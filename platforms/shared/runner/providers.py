"""Package providers and catalog verification checks.

Providers install missing packages. WinGet upgrades only below a declared minimum.
They remove a package
only when `windows.clear-apps` asks them to (docs/specs/clear-apps.md); nothing
else here touches software the plan does not name.
"""
from __future__ import annotations

import glob
import json
import os
import re
import shlex
import shutil
import sys
import tempfile
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from . import process
from .model import (
    CONVERGED, FAILED, MANUAL, MISSING, UNSUPPORTED, Result,
)

Capture = Callable[..., Tuple[int, str, str]]
Interactive = Callable[..., int]


WINGET_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9.+_-]*")
_SAFE_SUFFIXES = {
    ("--version",), ("-V",), ("-version",),
    ("version",), ("version", "--short"), ("-p",),
}


def verification_argv(record: object) -> Tuple[Optional[List[str]], str]:
    """Validate a catalog verification record against the read-only allowlist."""
    if not isinstance(record, dict):
        return None, "no verification is cataloged"
    command = record.get("command")
    if not isinstance(command, str) or not command.strip():
        return None, "verification check is missing its command"
    try:
        argv = shlex.split(command)
    except ValueError:
        return None, "invalid verification command"
    if not argv:
        return None, "empty verification command"
    # Never invoke a shell or accept arbitrary catalog commands.
    if argv[0] == "brew":
        if (len(argv) != 5 or argv[1] != "list" or argv[2] not in {"--cask", "--formula"}
                or argv[3] != "--versions"):
            return None, "unsupported Homebrew verification command"
        return argv, ""
    if argv[0] == "winget":
        if (len(argv) != 7 or argv[1:3] != ["list", "--id"] or argv[4:] != ["--exact", "--source", "winget"]
                or not WINGET_ID.fullmatch(argv[3])):
            return None, "unsupported winget verification command"
        return argv, ""
    if argv == ["pdbedit", "--help"]:
        return argv, ""
    # The Windows Python launcher: `py -3.13 --version`.
    if argv[0] == "py" and len(argv) == 3 and re.fullmatch(r"-3\.\d{1,2}", argv[1]) and argv[2] == "--version":
        return argv, ""
    if len(argv[0]) > 80 or any(
        not token.replace("-", "").replace(".", "").replace("_", "").isalnum()
        for token in argv
    ) or tuple(argv[1:]) not in _SAFE_SUFFIXES:
        return None, "verification command is outside the read-only allowlist"
    return argv, ""


def run_verification(record: object, capture: Capture = process.capture) -> Tuple[Optional[bool], str]:
    """Return (passed, detail); passed is None when no usable check exists."""
    argv, reason = verification_argv(record)
    if argv is None:
        return None, reason
    code, stdout, stderr = capture(argv, timeout=60)
    if argv == ["opencode", "--version"]:
        # Client startup errors can include excerpts of the user's configuration.
        return code == 0, "OpenCode version check passed" if code == 0 else f"OpenCode version check failed (exit {code})"
    if code == 0:
        return True, process.last_line(stdout.splitlines()[0] if stdout.strip() else "", stderr)
    return False, f"`{' '.join(argv)}` failed: {process.last_line(stderr, stdout) or f'exit {code}'}"


# Where a cataloged program file may be, and the only variables expanded in it.
_FILE_PATTERNS = {
    "windows": re.compile(r"(?:%(ProgramFiles|ProgramFiles\(x86\)|LOCALAPPDATA)%|[A-Za-z]:)"
                          r"(?:\\[^\\/:%\"<>|?\x00-\x1f]+)+"),
    "macos": re.compile(r"()(?:/[^/\x00-\x1f]+)+"),
    "linux": re.compile(r"()(?:/[^/\x00-\x1f]+)+"),
}


def valid_program_file(pattern: object, platform: str) -> bool:
    """An absolute path; `*` stands for part of one folder or file name."""
    allowed = _FILE_PATTERNS.get(platform)
    return (allowed is not None and isinstance(pattern, str) and bool(allowed.fullmatch(pattern))
            and "**" not in pattern and not {".", ".."} & set(re.split(r"[\\/]", pattern)))


