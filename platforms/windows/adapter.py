"""Windows adapter: winget/Chocolatey packages and PowerShell consumers.

Consumers live in consumers/*.ps1 and take named parameters. Verification runs
unelevated; a consumer elevates individual operations itself (lib.ps1).
"""
from __future__ import annotations

import base64
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Dict, List, Optional

from runner import process
from runner.adapter import Adapter
from runner.model import MISSING, WARNING, Result
from runner.onepassword import WINDOWS_SESSION_LINE, OnePasswordSession
from runner.providers import ChocolateyProvider, WingetProvider

# kind -> (script, parameter names for the plan's args, in order)
CONSUMERS = {
    "wireguard-endpoint-switch": ("wireguard-endpoint-switch.ps1", (
        "TunnelName", "EndpointHostname", "Port", "LocalEndpoint", "RemoteEndpoint",
        "ProbeAddress", "CooldownSeconds", "VerificationSeconds")),
    "ssh-authorized-keys": ("ssh-authorized-keys.ps1", ("SourceType", "Vault", "Item", "Section", "Field")),
    "ssh-config": ("ssh-config.ps1", ("Source",)),
    "smb-share-mount": ("smb-share-mount.ps1", (
        "Server", "Share", "Vault", "Item", "UsernameField", "PasswordField", "TunnelName", "DriveLetter")),
    "wireguard-client-tunnel": ("wireguard-client-tunnel.ps1", (
        "TunnelName", "EndpointHost", "EndpointPort", "AllowedIPs", "Keepalive", "Vault", "Item", "Field")),
    "remote-login": ("remote-login.ps1", ()),
    "power-settings": ("power-settings.ps1", ("Settings",)),
    "pinned-apps": ("pinned-apps.ps1", ("PinsBase64",)),
    "strip-onedrive": ("strip-onedrive.ps1", ()),
    "wsl": ("wsl.ps1", ()),
    "remote-shutdown": ("remote-shutdown.ps1", ("Account", "AllowedFrom", "Vault", "Item", "Field")),
}
# The endpoint-switch consumer predates -ConfigId.
WITHOUT_CONFIG_ID = {"wireguard-endpoint-switch"}


def encode(value: object) -> str:
    """Base64 JSON: Windows command-line quoting rules would mangle plain JSON."""
    return base64.b64encode(json.dumps(value).encode("utf-8")).decode("ascii")


def registry_path_entries() -> List[str]:
    """The machine's and user's PATH as the registry has them now."""
    import winreg
    entries: List[str] = []
    for hive, key in (
        (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
        (winreg.HKEY_CURRENT_USER, "Environment"),
    ):
        try:
            with winreg.OpenKey(hive, key) as handle:
                value = winreg.QueryValueEx(handle, "Path")[0]
        except OSError:
            continue
        entries.extend(os.path.expandvars(part) for part in value.split(";") if part.strip())
    return entries


class WindowsAdapter(OnePasswordSession, Adapter):
    platform = "windows"
    session_line = WINDOWS_SESSION_LINE
    comment_prefixes = ("#", "REM ", "rem ")

    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.consumers = self.root / "platforms" / "windows" / "consumers"
        self.dispatch = str(self.consumers / "dispatch.ps1")
        self.powershell = shutil.which("powershell.exe") or shutil.which("pwsh.exe") or "powershell.exe"
        self.providers = [WingetProvider(), ChocolateyProvider(self._choco_install)]
        self.init_onepassword()

    def host_facts(self) -> Dict[str, str]:
        facts = super().host_facts()
        # Windows 11 still calls itself "10" in the version number.
        version = sys.getwindowsversion() if hasattr(sys, "getwindowsversion") else None
        if version:
            facts["os"] = f"Windows {'11' if version.build >= 22000 else version.major} (build {version.build})"
        return facts

    # -- applications -----------------------------------------------------------
    def refresh_path(self) -> None:
        """Pick up PATH entries installers added after this process started."""
        current = os.environ.get("PATH", "").split(os.pathsep)
        known = {entry.rstrip("\\").lower() for entry in current}
        added = []
        for entry in registry_path_entries():
            if entry.rstrip("\\").lower() not in known:
                known.add(entry.rstrip("\\").lower())
                added.append(entry)
        if added:
            os.environ["PATH"] = os.pathsep.join(current + added)

    def probe(self, node: dict) -> Result:
        if node.get("type") == "application":
            self.refresh_path()
        return super().probe(node)

    def _choco_install(self, package: str) -> Result:
        return process.consumer_apply(self._script("choco-install.ps1", "-Package", package))

    # -- configurations ---------------------------------------------------------
    def _script(self, name: str, *args: str, prompts: bool = True) -> List[str]:
        # The execution policy is inherited from the parent configuremachine.ps1
        # process; this runner never bypasses it.
        interaction = [] if prompts else ["-NonInteractive"]
        return [self.powershell, "-NoProfile", *interaction, "-File", str(self.consumers / name), *args]

    def _argv(self, mode: str, node: dict) -> Optional[List[str]]:
        kind, prompts = node.get("kind"), mode == "apply" and bool(node.get("interactive"))
        if kind == "powershell-profile-snippet":
            snippets = [
                {"Id": member["id"], "Source": str(self.root / member["source"]), "Order": member["order"]}
                for member in node.get("members", [])
            ]
            return self._script("dispatch.ps1", "-Mode", mode, "-Kind", kind,
                                "-SnippetsBase64", encode(snippets), prompts=False)
        if kind not in CONSUMERS:
            return None
        script, names = CONSUMERS[kind]
        args = list(node.get("args", []))
        if kind == "ssh-config":
            args = [str(self.root / args[0])] if args else []
        elif kind == "power-settings":
            args = [",".join(args)]
        elif kind == "pinned-apps":
            args = [encode(args)]
        if len(args) != len(names):
            return None
        argv = self._script(script, "-Mode", mode, prompts=prompts)
        if kind not in WITHOUT_CONFIG_ID:
            argv.extend(["-ConfigId", node["name"]])
        for name, value in zip(names, args):
            if value:  # an empty value is the parameter's default
                argv.extend([f"-{name}", value])
        return argv

    def probe_configuration(self, node: dict) -> Result:
        argv = self._argv("verify", node)
        return process.consumer_probe(argv, env=self._consumer_env(node)) if argv else super().probe_configuration(node)

    def apply_configuration(self, node: dict) -> Optional[Result]:
        argv = self._argv("apply", node)
        return process.consumer_apply(argv, env=self._consumer_env(node)) if argv else None

    # -- readiness ----------------------------------------------------------------
    def probe_readiness(self, node: dict) -> Result:
        check = node.get("check")
        if check == "onepassword-session":
            return self._probe_op_session()
        if check == "wireguard-path":
            names = ("TunnelName", "Server", "Port", "HandshakeMaxAgeSeconds")
            args = [part for name, value in zip(names, node.get("args", [])) for part in (f"-{name}", value)]
            return process.consumer_probe(self._script("wireguard-path.ps1", *args, prompts=False))
        if check == "execution-policy":
            result = process.consumer_probe(self._script("execution-policy.ps1", prompts=False))
            return Result(WARNING, result.detail) if result.status == MISSING else result
        return super().probe_readiness(node)


def create_adapter(root: Path) -> WindowsAdapter:
    return WindowsAdapter(root)
