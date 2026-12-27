"""macOS adapter: Homebrew packages, bash consumers and live readiness probes."""
from __future__ import annotations

from pathlib import Path
import os
import plistlib
from typing import Dict, List, Optional

from runner import process
from runner.adapter import Adapter
from runner.model import CONVERGED, DRIFT, FAILED, MISSING, UNSUPPORTED, WARNING, Result
from runner.onepassword import OnePasswordSession, detect_op_mode  # noqa: F401 (re-exported)
from runner.providers import HomebrewProvider

LOADER_KINDS = {"bash-profile-loader", "zsh-profile-loader"}
CONSUMER_KINDS = LOADER_KINDS | {
    "ssh-authorized-keys", "ssh-config", "smb-share-mount", "wireguard-client-tunnel",
    "remote-login", "power-settings", "wireguard-endpoint-switch", "pinned-apps",
}


class MacOSAdapter(OnePasswordSession, Adapter):
    platform = "macos"

    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.providers = [HomebrewProvider()]
        self.dispatch = str(self.root / "platforms" / "macos" / "consumers" / "dispatch.sh")
        self.readiness = str(self.root / "platforms" / "macos" / "consumers" / "wireguard-smb-readiness.sh")
        self.init_onepassword()

    def host_facts(self) -> Dict[str, str]:
        facts = super().host_facts()
        _, version, _ = process.capture(["/usr/bin/sw_vers", "-productVersion"])
        _, model, _ = process.capture(["/usr/sbin/sysctl", "-n", "hw.model"])
        facts["os"] = f"macOS {version.strip()}" if version.strip() else facts["os"]
        if model.strip():
            facts["model"] = model.strip()
        return facts

    # -- configurations -------------------------------------------------------
    def _consumer_argv(self, mode: str, node: dict) -> Optional[List[str]]:
        kind = node.get("kind")
        if kind not in CONSUMER_KINDS:
            return None
        if kind in LOADER_KINDS:
            args: List[str] = []
            for member in node.get("members", []):
                args.extend([member["id"], member["source"], str(member["order"])])
            return ["/bin/bash", self.dispatch, mode, kind, *args]
        return ["/bin/bash", self.dispatch, mode, kind, node["name"], *node.get("args", [])]

    def probe_configuration(self, node: dict) -> Result:
        if node.get("kind") == "login-resume":
            return self._login_resume(False)
        argv = self._consumer_argv("verify", node)
        if argv is None:
            return super().probe_configuration(node)
        return process.consumer_probe(argv, env=self._consumer_env(node))

    def apply_configuration(self, node: dict) -> Optional[Result]:
        if node.get("kind") == "login-resume":
            return self._login_resume(True)
        argv = self._consumer_argv("apply", node)
        if argv is None:
            return None
        return process.consumer_apply(argv, env=self._consumer_env(node))

    @staticmethod
    def _login_resume(apply):
        """LaunchAgent checks at the next GUI login. Only pending work opens Terminal."""
        home = Path.home()
        scripts = home / ".config/machineconfigs/scripts/mcfg"
        label = "local.machineconfigs.resume"
        script = scripts / "mcfg.py"
        if not script.is_file():
            return Result(MISSING, "Login recovery requires the installed mcfg command")
        agent = plistlib.dumps(dict(Label=label, RunAtLoad=True, LimitLoadToSessionType="Aqua",
                                    ProgramArguments=["/usr/bin/python3", "-I", str(script), "--login"]))
        command = b'#!/bin/sh\nexec /usr/bin/python3 -I "$HOME/.config/machineconfigs/scripts/mcfg/mcfg.py" --continue\n'
        files = [(scripts / "resume.command", command, 0o700),
                 (home / "Library/LaunchAgents" / (label + ".plist"), agent, 0o600)]
        missing = []
        for path, content, mode in files:
            if any(p.is_symlink() for p in [path, *path.parents]):
                return Result(DRIFT, f"Linked login recovery path: {path}")
            if not path.exists():
                missing.append((path, content, mode))
            elif (not path.is_file() or path.read_bytes() != content
                  or path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o022
                  or (mode == 0o700 and not os.access(path, os.X_OK))):
                return Result(DRIFT, f"Existing login recovery file differs; review {path}")
        if missing and not apply:
            return Result(MISSING, "Login recovery is not installed")
        for path, content, mode in missing:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as handle:
                handle.write(content)
            path.chmod(mode)
        return Result(CONVERGED, "Current user's login recovery configured")

    def replace(self, node: dict) -> Optional[Result]:
        if self.uses_resource(node):
            return None
        argv = self._consumer_argv("replace", node)
        return process.consumer_replace(argv, env=self._consumer_env(node)) if argv else None

    def probe_os_app(self, node: dict) -> Result:
        launch = node.get("launch", "")
        path = launch[4:] if launch.startswith("app@") else ""
        if path and (Path(path) / "Contents" / "Info.plist").is_file():
            return Result(CONVERGED, f"found {path}")
        return Result(FAILED, f"not found at {path or launch}")

    # -- readiness --------------------------------------------------------------
    def probe_readiness(self, node: dict) -> Result:
        check = node.get("kind")
        if check == "wireguard-path":
            code, stdout, stderr = process.capture(["/bin/bash", self.readiness, *node.get("args", [])], timeout=30)
            detail = process.last_line(stderr, stdout)
            if code == 0:
                return Result(CONVERGED, detail)
            tunnel = (node.get("args") or ["?"])[0]
            if "utun" in detail or "inspectable" in detail:
                detail += (f"; if the tunnel is configured, its boot LaunchDaemon should bring it up "
                           f"(manually: sudo wg-quick up /etc/wireguard/{tunnel}.conf)")
            return Result(MISSING, detail)
        if check == "onepassword-session":
            return self._probe_op_session()
        if check == "filevault-unattended-boot":
            return self._probe_filevault()
        return super().probe_readiness(node)

    def _probe_filevault(self) -> Result:
        # `fdesetup status` reports state without root and changes nothing.
        code, stdout, stderr = process.capture(["/usr/bin/fdesetup", "status"], timeout=30)
        state = process.last_line(stdout.splitlines()[0] if stdout.strip() else "", stderr)
        if code == 0 and "FileVault is Off" in stdout:
            return Result(CONVERGED, "FileVault is off; the Mac boots unattended after a restart")
        if code == 0 and ("FileVault is On" in stdout or "progress" in stdout):
            return Result(
                WARNING,
                f"{state} An unplanned reboot (power cut, crash) stops at the disk-unlock "
                "screen, so SSH stays down until someone unlocks it locally. For planned "
                "reboots use: sudo fdesetup authrestart",
            )
        return Result(WARNING, f"could not determine FileVault state ({state or f'exit {code}'})")


def create_adapter(root: Path) -> MacOSAdapter:
    return MacOSAdapter(root)