def program_files(record: object) -> List[str]:
    """The cataloged alternatives; any one of them proves the app's files exist."""
    if not isinstance(record, dict):
        return []
    return list(record.get("files") or [])


def find_program_file(patterns: Sequence[str], platform: str) -> Optional[str]:
    """First existing program file. Looks only; never opens or runs it."""
    for pattern in patterns:
        if not valid_program_file(pattern, platform):
            continue
        variable = _FILE_PATTERNS[platform].fullmatch(pattern).group(1)
        base, rest = "", pattern
        if variable:
            base, rest = os.environ.get(variable, ""), pattern[len(variable) + 2:]
            if not base:
                continue
        # Only `*` is special; an app's name may contain brackets.
        for path in sorted(glob.glob(glob.escape(base) + re.sub(r"([\[?])", r"[\1]", rest))):
            # An .app is a folder; without Info.plist it is an empty shell.
            probe = os.path.join(path, "Contents", "Info.plist") if path.endswith(".app") else path
            if os.path.lexists(probe) and not os.path.isdir(probe):
                return path
    return None


class Provider:
    """Interface for a package provider."""
    names: Tuple[str, ...] = ()

    def available(self) -> bool:
        raise NotImplementedError

    def installed_version(self, provider: str, package: str) -> Optional[str]:
        raise NotImplementedError

    def install(self, provider: str, package: str) -> Result:
        raise NotImplementedError

    def unmanaged(self, managed: Dict[str, set]) -> Optional[List[str]]:
        return None

    def uninstall(self, provider: str, package: str) -> Result:
        return Result(UNSUPPORTED, f"{provider} packages cannot be removed by MachineConfigs")


class HomebrewProvider(Provider):
    names = ("homebrew-formula", "homebrew-cask")
    # Installing a missing package must not upgrade anything already present.
    INSTALL_ENV = {
        "HOMEBREW_NO_INSTALL_UPGRADE": "1",
        "HOMEBREW_NO_AUTO_UPDATE": "1",
        "HOMEBREW_NO_INSTALLED_DEPENDENTS_CHECK": "1",
        "HOMEBREW_NO_INSTALL_CLEANUP": "1",
    }

    def __init__(self, capture: Capture = process.capture,
                 interactive: Interactive = process.interactive,
                 which: Callable[[str], Optional[str]] = shutil.which) -> None:
        self._capture = capture
        self._interactive = interactive
        self._brew = which("brew")

    def available(self) -> bool:
        return bool(self._brew)

    @staticmethod
    def _kind_flag(provider: str) -> str:
        return "--cask" if provider == "homebrew-cask" else "--formula"

    def installed_version(self, provider: str, package: str) -> Optional[str]:
        code, stdout, _ = self._capture(
            [self._brew, "list", self._kind_flag(provider), "--versions", package]
        )
        if code != 0 or not stdout.strip():
            return None
        return stdout.strip().splitlines()[0]

    def install(self, provider: str, package: str) -> Result:
        info = [self._brew, "info", "--json=v2"]
        if provider == "homebrew-cask":
            info.append("--cask")
        info.append(package)
        code, _, _ = self._capture(info)
        if code != 0:
            return Result(FAILED, f"Homebrew could not confirm package availability ({package})")
        command = [self._brew, "install"]
        if provider == "homebrew-cask":
            command.append("--cask")
        command.append(package)
        print(f"    $ brew install {'--cask ' if provider == 'homebrew-cask' else ''}{package}", file=sys.stderr, flush=True)
        if self._interactive(command, env=self.INSTALL_ENV) != 0:
            return Result(FAILED, f"brew install failed ({package})")
        return Result(CONVERGED, "installed")

    def unmanaged(self, managed: Dict[str, set]) -> Optional[List[str]]:
        code, leaves, _ = self._capture([self._brew, "leaves", "--installed-on-request"])
        cask_code, casks, _ = self._capture([self._brew, "list", "--cask", "-1"])
        if code != 0 and cask_code != 0:
            return None
        formulae = managed.get("homebrew-formula", set())
        managed_casks = managed.get("homebrew-cask", set())
        results = []
        for name in sorted({line.strip() for line in leaves.splitlines() if line.strip()}):
            if name not in formulae and name.rsplit("/", 1)[-1] not in formulae:
                results.append(f"formula {name}")
        for name in sorted({line.strip() for line in casks.splitlines() if line.strip()}):
            if name not in managed_casks and name.rsplit("/", 1)[-1] not in managed_casks:
                results.append(f"cask {name}")
        return results


