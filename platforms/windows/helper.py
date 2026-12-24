"""The runner's side of the elevated helper: start it, end the attended window, stop it.

Consumers send their requests through Invoke-Elevated (consumers/lib.ps1). See
docs/specs/unattended-apply.md.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import shutil
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable, Optional

from runner import process

HELPER = "platforms/windows/consumers/elevated-helper.ps1"
PIPE_BUSY_SECONDS = 10
CONTROL_SECONDS = 30
# Read by the .NET runtime or PowerShell before any script could clear them.
EARLY_VARIABLES = (
    "COR_ENABLE_PROFILING", "COR_PROFILER", "COR_PROFILER_PATH", "COR_PROFILER_PATH_32", "COR_PROFILER_PATH_64",
    "COMPlus_Version", "COMPlus_InstallRoot", "COMPlus_ApplicationMigrationRuntimeActivationConfigPath",
    "APPDOMAIN_MANAGER_ASM", "APPDOMAIN_MANAGER_TYPE", "DEVPATH", "PSExecutionPolicyPreference",
)


def system_directory() -> str:
    """From Windows, not from %SystemRoot%."""
    import ctypes
    buffer = ctypes.create_unicode_buffer(260)
    if not ctypes.windll.kernel32.GetSystemDirectoryW(buffer, 260):
        raise OSError("the Windows system directory could not be resolved")
    return buffer.value


def bootstrap(root: Path, manifest_hash: str, helper_hash: str, session: Path, runner_pid: int, mode: str) -> str:
    """The elevated command line: fixed when UAC is approved, and readable in its details.

    It checks the helper's bytes and runs those bytes, so a file changed after
    approval is never loaded. No double quotes: the whole command sits in them.
    """
    def quote(value: object) -> str:
        text = str(value)
        # cmd expands % even inside quotes.
        if set('"%\r\n') & set(text):
            raise ValueError("unsupported character in a path")
        # PowerShell also treats typographic quotes as single quotes.
        return "'" + re.sub("(['\u2018\u2019\u201a\u201b])", r"\1\1", text) + "'"

    if not all(re.fullmatch(r"[0-9a-fA-F]{64}", value) for value in (manifest_hash, helper_hash)):
        raise ValueError("invalid SHA-256")
    if mode not in ("apply", "export"):
        raise ValueError("invalid helper mode")
    script = "; ".join((
        "$ErrorActionPreference='Stop'",
        "$env:PSModulePath=[Environment]::SystemDirectory+'\\WindowsPowerShell\\v1.0\\Modules'",
        f"$b=[IO.File]::ReadAllBytes({quote(root / HELPER)})",
        "$h=[BitConverter]::ToString([Security.Cryptography.SHA256]::Create().ComputeHash($b)).Replace('-','')",
        f"if($h -ne '{helper_hash}'){{exit 9}}",
        "& ([scriptblock]::Create([Text.Encoding]::UTF8.GetString($b).TrimStart([char]0xFEFF)))"
        f" -Root {quote(root)} -ManifestHash '{manifest_hash}' -SessionFile {quote(session)}"
        f" -RunnerPid {int(runner_pid)} -Mode {mode}",
    ))
    system = system_directory()
    powershell = rf"{system}\WindowsPowerShell\v1.0\powershell.exe"
    clear = "&".join([*(f'set "{name}="' for name in EARLY_VARIABLES),
                      rf'set "PSModulePath={system}\WindowsPowerShell\v1.0\Modules"',
                      'set "PSModuleAnalysisCachePath=NUL"'])
    # Arguments for System32\cmd.exe. /s keeps every inner quote; /d skips AutoRun.
    return (f'/d /v:off /s /c "{clear}&"{powershell}" -NoProfile -NonInteractive '
            f'-ExecutionPolicy RemoteSigned -Command "& {{ {script} }}""')


def pipe_server(name: str) -> Optional[int]:
    import ctypes
    import msvcrt
    from ctypes import wintypes
    try:
        with open(rf"\\.\pipe\{name}", "r+b", buffering=0) as stream:
            found = wintypes.ULONG()
            query = ctypes.windll.kernel32.GetNamedPipeServerProcessId
            query.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.ULONG))
            return found.value if query(msvcrt.get_osfhandle(stream.fileno()), ctypes.byref(found)) else None
    except OSError:
        return None


def parent_process(pid: int) -> Optional[int]:
    """Works for an elevated process too, which can't be opened from here."""
    import ctypes
    from ctypes import wintypes

    class Entry(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("usage", wintypes.DWORD), ("pid", wintypes.DWORD),
                    ("heap", ctypes.c_size_t), ("module", wintypes.DWORD), ("threads", wintypes.DWORD),
                    ("parent", wintypes.DWORD), ("priority", wintypes.LONG), ("flags", wintypes.DWORD),
                    ("exe", wintypes.WCHAR * 260)]

    kernel = ctypes.WinDLL("kernel32")
    kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    for name in ("Process32FirstW", "Process32NextW"):
        getattr(kernel, name).argtypes = (wintypes.HANDLE, ctypes.POINTER(Entry))
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    listing = kernel.CreateToolhelp32Snapshot(2, 0)
    try:
        entry = Entry()
        entry.size = ctypes.sizeof(Entry)
        more = kernel.Process32FirstW(listing, ctypes.byref(entry))
        while more:
            if entry.pid == pid:
                return entry.parent
            more = kernel.Process32NextW(listing, ctypes.byref(entry))
        return None
    finally:
        kernel.CloseHandle(listing)


