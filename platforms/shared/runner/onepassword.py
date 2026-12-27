"""1Password CLI session handling for the platform adapters."""
from __future__ import annotations

import getpass
import json
import os
import re
import shutil
import sys
from typing import Dict, Optional

from . import process
from .model import CONVERGED, FAILED, MISSING, Result

OP_MODES = ("app", "manual")
POSIX_SESSION_LINE = re.compile(r'^export (OP_SESSION_[A-Za-z0-9_]+)="([A-Za-z0-9_-]+)"$')
# PowerShell, cmd or POSIX form, depending on the shell `op` believes it is in.
# op 2.43 on Windows appends its help on the same line after the assignment:
#   $env:OP_SESSION_x="token"; # This command is meant to be used with ...
# so a trailing `# comment` is allowed; any other text after it is not.
WINDOWS_SESSION_LINE = re.compile(
    r'^(?:\$env:|set |export )(OP_SESSION_[A-Za-z0-9_]+) ?= ?"?([A-Za-z0-9_-]+)"?;?(?:\s*#.*)?$',
    re.IGNORECASE)
OP_ACCOUNT_ADD_HINT = "op account add --address my.1password.com --email <your 1Password email>"
# `op signin` attempts per run when the operator asks to try again.
SIGNIN_ATTEMPTS = 3
OP_ACCOUNT_ADD_FAILED = "1Password account setup was not completed; no account was confirmed."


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