class WingetProvider(Provider):
    """Windows Package Manager. Selecting an app accepts its license terms."""
    names = ("winget", "winget-msstore")
    # https://learn.microsoft.com/windows/package-manager/winget/returnCodes
    INSTALLED_CODES = {
        0x8A150061: "already installed",
        0x8A150109: "installed; restart Windows to finish",
    }
    REASONS = {
        0x8A150016: "the ID matches more than one package",
        0x8A150014: "no such package in the source",
        0x8A150019: "the installer needs administrator rights",
        0x8A150041: "the package agreements were not accepted",
        0x8A150046: "the source agreements were not accepted",
        0x8A150056: "this installer refuses to run elevated; run it from a normal desktop session",
        0x8A15010A: "restart Windows first, then run --apply again",
        0x8A15010C: "the installation was cancelled",
        0x8A15010D: "another version is already installed",
    }

    def __init__(self, capture: Capture = process.capture,
                 interactive: Interactive = process.interactive,
                 which: Callable[[str], Optional[str]] = shutil.which) -> None:
        self._capture = capture
        self._interactive = interactive
        self._which = which

    def available(self) -> bool:
        return bool(self._which("winget"))

    @staticmethod
    def _source(provider: str) -> str:
        return "msstore" if provider == "winget-msstore" else "winget"

    def _list(self, provider: str, package: str) -> Tuple[int, str, str]:
        return self._capture([
            self._which("winget"), "list", "--id", package, "--exact", "--source", self._source(provider),
            "--accept-source-agreements", "--disable-interactivity"])

    def installed_version(self, provider: str, package: str) -> Optional[str]:
        code, stdout, _ = self._list(provider, package)
        if code & 0xFFFFFFFF == 0x8A150014:
            return None
        if code:
            raise ValueError(f"winget list failed for {package} (0x{code & 0xFFFFFFFF:08X})")
        for line in stdout.splitlines():
            # "> 1.2" means winget only knows the version approximately.
            tokens = [token for token in line.split() if token not in ("<", ">")]
            if package in tokens[:-1]:
                return f"{package} {tokens[tokens.index(package) + 1]}"
        return f"{package} (version not reported)"

    def check_minimum(self, package: str, minimum: str) -> Tuple[Result, Optional[str]]:
        """Return the observation and the only safe remediation for this exact ID."""
        code, stdout, _ = self._list("winget", package)
        if code & 0xFFFFFFFF == 0x8A150014:
            return Result(MISSING, f"not installed (winget: {package})"), "install"
        if code:
            return Result(FAILED, f"winget list failed for {package} (0x{code & 0xFFFFFFFF:08X})"), None
        # Only trust the installed column, never a comparison bound or available update.
        versions = []
        for line in stdout.splitlines():
            tokens = line.split()
            if package in tokens[:-1]:
                versions.append(tokens[tokens.index(package) + 1])
        if len(versions) != 1 or not re.fullmatch(r"[0-9]+(?:\.[0-9]+){3}", versions[0]):
            return Result(FAILED, f"cannot determine exact installed version of {package}; need {minimum}"), None
        version = versions[0]
        if tuple(map(int, version.split("."))) < tuple(map(int, minimum.split("."))):
            return Result(MISSING, f"{package} {version} is older than required {minimum}"), "upgrade"
        return Result(CONVERGED, f"{package} {version}"), None

    def install(self, provider: str, package: str) -> Result:
        return self._change(provider, package, "install")

    def apply_minimum(self, package: str, minimum: str) -> Result:
        observation, action = self.check_minimum(package, minimum)
        return self._change("winget", package, action) if action else observation

    def _change(self, provider: str, package: str, action: str) -> Result:
        print(f"    $ winget {action} {package}", file=sys.stderr, flush=True)
        code = self._interactive([
            self._which("winget"), action, "--id", package, "--exact", "--source", self._source(provider),
            # Without --no-upgrade, winget upgrades a package that is already there.
            *(["--no-upgrade"] if action == "install" else []),
            "--silent", "--accept-package-agreements", "--accept-source-agreements",
            "--disable-interactivity"]) & 0xFFFFFFFF
        if action == "upgrade" and code in (0, 0x8A150109):
            return Result(CONVERGED, "upgraded" if not code else "upgraded; restart Windows to finish")
        if code == 0:
            return Result(CONVERGED, "installed")
        if code in self.INSTALLED_CODES:
            return Result(CONVERGED, self.INSTALLED_CODES[code])
        reason = self.REASONS.get(code, "see winget's output above")
        return Result(FAILED, f"winget {action} failed ({package}): {reason} (0x{code:08X})")

    # https://learn.microsoft.com/windows/package-manager/winget/returnCodes
    UNINSTALLED_CODES = {
        0x8A150014: "not installed",
        0x8A150109: "removed; restart Windows to finish",
    }

    def uninstall(self, provider: str, package: str) -> Result:
        print(f"    $ winget uninstall {package}", file=sys.stderr, flush=True)
        # No --source: winget matches the installed app by the ID `winget list` shows.
        code = self._interactive([
            self._which("winget"), "uninstall", "--id", package, "--exact", "--silent",
            "--accept-source-agreements", "--disable-interactivity"]) & 0xFFFFFFFF
        if code == 0:
            return Result(CONVERGED, "removed")
        if code in self.UNINSTALLED_CODES:
            return Result(CONVERGED, self.UNINSTALLED_CODES[code])
        reason = self.REASONS.get(code, "see winget's output above")
        return Result(FAILED, f"winget uninstall failed ({package}): {reason} (0x{code:08X})")

    def unmanaged(self, managed: Dict[str, set]) -> Optional[List[str]]:
        with tempfile.TemporaryDirectory(prefix="mcfg-winget-") as folder:
            output = os.path.join(folder, "export.json")
            # winget warns through its exit code about apps no source knows.
            self._capture([self._which("winget"), "export", "--output", output, "--source", "winget",
                           "--accept-source-agreements", "--disable-interactivity"])
            try:
                with open(output, encoding="utf-8-sig") as stream:
                    sources = json.load(stream).get("Sources", [])
            except (OSError, ValueError):
                return None
        names = {str(item.get("PackageIdentifier")) for source in sources for item in source.get("Packages", [])}
        known = {name.lower() for name in managed.get("winget", set())}
        return [f"winget {name}" for name in sorted(names) if name.lower() not in known]


