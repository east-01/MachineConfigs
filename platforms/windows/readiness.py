"""Windows checks for export: the store, and Unison's reset readiness. Read-only."""
from __future__ import annotations

import json
import os
import shutil
import socket
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, Optional

from runner import process
from runner.model import CONVERGED, MISSING, WARNING, Result


def can_add_files(folder: Path) -> bool:
    """Open the folder for adding files, without adding one."""
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                   wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    # FILE_ADD_FILE | FILE_ADD_SUBDIRECTORY; share all; OPEN_EXISTING; BACKUP_SEMANTICS (folders).
    handle = kernel.CreateFileW(str(folder), 0x2 | 0x4, 7, None, 3, 0x02000000, None)
    if handle in (None, wintypes.HANDLE(-1).value):
        return False
    kernel.CloseHandle(handle)
    return True


def on_this_machines_system_drive(folder: Path) -> bool:
    # resolve() follows junctions and subst drives, and turns a mapped drive into its share.
    resolved = str(folder.resolve())
    if resolved.startswith("\\\\?\\UNC\\"):
        resolved = "\\\\" + resolved[8:]
    elif resolved.startswith("\\\\?\\"):
        resolved = resolved[4:]
    if resolved.startswith("\\\\"):
        host = resolved[2:].split("\\", 1)[0].lower()
        if host.split(".")[0] in {"localhost", "127", socket.gethostname().split(".")[0].lower()}:
            return True
        try:
            return host in socket.gethostbyname_ex(socket.gethostname())[2]
        except OSError:
            return False
    return resolved[:2].lower() == os.environ.get("SystemDrive", "C:").lower()


def check_store(roots: Dict[str, str], writable: Callable[[Path], bool] = can_add_files,
                local: Callable[[Path], bool] = on_this_machines_system_drive) -> Result:
    if not roots:
        return Result(MISSING, "the plan names no export folders")
    for name, value in sorted(roots.items()):
        folder = Path(value)
        try:
            if not folder.is_dir():
                return Result(MISSING, f"{name}: {folder} is not reachable from this session")
            if local(folder):
                return Result(MISSING, f"{name}: {folder} is on this machine's system drive, which a reset erases")
            if not writable(folder):
                return Result(MISSING, f"{name}: {folder} is not writable")
        except OSError as error:
            return Result(MISSING, f"{name}: {folder} could not be checked ({error})")
    return Result(CONVERGED, f"writable and off this machine: {', '.join(roots[name] for name in sorted(roots))}")


def check_unison(max_age_hours: int, capture: Callable = process.capture,
                 now: Optional[datetime] = None, hostname: Optional[str] = None) -> Result:
    """MISSING for spooled records; WARNING where safety can't be confirmed."""
    local, roaming = os.environ.get("LOCALAPPDATA", ""), os.environ.get("APPDATA", "")
    spool = Path(local) / "unisonw" / "spool.jsonl"
    try:
        # Read here too: `unisonw status` gives no count when the hub is unreachable.
        count = sum(1 for line in spool.read_text(encoding="utf-8").splitlines() if line.strip())
    except FileNotFoundError:
        count = 0
    except (OSError, ValueError) as error:
        return Result(MISSING, f"the unisonw spool could not be read ({error})")
    if count:
        return Result(MISSING, f"run `unisonw` to deliver {count} spooled ledger record{'s' if count != 1 else ''}")
    if not (Path(roaming) / "unisonw" / "config.ini").is_file():
        return Result(CONVERGED, "unisonw is not set up here and nothing is spooled")
    command = shutil.which("unisonw") or str(Path(local) / "MachineConfigs" / "bin" / "unisonw.cmd")
    if not os.path.isfile(command):
        return Result(WARNING, "unisonw is not installed, so the last sync is unknown; run a final sync before resetting")
    code, stdout, stderr = capture([command, "status", "--json"], timeout=90)
    try:
        if code != 0:
            raise ValueError(process.last_line(stderr, stdout) or f"exit {code}")
        me = (hostname or socket.gethostname()).lower()
        runs = {name: run for name, hosts in json.loads(stdout)["profiles"].items()
                for host, run in hosts.items() if host.lower() == me}
        moment = now or datetime.now(timezone.utc)
        notes = []
        for name, run in sorted(runs.items()):
            age = (moment - datetime.fromisoformat(run["time"].replace("Z", "+00:00"))).total_seconds() / 3600
            if run["result"] != "complete":
                notes.append(f"{name}: the last sync ended '{run['result']}'")
            elif age > max_age_hours:
                when = f"{age / 24:.0f} days" if age >= 48 else f"{age:.0f} hours"
                notes.append(f"{name}: last sync was {when} ago")
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        return Result(WARNING, f"the last sync could not be checked ({error}); run a final sync before resetting")
    if not runs:
        return Result(WARNING, "no sync from this machine is recorded; run a final sync before resetting")
    if notes:
        return Result(WARNING, "; ".join(notes) + "; run a final sync before resetting")
    return Result(CONVERGED, f"nothing spooled and the last sync is under {max_age_hours} hours old "
                             "(edits made since then are not detected)")