class OnePasswordSession:
    """Adapter mixin. Call init_onepassword() from the adapter's __init__."""

    session_line = POSIX_SESSION_LINE
    comment_prefixes = ("#",)

    def init_onepassword(self) -> None:
        self.op_mode = detect_op_mode()
        # Run-scoped 1Password session for password sign-in (manual mode):
        # memory only, never in argv, details, reports or logs.
        self._op_env: Dict[str, str] = {}

    def _op_base_env(self) -> Dict[str, str]:
        # Keep `op` from trying the unreachable desktop app; only for the
        # runner's own child processes, never the operator's shell.
        return {"OP_BIOMETRIC_UNLOCK_ENABLED": "false"} if self.op_mode == "manual" else {}

    def op_env(self) -> Dict[str, str]:
        return {**self._op_base_env(), **self._op_env}

    def read_item_json(self, vault: str, item: str) -> tuple[Optional[str], Optional[str]]:
        """Resolve a complete item in the operator's CLI session, in memory only.

        The returned JSON must be passed to the consuming operation through a
        protected file or stdin; never include it in a Result, argv, or log.
        """
        if (not isinstance(vault, str) or not vault.strip()
                or not isinstance(item, str) or not item.strip()
                or any(ord(c) < 32 for c in vault + item)):
            return None, "invalid 1Password vault or item reference"
        op = shutil.which("op")
        if not op:
            return None, "1Password CLI (op) is not installed"
        code, stdout, _ = process.capture(
            [op, "item", "get", item, "--vault", vault, "--format", "json"],
            env=self.op_env(), timeout=60,
        )
        if code != 0:
            return None, "could not retrieve the 1Password item; check sign-in and item access"
        def unique(pairs):
            data = dict(pairs)
            if len(data) != len(pairs):
                raise ValueError("duplicate JSON field")
            return data

        try:
            parsed = json.loads(stdout, object_pairs_hook=unique)
        except (TypeError, ValueError, RecursionError):
            return None, "1Password returned invalid item JSON"
        if "\ufffd" in stdout:
            return None, "1Password returned invalid item encoding"
        if not isinstance(parsed, dict):
            return None, "1Password returned an unexpected item"
        return stdout, None

    def _consumer_env(self, node: dict) -> Optional[Dict[str, str]]:
        return (self.op_env() or None) if "onepassword.session" in node.get("depends_on", []) else None

    def _op_has_account(self, op: str) -> bool:
        code, stdout, _ = process.capture([op, "account", "list", "--format", "json"],
                                          env=self.op_env(), timeout=30)
        if code != 0:
            return False
        try:
            return bool(json.loads(stdout or "[]"))
        except ValueError:
            return False

    def ensure_session(self) -> Optional[Result]:
        if self._probe_op_session().status == CONVERGED:
            return None
        outcome = self._sign_in_op()
        return outcome or Result(MISSING, "1Password CLI is not signed in")

    def leave_attended(self) -> None:
        # Stage 3 makes no op calls, so the session ends before the long work.
        self.release_session()

    def finish(self) -> None:
        self.release_session()

    def release_session(self) -> None:
        """End the password-sign-in session so the token is useless from here on."""
        if not self._op_env:
            return
        op = shutil.which("op")
        if op:
            process.capture([op, "signout"], env=self.op_env(), timeout=30)
        self._op_env.clear()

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
                "for password sign-in; --apply can set one up interactively",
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

    def live_test(self, node: dict) -> Optional[Result]:
        # Signing in changes no machine state; finish() ends a password session.
        return self._sign_in_op(setup_account=False) if node.get("kind") == "onepassword-session" else None

    def apply_readiness(self, node: dict) -> Optional[Result]:
        # Other checks (for example the WireGuard path) have no safe automatic remediation.
        return self._sign_in_op(setup_account=True) if node.get("kind") == "onepassword-session" else None

    def _sign_in_op(self, setup_account: bool = False) -> Optional[Result]:
        op = shutil.which("op")
        if not op or self.op_mode not in OP_MODES:
            return None
        if self.op_mode == "manual":
            if not self._op_has_account(op):
                if not setup_account:
                    return Result(MISSING, "no account is set up for SSH password sign-in; "
                                           f"run: {OP_ACCOUNT_ADD_HINT}")
                if not getattr(sys.stdin, "isatty", lambda: False)():
                    return Result(MISSING, "1Password CLI has no account configured. Rerun --apply with an "
                                           "interactive terminal so `op account add` can prompt for the details.")
                if not self._add_op_account(op):
                    return Result(MISSING, OP_ACCOUNT_ADD_FAILED)
            print("Signing in to 1Password with your account password (the desktop app is "
                  "unreachable over SSH). The session is kept in memory for this run only.",
                  file=sys.stderr, flush=True)
        elif setup_account and not self._wait_for_app(op):
            return Result(MISSING, "1Password app sign-in and CLI integration were not completed")
        # The runner's equivalent of `eval $(op signin)`: prompts stay on the
        # terminal, stdout is captured. `op signin` refuses to print a
        # session to a terminal, so stdout is never left on the TTY.
        # A mistyped password or code gets another try, at a terminal only.
        for attempt in range(1, SIGNIN_ATTEMPTS + 1):
            code, stdout = process.interactive_capture_stdout([op, "signin"], env=self.op_env())
            if code == 0 or attempt == SIGNIN_ATTEMPTS or not self._retry_sign_in():
                break
            del stdout
        # Like the shell under eval, ignore blank and comment lines.
        lines = [line.strip() for line in stdout.splitlines()
                 if line.strip() and not line.strip().startswith(self.comment_prefixes)]
        sessions = [match for match in (self.session_line.match(line) for line in lines) if match]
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

    def _wait_for_app(self, op: str) -> bool:
        """A fresh install: wait while the operator signs in to the app and turns on CLI integration."""
        if not all(getattr(stream, "isatty", lambda: False)() for stream in (sys.stdin, sys.stderr)):
            return True  # nobody to wait for; op reports what is missing
        while not self._op_has_account(op):
            print("Open 1Password, sign in, and turn on Settings > Developer > Integrate with 1Password CLI. "
                  "Then press Enter here (s = skip what needs 1Password): ", end="", file=sys.stderr, flush=True)
            answer = sys.stdin.readline()
            if not answer or answer.strip().lower() == "s":
                return False
        return True

    @staticmethod
    def _retry_sign_in() -> bool:
        """After a failed `op signin`: try again? Only asked at a terminal."""
        if not all(getattr(stream, "isatty", lambda: False)() for stream in (sys.stdin, sys.stderr)):
            return False
        print("1Password sign-in failed (a mistyped password or code?). Try again? [Y/n] ",
              end="", file=sys.stderr, flush=True)
        answer = sys.stdin.readline()
        if not answer:
            print("", file=sys.stderr)
            return False
        return answer.strip().lower() in ("", "y", "yes")

    def _add_op_account(self, op: str) -> bool:
        """Collect account selectors and a hidden Secret Key; let `op` prompt for password."""
        print("1Password CLI needs an account for this SSH session. Enter the sign-in address "
              "and email. Enter the Secret Key at the hidden prompt; `op` will prompt for the "
              "password. MachineConfigs uses the Secret Key only in the child process environment "
              "and never puts it in argv, logs, or reports.",
              file=sys.stderr, flush=True)
        print("Sign-in address (for example, my.1password.com): ", end="", file=sys.stderr, flush=True)
        address = sys.stdin.readline().strip()
        print("1Password account email: ", end="", file=sys.stderr, flush=True)
        email = sys.stdin.readline().strip()
        if not address or not email:
            return False
        try:
            secret_key = getpass.getpass("1Password Secret Key (input hidden): ", stream=sys.stderr)
        except (EOFError, KeyboardInterrupt):
            return False
        if not secret_key:
            return False
        account_env = self.op_env()
        account_env["OP_SECRET_KEY"] = secret_key
        try:
            code = process.interactive(
                [op, "account", "add", "--address", address, "--email", email],
                env=account_env,
            )
        finally:
            account_env.pop("OP_SECRET_KEY", None)
            del secret_key
        return code == 0 and self._op_has_account(op)