class ChocolateyProvider(Provider):
    names = ("chocolatey",)

    def __init__(self, elevated_install: Callable[[str], Result],
                 capture: Capture = process.capture,
                 which: Callable[[str], Optional[str]] = shutil.which,
                 elevated_uninstall: Optional[Callable[[str], Result]] = None) -> None:
        self._elevated_install = elevated_install
        self._elevated_uninstall = elevated_uninstall
        self._capture = capture
        self._which = which

    def available(self) -> bool:
        return bool(self._which("choco"))

    def _list(self, *extra: str) -> Tuple[int, str]:
        choco = self._which("choco")
        _, version, _ = self._capture([choco, "--version"])
        # Version 1 searches the online feed unless told otherwise.
        local = ["--local-only"] if version.strip().startswith(("0.", "1.")) else []
        code, stdout, _ = self._capture([choco, "list", *extra, "--limit-output", *local])
        return code, stdout

    def installed_version(self, provider: str, package: str) -> Optional[str]:
        _, stdout = self._list(package, "--exact")
        for line in stdout.splitlines():
            name, _, version = line.strip().partition("|")
            if name.lower() == package.lower() and version:
                return f"{name} {version}"
        return None

    def install(self, provider: str, package: str) -> Result:
        print(f"    $ choco install {package}", file=sys.stderr, flush=True)
        return self._elevated_install(package)

    def uninstall(self, provider: str, package: str) -> Result:
        if self._elevated_uninstall is None:
            return super().uninstall(provider, package)
        # Dependencies stay: a package such as rustdesk.install may serve another one.
        print(f"    $ choco uninstall {package}", file=sys.stderr, flush=True)
        return self._elevated_uninstall(package)

    def unmanaged(self, managed: Dict[str, set]) -> Optional[List[str]]:
        code, stdout = self._list()
        if code != 0:
            return None
        names = {line.split("|", 1)[0].strip() for line in stdout.splitlines() if "|" in line}
        # Chocolatey lists itself and its helper packages.
        names = {name for name in names if name.lower() != "chocolatey" and not name.startswith("chocolatey-")}
        known = {name.lower() for name in managed.get("chocolatey", set())}
        return [f"chocolatey {name}" for name in sorted(names) if name.lower() not in known]


