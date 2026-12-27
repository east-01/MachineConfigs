"""Windows adapter: winget/Chocolatey packages and PowerShell consumers.

Consumers live in consumers/*.ps1 and take named parameters. Verification runs
unelevated. An elevated operation goes to the run's one helper (helper.py), or
runs directly in a session that is already elevated; see lib.ps1.
"""
from __future__ import annotations

import base64
import fnmatch
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from runner import installed, process
from runner.adapter import Adapter
from runner.installed import InstallRecord
from runner.model import CONVERGED, DRIFT, FAILED, MANUAL, MISSING, SATISFIED, Result, status_for_exit_code
from runner.onepassword import WINDOWS_SESSION_LINE, OnePasswordSession
from runner.providers import ChocolateyProvider, WingetProvider


def _sibling(name: str):
    """A module beside this file. The runner starts with -I and loads this file by path."""
    path = Path(__file__).resolve().with_name(f"{name}.py")
    spec = importlib.util.spec_from_file_location(f"machineconfigs_windows_{name}", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


helper_module = _sibling("helper")
readiness = _sibling("readiness")
secret_pipe = _sibling("secret_pipe")
# An install that takes this long may be waiting for someone.
LONG_INSTALL_SECONDS = 600
# Without install_timeout_minutes in the plan, and for every uninstall.
INSTALL_MINUTES = 45
# The helper stops an install itself; the runner waits this much longer for its answer.
HELPER_MARGIN_SECONDS = 120
WIREGUARD_KEY = re.compile(r"[A-Za-z0-9+/]{43}=")

# kind -> (script, parameter names for the plan's args, in order)
CONSUMERS = {
    "wireguard-endpoint-switch": ("wireguard-endpoint-switch.ps1", (
        "TunnelName", "EndpointHostname", "Port", "LocalEndpoint", "RemoteEndpoint",
        "ProbeAddress", "CooldownSeconds", "VerificationSeconds")),
    "ssh-authorized-keys": ("ssh-authorized-keys.ps1", ("SourceType", "Vault", "Item", "Section", "Field")),
    "ssh-config": ("ssh-config.ps1", ("Source",)),
    "ssh-known-hosts": ("ssh-known-hosts.ps1", ("Vault", "Item", "Field")),
    "ssh-identity": ("ssh-identity.ps1", ("IdentityMode", "Source", "Identity", "Comment")),
    "ssh-agent": ("ssh-agent.ps1", ("Identity",)),
    "private-connection": ("private-connection.ps1", ("NetworksBase64",)),
    "taskbar-settings": ("personalization.ps1", ("Kind", "SettingsBase64")),
    "system-theme": ("personalization.ps1", ("Kind", "SettingsBase64")),
    "smb-share-mount": ("smb-share-mount.ps1", (
        "Server", "Share", "Vault", "Item", "UsernameField", "PasswordField", "TunnelName", "DriveLetter")),
    "wireguard-client-tunnel": ("wireguard-client-tunnel.ps1", (
        "TunnelName", "EndpointHost", "EndpointPort", "AllowedIPs", "Keepalive", "Vault", "Item", "Field", "Restore")),
    "remote-login": ("remote-login.ps1", ()),
    "power-settings": ("power-settings.ps1", ("Settings",)),
    "pinned-apps": ("pinned-apps.ps1", ("PinsBase64",)),
    "disable-settings-sync": ("disable-settings-sync.ps1", ()),
    "set-execution-policy": ("set-execution-policy.ps1", ()),
    "setup-launcher": ("setup-launcher.ps1", ("ProfileId",)),
    "explorer-pins": ("explorer-pins.ps1", ("FoldersBase64",)),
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
        self.helper = None
        self.walk_away = False
        self._attended = True
        self._node_id = ""
        self._no_elevation = ""

    def host_facts(self) -> Dict[str, str]:
        facts = super().host_facts()
        # Windows 11 still calls itself "10" in the version number.
        version = sys.getwindowsversion() if hasattr(sys, "getwindowsversion") else None
        if version:
            facts["os"] = f"Windows {'11' if version.build >= 22000 else version.major} (build {version.build})"
        return facts

    # -- the run ----------------------------------------------------------------
    def already_elevated(self) -> bool:
        if os.name != "nt":
            return False
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())

    def begin(self, mode: str, nodes, interactive: bool) -> None:
        """One UAC prompt, at the start, when this run has elevated work."""
        self.walk_away = interactive
        # An hours-long stage 3 must not end because the PC went to sleep.
        self._keep_awake(True)
        if self.already_elevated():
            return
        if not interactive:
            self._no_elevation = "administrator approval is needed, and --non-interactive cannot ask for it"
            return
        if mode == "apply" and not self._needs_approval(nodes):
            self._no_elevation = "administrator approval was not asked for at the start; run apply again"
            return
        print("Approve the administrator (UAC) prompt. This run asks only once.", file=sys.stderr, flush=True)
        helper = helper_module.Helper(self.root, self.powershell)
        problem = helper.start(mode)
        if problem:
            self._no_elevation = problem
            print(f"No elevated helper: {problem}. Steps that need it will be SKIPPED.", file=sys.stderr, flush=True)
        else:
            self.helper = helper

    @staticmethod
    def _keep_awake(on: bool) -> None:
        """For this process only, until finish(); no setting is changed."""
        if os.name == "nt":
            import ctypes
            ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
            ctypes.windll.kernel32.SetThreadExecutionState(
                ctypes.c_uint(ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if on else 0)))

    def _needs_approval(self, nodes) -> bool:
        # Package probes are slow, and the prompt should come at the very start.
        for node in sorted(nodes, key=lambda item: item.get("kind") == "package"):
            if node.get("export_only") or node.get("elevation") in (None, "none") or node.get("supported") is False:
                continue
            # A refreshed step elevates when its vault value changed, which no probe can see.
            if node.get("refresh_on_apply"):
                return True
            try:
                result = self.probe(node)
                if node["kind"] == "package" and result.status == MANUAL and result.present:
                    continue  # Already installed; a human check never needs UAC.
                if result.status not in SATISFIED:
                    return True
            except Exception:  # an unknown state may need it
                return True
        return False

    def leave_attended(self) -> None:
        super().leave_attended()
        if self.helper and not self.helper.control("close-attended"):
            # A window that can't be closed must not stay open.
            self.helper.stop()
            self.helper = None
            self._no_elevation = "the elevated helper stopped answering"
        if self.walk_away:
            self._attended = False
            process.set_attended(False)

    def finish(self) -> None:
        try:
            super().finish()
        finally:
            if self.helper:
                self.helper.stop()
                self.helper = None
            self._attended = True
            process.set_attended(True)
            self._keep_awake(False)

    def _consumer_env(self, node: dict) -> None:
        """Windows consumers request fields. The CLI session stays in the runner."""
        return None

    def _run_env(self, node: Optional[dict] = None) -> Dict[str, str]:
        """Tell a changing consumer its node and helper; reset inherited pipe selectors."""
        env = {"MCFG_OP_REQUEST": "", "MCFG_OP_REPLY": ""}
        env["MCFG_NODE"] = node["id"] if node and "id" in node else self._node_id
        # Always set, so a value left in the operator's shell is never used.
        env["MCFG_HELPER"] = str(self.helper.session) if self.helper and self.helper.session else ""
        env["MCFG_ELEVATION"] = self._no_elevation
        return env

    def apply(self, node: dict) -> Optional[Result]:
        self._node_id = node.get("id", "")
        return super().apply(node)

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
        family = node.get("verify", {}).get("appx_family")
        if family:
            # Query this user's main packages only. Store games may have no WinGet entry.
            code, stdout, stderr = process.capture([
                self.powershell, "-NoProfile", "-NonInteractive", "-Command",
                "$ErrorActionPreference = 'Stop'; Get-AppxPackage -PackageTypeFilter Main | "
                "Where-Object { $_.PackageFamilyName -eq $env:MCFG_APPX_FAMILY } | "
                "ForEach-Object { if ($_.Status -eq 'Ok' -and -not $_.IsPartiallyStaged) "
                "{ 'Ready' } else { 'Incomplete' } }"], env={"MCFG_APPX_FAMILY": family}, timeout=45)
            if code:
                return Result(FAILED, f"cannot check Store registration for {family}: {process.last_line(stderr)}")
            if stdout.strip() == "Ready":
                return Result(CONVERGED, f"Store app registered for this user: {family}")
            if stdout.strip():
                return Result(FAILED, f"check the incomplete Store installation: {node['url']}")
            return Result(MANUAL, f"Click Install in Microsoft Store: {node['url']}; run mcfg apply again to verify")
        self.refresh_path()
        return super().probe_package(node)

    def _choco_install(self, package: str) -> Result:
        return self._elevated_package("choco-install.ps1", "-Package", package)

    def _choco_uninstall(self, package: str) -> Result:
        return process.consumer_apply(self._script("choco-uninstall.ps1", "-Package", package, prompts=False),
                                      env=self._run_env())

    def _elevated_package(self, script: str, *args: str) -> Result:
        result = process.consumer_apply(self._script(script, *args, prompts=False), env=self._run_env())
        # "installed", not the generic "applied": that is what joins the install record.
        return Result(CONVERGED, "installed") if result.status == CONVERGED and result.detail == "applied" else result

    def apply_package(self, node: dict) -> Optional[Result]:
        started, done = time.monotonic(), threading.Event()

        def still_running() -> None:
            while not done.wait(LONG_INSTALL_SECONDS):
                print(f"    still installing {node.get('id', '')} after {(time.monotonic() - started) / 60:.0f} "
                      "minutes; it may be waiting for approval or input", file=sys.stderr, flush=True)

        minutes = node.get("install_timeout_minutes", INSTALL_MINUTES)
        through_helper = bool(node.get("elevated_install")) or node.get("provider") == "chocolatey"
        limit = minutes * 60 + (HELPER_MARGIN_SECONDS if through_helper else 0)
        threading.Thread(target=still_running, daemon=True).start()
        try:
            with process.time_limit(limit):
                result = (self._elevated_package("winget-install.ps1") if node.get("elevated_install")
                          else super().apply_package(node))
        finally:
            done.set()
        seconds = time.monotonic() - started
        if result is not None and result.status != CONVERGED and seconds >= limit:
            result = Result(FAILED, f"stopped after its {minutes}-minute limit; it was probably waiting for someone. "
                                    "Run apply again at the machine, or raise install_timeout_minutes")
        if result is not None and LONG_INSTALL_SECONDS <= seconds < limit:
            result = Result(result.status, f"{result.detail}; took {seconds / 60:.0f} minutes (if it waited for "
                                           "approval, mark it elevated_install in the catalog)")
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
        if settings.get("remove_dropped_packages"):
            keep = {item.lower() for item in settings.get("keep", [])}
            selected = set(settings.get("selected", []))
            listed = {installed.key(provider, package) for provider, package, _ in pending}
            for item in self.install_record.packages():
                provider, package = item["provider"], item["package"]
                name = installed.key(provider, package)
                if (item.get("config_id") in selected or name in keep or name in listed
                        or self._protected(settings, provider, package)):
                    continue
                if self._installed(provider, package):
                    pending.append((provider, package, "dropped from the profile"))
                else:
                    gone.append((provider, package))
        return pending, gone

    def _onedrive_argv(self, mode: str, node: dict) -> List[str]:
        prompts = self._prompts(mode, node)
        return self._script("strip-onedrive.ps1", "-Mode", mode, "-ConfigId", node["name"], prompts=prompts)

    def probe_clear_apps(self, node: dict) -> Result:
        settings = json.loads(node["args"][0])
        onedrive = process.consumer_probe(self._onedrive_argv("verify", node))
        try:
            pending, _ = self._removals(settings)
        except ValueError as error:
            return Result(FAILED, f"{onedrive.detail} {error}".strip())
        parts = [onedrive.detail]
        if pending:
            parts.append("To remove: " + ", ".join(f"{p}:{pkg} ({why})" for p, pkg, why in pending) + ".")
        if onedrive.status != CONVERGED:
            return Result(onedrive.status, " ".join(parts))
        if pending:
            return Result(MISSING, " ".join(parts))
        return Result(CONVERGED, " ".join(parts + ["No listed or dropped app is installed."]))

    def apply_clear_apps(self, node: dict) -> Result:
        settings = json.loads(node["args"][0])
        onedrive = process.consumer_probe(self._onedrive_argv("verify", node))
        if onedrive.status != CONVERGED:
            onedrive = process.consumer_apply(self._onedrive_argv("apply", node), env=self._run_env(node))
            if onedrive.status != CONVERGED:
                return onedrive  # Other apps wait until OneDrive is dealt with.
        try:
            pending, gone = self._removals(settings)
            for provider, package in gone:
                self.install_record.discard(provider, package)
        except (OSError, ValueError) as error:
            return Result(FAILED, str(error))
        removed, failed = [], []
        restart = False
        for provider_name, package, _ in pending:
            provider = self._provider(provider_name)
            with process.time_limit(INSTALL_MINUTES * 60 + HELPER_MARGIN_SECONDS):
                outcome = provider.uninstall(provider_name, package) if provider else Result(
                    FAILED, f"{provider_name} is not available")
            if outcome.status == CONVERGED:
                restart |= "restart windows" in outcome.detail.lower()
                removed.append(f"{provider_name}:{package}")
                try:
                    self.install_record.discard(provider_name, package)
                except (OSError, ValueError) as error:
                    failed.append(f"{provider_name}:{package} removed, but the record kept it: {error}")
            else:
                failed.append(outcome.detail)
        suffix = "; restart Windows to finish" if restart else ""
        if failed:
            return Result(FAILED, "; ".join(failed) + suffix)
        return Result(CONVERGED, "removed " + ", ".join(removed) + suffix if removed else "nothing to remove")

    # -- configurations ---------------------------------------------------------
    def _script(self, name: str, *args: str, prompts: bool = True) -> List[str]:
        # The execution policy is inherited from the parent configuremachine.ps1
        # process; this runner never bypasses it.
        interaction = [] if prompts else ["-NonInteractive"]
        return [self.powershell, "-NoProfile", *interaction, "-File", str(self.consumers / name), *args]

    def _prompts(self, mode: str, node: dict) -> bool:
        # `asks` is separate from needing UAC, which the helper answered already.
        asks = node.get("asks", node.get("interactive"))
        return mode == "apply" and self._attended and bool(asks)

    def _argv(self, mode: str, node: dict) -> Optional[List[str]]:
        kind, prompts = node.get("kind"), self._prompts(mode, node)
        if kind == "path-item":
            return self._script("path-item.ps1", "-Mode", mode, "-Directory", node["args"][0], prompts=False)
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
        if kind == "ssh-config":
            args = [str(self.root / args[0])] if args else []
        elif kind == "wireguard-client-tunnel":
            # The exported record and key are optional.
            args = args[:8] + [self.bundle_path(args[8]) if len(args) > 8 else ""]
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
        if node.get("kind") == "wsl-distribution":
            return self._wsl_distribution(node, False)
        if node.get("kind") == "login-resume":
            return self._login_resume(False)
        if node.get("kind") == "clear-apps":
            return self.probe_clear_apps(node)
        argv = self._argv("verify", node)
        return process.consumer_probe(argv) if argv else super().probe_configuration(node)

    @staticmethod
    def _wsl_registration(name):
        """Read WSL's per-user registration without launching Linux or first-run setup."""
        import winreg
        try:
            root = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Lxss")
        except FileNotFoundError:
            return None
        with root:
            try:
                default_id = winreg.QueryValueEx(root, "DefaultDistribution")[0]
            except FileNotFoundError:
                default_id = ""
            for index in range(winreg.QueryInfoKey(root)[0]):
                distro_id = winreg.EnumKey(root, index)
                with winreg.OpenKey(root, distro_id) as key:
                    values = dict(winreg.EnumValue(key, i)[:2] for i in range(winreg.QueryInfoKey(key)[1]))
                    if values.get("DistributionName", "").casefold() == name.casefold():
                        values["IsDefault"] = distro_id.casefold() == default_id.casefold()
                        return values
        return None

    def _wsl_distribution(self, node, apply):
        name, = node["args"]
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name) or "windows.wsl" not in node["depends_on"]:
            return Result(FAILED, "invalid WSL distribution or missing prerequisite")
        # The System32 stub can offer to install WSL even during a probe.
        program = Path(os.environ["ProgramFiles"]) / "WSL/wsl.exe"
        if not program.is_file():
            return Result(MISSING, "install windows.wsl first")
        registration = self._wsl_registration(name)
        env = {"WSL_UTF8": "1"}
        if registration is None:
            if not apply:
                return Result(MISSING, f"WSL distribution {name} is not registered for this user")
            with process.time_limit(INSTALL_MINUTES * 60):
                code = process.interactive([str(program), "--install", name, "--version", "2", "--no-launch"], env=env)
            if code:
                return Result(FAILED, f"WSL could not install {name} (exit {code}); check wsl --list --online")
            registration = self._wsl_registration(name)
            if registration is None:
                return Result(FAILED, f"WSL did not register {name} after installation")
        code, stdout, stderr = process.capture([str(program), "--list", "--quiet"], env=env, timeout=30)
        if code or name.casefold() not in {s.strip().casefold() for s in stdout.replace("\0", "").splitlines()}:
            return Result(FAILED, f"WSL could not confirm the registration of {name}: "
                                  f"{process.last_line(stderr) or 'check wsl --list --verbose'}")
        if registration.get("Version") != 2:
            return Result(DRIFT, f"{name} exists but is not a WSL 2 distribution; review it manually")
        # Set the default before first launch, even when Linux account setup is pending.
        if node.get("make_default") and not registration["IsDefault"]:
            if not apply:
                return Result(MISSING, f"{name} is registered but is not the default WSL distribution")
            with process.time_limit(60):
                code = process.interactive([str(program), "--set-default", name], env=env)
            if code:
                return Result(FAILED, f"WSL could not set {name} as the default distribution (exit {code})")
            return Result(CONVERGED, f"set {name} as the default WSL distribution")
        if apply:
            # The engine probes again for the actual default and first-run status.
            return Result(CONVERGED, f"registered {name} on WSL 2")
        detail = f"{name} registered on WSL 2" + (" as the default distribution" if node.get("make_default") else "")
        if registration.get("RunOOBE") or not registration.get("DefaultUid"):
            return Result(MANUAL, f"{detail}. Run `wsl -d {name}` to finish Linux user setup, "
                                  "then run mcfg apply again", present=True)
        return Result(CONVERGED, f"{detail} with a default Linux user")

    def _login_resume(self, apply):
        """HKCU Run starts a silent check; only pending recovery opens a console."""
        import winreg
        pythonw = Path(sys.executable).with_name("pythonw.exe")
        script = Path(os.environ["LOCALAPPDATA"]) / "MachineConfigs/Scripts/mcfg/mcfg.py"
        if not pythonw.is_file() or not script.is_file():
            return Result(MISSING, "Login recovery requires pythonw.exe and the installed mcfg command")
        command = subprocess.list2cmdline([str(pythonw), "-I", str(script), "--login"])
        if len(command) > 260:
            return Result(FAILED, "Login recovery exceeds the Windows Run command length limit")
        key = r"Software\Microsoft\Windows\CurrentVersion\Run"
        name = "MachineConfigsResume"
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as run:
                value, kind = winreg.QueryValueEx(run, name)
        except FileNotFoundError:
            if not apply:
                return Result(MISSING, "Login recovery is not installed")
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE) as run:
                winreg.SetValueEx(run, name, 0, winreg.REG_SZ, command)
        else:
            if value != command or kind != winreg.REG_SZ:
                return Result(DRIFT, "Existing MachineConfigsResume login entry differs; review it manually")
        return Result(CONVERGED, "Current user's login recovery configured")

    def _read_reference(self, reference):
        op = shutil.which("op")
        if op and self._attended:
            code, text, _ = process.capture([op, "read", "--no-newline", reference],
                                             env=self.op_env(), timeout=60)
            if not code:
                return text
        return None

    def apply_configuration(self, node: dict) -> Optional[Result]:
        if node.get("kind") == "wsl-distribution":
            return self._wsl_distribution(node, True)
        if node.get("kind") == "login-resume":
            return self._login_resume(True)
        if node.get("kind") == "clear-apps":
            return self.apply_clear_apps(node)
        argv = self._argv("apply", node)
        if not argv:
            return None
        env = self._run_env(node)
        allowed = secret_pipe.references(node["kind"], node.get("args", []))
        if allowed:
            if not self._attended or "onepassword.session" not in node.get("depends_on", []):
                return Result(MISSING, "1Password reads require the attended session")
            return process.consumer_apply(argv, env=env,
                                          channel=secret_pipe.channel(env, allowed, self._read_reference))
        return process.consumer_apply(argv, env=env)

    def replace(self, node: dict) -> Optional[Result]:
        if self.uses_resource(node):
            return None  # No approval token: never replace an edited hook.
        argv = self._argv("replace", node)
        return process.consumer_replace(argv) if argv else None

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

    # -- export (docs/specs/export.md) ------------------------------------------
    def install_id(self) -> str:
        """Changes when Windows is reinstalled."""
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography", 0,
                                winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
                return str(winreg.QueryValueEx(key, "MachineGuid")[0])
        except (ImportError, OSError):
            return ""

    def nothing_to_export(self, node: dict) -> Optional[Result]:
        if not node["export"].get("private_key"):
            return None
        tunnel = node["args"][0]
        code, _, _ = process.capture(["sc.exe", "query", f"WireGuardTunnel${tunnel}"], timeout=30)
        if code == 0:
            return Result(MISSING, f"a {tunnel} tunnel exists that MachineConfigs did not create; "
                                   "save its key and address by hand before a reset")
        if code == 1060:  # no such service
            # Deactivating a tunnel deletes its service and keeps its key, where only SYSTEM can look.
            if not self._wireguard_installed():
                return None
            return Result(MISSING, f"MachineConfigs has no record of a {tunnel} tunnel, and a deactivated one can't "
                                   "be ruled out; check the WireGuard app and save its key and address by hand")
        return Result(FAILED, f"could not tell whether a {tunnel} tunnel exists (sc exit {code})")

    @staticmethod
    def _wireguard_installed() -> bool:
        return (Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "WireGuard" / "wireguard.exe").is_file()

    def export_state_problem(self, node: dict, local: Dict[str, bytes]) -> Optional[Result]:
        """A tunnel edited in the WireGuard app no longer matches its record."""
        tunnel = node["args"][0]
        try:
            record = json.loads(local[node["export"]["files"][0]].decode("utf-8-sig"))
            recorded = str(record["address"]).split("/")[0]
        except (ValueError, KeyError, TypeError):
            return Result(FAILED, f"the {tunnel} client record is unreadable")
        if not re.fullmatch(r"[A-Za-z0-9_=+.-]{1,15}", tunnel):
            return Result(FAILED, "invalid tunnel name")
        code, stdout, _ = process.capture([
            self.powershell, "-NoProfile", "-NonInteractive", "-Command",
            f"(Get-NetIPAddress -InterfaceAlias '{tunnel}' -AddressFamily IPv4 -ErrorAction SilentlyContinue).IPAddress"],
            timeout=30)
        live = stdout.split() if code == 0 else []
        if live and recorded not in live:
            return Result(FAILED, f"{tunnel} uses {', '.join(live)}, but its record says {recorded}; "
                                  "it was changed outside MachineConfigs, so save it by hand")
        return None

    def export_key_matches(self, node: dict, local: Dict[str, bytes], saved: bytes) -> bool:
        """Compare without elevation: the saved key's public half is the recorded one."""
        try:
            recorded = json.loads(local[node["export"]["files"][0]].decode("utf-8-sig"))["public_key"]
            private = saved.decode("ascii").strip()
        except (ValueError, KeyError, TypeError):
            return False
        return bool(WIREGUARD_KEY.fullmatch(private)) and self._public_key(private) == recorded

    def _public_key(self, private: str) -> Optional[str]:
        wg = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "WireGuard" / "wg.exe"
        try:
            # The key goes on stdin, never argv.
            done = subprocess.run([str(wg), "pubkey"], input=(private + "\n").encode("ascii"),
                                  capture_output=True, timeout=30, check=False)
        except (OSError, subprocess.SubprocessError) as error:
            raise OSError(f"wg.exe could not check the key ({type(error).__name__})") from None
        return done.stdout.decode("ascii", "replace").strip() if done.returncode == 0 else None

    def read_export_key(self, node: dict, local: Dict[str, bytes]) -> Tuple[Optional[bytes], Result]:
        code, stdout, stderr = process.capture(self._script("wireguard-export.ps1", prompts=False),
                                               env=self._run_env(node))
        if code != 0:
            status = status_for_exit_code(code)
            detail = process.last_line(stderr) or f"could not read the key (exit {code})"
            return None, Result(FAILED if status == CONVERGED else status, detail)
        # stdout is the key: never let it reach a Result.
        secret = (process.last_line(stdout) + "\n").encode("utf-8")
        if not self.export_key_matches(node, local, secret):
            return None, Result(FAILED, "the key that was read does not match the tunnel's record; nothing was written")
        return secret, Result(CONVERGED, "key read")

    # -- readiness ----------------------------------------------------------------
    def apply_readiness(self, node: dict) -> Optional[Result]:
        if node.get("kind") != "wireguard-path":
            return super().apply_readiness(node)
        # Right after a tunnel starts, its handshake and route take a few seconds.
        deadline = time.monotonic() + 30
        while True:
            result = self.probe_readiness(node)
            if result.status == CONVERGED or time.monotonic() >= deadline:
                return result
            time.sleep(3)

    def probe_readiness(self, node: dict) -> Result:
        check = node.get("kind")
        if check == "onepassword-session":
            return self._probe_op_session()
        if check == "export-store":
            return readiness.check_store(node.get("roots", {}))
        if check == "unison-reset-ready":
            return readiness.check_unison(int((node.get("args") or ["24"])[0]))
        if check == "wireguard-path":
            names = ("TunnelName", "Server", "Port", "HandshakeMaxAgeSeconds")
            args = [part for name, value in zip(names, node.get("args", [])) for part in (f"-{name}", value)]
            return process.consumer_probe(self._script("wireguard-path.ps1", *args, prompts=False))
        return super().probe_readiness(node)


def create_adapter(root: Path) -> WindowsAdapter:
    return WindowsAdapter(root)