class Helper:
    def __init__(self, root: Path, powershell: str, capture: Callable = process.capture) -> None:
        self.root, self.powershell, self._capture = root, powershell, capture
        self.folder: Optional[Path] = None
        self.session: Optional[Path] = None
        self.pipe = self.token = ""
        self.running = False

    def start(self, mode: str, ready_seconds: float = 60) -> str:
        """Show the one UAC prompt. Returns why there is no helper, or ''."""
        try:
            manifest = (self.root / "BUILD-MANIFEST.json").read_bytes()
            expected = {item["path"]: item["sha256"] for item in json.loads(manifest)["files"]}[HELPER]
        except (OSError, ValueError, KeyError, TypeError):
            return "the elevated helper needs a built bundle (BUILD-MANIFEST.json is missing or incomplete)"
        self.folder = Path(tempfile.mkdtemp(prefix="mcfg-helper-"))
        self.session = self.folder / "session.json"
        self.pipe = f"mcfg-{secrets.token_hex(16)}"
        self.token = secrets.token_hex(32)
        try:
            self._save_session(0)
            arguments = bootstrap(self.root, hashlib.sha256(manifest).hexdigest(), expected,
                                  self.session, os.getpid(), mode)
        except (OSError, ValueError) as error:
            self.discard()
            return f"the elevated helper could not be prepared: {error}"
        code, stdout, _ = self._capture([
            self.powershell, "-NoProfile", "-NonInteractive", "-File",
            str(self.root / "platforms/windows/consumers/helper-start.ps1"),
            "-ArgumentsBase64", base64.b64encode(arguments.encode("utf-8")).decode("ascii"),
        ], timeout=300)
        starter = process.last_line(stdout)
        if code != 0 or not starter.isdigit():
            self.discard()
            return "administrator approval was declined"
        if self.await_ready(int(starter), ready_seconds):
            return ""
        self.discard()
        return "the elevated helper did not start"

    def _save_session(self, helper_pid: int) -> None:
        assert self.session is not None
        self.session.write_text(json.dumps(
            {"pipe": self.pipe, "token": self.token, "helper_pid": helper_pid}), encoding="utf-8")

    def await_ready(self, starter_pid: int, ready_seconds: float) -> bool:
        """The helper is PowerShell under the cmd that was approved; no other pipe server will do."""
        deadline = time.monotonic() + ready_seconds
        while time.monotonic() < deadline:
            server = pipe_server(self.pipe)
            if server and parent_process(server) == starter_pid and self.control("ping", wait=1, limit=5):
                self._save_session(server)
                self.running = True
                return True
            time.sleep(0.3)
        return False

    def control(self, operation: str, wait: float = PIPE_BUSY_SECONDS, limit: float = CONTROL_SECONDS) -> bool:
        """False when the helper refuses or doesn't answer in time; it never hangs the run."""
        answer: list = []
        worker = threading.Thread(target=lambda: answer.append(self._control(operation, wait)), daemon=True)
        worker.start()
        worker.join(wait + limit)
        return bool(answer and answer[0])

    def _control(self, operation: str, wait: float) -> bool:
        deadline = time.monotonic() + wait
        while True:
            try:
                with open(rf"\\.\pipe\{self.pipe}", "r+b", buffering=0) as stream:
                    stream.write(json.dumps({"token": self.token, "operation": operation}).encode("utf-8") + b"\n")
                    received = b""
                    while not received.endswith(b"\n"):
                        chunk = stream.read(4096)
                        if not chunk:
                            break
                        received += chunk
                return json.loads(received.decode("utf-8-sig")).get("Code") == 0
            except (OSError, ValueError):
                if time.monotonic() >= deadline:
                    return False
                time.sleep(0.2)

    def stop(self) -> None:
        if self.running:
            # If it can't be reached it still exits when the runner does.
            self.control("shutdown", wait=2, limit=5)
        self.discard()

    def discard(self) -> None:
        self.running = False
        if self.folder:
            shutil.rmtree(self.folder, ignore_errors=True)
        self.folder = self.session = None
