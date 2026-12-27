"""Installed command. Keep identity validation in the bundle's native entry point."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

MODES = {"apply": "Apply", "resume": "Resume", "cancel": "Cancel", "status": "Status", "verify": "VerifyManual",
         "audit": "Audit", "dry-run": "DryRun", "export": "Export", "list": "List"}


def state_file():
    if sys.platform == "win32":
        return Path(os.environ["LOCALAPPDATA"]) / "MachineConfigs/state/apply.json"
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/MachineConfigs/state/apply.json"
    base = Path(os.environ.get("XDG_STATE_HOME", ""))
    return (base if base.is_absolute() else Path.home() / ".local/state") / "machineconfigs/apply.json"


def pending():
    try:
        record = json.loads(state_file().read_bytes())
    except (OSError, ValueError):
        return None
    if (isinstance(record, dict) and record.get("schema") == 1 and record.get("automatic") is True
            and record.get("phase") in ("running", "restart")):
        return record
    return None


def login():
    if not pending():
        return 0
    if sys.platform == "win32":
        return subprocess.call([str(Path(sys.executable).with_name("python.exe")), "-I",
                                str(Path(__file__).resolve()), "--continue"],
                               creationflags=subprocess.CREATE_NEW_CONSOLE)
    if sys.platform == "darwin":
        return subprocess.call(["/usr/bin/open", "-a", "Terminal",
                                str(Path(__file__).with_name("resume.command"))])
    return main(["--continue"])


def unchanged(root, raw, record):
    # Do not start any code from a replacement bundle automatically.
    if (record.get("root") != str(root) or record.get("bundle") != hashlib.sha256(raw).hexdigest()):
        return False
    for item in json.loads(raw)["files"]:
        path = (root / item["path"]).resolve()
        # The runner checks the full manifest under its exclusive lock. Before
        # starting it, verify every executable component of the bootstrap.
        if not item["path"].startswith(("platforms/", "configuremachine.", "platform-target.")):
            continue
        if not path.is_relative_to(root) or hashlib.sha256(path.read_bytes()).hexdigest() != item["sha256"]:
            return False
    return True


def main(argv):
    if argv == ["--login"]:
        return login()
    automatic = argv == ["--continue"]
    if automatic:
        record = pending()
        if not record or not sys.stdin.isatty() or not sys.stdout.isatty():
            return 0
        argv = ["resume"]
    parser = argparse.ArgumentParser(
        prog="mcfg", description="Manage the bundle in ~/mcfg.", allow_abbrev=False,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""Commands:
  status     Show saved progress and the next action (default).
  audit      Check the machine live, without changing configuration.
  apply      Configure outstanding work. Use --full to recheck all selected work.
  verify     Confirm manual packages you have tested. No installation or elevation.
  resume     Continue an interrupted apply in its original scope.
  cancel     Cancel pending recovery without losing verified checks.
  dry-run    Preview the plan without running checks.
  list       Show configuration IDs in execution order.
  export     Save selected data before a reset.
  version    Show the installed profile and distribution version.

Examples: mcfg status --json
          mcfg apply --only package.git --full""")
    parser.add_argument("command", nargs="?", default="status", choices=[*MODES, "version", "help"])
    parser.add_argument("--only", "-Only", action="append", default=[], metavar="ID")
    parser.add_argument("--full", "-Full", action="store_true", help="Validate all selected work on apply.")
    parser.add_argument("--json", "-Json", action="store_true")
    parser.add_argument("-v", "--verbose", "-Verbose", action="store_true",
                        help="Include unmanaged software in audit, apply and resume reports.")
    parser.add_argument("--non-interactive", "-NonInteractive", action="store_true")
    args = parser.parse_args(argv)
    if args.command == "help":
        parser.print_help()
        return 0
    root = (Path.home() / "mcfg").resolve()
    raw = (root / "BUILD-MANIFEST.json").read_bytes()
    if automatic and not unchanged(root, raw, record):
        print("Interrupted setup: bundle changed. Review it and run mcfg apply.", file=sys.stderr)
        return 4
    manifest = json.loads(raw)
    profile = manifest["profile"]
    if not re.fullmatch(r"[A-Za-z0-9_-]+", profile):
        parser.error("Invalid bundled profile.")
    if args.command == "version":
        print(json.dumps({"profile": profile, "version": manifest["version"]}) if args.json
              else f"MachineConfigs v{manifest['version']} ({profile})")
        return 0
    windows = sys.platform == "win32"
    if windows:
        shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        command = [str(shell), "-NoProfile", "-ExecutionPolicy", "RemoteSigned", "-File",
                   str(root / "configuremachine.ps1"), "-Profile", profile, "-" + MODES[args.command]]
    else:
        mode = "verify-manual" if args.command == "verify" else args.command
        command = ["/bin/bash", str(root / "configuremachine.sh"), "--profile", profile, "--" + mode]
    ids = [key for value in args.only for key in value.split(",")]
    if any(not re.fullmatch(r"[A-Za-z0-9_.-]+", key) or key.startswith("-") for key in ids):
        parser.error("Invalid configuration ID.")
    if windows and ids:
        command += ["-Only", ",".join(ids)]
    else:
        for key in ids:
            command += ["--only", key]
    for selected, win, unix in ((args.full, "-Full", "--full"), (args.json, "-Json", "--json"),
                                (args.verbose, "-Verbose", "--verbose"),
                                (args.non_interactive, "-NonInteractive", "--non-interactive"),
                                (automatic, "-Automatic", "--automatic")):
        if selected:
            command.append(win if windows else unix)
    return subprocess.call(command, cwd=root)


if __name__ == "__main__":
    try:
        result = main(sys.argv[1:])
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"Cannot open the installed ~/mcfg bundle. Check delivery and run mcfg apply. ({error})",
              file=sys.stderr)
        result = 4
    if sys.argv[1:] == ["--continue"] and sys.platform == "win32" and sys.stdin.isatty():
        input("Press Enter to close setup.")
    raise SystemExit(result)