class AptProvider(Provider):
    """Apt package probe with an adapter-supplied, per-package installer."""
    names = ("apt",)

    def __init__(self, capture: Capture = process.capture,
                 which: Callable[[str], Optional[str]] = shutil.which,
                 installer: Optional[Callable[[str], Result]] = None) -> None:
        self._capture = capture
        self._dpkg = which("dpkg-query")
        self._installer = installer

    def available(self) -> bool:
        return bool(self._dpkg)

    def installed_version(self, provider: str, package: str) -> Optional[str]:
        code, stdout, _ = self._capture(
            [self._dpkg, "-W", "-f=${Status}\t${Version}", package]
        )
        if code != 0 or "install ok installed" not in stdout:
            return None
        return f"{package} {stdout.split(chr(9), 1)[-1].strip()}"

    def install(self, provider: str, package: str) -> Result:
        if self._installer is None:
            return Result(MISSING, "apt installation is not implemented; install it manually")
        return self._installer(package)


def probe_application(node: dict, providers: Sequence[Provider], platform: str,
                      capture: Capture = process.capture) -> Result:
    provider_name, package = node.get("provider"), node.get("package")
    files = program_files(node.get("verify"))
    found = find_program_file(files, platform)
    if provider_name == "manual":
        if found:
            return Result(CONVERGED, f"installed by hand, found {found}")
        return Result(MANUAL, f"manual installation: {node.get('url')}")
    provider = _provider_for(providers, provider_name)
    if provider is None:
        return Result(UNSUPPORTED, f"provider '{provider_name}' is not implemented for {platform}")
    if not provider.available():
        return Result(FAILED, f"{provider_name} tooling is unavailable")
    if provider_name == "winget" and "minimum_version" in node:
        observation, _ = provider.check_minimum(package, node["minimum_version"])
        if observation.status != CONVERGED:
            return observation
        if node.get("verify") == {"command": f"winget list --id {package} --exact --source winget"}:
            return observation  # The version check already ran this command.
        version = observation.detail
    else:
        try:
            version = provider.installed_version(provider_name, package)
        except ValueError as error:
            return Result(FAILED, str(error))
    if version is None:
        return Result(MISSING, f"not installed ({provider_name}: {package})")
    if files and not found:
        return Result(FAILED, f"installed {version}, but no program file at: {', '.join(map(str, files))}. "
                              "Reinstall it, or correct the catalog verify.files if it is installed elsewhere")
    passed, detail = run_verification(node.get("verify"), capture=capture)
    if passed is None and found:
        return Result(CONVERGED, f"{version}; found {found}")
    if passed is None:
        # Installed, but no script can prove it works: an engineer verifies it.
        return Result(MANUAL, f"installed {version}; no automated check is cataloged, verify manually",
                      present=True)
    if not passed:
        return Result(FAILED, f"installed {version}, but {detail}")
    return Result(CONVERGED, version)


def apply_application(node: dict, providers: Sequence[Provider]) -> Optional[Result]:
    provider_name, package = node.get("provider"), node.get("package")
    if provider_name == "manual" or not package:
        return None
    provider = _provider_for(providers, provider_name)
    if provider is None or not provider.available():
        return None
    if provider_name == "winget" and "minimum_version" in node:
        return provider.apply_minimum(package, node["minimum_version"])
    return provider.install(provider_name, package)


def managed_packages(nodes: Sequence[dict]) -> Dict[str, set]:
    managed: Dict[str, set] = {}
    for node in nodes:
        if node.get("kind") != "package":
            continue
        provider, package = node.get("provider"), node.get("package")
        if provider != "manual" and package:
            managed.setdefault(provider, set()).add(package)
    return managed


def _provider_for(providers: Sequence[Provider], name: Optional[str]) -> Optional[Provider]:
    for provider in providers:
        if name in provider.names:
            return provider
    return None
