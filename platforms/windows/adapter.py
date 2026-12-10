"""Windows adapter (loosely maintained): PowerShell profile snippets and
WireGuard endpoint switching.

Package providers (winget/Chocolatey) are not implemented, so application
nodes report UNSUPPORTED until they are.
"""
from __future__ import annotations

import base64
import json
import shutil
from pathlib import Path
from typing import Dict, List, Optional

from runner import process
from runner.adapter import Adapter
from runner.model import Result


class WindowsAdapter(Adapter):
    platform = "windows"

    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.dispatch = str(self.root / "platforms" / "windows" / "consumers" / "dispatch.ps1")
        self.powershell = shutil.which("powershell.exe") or shutil.which("pwsh.exe") or "powershell.exe"

    def _argv(self, mode: str, node: dict) -> Optional[List[str]]:
        if node.get("kind") == "wireguard-endpoint-switch":
            names = ("TunnelName", "EndpointHostname", "Port", "LocalEndpoint", "RemoteEndpoint",
                     "ProbeAddress", "CooldownSeconds", "VerificationSeconds")
            args = node.get("args", [])
            if len(args) != len(names):
                return None
            script = str(self.root / "platforms" / "windows" / "consumers" / "wireguard-endpoint-switch.ps1")
            argv = [self.powershell, "-NoProfile", "-NonInteractive", "-File", script, "-Mode", mode]
            for name, value in zip(names, args):
                argv.extend([f"-{name}", value])
            return argv
        if node.get("kind") != "powershell-profile-snippet":
            return None
        snippets = [
            {"Id": member["id"], "Source": str(self.root / member["source"]), "Order": member["order"]}
            for member in node.get("members", [])
        ]
        # The execution policy is inherited from the parent configuremachine.ps1
        # process; this runner never bypasses it.
        return [
            self.powershell, "-NoProfile", "-NonInteractive", "-File", self.dispatch,
            "-Mode", mode, "-Kind", "powershell-profile-snippet",
            # Base64 avoids Windows command-line quoting rules mangling JSON.
            "-SnippetsBase64", base64.b64encode(json.dumps(snippets).encode("utf-8")).decode("ascii"),
        ]

    def probe_configuration(self, node: dict) -> Result:
        argv = self._argv("verify", node)
        return process.consumer_probe(argv) if argv else super().probe_configuration(node)

    def apply_configuration(self, node: dict) -> Optional[Result]:
        argv = self._argv("apply", node)
        return process.consumer_apply(argv) if argv else None


def create_adapter(root: Path) -> WindowsAdapter:
    return WindowsAdapter(root)
