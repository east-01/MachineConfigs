"""Keep tests off the real machine, and stand in for the elevated helper.

A test once started a real UAC step: its fake Invoke-Elevated was replaced when
the consumer dot-sourced lib.ps1, and the elevated child had none of the fakes,
so it wrote this machine's real taskbar policy. So:

- consumers can't start UAC at all (only helper-start.ps1 can; see SafetyTests);
- every harness starts with GUARD, which refuses `Start-Process -Verb`;
- consumers that need elevation talk to FakeHelper, in this unelevated process.
"""
import json
import os
import secrets
import threading

# Functions win over cmdlets, also inside the scripts a harness calls.
GUARD = r"""
function Start-Process {
    [CmdletBinding()]
    param([string]$FilePath, $ArgumentList, $Verb, [switch]$NoNewWindow, [switch]$Wait, [switch]$PassThru, $WindowStyle)
    if ($Verb) { throw "TEST GUARD: refused to start $FilePath with -Verb $Verb." }
    Microsoft.PowerShell.Management\Start-Process @PSBoundParameters
}
"""


class FakeHelper:
    """A real named pipe, answered here. `handler(request)` returns the response."""

    def __init__(self, session_path, handler):
        import _winapi
        self._api = _winapi
        self.handler = handler
        self.requests = []
        self.name = f"mcfg-{secrets.token_hex(16)}"
        self.token = secrets.token_hex(32)
        self.session = session_path
        session_path.write_text(json.dumps(
            {"pipe": self.name, "token": self.token, "helper_pid": os.getpid()}), encoding="utf-8")
        self._stopping = False
        self._next = self._create()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _create(self):
        # Duplex, byte mode, blocking; a second instance so the name never disappears.
        return self._api.CreateNamedPipe(rf"\\.\pipe\{self.name}", 3, 0, 4, 65536, 65536, 0, 0)

    def _serve(self):
        while True:
            handle = self._next
            try:
                self._api.ConnectNamedPipe(handle, False)
            except OSError:
                pass  # connected already, or connected and gone
            if self._stopping:
                self._api.CloseHandle(handle)
                return
            self._next = self._create()
            try:
                data = b""
                while not data.endswith(b"\n"):
                    chunk, _ = self._api.ReadFile(handle, 65536)
                    if not chunk:
                        break
                    data += chunk
                request = json.loads(data.decode("utf-8-sig"))
                self.requests.append(request)
                try:
                    response = self.handler(request)
                except Exception as error:
                    response = {"Code": 1, "Message": f"fake helper: {error}"}
                self._api.WriteFile(handle, (json.dumps(response) + "\n").encode("utf-8"))
            except (OSError, ValueError):
                pass
            finally:
                self._api.CloseHandle(handle)

    def stop(self):
        self._stopping = True
        try:
            with open(rf"\\.\pipe\{self.name}", "r+b", buffering=0):
                pass
        except OSError:
            pass
        self._thread.join(5)
