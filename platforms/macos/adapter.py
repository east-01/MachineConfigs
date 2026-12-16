"""macOS adapter: Homebrew packages, bash consumers and live readiness probes."""
from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Optional

from runner import process
from runner.adapter import Adapter
from runner.model import CONVERGED, FAILED, MISSING, UNSUPPORTED, WARNING, Result
from runner.onepassword import OnePasswordSession, detect_op_mode  # noqa: F401 (re-exported)
from runner.providers import HomebrewProvider

SNIPPET_KINDS = {"bash-profile-snippet", "zsh-profile-snippet"}
LOADER_KINDS = {"bash-profile-loader", "zsh-profile-loader"}
CONSUMER_KINDS = SNIPPET_KINDS | LOADER_KINDS | {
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
        if kind in {"path-item", "bin-script"}:
            return self.script_argv(mode, node)
        if kind not in CONSUMER_KINDS:
            return None
        if kind in LOADER_KINDS:
            args: List[str] = []
            for member in node.get("members", []):
                args.extend([member["id"], member["source"], str(member["order"])])
            return ["/bin/bash", self.dispatch, mode, kind, *args]
        return ["/bin/bash", self.dispatch, mode, kind, node["name"], *node.get("args", [])]

    def probe_configuration(self, node: dict) -> Result:
        argv = self._consumer_argv("verify", node)
        if argv is None:
            return super().probe_configuration(node)
        return process.consumer_probe(argv, env=self._consumer_env(node))

    def apply_configuration(self, node: dict) -> Optional[Result]:
        argv = self._consumer_argv("apply", node)
        if argv is None:
            return None
        return process.consumer_apply(argv, env=self._consumer_env(node))

    def replace(self, node: dict) -> Optional[Result]:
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
