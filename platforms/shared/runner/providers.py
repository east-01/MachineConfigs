"""Package providers and catalog verification checks.

Providers only install missing packages. They never upgrade, never remove and
never touch software the plan does not name.
"""
from __future__ import annotations

import shlex
import shutil
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from . import process
from .model import (
    CONVERGED, FAILED, MANUAL, MISSING, UNSUPPORTED, Result,
)

Capture = Callable[..., Tuple[int, str, str]]
Interactive = Callable[..., int]


def parse_target(target: object) -> Tuple[str, Optional[str], Optional[str]]:
    """Return (kind, provider, package) where kind is package/manual/none."""
    if not isinstance(target, str) or not target:
        return "none", None, None
    if target.startswith("https://"):
        return "manual", None, target
    if "@" in target:
        provider, package = target.split("@", 1)
        if provider and package:
            return "package", provider, package
    return "none", None, None


_SAFE_SUFFIXES = {
    ("--version",), ("-V",), ("-version",),
    ("version",), ("version", "--short"), ("-p",),
}


def verification_argv(record: object) -> Tuple[Optional[List[str]], str]:
    """Validate a catalog verification record against the read-only allowlist."""
    if not isinstance(record, dict):
        return None, "no verification is cataloged"
    status = record.get("status")
    if status != "verified":
        return None, f"verification is {status or 'unsupported'}"
    command = record.get("command")
    if not isinstance(command, str) or not command.strip():
        return None, "verified check is missing its command"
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
    if code == 0:
        return True, process.last_line(stdout.splitlines()[0] if stdout.strip() else "", stderr)
    return False, f"`{' '.join(argv)}` failed: {process.last_line(stderr, stdout) or f'exit {code}'}"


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
        print(f"    $ brew install {'--cask ' if provider == 'homebrew-cask' else ''}{package}", flush=True)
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


class AptProvider(Provider):
    """Read-only apt probe; installation is not implemented yet."""
    names = ("apt",)

    def __init__(self, capture: Capture = process.capture,
                 which: Callable[[str], Optional[str]] = shutil.which) -> None:
        self._capture = capture
        self._dpkg = which("dpkg-query")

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
        return Result(MISSING, "apt installation is not implemented; install it manually")


def probe_application(node: dict, providers: Sequence[Provider], platform: str,
                      capture: Capture = process.capture) -> Result:
    kind, provider_name, package = parse_target(node.get("target"))
    if kind == "none":
        return Result(UNSUPPORTED, f"no {platform} target is cataloged")
    if kind == "manual":
        return Result(MANUAL, f"manual installation: {package}")
    provider = _provider_for(providers, provider_name)
    if provider is None:
        return Result(UNSUPPORTED, f"provider '{provider_name}' is not implemented for {platform}")
    if not provider.available():
        return Result(FAILED, f"{provider_name} tooling is unavailable")
    version = provider.installed_version(provider_name, package)
    if version is None:
        return Result(MISSING, f"not installed ({node.get('target')})")
    passed, detail = run_verification(node.get("verification"), capture=capture)
    if passed is None:
        # Installed, but no script can prove it works: an engineer verifies it.
        return Result(MANUAL, f"installed {version}; no automated check is cataloged, verify manually",
                      present=True)
    if not passed:
        return Result(FAILED, f"installed {version}, but {detail}")
    return Result(CONVERGED, version)


def apply_application(node: dict, providers: Sequence[Provider]) -> Optional[Result]:
    kind, provider_name, package = parse_target(node.get("target"))
    if kind != "package":
        return None
    provider = _provider_for(providers, provider_name)
    if provider is None or not provider.available():
        return None
    return provider.install(provider_name, package)


def managed_packages(nodes: Sequence[dict]) -> Dict[str, set]:
    managed: Dict[str, set] = {}
    for node in nodes:
        if node.get("type") != "application":
            continue
        kind, provider, package = parse_target(node.get("target"))
        if kind == "package":
            managed.setdefault(provider, set()).add(package)
    return managed


def _provider_for(providers: Sequence[Provider], name: Optional[str]) -> Optional[Provider]:
    for provider in providers:
        if name in provider.names:
            return provider
    return None
