"""macOS adapter: Homebrew packages, bash consumers and live readiness probes."""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Dict, List, Optional

from runner import process
from runner.adapter import Adapter
from runner.model import CONVERGED, FAILED, MISSING, UNSUPPORTED, WARNING, Result
from runner.providers import HomebrewProvider

SNIPPET_KINDS = {"bash-profile-snippet", "zsh-profile-snippet"}
CONSUMER_KINDS = SNIPPET_KINDS | {
    "ssh-authorized-keys", "ssh-config", "smb-share-mount", "wireguard-client-tunnel",
    "remote-login", "power-settings", "wireguard-endpoint-switch", "pinned-apps",
}
# Consumers that read 1Password items. Only these (and the runner's own `op`
# checks) receive the run's 1Password session. Must equal the builder's
# SECRET_BACKED_KINDS (a test checks this).
OP_KINDS = {"ssh-authorized-keys", "smb-share-mount", "wireguard-client-tunnel"}
OP_MODES = ("app", "manual")
_SESSION_LINE = re.compile(r'^export (OP_SESSION_[A-Za-z0-9_]+)="([A-Za-z0-9_-]+)"$')
OP_ACCOUNT_ADD_HINT = "op account add --address my.1password.com --email <your 1Password email>"


def detect_op_mode(environ=None) -> str:
    """'app' (desktop-app integration) locally, 'manual' (password) over SSH.

    The 1Password desktop app is reachable only from the logged-in GUI
    session; an SSH login cannot use it. MCFG_OP_SIGNIN overrides detection.
    """
    environ = os.environ if environ is None else environ
    override = environ.get("MCFG_OP_SIGNIN", "").strip().lower()
    if override:
        return override  # validated where it is used, so a typo is reported
    return "manual" if environ.get("SSH_CONNECTION") or environ.get("SSH_TTY") else "app"


class MacOSAdapter(Adapter):
    platform = "macos"

    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.providers = [HomebrewProvider()]
        self.dispatch = str(self.root / "platforms" / "macos" / "consumers" / "dispatch.sh")
        self.readiness = str(self.root / "platforms" / "macos" / "consumers" / "wireguard-smb-readiness.sh")
        self.op_mode = detect_op_mode()
        # Run-scoped 1Password session for password sign-in (manual mode):
        # memory only, never in argv, details, reports or logs.
        self._op_env: Dict[str, str] = {}

    # -- 1Password session ------------------------------------------------------
    def _op_base_env(self) -> Dict[str, str]:
        # Keep `op` from trying the unreachable desktop app; only for the
        # runner's own child processes, never the operator's shell.
        return {"OP_BIOMETRIC_UNLOCK_ENABLED": "false"} if self.op_mode == "manual" else {}

    def op_env(self) -> Dict[str, str]:
        return {**self._op_base_env(), **self._op_env}

    def _consumer_env(self, node: dict) -> Optional[Dict[str, str]]:
        return (self.op_env() or None) if node.get("kind") in OP_KINDS else None

    def _op_has_account(self, op: str) -> bool:
        code, stdout, _ = process.capture([op, "account", "list", "--format", "json"],
                                          env=self.op_env(), timeout=30)
        if code != 0:
            return False
        try:
            return bool(json.loads(stdout or "[]"))
        except ValueError:
            return False

    def finish(self) -> None:
        """End the password-sign-in session so the token is useless after the run."""
        if not self._op_env:
            return
        op = shutil.which("op")
        if op:
            process.capture([op, "signout"], env=self.op_env(), timeout=30)
        self._op_env.clear()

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
        if kind in SNIPPET_KINDS:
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

    # -- readiness --------------------------------------------------------------
    def probe_readiness(self, node: dict) -> Result:
        check = node.get("check")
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

    def _probe_op_session(self) -> Result:
        if self.op_mode not in OP_MODES:
            return Result(FAILED, f"MCFG_OP_SIGNIN must be 'app' or 'manual', not '{self.op_mode}'")
        op = shutil.which("op")
        if not op:
            return Result(MISSING, "1Password CLI (op) is not installed")
        if self.op_mode == "manual" and not self._op_has_account(op):
            return Result(
                MISSING,
                "this session cannot use the 1Password desktop app (SSH) and no account is set up "
                f"for password sign-in; run once by hand: {OP_ACCOUNT_ADD_HINT}",
            )
        # `op whoami` reports the session only; it reads no vault items.
        code, _, _ = process.capture([op, "whoami"], env=self.op_env(), timeout=30)
        if code == 0:
            how = "password session for this run" if self._op_env else (
                "desktop-app integration" if self.op_mode == "app" else "existing session")
            return Result(CONVERGED, f"1Password CLI is signed in ({how})")
        if self.op_mode == "manual":
            return Result(
                MISSING,
                "1Password CLI is not signed in; over SSH --apply asks for your 1Password password "
                "once and keeps the session in memory for this run only (signed out at the end)",
            )
        return Result(
            MISSING,
            "1Password CLI is not signed in; unlock 1Password and enable "
            "Settings > Developer > Integrate with 1Password CLI",
        )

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

    def live_test(self, node: dict) -> Optional[Result]:
        # Signing in changes no machine state; finish() ends a password session.
        return self.apply_readiness(node) if node.get("check") == "onepassword-session" else None

    def apply_readiness(self, node: dict) -> Optional[Result]:
        if node.get("check") == "onepassword-session":
            op = shutil.which("op")
            if not op or self.op_mode not in OP_MODES:
                return None
            if self.op_mode == "manual":
                if not self._op_has_account(op):
                    # Adding an account is a lasting change: left to the operator.
                    return Result(MISSING, f"no account is set up for password sign-in; run once by hand: "
                                           f"{OP_ACCOUNT_ADD_HINT}")
                print("Signing in to 1Password with your account password (the desktop app is "
                      "unreachable over SSH). The session is kept in memory for this run only.",
                      file=sys.stderr, flush=True)
            # The runner's equivalent of `eval $(op signin)`: prompts stay on the
            # terminal, stdout is captured. `op signin` refuses to print a
            # session to a terminal, so stdout is never left on the TTY.
            code, stdout = process.interactive_capture_stdout([op, "signin"], env=self.op_env())
            # Like the shell under eval, ignore blank and `#` comment lines.
            lines = [line.strip() for line in stdout.splitlines()
                     if line.strip() and not line.strip().startswith("#")]
            sessions = [match for match in (_SESSION_LINE.match(line) for line in lines) if match]
            del stdout
            if code != 0:
                return Result(MISSING, "1Password sign-in was not completed")
            if len(sessions) == 1 and len(lines) == 1:
                name, token = sessions[0].group(1), sessions[0].group(2)
                self._op_env = {name: token}
                return Result(CONVERGED, "signed in for this run")
            if not lines and self.op_mode == "app":
                # Desktop-app integration: the app holds the session, nothing to keep.
                return Result(CONVERGED, "signed in")
            return Result(MISSING, "1Password sign-in did not return a session")
        # WireGuard path readiness has no safe automatic remediation.
        return None


def create_adapter(root: Path) -> MacOSAdapter:
    return MacOSAdapter(root)
