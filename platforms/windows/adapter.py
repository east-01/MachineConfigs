"""Windows adapter: winget/Chocolatey packages and PowerShell consumers.

Consumers live in consumers/*.ps1 and take named parameters. Verification runs
unelevated; a consumer elevates individual operations itself (lib.ps1).
"""
from __future__ import annotations

import base64
import fnmatch
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from runner import installed, process
from runner.adapter import Adapter
from runner.installed import InstallRecord
from runner.model import CONVERGED, FAILED, MISSING, Result
from runner.onepassword import WINDOWS_SESSION_LINE, OnePasswordSession
from runner.providers import ChocolateyProvider, WingetProvider

# kind -> (script, parameter names for the plan's args, in order)
CONSUMERS = {
    "wireguard-endpoint-switch": ("wireguard-endpoint-switch.ps1", (
        "TunnelName", "EndpointHostname", "Port", "LocalEndpoint", "RemoteEndpoint",
        "ProbeAddress", "CooldownSeconds", "VerificationSeconds")),
    "ssh-authorized-keys": ("ssh-authorized-keys.ps1", ("SourceType", "Vault", "Item", "Section", "Field")),
    "ssh-config": ("ssh-config.ps1", ("Source",)),
    "ssh-identity": ("ssh-identity.ps1", ("IdentityMode", "Source", "Identity", "Comment")),
    "ssh-agent": ("ssh-agent.ps1", ("Identity",)),
    "private-connection": ("private-connection.ps1", ("NetworksBase64",)),
    "taskbar-settings": ("personalization.ps1", ("Kind", "SettingsBase64")),
    "system-theme": ("personalization.ps1", ("Kind", "SettingsBase64")),
    "smb-share-mount": ("smb-share-mount.ps1", (
        "Server", "Share", "Vault", "Item", "UsernameField", "PasswordField", "TunnelName", "DriveLetter")),
    "wireguard-client-tunnel": ("wireguard-client-tunnel.ps1", (
        "TunnelName", "EndpointHost", "EndpointPort", "AllowedIPs", "Keepalive", "Vault", "Item", "Field")),
    "remote-login": ("remote-login.ps1", ()),
    "power-settings": ("power-settings.ps1", ("Settings",)),
    "pinned-apps": ("pinned-apps.ps1", ("PinsBase64",)),
    "disable-settings-sync": ("disable-settings-sync.ps1", ()),
    "set-execution-policy": ("set-execution-policy.ps1", ()),
    "setup-launcher": ("setup-launcher.ps1", ("ProfileId",)),
    "explorer-pins": ("explorer-pins.ps1", ("FoldersBase64",)),
    "unison-profiles": ("unison-profiles.ps1", ("Source",)),
    "desktop-wallpaper": ("desktop-wallpaper.ps1", ("Source", "Fit")),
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
        self.providers = [WingetProvider(),
                          ChocolateyProvider(self._choco_install, elevated_uninstall=self._choco_uninstall)]
        self.install_record = InstallRecord(installed.default_path())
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

    def probe_package(self, node: dict) -> Result:
        self.refresh_path()
        return super().probe_package(node)

    def _choco_install(self, package: str) -> Result:
        return process.consumer_apply(self._script("choco-install.ps1", "-Package", package))

    def _choco_uninstall(self, package: str) -> Result:
        return process.consumer_apply(self._script("choco-uninstall.ps1", "-Package", package))

    def apply_package(self, node: dict) -> Optional[Result]:
        result = super().apply_package(node)
        self.refresh_path()
        # Only a fresh install joins the record; "already installed" never does.
        if result is not None and result.status == CONVERGED and result.detail.startswith("installed"):
            try:
                self.install_record.add(node["provider"], node["package"], node.get("id", ""))
            except (OSError, ValueError) as error:
                result = Result(result.status, f"{result.detail}; not added to the install record: {error}")
        return result

    # -- clear-apps (docs/specs/clear-apps.md) ----------------------------------
    def _provider(self, name: str):
        return next((provider for provider in self.providers if name in provider.names), None)

    def _installed(self, provider_name: str, package: str) -> bool:
        provider = self._provider(provider_name)
        return bool(provider and provider.available() and provider.installed_version(provider_name, package))

    @staticmethod
    def _protected(settings: dict, provider: str, package: str) -> bool:
        family = "winget" if provider.startswith("winget") else provider
        return any(fnmatch.fnmatchcase(package.lower(), pattern.lower())
                   for pattern in settings.get("protected", {}).get(family, []))

    def _removals(self, settings: dict) -> Tuple[List[Tuple[str, str, str]], List[Tuple[str, str]]]:
        """(installed apps to remove with the reason, recorded packages already gone)."""
        pending: List[Tuple[str, str, str]] = []
        gone: List[Tuple[str, str]] = []
        for entry in settings.get("remove", []):
            if self._installed(entry["provider"], entry["package"]):
                pending.append((entry["provider"], entry["package"], "listed in remove"))
        if settings.get("remove_dropped_packages") and self.install_record.adopted():
            keep = {item.lower() for item in settings.get("keep", [])}
            listed = {installed.key(provider, package) for provider, package, _ in pending}
            for item in self.install_record.packages():
                provider, package = item["provider"], item["package"]
                name = installed.key(provider, package)
                if name in keep or name in listed or self._protected(settings, provider, package):
                    continue
                if self._installed(provider, package):
                    pending.append((provider, package, "dropped from the profile"))
                else:
                    gone.append((provider, package))
        return pending, gone

    def _onedrive_argv(self, mode: str, node: dict) -> List[str]:
        prompts = mode == "apply" and bool(node.get("interactive"))
        return self._script("strip-onedrive.ps1", "-Mode", mode, "-ConfigId", node["name"], prompts=prompts)

    def probe_clear_apps(self, node: dict) -> Result:
        settings = json.loads(node["args"][0])
        onedrive = process.consumer_probe(self._onedrive_argv("verify", node))
        try:
            pending, _ = self._removals(settings)
            adopt = bool(settings.get("remove_dropped_packages")) and not self.install_record.adopted()
        except ValueError as error:
            return Result(FAILED, f"{onedrive.detail} {error}".strip())
        parts = [onedrive.detail]
        if pending:
            parts.append("To remove: " + ", ".join(f"{p}:{pkg} ({why})" for p, pkg, why in pending) + ".")
        if adopt:
            parts.append("The install record has not been adopted yet; apply asks once.")
        if onedrive.status != CONVERGED:
            return Result(onedrive.status, " ".join(parts))
        if pending or adopt:
            return Result(MISSING, " ".join(parts))
        return Result(CONVERGED, " ".join(parts + ["No listed or dropped app is installed."]))

    def _confirm(self, question: str) -> Optional[bool]:
        """y/N at a terminal; None when nobody can answer."""
        if not (sys.stdin and sys.stdin.isatty() and sys.stderr and sys.stderr.isatty()):
            return None
        print(f"{question} [y/N] ", end="", file=sys.stderr, flush=True)
        answer = sys.stdin.readline()
        if not answer:
            print("", file=sys.stderr)
        return answer.strip().lower() in ("y", "yes")

    def _adopt(self, settings: dict) -> Optional[Result]:
        candidates = []
        for item in settings.get("keep", []):
            provider, _, package = item.partition(":")
            if self._installed(provider, package):
                candidates.append({"provider": provider, "package": package})
        if candidates:
            print("MachineConfigs started keeping a record of the packages it installs. These packages the "
                  "profile selects are already here, and it can't tell who installed them:", file=sys.stderr)
            for item in candidates:
                print(f"  - {item['provider']}:{item['package']}", file=sys.stderr)
            print("On a machine MachineConfigs set up from scratch, it installed all of them. Adding them "
                  "means that dropping one from the profile later removes it from this machine.", file=sys.stderr)
            answer = self._confirm("Add these packages to the install record?")
            if answer is None:
                return Result(MISSING, "the one-time adopt question needs a terminal; run apply at a terminal.")
        else:
            answer = False
        self.install_record.adopt(candidates if answer else [])
        return None

    def apply_clear_apps(self, node: dict) -> Result:
        settings = json.loads(node["args"][0])
        onedrive = process.consumer_probe(self._onedrive_argv("verify", node))
        if onedrive.status != CONVERGED:
            onedrive = process.consumer_apply(self._onedrive_argv("apply", node))
            if onedrive.status != CONVERGED:
                return onedrive  # Other apps wait until OneDrive is dealt with.
        try:
            if settings.get("remove_dropped_packages") and not self.install_record.adopted():
                stopped = self._adopt(settings)
                if stopped is not None:
                    return stopped
            pending, gone = self._removals(settings)
            for provider, package in gone:
                self.install_record.discard(provider, package)
        except (OSError, ValueError) as error:
            return Result(FAILED, str(error))
        removed, failed = [], []
        for provider_name, package, _ in pending:
            provider = self._provider(provider_name)
            outcome = provider.uninstall(provider_name, package) if provider else Result(
                FAILED, f"{provider_name} is not available")
            if outcome.status == CONVERGED:
                removed.append(f"{provider_name}:{package}")
                try:
                    self.install_record.discard(provider_name, package)
                except (OSError, ValueError) as error:
                    failed.append(f"{provider_name}:{package} removed, but the record kept it: {error}")
            else:
                failed.append(outcome.detail)
        if failed:
            return Result(FAILED, "; ".join(failed))
        return Result(CONVERGED, "removed " + ", ".join(removed) if removed else "nothing to remove")

    # -- configurations ---------------------------------------------------------
    def _script(self, name: str, *args: str, prompts: bool = True) -> List[str]:
        # The execution policy is inherited from the parent configuremachine.ps1
        # process; this runner never bypasses it.
        interaction = [] if prompts else ["-NonInteractive"]
        return [self.powershell, "-NoProfile", *interaction, "-File", str(self.consumers / name), *args]

    def _argv(self, mode: str, node: dict) -> Optional[List[str]]:
        kind, prompts = node.get("kind"), mode == "apply" and bool(node.get("interactive"))
        if kind == "path-item":
            return self._script("path-item.ps1", "-Mode", mode, "-Directory", node["args"][0], prompts=False)
        if kind == "bin-script":
            source, command, entry = node["args"]
            argv = self._script("bin-script.ps1", "-Mode", mode, "-Source", self.bundle_path(source),
                                "-Command", command, prompts=False)
            if entry:
                argv.extend(["-Entry", entry])
            return argv
        if kind == "powershell-profile-snippet":
            args = node.get("args", [])
            if not args:
                return None
            argv = self._script("dispatch.ps1", "-Mode", mode, "-Kind", kind,
                                "-ConfigId", node["name"], "-Source", str(self.root / args[0]), prompts=False)
            if len(args) > 1:
                argv.extend(["-Order", str(args[1])])
            return argv
        if kind == "powershell-profile-loader":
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
        if kind in {"ssh-config", "unison-profiles"}:
            args = [str(self.root / args[0])] if args else []
        elif kind == "desktop-wallpaper":
            args = [str(self.root / args[0]), args[1]]
        elif kind == "ssh-identity":
            args = [args[0], self.bundle_path(args[1]) if args[1] else "", args[2], args[3]]
        elif kind in {"private-connection", "explorer-pins"}:
            args = [encode(json.loads(args[0]))]
        elif kind in {"taskbar-settings", "system-theme"}:
            args = [kind, encode(json.loads(args[0]))]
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
        if node.get("kind") == "clear-apps":
            return self.probe_clear_apps(node)
        argv = self._argv("verify", node)
        return process.consumer_probe(argv, env=self._consumer_env(node)) if argv else super().probe_configuration(node)

    def apply_configuration(self, node: dict) -> Optional[Result]:
        if node.get("kind") == "clear-apps":
            return self.apply_clear_apps(node)
        argv = self._argv("apply", node)
        return process.consumer_apply(argv, env=self._consumer_env(node)) if argv else None

    def replace(self, node: dict) -> Optional[Result]:
        argv = self._argv("replace", node)
        return process.consumer_replace(argv, env=self._consumer_env(node)) if argv else None

    def probe_os_app(self, node: dict) -> Result:
        launch = node.get("launch", "")
        if launch.startswith("link@"):
            path = os.path.expandvars(launch[5:])
            return Result(CONVERGED, f"found {path}") if Path(path).is_file() else Result(FAILED, f"not found at {path}")
        if launch.startswith("aumid@"):
            code, stdout, _ = process.capture([
                self.powershell, "-NoProfile", "-NonInteractive", "-Command",
                "Get-StartApps | Select-Object -ExpandProperty AppID"], timeout=30)
            if code == 0 and launch[6:].lower() in {line.strip().lower() for line in stdout.splitlines()}:
                return Result(CONVERGED, f"found {launch[6:]}")
        return Result(FAILED, f"not found at {launch}")

    # -- readiness ----------------------------------------------------------------
    def probe_readiness(self, node: dict) -> Result:
        check = node.get("kind")
        if check == "onepassword-session":
            return self._probe_op_session()
        if check == "wireguard-path":
            names = ("TunnelName", "Server", "Port", "HandshakeMaxAgeSeconds")
            args = [part for name, value in zip(names, node.get("args", [])) for part in (f"-{name}", value)]
            return process.consumer_probe(self._script("wireguard-path.ps1", *args, prompts=False))
        return super().probe_readiness(node)


def create_adapter(root: Path) -> WindowsAdapter:
    return WindowsAdapter(root)
