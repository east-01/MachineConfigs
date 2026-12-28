#!/usr/bin/env python3
"""Build and deliver a profile-specific MachineConfigs archive."""
from __future__ import annotations

import argparse
import copy
import fnmatch
import heapq
import ipaddress
import json
import os
import platform as host_platform
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any
from urllib.parse import urlsplit

import yaml
import exports
import external
from external import file_hash
import sources
import vendor_extfd
import staging
from rich.console import Console
from rich.panel import Panel
from rich.prompt import Confirm, Prompt
from rich.table import Table


DISTPY_ROOT = Path(__file__).resolve().parent
ROOT = DISTPY_ROOT.parent
VERSION_PATH = ROOT / "VERSION"
VERSION_PATTERN = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\Z")
CONSOLE = Console()


class UniqueSafeLoader(yaml.SafeLoader):
    """Safe YAML loader that rejects duplicate mapping keys."""


def _construct_unique_mapping(loader: UniqueSafeLoader, node: yaml.MappingNode, deep: bool = False) -> dict:
    loader.flatten_mapping(node)
    result: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in result:
            raise yaml.constructor.ConstructorError(
                "while constructing a mapping",
                node.start_mark,
                f"duplicate key {key!r}",
                key_node.start_mark,
            )
        result[key] = loader.construct_object(value_node, deep=deep)
    return result


UniqueSafeLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_unique_mapping
)


def load_yaml(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as stream:
        result = yaml.load(stream, Loader=UniqueSafeLoader)
    if not isinstance(result, dict):
        raise ValueError(f"{path.relative_to(ROOT)} must contain a YAML mapping.")
    return result


def validate_version(value: str) -> tuple[int, int, int]:
    match = VERSION_PATTERN.fullmatch(value)
    if not match:
        raise ValueError(f"Invalid version '{value}'; expected major.minor.patch, e.g. 1.2.3.")
    return tuple(int(part) for part in match.groups())  # type: ignore[return-value]


def bump_version(current: str, part: str) -> str:
    major, minor, patch = validate_version(current)
    if part == "major":
        return f"{major + 1}.0.0"
    if part == "minor":
        return f"{major}.{minor + 1}.0"
    if part == "patch":
        return f"{major}.{minor}.{patch + 1}"
    raise ValueError(f"Unknown version component: {part}")


def resolve_selection(
    direct: list[str], groups_selected: list[str], exclusions: list[str], groups: dict[str, list[str]], known: set[str]
) -> list[str]:
    selected, _ = resolve_selection_with_sources(
        direct, groups_selected, exclusions, groups, known, "direct profile include"
    )
    return selected


def resolve_selection_with_sources(
    direct: list[str],
    groups_selected: list[str],
    exclusions: list[str],
    groups: dict[str, list[str]],
    known: set[str],
    direct_source: str,
) -> tuple[list[str], dict[str, list[str]]]:
    if not all(isinstance(items, list) for items in (direct, groups_selected, exclusions)):
        raise ValueError("Profile selections and exclusions must be YAML/JSON arrays.")
    sources: dict[str, set[str]] = {}
    for item in direct:
        sources.setdefault(item, set()).add(direct_source)
    unknown_exclusions = set(exclusions) - known
    if unknown_exclusions:
        raise ValueError(f"Unknown exclusion IDs: {', '.join(sorted(unknown_exclusions))}")
    for group_id in groups_selected:
        if group_id not in groups:
            raise ValueError(f"Unknown group '{group_id}'.")
        for item in groups[group_id]:
            sources.setdefault(item, set()).add(group_id)
    unknown = sources.keys() - known
    if unknown:
        raise ValueError(f"Unknown selection IDs: {', '.join(sorted(unknown))}")
    selected = sorted(sources.keys() - set(exclusions))
    return selected, {item: sorted(sources[item]) for item in selected}


def load_profiles() -> dict[str, Path]:
    return {path.stem: path for path in sorted((ROOT / "profiles").glob("*.json"))}


def choose_profile(profiles: dict[str, Path]) -> str:
    if not profiles:
        raise ValueError("No profiles were found under profiles/.")
    table = Table(title="Available machine profiles")
    table.add_column("#", justify="right")
    table.add_column("Profile")
    for index, profile_id in enumerate(profiles, start=1):
        table.add_row(str(index), profile_id)
    CONSOLE.print(table)
    choice = Prompt.ask(
        "Select a profile",
        choices=[str(index) for index in range(1, len(profiles) + 1)],
    )
    return list(profiles)[int(choice) - 1]


def choose_version(current: str) -> tuple[str, str | None]:
    """Prompt for the version. Returns (version, bump part or None)."""
    CONSOLE.print(
        Panel(
            f"Current version: [bold]{current}[/]\n"
            "Enter=current  p=patch  n=minor  m=major  v=custom",
            title="Distribution version",
        )
    )
    while True:
        choice = Prompt.ask("Version", default="current").strip().lower()
        if choice in ("", "current", "c"):
            return current, None
        if choice in ("p", "patch"):
            return bump_version(current, "patch"), "patch"
        if choice in ("n", "minor"):
            return bump_version(current, "minor"), "minor"
        if choice in ("m", "major"):
            return bump_version(current, "major"), "major"
        if choice in ("v", "custom"):
            candidate = Prompt.ask("Target version (major.minor.patch)")
            requested = validate_version(candidate)
            if requested < validate_version(current):
                CONSOLE.print("[red]Target version cannot be older than the current version.[/]")
                continue
            return candidate, None
        CONSOLE.print("[red]Choose current, p, n, m, or v.[/]")


EXECUTION_PLAN_SCHEMA_VERSION = 3
PLATFORMS = ("macos", "windows", "linux")
# Keys a profile's `configuration_settings` may override, per kind. Anything
# else (kind, requires, 1Password references) stays catalog-owned.
OVERRIDABLE_SETTINGS: dict[str, set[str]] = {
    "unison-hub-login": {"hub"},
    "ssh-identity": {"mode", "source_path", "comment"},
    "private-connection": {"trusted_networks"},
    "taskbar-settings": {"search", "widgets", "resume"},
    "system-theme": {"mode"},
    "wireguard-client-tunnel": {"allowed_ips", "endpoint_host", "endpoint_port", "keepalive_seconds", "export_path"},
    "managed-file": {"source_path", "mode", "runtime_source"},
    "external-directory": {"runtime_source", "destination"},
    "unison-profiles": {"runtime_source"},
    "bin-script": {"runtime_source", "release_source"},
    "unison-reset-ready": {"max_age_hours"},
    "wireguard-endpoint-switch": {
        "lan_endpoint", "relay_endpoint", "probe_address", "cooldown_seconds", "verification_seconds",
    },
    "power-settings": {"settings"},
    "pinned-apps": {"taskbar", "start_menu"},
    "remote-shutdown": {"allowed_from"},
    "clear-apps": {"remove", "remove_dropped_packages"},
    "explorer-pins": {"folders"},
    "desktop-wallpaper": {"image", "fit"},
}
# windows.clear-apps never removes these, whether listed in `remove` or dropped
# from the profile: winget itself, shared runtimes other apps depend on, WSL,
# Windows Terminal and the Python the runner needs. Patterns ignore case; `*`
# matches any text. See docs/specs/clear-apps.md.
PROTECTED_REMOVALS = {
    "winget": (
        "Microsoft.AppInstaller", "Microsoft.VCLibs*", "Microsoft.VCRedist*", "Microsoft.UI.Xaml*",
        "Microsoft.WindowsAppRuntime*", "Microsoft.DotNet.*Runtime*", "Microsoft.WSL",
        "Microsoft.WindowsTerminal", "Microsoft.EdgeWebView2Runtime", "Microsoft.GameInput",
        "Python.Launcher", "Python.Python.*",
    ),
    "chocolatey": ("chocolatey", "chocolatey-*"),
}
# Every Windows install is stopped after this, so none can hold an unattended
# run; a catalog entry may set install_timeout_minutes.
INSTALL_MINUTES = 45
MAX_INSTALL_MINUTES = 1440
REMOVABLE_PROVIDERS = ("winget", "winget-msstore", "chocolatey")
WINGET_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9.+_-]*")
# Package providers are valid only on the operating systems listed here.
PACKAGE_PROVIDERS = {
    "macos": {"homebrew-formula", "homebrew-cask", "manual"},
    "windows": {"winget", "winget-msstore", "chocolatey", "manual"},
    "linux": {"apt", "homebrew-formula", "manual"},
}
PROVIDER_TRAITS = {
    ("windows", "chocolatey"): {"interactive": True, "elevation": "uac-per-operation"},
}
# Where each OS can pin apps (`taskbar` is the Dock on macOS).
PIN_SURFACES = {"macos": ("taskbar",), "windows": ("taskbar", "start_menu")}
# Launch target formats on package and os-app OS blocks.
LAUNCH_TARGET_PATTERNS = {
    "macos": re.compile(r"app@/(?:[^/\x00-\x1f]+/)*[^/\x00-\x1f]+\.app"),
    # Start menu IDs may contain spaces (for example "...\\Epic Games\\..."); pins
    # reach the target base64-encoded, so only control characters are refused.
    "windows": re.compile(r"aumid@\S(?:[^\x00-\x1f]*\S)?|link@(?:%[A-Za-z]+%|[A-Za-z]:)\\[^\x00-\x1f]+\.lnk"),
}
# What a person does on another machine while such a step is unresolved.
MANUAL_STEPS = {
    "unison-hub-login": "authorize this machine's SSH key on the hub, and check that ssh.known_hosts lists the hub's host key",
    "wireguard-client-tunnel": "register this machine's public key on the WireGuard server, then run apply again",
}
# A configuration's `common:` block holds OS-independent settings only.
COMMON_FORBIDDEN_KEYS = {"kind", "requires", "source"}
# wg-quick on macOS (and Linux interface names) allow at most 15 characters.
TUNNEL_NAME_PATTERN = re.compile(r"[A-Za-z0-9_=+.-]{1,15}")
HOSTNAME_PATTERN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*")
# A kind names an intent; each (platform, kind) pair with an end-to-end
# consumer is listed here with that implementation's traits. A selected kind
# without an entry for the target OS is emitted as an UNSUPPORTED node, so it
# stays visible instead of being dropped.
#   interactive:      skipped by --non-interactive: it asks, or needs approval
#   asks:             the consumer may ask a question, so it runs while the
#                     operator is present (staging.py)
#   session:          the step that signs in; its dependents read secrets
#   export_only:      part of --export and the audit's Exports, never of --apply
#   elevation:        the consumer elevates individual operations itself
#   refresh_on_apply: re-run the idempotent consumer even when the probe passes
#                     (external content refresh or managed-file hash adoption)
CONSUMERS: dict[tuple[str, str], dict] = {
    ("macos", "bash-profile-snippet"): {},
    ("macos", "zsh-profile-snippet"): {},
    ("macos", "ssh-authorized-keys"): {"refresh_on_apply": True},
    ("macos", "ssh-config"): {},
    ("macos", "smb-share-mount"): {},
    ("macos", "wireguard-client-tunnel"): {"interactive": True, "asks": True, "elevation": "sudo-per-operation"},
    ("macos", "remote-login"): {"interactive": True, "elevation": "sudo-per-operation"},
    ("macos", "power-settings"): {"interactive": True, "elevation": "sudo-per-operation"},
    ("macos", "wireguard-endpoint-switch"): {"interactive": True, "elevation": "sudo-per-operation"},
    ("macos", "pinned-apps"): {},
    ("linux", "bash-profile-snippet"): {},
    ("linux", "managed-file"): {"replace_on_drift": True, "refresh_on_apply": True,
                                 "elevation": "sudo-per-operation"},
    ("linux", "managed-directory"): {"refresh_on_apply": True, "elevation": "sudo-per-operation"},
    ("linux", "systemd-units"): {"replace_on_drift": True, "refresh_on_apply": True,
                                  "elevation": "sudo-per-operation"},
    ("linux", "systemd-dropins"): {"refresh_on_apply": True, "replace_on_drift": True,
                                  "elevation": "sudo-per-operation"},
    ("linux", "systemd-unit-state"): {"refresh_on_apply": True, "elevation": "sudo-per-operation"},
    ("linux", "onepassword-item-import"): {
        "elevation": "sudo-per-operation", "refresh_on_apply": True,
    },
    ("linux", "onepassword-secure-files"): {
        "elevation": "sudo-per-operation", "refresh_on_apply": True,
    },
    ("windows", "powershell-profile-snippet"): {},
    ("windows", "ssh-authorized-keys"): {
        "interactive": True, "elevation": "uac-per-operation", "refresh_on_apply": True},
    ("windows", "ssh-config"): {},
    ("windows", "ssh-known-hosts"): {"refresh_on_apply": True},
    ("windows", "ssh-identity"): {"interactive": True, "asks": True},
    ("windows", "ssh-agent"): {"interactive": True, "asks": True, "elevation": "uac-per-operation"},
    ("windows", "private-connection"): {"interactive": True, "elevation": "uac-per-operation"},
    ("windows", "taskbar-settings"): {},
    ("windows", "system-theme"): {},
    ("windows", "smb-share-mount"): {},
    ("windows", "wireguard-client-tunnel"): {"interactive": True, "asks": True, "elevation": "uac-per-operation"},
    ("windows", "remote-login"): {"interactive": True, "elevation": "uac-per-operation"},
    ("windows", "power-settings"): {"interactive": True, "elevation": "uac-per-operation"},
    ("windows", "wireguard-endpoint-switch"): {"interactive": True, "elevation": "uac-per-operation"},
    ("windows", "pinned-apps"): {"interactive": True, "elevation": "uac-per-operation"},
    ("windows", "clear-apps"): {"interactive": True, "asks": True, "elevation": "uac-per-operation"},
    ("windows", "managed-file"): {"replace_on_drift": True, "refresh_on_apply": True},
    ("windows", "export-store"): {"section": "Readiness checks", "export_only": True},
    ("windows", "unison-reset-ready"): {"section": "Readiness checks", "export_only": True},
    ("windows", "setup-launcher"): {},
    ("windows", "explorer-pins"): {},
    ("windows", "unison-profiles"): {"replace_on_drift": True, "refresh_on_apply": True},
    ("windows", "desktop-wallpaper"): {},
    ("windows", "disable-settings-sync"): {"interactive": True, "elevation": "uac-per-operation"},
    ("windows", "set-execution-policy"): {},
    ("windows", "wsl"): {"interactive": True, "elevation": "uac-per-operation"},
    ("windows", "wsl-distribution"): {"section": "Applications", "reapply_on_failed": False},
    ("windows", "remote-shutdown"): {
        "interactive": True, "elevation": "uac-per-operation", "refresh_on_apply": True},
}
for _platform in PLATFORMS:
    CONSUMERS[(_platform, "package")] = {"section": "Applications", "reapply_on_failed": False}
for _platform in ("macos", "windows"):
    CONSUMERS[(_platform, "os-app")] = {"section": "Applications", "reapply_on_failed": False}
    for _kind in ("onepassword-session", "wireguard-path"):
        CONSUMERS[(_platform, _kind)] = {
            "section": "Readiness checks",
            "interactive": _kind == "onepassword-session",
            "live_testable": _kind == "onepassword-session",
            "asks": _kind == "onepassword-session",
            "session": _kind == "onepassword-session",
        }
CONSUMERS[("linux", "onepassword-session")] = {
    "section": "Readiness checks", "interactive": True, "live_testable": True,
    "asks": True, "session": True,
}
CONSUMERS[("macos", "filevault-unattended-boot")] = {"section": "Readiness checks"}
for _platform, _shells in {
    "macos": ("bash", "zsh"), "linux": ("bash",), "windows": ("powershell",),
}.items():
    for _shell in _shells:
        CONSUMERS[(_platform, f"{_shell}-profile-loader")] = {}
        CONSUMERS[(_platform, f"{_shell}-profile-snippet")].update(
            replace_on_drift=True, refresh_on_apply=True)
for _platform in ("macos", "windows"):
    CONSUMERS[(_platform, "ssh-config")].update(replace_on_drift=True, refresh_on_apply=True)
for _platform in PLATFORMS:
    CONSUMERS[(_platform, "login-resume")] = {}
    CONSUMERS[(_platform, "bin-script")] = {"replace_on_drift": True, "refresh_on_apply": True}
    CONSUMERS[(_platform, "external-directory")] = {"replace_on_drift": True, "refresh_on_apply": True}
    CONSUMERS[(_platform, "opencode-agentconfigs")] = {"reapply_on_failed": False, "refresh_on_apply": True}
    CONSUMERS[(_platform, "path-item")] = (
        {} if _platform == "windows" else {"replace_on_drift": True, "refresh_on_apply": True})
    CONSUMERS[(_platform, "unison-hub-login")] = {"section": "Readiness checks"}
CONSUMERS[("windows", "external-directory")]["probe_requires"] = ["windows.clear-apps"]
SUPPORTED_CONFIG_KINDS: dict[str, set[str]] = {}
for (_platform, _kind) in CONSUMERS:
    SUPPORTED_CONFIG_KINDS.setdefault(_platform, set()).add(_kind)
# Power settings each OS's consumer knows how to set (macOS: pmset names;
# Windows: minutes while plugged in, 0 = never).
POWER_SETTINGS = {
    "macos": {"sleep", "womp", "autorestart", "displaysleep", "disksleep", "powernap", "tcpkeepalive"},
    "windows": {"sleep", "hibernate", "displaysleep"},
}


def topological_order(nodes: dict[str, dict]) -> list[str]:
    """Order dependency-first: by stage, then configurations before applications, then by ID."""
    for identifier, node in nodes.items():
        for dependency in node.get("depends_on", []):
            if dependency not in nodes:
                raise ValueError(f"Node '{identifier}' depends on unresolved node '{dependency}'.")
    remaining = {identifier: set(node.get("depends_on", [])) for identifier, node in nodes.items()}
    dependents: dict[str, list[str]] = {identifier: [] for identifier in nodes}
    for identifier, dependencies in remaining.items():
        for dependency in dependencies:
            dependents[dependency].append(identifier)

    def priority(identifier: str) -> tuple[int, int, str]:
        node = nodes[identifier]
        return (node.get("stage", staging.UNATTENDED), 1 if node.get("section") == "Applications" else 0, identifier)

    ready = [(priority(identifier), identifier) for identifier, deps in remaining.items() if not deps]
    heapq.heapify(ready)
    ordered: list[str] = []
    while ready:
        _, identifier = heapq.heappop(ready)
        ordered.append(identifier)
        for dependent in dependents[identifier]:
            remaining[dependent].discard(identifier)
            if not remaining[dependent]:
                heapq.heappush(ready, (priority(dependent), dependent))
    if len(ordered) != len(nodes):
        cyclic = sorted(set(nodes) - set(ordered))
        raise ValueError(f"Dependency cycle among: {', '.join(cyclic)}.")
    return ordered


def apply_configuration_layers(configs: dict[str, dict], profile: dict) -> dict[str, dict]:
    """Return configurations with `common:` and profile settings merged in.

    Precedence: catalog `common` < catalog OS spec < profile
    `configuration_settings`. Only OS specs that exist are merged, so a common
    block never makes a configuration supported on another OS. The merged
    result has no `common` key.
    """
    merged: dict[str, dict] = {}
    for config_id, definition in configs.items():
        if not isinstance(definition, dict):
            raise ValueError(f"Configuration '{config_id}' must be a mapping.")
        common = definition.get("common", {})
        if not isinstance(common, dict):
            raise ValueError(f"Configuration '{config_id}' has an invalid common block.")
        forbidden = COMMON_FORBIDDEN_KEYS & common.keys()
        if forbidden:
            raise ValueError(
                f"Configuration '{config_id}' common block may not set: {', '.join(sorted(forbidden))}."
            )
        entry: dict[str, Any] = {}
        for key, value in definition.items():
            if key == "common":
                continue
            if key in PLATFORMS and isinstance(value, dict):
                entry[key] = {**copy.deepcopy(common), **copy.deepcopy(value)}
            else:
                entry[key] = copy.deepcopy(value)
        merged[config_id] = entry

    overrides = profile.get("configuration_settings", {})
    if not isinstance(overrides, dict):
        raise ValueError("Profile configuration_settings must be a mapping.")
    for config_id, settings in overrides.items():
        if config_id not in merged:
            raise ValueError(f"configuration_settings names unknown configuration '{config_id}'.")
        if not isinstance(settings, dict) or not settings:
            raise ValueError(f"configuration_settings for '{config_id}' must be a non-empty mapping.")
        specs = [spec for platform, spec in merged[config_id].items()
                 if platform in PLATFORMS and isinstance(spec, dict)]
        for key in settings:
            for spec in specs:
                allowed = OVERRIDABLE_SETTINGS.get(spec.get("kind"), set())
                if key not in allowed:
                    raise ValueError(
                        f"Profile may not override '{key}' of configuration '{config_id}' "
                        f"(kind '{spec.get('kind')}')."
                    )
        for spec in specs:
            spec.update(copy.deepcopy(settings))
    return merged


def _valid_hostname(value: Any) -> bool:
    return isinstance(value, str) and len(value) <= 253 and bool(HOSTNAME_PATTERN.fullmatch(value))


def _valid_ipv4(value: Any) -> bool:
    try:
        return isinstance(value, str) and isinstance(ipaddress.ip_address(value), ipaddress.IPv4Address)
    except ValueError:
        return False


def _valid_address_or_network(value: Any) -> bool:
    """An IPv4/IPv6 address, or a network in CIDR form with no host bits set."""
    if not isinstance(value, str) or value != value.strip():
        return False
    try:
        if "/" in value:
            ipaddress.ip_network(value, strict=True)
        else:
            ipaddress.ip_address(value)
        return True
    except ValueError:
        return False


def _valid_ipv4_network(value: Any) -> bool:
    try:
        return isinstance(value, str) and "/" in value and isinstance(
            ipaddress.ip_network(value, strict=True), ipaddress.IPv4Network
        )
    except ValueError:
        return False


def _valid_int(value: Any, low: int, high: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high


def _valid_tunnel_name(value: Any) -> bool:
    return isinstance(value, str) and bool(TUNNEL_NAME_PATTERN.fullmatch(value))


def tunnel_settings(owner: str, reference: Any, platform: str, config_defs: dict[str, dict]) -> dict:
    """Validated name/endpoint settings of the tunnel configuration `reference`."""
    if not isinstance(reference, str) or reference not in config_defs:
        raise ValueError(f"'{owner}' references unknown tunnel configuration '{reference}'.")
    spec = config_defs[reference].get(platform)
    if not isinstance(spec, dict) or spec.get("kind") != "wireguard-client-tunnel":
        raise ValueError(f"'{owner}' references '{reference}', which is not a {platform} WireGuard tunnel.")
    if not _valid_tunnel_name(spec.get("tunnel_name")):
        raise ValueError(f"Tunnel '{reference}' needs a tunnel_name of 1-15 safe characters.")
    if not _valid_hostname(spec.get("endpoint_host")):
        raise ValueError(f"Tunnel '{reference}' has an invalid endpoint_host.")
    if not _valid_int(spec.get("endpoint_port"), 1, 65535):
        raise ValueError(f"Tunnel '{reference}' has an invalid endpoint_port.")
    return spec


def _tunnel_name_of(owner: str, spec: dict, platform: str, config_defs: dict[str, dict]) -> str:
    if "tunnel" in spec:
        return tunnel_settings(owner, spec["tunnel"], platform, config_defs)["tunnel_name"]
    name = spec.get("tunnel_name")
    if not _valid_tunnel_name(name):
        raise ValueError(f"'{owner}' needs a tunnel reference or a valid tunnel_name.")
    return name


def _require_text(spec: dict, keys: tuple[str, ...], message: str) -> None:
    if any(not isinstance(spec.get(key), str) or not spec[key].strip() for key in keys):
        raise ValueError(message)


def _has_control_characters(value: str) -> bool:
    return any(ord(character) < 32 or ord(character) == 127 for character in value)


def _valid_https_url(value: Any) -> bool:
    """Require an actual HTTPS authority, not merely an HTTPS-looking prefix."""
    if (not isinstance(value, str) or not value or _has_control_characters(value)
            or any(character.isspace() for character in value) or "\\" in value):
        return False
    try:
        parsed = urlsplit(value)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.netloc.endswith(":")
                or parsed.username is not None
                or parsed.password is not None or parsed.port == 0):
            return False
        hostname = parsed.hostname
        try:
            ipaddress.ip_address(hostname)
            return True
        except ValueError:
            return _valid_hostname(hostname)
    except ValueError:
        return False


def validate_path_directory(platform: str, value: Any) -> None:
    if not isinstance(value, str) or not value or _has_control_characters(value):
        raise ValueError("path-item needs a directory.")
    if ".." in value.replace("\\", "/").split("/"):
        raise ValueError("path-item directory may not contain '..'.")
    if platform == "windows":
        if (not re.match(r"^(?:%(?:LOCALAPPDATA|USERPROFILE|ProgramFiles|ProgramFiles\(x86\))%(?:\\|$)|[A-Za-z]:\\)", value, re.I)
                or re.search(r"%", re.sub(r"^%[^%]+%", "", value)) or ";" in value):
            raise ValueError("Unsupported Windows path-item directory.")
    elif not value.startswith(("~/", "/")) or any(c in value for c in "$`\\:\n"):
        raise ValueError("Unsupported Unix path-item directory.")


def path_snippet(directory: str) -> str:
    # Quote all literal content; expand only the leading home marker.
    path = ('"$HOME"/' + shlex.quote(directory[2:]) if directory.startswith("~/")
            else shlex.quote(directory))
    return f'export PATH="$PATH":{path}\n'


def validate_configuration_spec(platform: str, config_id: str, spec: dict) -> None:
    """Validate shared catalog contracts, including the runner's probe allowlist."""
    requirements = spec.get("requires", [])
    if not isinstance(requirements, list) or not all(
        isinstance(item, str) and "." in item and not _has_control_characters(item)
        and not any(character.isspace() for character in item) for item in requirements
    ):
        raise ValueError(f"Configuration '{config_id}' requires must be a list of IDs.")
    source = spec.get("source")
    if "source" in spec:
        sources.validate_source(source)
    exports.validate(platform, config_id, spec)
    if spec.get("kind") == "ssh-identity":
        mode = spec.get("mode", "existing")
        if not isinstance(mode, str) or mode not in {"existing", "generate"}:
            raise ValueError(f"Configuration '{config_id}' mode must be existing or generate.")
        identity = spec.get("identity", "id_ed25519")
        if not isinstance(identity, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", identity):
            raise ValueError(f"Configuration '{config_id}' needs a safe identity filename.")
        comment = spec.get("comment", "")
        if (not isinstance(comment, str) or not comment.strip() or len(comment) > 256
                or _has_control_characters(comment)):
            raise ValueError(f"Configuration '{config_id}' needs a nonempty printable key comment (maximum 256 characters).")
        if mode == "existing":
            source = {**source, "path": spec.get("source_path", source.get("path"))}
            sources.validate_source(source)
            if source.get("type") != "external-file":
                raise ValueError(f"Configuration '{config_id}' needs an external keypair source.")
            if source.get("path") in {"", ".", ".."}:
                raise ValueError(f"Configuration '{config_id}' needs a keypair subdirectory.")
        elif "source_path" in spec:
            sources.relative_path(spec["source_path"])
    if (isinstance(source, dict) and str(source.get("type", "")).startswith("onepassword-")
            and "onepassword.session" not in requirements):
        raise ValueError(f"Configuration '{config_id}' must require onepassword.session.")
    kind = spec.get("kind")
    if not isinstance(kind, str) or not kind or _has_control_characters(kind):
        raise ValueError(f"Configuration '{config_id}' requires a valid kind.")
    if spec.get("delivery", "snapshot") not in ("live", "snapshot"):
        raise ValueError(f"Unsupported delivery for {config_id}")
    if spec.get("delivery") == "live":
        if (kind not in {"external-directory", "unison-profiles", "managed-file", "bin-script"}
                or (platform == "linux" and kind == "managed-file")
                or not source or source["type"] != "external-file"):
            raise ValueError(f"Unsafe live resource: {config_id}")
    elif "runtime_source" in spec:
        raise ValueError("Runtime source requires live delivery")
    if "release_source" in spec:
        if (config_id != "extfd.command" or kind != "bin-script" or spec.get("command") != "extfd"
                or spec.get("entry") != "extfd.py" or source != {"type": "repo-file", "path": "shared/extfd"}):
            raise ValueError("Only the bundled extfd command can enroll in release updates")
        publisher = spec["release_source"]
        if isinstance(publisher, str):
            runtime_source(platform, dict(spec, runtime_source=publisher), {})
        elif publisher != {"type": "external-file", "root": "scripts", "path": "extfd"}:
            raise ValueError("Expected the extfd publisher or an absolute release_source")
    if kind == "opencode-agentconfigs":
        if config_id == "opencode.agentconfigs":
            if set(requirements) != {"agents.configs", "package.opencode-cli"}:
                raise ValueError("OpenCode integration requires agents.configs and package.opencode-cli")
        elif config_id != "opencode.uninstall-agentconfigs" or requirements:
            raise ValueError("Expected opencode.uninstall-agentconfigs with no prerequisites")
    if kind == "external-directory":
        if config_id != "agents.configs" or spec.get("delivery") != "live":
            raise ValueError("Expected the live AgentConfigs directory")
        for dependency in CONSUMERS[(platform, kind)].get("probe_requires", []):
            if dependency not in requirements:
                raise ValueError(f"AgentConfigs must require {dependency}")
        sys.path.insert(0, str(DISTPY_ROOT.parent / "platforms/shared"))
        from runner.agentconfigs import destination_parts
        destination_parts(spec.get("destination"))
    if "exclude" in spec and (kind not in {"external-directory", "unison-profiles"}
                               or not isinstance(spec["exclude"], list)
                               or any(not isinstance(p, str) or not 0 < len(p) <= 256 or set(p) & set("/\\\0")
                                      for p in spec["exclude"])):
        raise ValueError(f"Invalid basename exclusions: {config_id}")
    if "elevated_install" in spec and (
            not isinstance(spec["elevated_install"], bool) or platform != "windows"
            or kind != "package" or spec.get("provider") != "winget"):
        raise ValueError(f"Configuration '{config_id}': elevated_install is a true/false trait of winget packages.")
    if "install_timeout_minutes" in spec and (
            platform != "windows" or kind != "package" or spec.get("provider") == "manual"
            or not _valid_int(spec["install_timeout_minutes"], 1, MAX_INSTALL_MINUTES)):
        raise ValueError(f"Configuration '{config_id}': install_timeout_minutes is 1 to {MAX_INSTALL_MINUTES}, "
                         "on installable Windows packages only.")
    if kind == "managed-file":
        if not isinstance(source, dict) or source.get("type") != "external-file":
            raise ValueError(f"managed-file '{config_id}' needs an external-file source.")
        sources.relative_path(spec.get("source_path", source["path"]))
        if platform == "windows":
            if not exports.valid_local_path(spec.get("destination")):
                raise ValueError(f"managed-file '{config_id}' needs a safe absolute Windows destination file.")
        elif platform == "linux":
            destination = spec.get("destination")
            if (not isinstance(destination, str) or not destination.startswith("/")
                    or destination == "/" or destination.endswith("/")
                    or ".." in destination.split("/") or any(ord(c) < 32 for c in destination)):
                raise ValueError(f"managed-file '{config_id}' needs a safe absolute Linux destination.")
            file_mode = spec.get("mode", "0644")
            if (not isinstance(file_mode, str) or len(file_mode) != 4
                    or any(c not in "01234567" for c in file_mode) or file_mode[0] != "0"):
                raise ValueError(f"managed-file '{config_id}' mode must be a four-digit octal mode.")
            if int(file_mode, 8) & 0o022:
                raise ValueError(f"managed-file '{config_id}' mode may not grant group/other write access.")
            if spec.get("owner", "root") != "root" or spec.get("group", "root") != "root":
                raise ValueError(f"Linux managed-file '{config_id}' must be root:root.")
        else:
            raise ValueError(f"managed-file '{config_id}' is unsupported on {platform}.")
    if kind == "managed-directory":
        path = spec.get("path")
        if (platform != "linux" or not isinstance(path, str) or not path.startswith("/")
                or path == "/" or ".." in path.split("/") or any(ord(c) < 32 for c in path)):
            raise ValueError(f"managed-directory '{config_id}' needs a safe absolute Linux path.")
        if spec.get("owner", "root") != "root" or spec.get("group", "root") != "root":
            raise ValueError(f"managed-directory '{config_id}' must be root:root.")
        directory_mode = spec.get("mode", "0755")
        if (not isinstance(directory_mode, str) or len(directory_mode) != 4
                or directory_mode[0] != "0" or any(c not in "01234567" for c in directory_mode)):
            raise ValueError(f"managed-directory '{config_id}' needs a four-digit octal mode.")
        if not isinstance(spec.get("preserve_permissions", False), bool):
            raise ValueError(f"managed-directory '{config_id}' preserve_permissions must be boolean.")
    if kind == "systemd-dropins":
        if platform != "linux" or not isinstance(source, dict) or source.get("type") not in sources.FILE_TYPES:
            raise ValueError(f"systemd-dropins '{config_id}' needs a Linux bundled source.")
        templates = spec.get("templates")
        if (not isinstance(templates, list) or not templates or len(set(templates)) != len(templates)
                or not all(isinstance(item, str) and re.fullmatch(r"[A-Za-z0-9_.@-]+\.service", item)
                           for item in templates)):
            raise ValueError(f"systemd-dropins '{config_id}' needs unique service template names.")
    if kind == "systemd-units":
        if platform != "linux" or not isinstance(source, dict) or source.get("type") not in sources.FILE_TYPES:
            raise ValueError(f"systemd-units '{config_id}' needs a Linux bundled file source.")
        unit_names = spec.get("units")
        if (not isinstance(unit_names, list) or not unit_names
                or not all(isinstance(name, str) and re.fullmatch(
                    r"[A-Za-z0-9_.@-]+\.(?:service|timer|socket|target|path|mount|automount|slice|scope|device|swap)", name)
                    for name in unit_names)
                or len(set(unit_names)) != len(unit_names)):
            raise ValueError(f"systemd-units '{config_id}' needs unique, safe unit filenames.")
    if kind == "systemd-unit-state":
        unit_names = spec.get("units")
        unit_pattern = r"[A-Za-z0-9_.@-]+\.(?:service|timer|socket|target|path|mount|automount|slice|scope|device|swap)"
        if (platform != "linux" or not isinstance(unit_names, list) or not unit_names
                or not all(isinstance(name, str) and re.fullmatch(unit_pattern, name) for name in unit_names)
                or len(set(unit_names)) != len(unit_names)):
            raise ValueError(f"systemd-unit-state '{config_id}' needs unique, safe unit names.")
        states = {}
        for key in ("enabled", "disabled", "active"):
            values = spec.get(key, [])
            if (not isinstance(values, list) or not all(isinstance(item, str) for item in values)
                    or len(set(values)) != len(values) or not set(values) <= set(unit_names)):
                raise ValueError(f"systemd-unit-state '{config_id}' {key} must list configured units.")
            states[key] = set(values)
        if states["enabled"] & states["disabled"]:
            raise ValueError(f"systemd-unit-state '{config_id}' cannot both enable and disable a unit.")
    if kind == "onepassword-item-import":
        if platform != "linux":
            raise ValueError(f"onepassword-item-import '{config_id}' is supported only on Linux.")
        _require_text(spec, ("vault", "item", "importer", "executable", "state_directory"),
                      f"onepassword-item-import '{config_id}' needs vault, item, importer, executable, and state_directory.")
        if ("onepassword.session" not in requirements or spec["importer"] not in requirements):
            raise ValueError(f"onepassword-item-import '{config_id}' must require onepassword.session and its importer.")
        if not spec["executable"].startswith("/") or ".." in spec["executable"].split("/"):
            raise ValueError(f"onepassword-item-import '{config_id}' executable must be an absolute safe path.")
        if (not spec["state_directory"].startswith("/") or ".." in spec["state_directory"].split("/")
                or spec["state_directory"] == "/"):
            raise ValueError(f"onepassword-item-import '{config_id}' needs a safe absolute state directory.")
        arguments = spec.get("arguments", [])
        if (not isinstance(arguments, list) or not all(isinstance(value, str) and value
                                                        and not _has_control_characters(value)
                                                        for value in arguments)):
            raise ValueError(f"onepassword-item-import '{config_id}' arguments must be nonempty safe strings.")
        files = spec.get("state_files")
        if (not isinstance(files, list) or not files or not all(
                isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_.-]+", name) for name in files)
                or len(set(files)) != len(files)):
            raise ValueError(f"onepassword-item-import '{config_id}' needs unique state_files.")
    if kind == "onepassword-secure-files":
        if platform != "linux":
            raise ValueError(f"onepassword-secure-files '{config_id}' is supported only on Linux.")
        _require_text(spec, ("vault", "item", "destination"),
                      f"onepassword-secure-files '{config_id}' needs vault, item, and destination.")
        if ("onepassword.session" not in requirements
                or not spec["destination"].startswith("/")
                or spec["destination"] == "/"
                or ".." in spec["destination"].split("/")):
            raise ValueError(f"onepassword-secure-files '{config_id}' needs a safe destination and session requirement.")
        files = spec.get("files")
        if (not isinstance(files, dict) or not files
                or not all(isinstance(field, str) and re.fullmatch(r"[a-z0-9_-]+", field)
                           and isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_.-]+", name)
                           and name not in {".", ".."} for field, name in files.items())
                or len(set(files.values())) != len(files)):
            raise ValueError(f"onepassword-secure-files '{config_id}' needs unique safe field-to-file mappings.")
    if kind == "unison-reset-ready" and not _valid_int(spec.get("max_age_hours", 24), 1, 8760):
        raise ValueError(f"'{config_id}' max_age_hours must be a whole number from 1 to 8760.")
    if kind == "path-item":
        validate_path_directory(platform, spec.get("directory"))
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", config_id) or config_id in {".", ".."}:
            raise ValueError("path-item needs a filename-safe configuration ID.")
    if kind == "private-connection":
        networks = spec.get("trusted_networks")
        if not isinstance(networks, list):
            raise ValueError(f"'{config_id}' trusted_networks must be a list.")
        aliases = set()
        for network in networks:
            if (not isinstance(network, dict)
                    or set(network) != {"profile_name", "interface_alias", "ipv4_subnet"}):
                raise ValueError(f"'{config_id}' trusted network entries need profile_name, interface_alias, and ipv4_subnet.")
            for key in ("profile_name", "interface_alias"):
                value = network.get(key)
                if (not isinstance(value, str) or not value.strip()
                        or _has_control_characters(value) or len(value) > 128):
                    raise ValueError(f"'{config_id}' has an invalid trusted-network {key}.")
            try:
                ipaddress.IPv4Network(network["ipv4_subnet"], strict=True)
            except (ValueError, TypeError):
                raise ValueError(f"'{config_id}' trusted network ipv4_subnet must be a strict IPv4 CIDR.") from None
            match_key = (network["interface_alias"].casefold(), network["profile_name"].casefold())
            if match_key in aliases:
                raise ValueError(f"'{config_id}' trusted networks contain a duplicate interface/profile match.")
            aliases.add(match_key)
    if kind == "taskbar-settings":
        if (spec.get("search") != "hide"
                or not isinstance(spec.get("widgets"), bool)
                or not isinstance(spec.get("resume"), bool)):
            raise ValueError(f"'{config_id}' requires search: hide and boolean widgets/resume values.")
    if kind == "system-theme" and (
            not isinstance(spec.get("mode"), str) or spec.get("mode") not in {"dark", "light"}):
        raise ValueError(f"'{config_id}' mode must be dark or light.")
    if kind == "bin-script":
        if (not isinstance(spec.get("command"), str)
                or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", spec["command"])
                or spec.get("interpreter") != "python"):
            raise ValueError(f"bin-script '{config_id}' needs a safe command and interpreter: python.")
        sources.bundle_path(source)
        if "entry" in spec:
            sources.relative_path(spec["entry"])
        if "path.machineconfigs-bin" not in requirements:
            raise ValueError(f"bin-script '{config_id}' must require path.machineconfigs-bin.")
    if kind == "unison-hub-login" and (
            not isinstance(spec.get("hub"), str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", spec["hub"])):
        raise ValueError(f"'{config_id}' needs a safe SSH hub alias.")
    if kind == "wsl-distribution":
        if not isinstance(spec.get("make_default", False), bool):
            raise ValueError(f"'{config_id}' make_default must be a boolean.")
        if (platform != "windows" or "windows.wsl" not in requirements
                or not isinstance(spec.get("distribution"), str)
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", spec["distribution"])):
            raise ValueError(f"'{config_id}' needs a WSL distribution name and requires windows.wsl.")
    if kind == "package":
        provider = spec.get("provider")
        if not isinstance(provider, str) or provider not in PACKAGE_PROVIDERS.get(platform, set()):
            raise ValueError(f"Package '{config_id}' has invalid {platform} provider '{provider}'.")
        if provider == "manual":
            if not _valid_https_url(spec.get("url")):
                raise ValueError(f"Manual package '{config_id}' requires an HTTPS url.")
        else:
            _require_text(spec, ("package",), f"Package '{config_id}' requires a package ID.")
            package = spec["package"]
            if (package.startswith("-") or _has_control_characters(package)
                    or any(character.isspace() for character in package)):
                raise ValueError(f"Package '{config_id}' has an invalid package ID.")
            if "url" in spec:
                raise ValueError(f"Package '{config_id}' may only set url for provider manual.")
        if "minimum_version" in spec:
            minimum = spec["minimum_version"]
            if platform == "windows" and provider == "winget" and not spec.get("elevated_install"):
                pattern = r"[0-9]+(?:\.[0-9]+){3}"
            elif platform == "linux":
                pattern = r"[0-9]+(?:\.[0-9]+){1,2}"
            else:
                raise ValueError(f"Package '{config_id}' does not support minimum_version.")
            if not isinstance(minimum, str) or not re.fullmatch(pattern, minimum):
                raise ValueError(f"Package '{config_id}' has an invalid {platform} minimum_version.")
        if provider == "chocolatey" and "package.chocolatey" not in requirements:
            raise ValueError(f"Package '{config_id}' must require package.chocolatey.")
    if "verify" in spec:
        sys.path.insert(0, str(ROOT / "platforms" / "shared"))
        from runner.providers import valid_program_file, verification_argv
        record = spec["verify"]
        if (not isinstance(record, dict) or set(record) - {"command", "files", "appx_family", "evidence", "note"}
                or not (record.get("command") or record.get("files") or record.get("appx_family"))
                or not (record.get("evidence") or record.get("note"))):
            raise ValueError(f"Configuration '{config_id}' has an invalid verify block.")
        if "appx_family" in record and (
            platform != "windows" or kind != "package" or spec.get("provider") != "manual"
            or "files" in record or "command" in record or not isinstance(record["appx_family"], str)
            or not re.fullmatch(r"[A-Za-z0-9.-]+_[a-z0-9]{13}", record["appx_family"])
        ):
            raise ValueError(f"Configuration '{config_id}' has an invalid verify.appx_family.")
        if "command" in record:
            if not isinstance(record["command"], str) or _has_control_characters(record["command"]):
                raise ValueError(f"Configuration '{config_id}' has an invalid verify command.")
            argv, reason = verification_argv(record)
            if argv is None:
                raise ValueError(f"Configuration '{config_id}' verify command: {reason}.")
        if "files" in record and (
            not isinstance(record["files"], list) or not record["files"]
            or not all(valid_program_file(path, platform) and not _has_control_characters(path)
                       for path in record["files"])
        ):
            raise ValueError(f"Configuration '{config_id}' has invalid verify files.")
        if "evidence" in record and (
            not _valid_https_url(record["evidence"])
        ):
            raise ValueError(f"Configuration '{config_id}' verify evidence must be HTTPS.")
        if "note" in record and (not isinstance(record["note"], str) or not record["note"].strip()):
            raise ValueError(f"Configuration '{config_id}' verify note must be nonempty text.")
        if "note" in record and _has_control_characters(record["note"].replace("\n", "").replace("\t", "")):
            raise ValueError(f"Configuration '{config_id}' verify note contains control characters.")
    if "launch" in spec or kind == "os-app":
        launch = spec.get("launch")
        pattern = LAUNCH_TARGET_PATTERNS.get(platform)
        if (kind not in {"package", "os-app"} or pattern is None
                or not isinstance(launch, str) or _has_control_characters(launch)
                or not pattern.fullmatch(launch)):
            raise ValueError(f"Configuration '{config_id}' has an invalid {platform} launch target.")
        if platform == "macos":
            apps = [path for path in spec.get("verify", {}).get("files", []) if path.endswith(".app")]
            if apps and any(path != launch.split("@", 1)[1] for path in apps):
                raise ValueError(f"Configuration '{config_id}' launch and verify .app paths differ.")


def pinned_app_lists(platform: str, config_id: str, spec: dict,
                     config_defs: dict[str, dict]) -> dict[str, list[str]]:
    """Validated pin order per surface. Independent of consumer support."""
    surfaces = PIN_SURFACES.get(platform, ())
    for surface in ("taskbar", "start_menu"):
        if surface in spec and surface not in surfaces:
            raise ValueError(f"Configuration '{config_id}' sets {surface}, which {platform} does not have.")
    lists = {surface: spec[surface] for surface in surfaces if surface in spec}
    if not lists:
        raise ValueError(f"Configuration '{config_id}' needs an app order in the profile's "
                         f"configuration_settings ({' or '.join(surfaces)}).")
    for surface, ids in lists.items():
        if not isinstance(ids, list) or not ids or not all(isinstance(item, str) for item in ids):
            raise ValueError(f"Configuration '{config_id}' {surface} must be a non-empty list of app IDs.")
        if len(set(ids)) != len(ids):
            raise ValueError(f"Configuration '{config_id}' {surface} lists an app twice.")
        unknown = [item for item in ids if not isinstance(config_defs.get(item, {}).get(platform), dict)
                   or config_defs[item][platform].get("kind") not in {"package", "os-app"}
                   or not config_defs[item][platform].get("launch")]
        if unknown:
            raise ValueError(f"Configuration '{config_id}' {surface} has no launch target for: "
                             f"{', '.join(unknown)}.")
    return lists


def pinned_apps_args(platform: str, config_id: str, spec: dict, config_defs: dict[str, dict]) -> list[str]:
    lists = pinned_app_lists(platform, config_id, spec, config_defs)
    args = []
    for surface, ids in lists.items():
        for app_id in ids:
            target = config_defs[app_id][platform]["launch"]
            if target is None:
                raise ValueError(f"Configuration '{config_id}' pins '{app_id}', whose {platform} "
                                 "launch target is not determined yet.")
            # macOS has one surface and one target type; Windows has two of each.
            args.append(f"{app_id}={target.split('@', 1)[1]}" if platform == "macos"
                        else f"{surface}:{app_id}={target}")
    return args


def pinned_app_edges(platform: str, config_id: str, spec: dict, nodes: dict[str, dict],
                     config_defs: dict[str, dict]) -> list[str]:
    """Prerequisites of a pin list: its selected, package-installed apps.

    Pinning never installs, so an unselected app is an error. Manual installs
    cannot be proven present by the runner; the consumer checks them itself.
    """
    edges: list[str] = []
    for ids in pinned_app_lists(platform, config_id, spec, config_defs).values():
        for app_id in ids:
            identifier = app_id
            if identifier not in nodes:
                raise ValueError(f"Configuration '{config_id}' pins '{app_id}', "
                                 "which the profile does not select.")
            if nodes[identifier].get("provider") != "manual" and identifier not in edges:
                edges.append(identifier)
    return edges


def consumer_args(platform: str, config_id: str, spec: dict, config_defs: dict[str, dict]) -> list[str]:
    """Validate a configuration definition and return its consumer arguments.

    Arguments exclude mode, kind and configuration ID, which the runner adds.
    Only references are emitted; secret values are fetched on the target.
    """
    kind = spec.get("kind")
    source = spec.get("source")
    if kind == "opencode-agentconfigs":
        return [config_defs["agents.configs"][platform]["destination"]] if spec.get("requires") else []
    if kind == "path-item":
        return [spec["directory"]]
    if kind == "bin-script":
        return [sources.bundle_path(source), spec["command"], spec.get("entry", "")]
    if kind == "ssh-authorized-keys":
        if not isinstance(source, dict) or source.get("type") not in {
            "onepassword-field", "onepassword-attachment"
        }:
            raise ValueError(f"Configuration '{config_id}' has an unsupported 1Password source.")
        source_name = "field" if source["type"] == "onepassword-field" else "attachment"
        _require_text(source, ("vault", "item", source_name),
                      f"Configuration '{config_id}' has an incomplete 1Password source.")
        section = source.get("section", "")
        if not isinstance(section, str):
            raise ValueError(f"Configuration '{config_id}' has an invalid 1Password section.")
        return [source["type"], source["vault"], source["item"], section, source[source_name]]
    if kind == "ssh-known-hosts":
        if not isinstance(source, dict) or source.get("type") != "onepassword-field":
            raise ValueError(f"Configuration '{config_id}' needs a onepassword-field host key source.")
        _require_text(source, ("vault", "item", "field"),
                      f"Configuration '{config_id}' has an incomplete 1Password source.")
        return [source["vault"], source["item"], source["field"]]
    if kind == "remote-shutdown":
        account, allowed_from = spec.get("account"), spec.get("allowed_from")
        if not isinstance(account, str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,19}", account):
            raise ValueError(f"Configuration '{config_id}' needs a lowercase local account name (at most 20 characters).")
        if (not isinstance(allowed_from, list) or not allowed_from
                or not all(_valid_address_or_network(value) for value in allowed_from)):
            raise ValueError(f"Configuration '{config_id}' needs allowed_from: a list of IP addresses or networks.")
        if not isinstance(source, dict) or source.get("type") != "onepassword-field":
            raise ValueError(f"Configuration '{config_id}' needs a onepassword-field public key source.")
        _require_text(source, ("vault", "item", "field"),
                      f"Configuration '{config_id}' has an incomplete 1Password source.")
        return [account, ",".join(allowed_from), source["vault"], source["item"], source["field"]]
    if kind in {"remote-login", "disable-settings-sync", "set-execution-policy", "wsl", "login-resume"}:
        return []
    if kind == "wsl-distribution":
        return [spec["distribution"]]
    if kind == "clear-apps":
        # finish_clear_apps sets its arguments once every package node is known.
        return []
    if kind == "setup-launcher":
        # build_execution_plan adds the profile ID, which only the plan knows.
        return []
    if kind == "explorer-pins":
        return [json.dumps(explorer_pin_folders(config_id, spec), separators=(",", ":"))]
    if kind in ("unison-profiles", "external-directory"):
        return [sources.bundle_path(source)]
    if kind == "desktop-wallpaper":
        return [sources.bundle_path(wallpaper_source(config_id, spec)), spec.get("fit", "fill")]
    if kind == "pinned-apps":
        return pinned_apps_args(platform, config_id, spec, config_defs)
    if kind == "power-settings":
        settings = spec.get("settings")
        allowed = POWER_SETTINGS.get(platform, set())
        if not isinstance(settings, dict) or not settings:
            raise ValueError(f"Configuration '{config_id}' requires a settings mapping for {platform}.")
        args = []
        for name, value in settings.items():
            if name not in allowed:
                raise ValueError(f"Configuration '{config_id}' has unknown {platform} power setting '{name}'.")
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise ValueError(f"Configuration '{config_id}' power setting '{name}' must be a whole number.")
            args.append(f"{name}={value}")
        return args
    if kind == "ssh-config":
        return [sources.bundle_path(source)]
    if kind == "private-connection":
        networks = spec.get("trusted_networks")
        if not isinstance(networks, list):
            raise ValueError(f"'{config_id}' trusted_networks must be a list.")
        return [json.dumps(networks, separators=(",", ":"))]
    if kind == "taskbar-settings":
        return [json.dumps({
            "search": spec["search"],
            "widgets": spec["widgets"],
            "resume": spec["resume"],
        }, separators=(",", ":"))]
    if kind == "system-theme":
        return [json.dumps({"mode": spec["mode"]}, separators=(",", ":"))]
    if kind == "ssh-identity":
        mode = spec.get("mode", "existing")
        identity = spec.get("identity", "id_ed25519")
        comment = spec.get("comment", "")
        if not isinstance(identity, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", identity):
            raise ValueError(f"Configuration '{config_id}' needs a safe identity filename.")
        if mode == "generate":
            return [mode, "", identity, comment]
        selected_source = {**source, "path": spec.get("source_path", source.get("path"))}
        return [mode, sources.bundle_path(selected_source), identity, comment]
    if kind == "managed-file":
        args = [sources.bundle_path(effective_source(spec)), spec["destination"]]
        if platform == "linux":
            args.extend([spec.get("mode", "0644"), spec.get("owner", "root"), spec.get("group", "root")])
        return args
    if kind == "systemd-units":
        source_path = sources.bundle_path(source)
        return [source_path, ",".join(spec["units"])]
    if kind == "managed-directory":
        return [spec["path"], spec.get("owner", "root"), spec.get("group", "root"),
                spec.get("mode", "0755"),
                "preserve" if spec.get("preserve_permissions", False) else "strict"]
    if kind == "systemd-dropins":
        return [sources.bundle_path(source), ",".join(spec["templates"])]
    if kind == "systemd-unit-state":
        return [json.dumps({
            "units": spec["units"], "enabled": spec.get("enabled", []),
            "disabled": spec.get("disabled", []), "active": spec.get("active", []),
        }, separators=(",", ":"))]
    if kind == "onepassword-item-import":
        return [json.dumps({
            "vault": spec["vault"], "item": spec["item"], "importer": spec["importer"],
            "executable": spec["executable"], "arguments": spec.get("arguments", []),
            "state_directory": spec["state_directory"], "state_files": spec["state_files"],
        }, separators=(",", ":"))]
    if kind == "onepassword-secure-files":
        return [json.dumps({
            "vault": spec["vault"], "item": spec["item"],
            "destination": spec["destination"], "files": spec["files"],
        }, separators=(",", ":"))]
    if kind == "ssh-agent":
        identity = spec.get("identity", "id_ed25519")
        if not isinstance(identity, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", identity):
            raise ValueError(f"Configuration '{config_id}' needs a safe identity filename.")
        return [identity]
    if kind == "smb-share-mount":
        if not isinstance(source, dict) or source.get("type") != "onepassword-field":
            raise ValueError(f"Configuration '{config_id}' has an invalid SMB credential reference.")
        _require_text(source, ("vault", "item", "username_field", "password_field"),
                      f"Configuration '{config_id}' has an invalid SMB credential reference.")
        server, share = spec.get("server"), spec.get("share")
        if not isinstance(server, str) or not isinstance(share, str):
            raise ValueError(f"Configuration '{config_id}' requires an SMB server and share.")
        requirements = spec.get("requires", [])
        tunnel_name = None
        for check in requirements:
            check_spec = config_defs.get(check, {}).get(platform)
            if isinstance(check_spec, dict) and check_spec.get("kind") == "wireguard-path":
                tunnel_name = _tunnel_name_of(f"readiness check {check}", check_spec, platform, config_defs)
        if not isinstance(tunnel_name, str) or not tunnel_name:
            raise ValueError(f"Configuration '{config_id}' has no supported WireGuard readiness check.")
        args = [server, share, source["vault"], source["item"],
                source["username_field"], source["password_field"], tunnel_name]
        if platform == "windows":
            drive = spec.get("drive_letter")
            if not isinstance(drive, str) or not re.fullmatch(r"[D-Z]", drive):
                raise ValueError(f"Configuration '{config_id}' needs a Windows drive_letter (D-Z).")
            args.append(drive)
        return args
    if kind == "wireguard-client-tunnel":
        # Validate this spec as given (it is the effective, already-merged one).
        tunnel = tunnel_settings(f"configuration {config_id}", config_id, platform,
                                 {config_id: {platform: spec}})
        allowed_ips = spec.get("allowed_ips")
        keepalive = spec.get("keepalive_seconds", 25)
        if (
            not isinstance(source, dict)
            or source.get("type") != "onepassword-field"
            or any(not isinstance(source.get(key), str) or not source[key].strip()
                   for key in ("vault", "item", "field"))
            or not isinstance(allowed_ips, list)
            or not allowed_ips
            or not all(_valid_ipv4_network(value) for value in allowed_ips)
            or not _valid_int(keepalive, 0, 65535)
        ):
            raise ValueError(f"Configuration '{config_id}' has an invalid WireGuard tunnel definition.")
        args = [tunnel["tunnel_name"], tunnel["endpoint_host"], str(tunnel["endpoint_port"]),
                ",".join(allowed_ips), str(keepalive),
                source["vault"], source["item"], source["field"]]
        if "export" in spec:
            # Where the bundle carries an exported record and key, when there is one.
            args.append(sources.bundle_path(exports.location(spec)))
        return args
    if kind == "wireguard-endpoint-switch":
        tunnel = tunnel_settings(f"configuration {config_id}", spec.get("tunnel"), platform, config_defs)
        for key in ("lan_endpoint", "relay_endpoint", "probe_address"):
            if not _valid_ipv4(spec.get(key)):
                raise ValueError(f"Configuration '{config_id}' needs an IPv4 {key}.")
        cooldown = spec.get("cooldown_seconds", 20)
        verification = spec.get("verification_seconds", 12)
        if not _valid_int(cooldown, 0, 3600) or not _valid_int(verification, 1, 120):
            raise ValueError(f"Configuration '{config_id}' has invalid cooldown/verification seconds.")
        return [tunnel["tunnel_name"], tunnel["endpoint_host"], str(tunnel["endpoint_port"]),
                spec["lan_endpoint"], spec["relay_endpoint"], spec["probe_address"],
                str(cooldown), str(verification)]
    raise ValueError(f"Configuration kind '{kind}' has no argument mapping.")


def readiness_args(check_id: str, spec: dict, platform: str = "macos",
                   config_defs: dict[str, dict] | None = None) -> list[str]:
    check = spec.get("kind")
    if check == "unison-hub-login":
        return [spec["hub"]]
    if check == "wireguard-path":
        target = spec.get("target")
        tunnel_name = _tunnel_name_of(f"readiness check {check_id}", spec, platform, config_defs or {})
        max_age = spec.get("handshake_max_age_seconds", 180)
        if (
            not isinstance(target, dict)
            or not isinstance(target.get("host"), str)
            or not isinstance(target.get("tcp_port"), int)
            or not isinstance(max_age, int)
        ):
            raise ValueError(f"Readiness check '{check_id}' has an invalid WireGuard path definition.")
        return [tunnel_name, target["host"], str(target["tcp_port"]), str(max_age)]
    if check == "unison-reset-ready":
        return [str(spec.get("max_age_hours", 24))]
    if check in ("onepassword-session", "filevault-unattended-boot", "export-store"):
        return []
    raise ValueError(f"Readiness check '{check_id}' has unknown check type '{check}'.")


def runtime_source(platform: str, spec: dict, configs: dict) -> str:
    """Resolve target paths independently of the builder's source-root table."""
    source = effective_source(spec)
    target = spec.get("runtime_source")
    path_type = PureWindowsPath if platform == "windows" else PurePosixPath
    if target is None:
        share = configs.get("smb.storage", {}).get(platform, {})
        if platform == "windows":
            base = PureWindowsPath(share.get("drive_letter", "Z") + ":\\")
        elif platform == "macos":
            base = PurePosixPath("/Volumes") / share.get("share", "storage")
        else:
            raise ValueError("Set runtime_source to an absolute target path for Linux or WSL")
        folders = {"documents": "Documents", "scripts": "Prog/Scripts",
                   "machine-secrets": "Documents/MachineSecrets"}
        if source["root"] not in folders:
            raise ValueError("Live resource needs an explicit runtime_source")
        target = str(base / folders[source["root"]] / sources.relative_path(source["path"]))
    if (not isinstance(target, str) or not path_type(target).is_absolute() or ".." in path_type(target).parts
            or _has_control_characters(target) or len(path_type(target).parts) < 2
            or target.startswith(("\\\\?", "\\\\."))):
        raise ValueError("Unsafe target runtime_source")
    return str(path_type(target))


def build_execution_plan(
    profile_id: str,
    platform: str,
    config_ids: list[str],
    config_defs: dict[str, dict],
    config_sources: dict[str, list[str]] | None = None,
    hostname: str | None = None,
) -> dict:
    """Resolve the selection into one dependency-ordered pool of nodes.

    `hostname` is the target's, needed only to resolve export roots. It
    defaults to the one in that profile's file.
    """
    config_sources = config_sources or {}
    nodes: dict[str, dict] = {}
    for config_id in config_ids:
        spec = config_defs.get(config_id, {}).get(platform)
        if not isinstance(spec, dict):
            raise ValueError(
                f"Configuration '{config_id}' has no {platform} definition "
                f"(selected via {', '.join(config_sources.get(config_id, [])) or 'plan selection'}). "
                "Add it to configuration_excludes to build without it."
            )
        validate_configuration_spec(platform, config_id, spec)
        kind = spec.get("kind")
        # Linux uses the existing managed interactive Bash loader.
        if platform == "linux" and kind == "login-resume":
            kind = "bash-profile-snippet"
        traits = dict(CONSUMERS.get((platform, kind), {}))
        if kind == "package":
            traits.update(PROVIDER_TRAITS.get((platform, spec["provider"]), {}))
        node = {
            "id": config_id,
            "name": config_id,
            "selected_via": list(config_sources.get(config_id, [])),
            "depends_on": list(dict.fromkeys(spec.get("requires", []))),
            "kind": kind,
            "supported": (platform, kind) in CONSUMERS,
            "interactive": bool(traits.get("interactive")),
            "elevation": traits.get("elevation", "none"),
            "refresh_on_apply": bool(traits.get("refresh_on_apply")),
            "advisory": spec.get("advisory") is True,
            "live_testable": bool(traits.get("live_testable")),
            "reapply_on_failed": traits.get("reapply_on_failed", True),
            "replace_on_drift": bool(traits.get("replace_on_drift")),
            "asks": bool(traits.get("asks")),
            "session": bool(traits.get("session")),
            "export_only": bool(traits.get("export_only")),
            "section": traits.get("section", "Configurations"),
            "args": [],
            "detail": str(kind),
        }
        if traits.get("probe_requires"):
            node["probe_requires"] = list(traits["probe_requires"])
        if "release_source" in spec:
            publisher = spec["release_source"]
            lookup = dict(spec, runtime_source=publisher) if isinstance(publisher, str) else {"source": publisher}
            node["release_source"] = runtime_source(platform, lookup, config_defs)
            node["detail"] = f"Bundled extfd command; standalone updates from {node['release_source']}"
        if spec.get("delivery") == "live":
            node["runtime_source"] = runtime_source(platform, spec, config_defs)
            node["exclude"] = spec.get("exclude", ["__pycache__", "*.pyc"] if kind == "unison-profiles" else [])
            if kind == "external-directory":
                node["destination"] = spec["destination"]
                node["detail"] = f"AgentConfigs in {spec['destination']}"
        if "verify" in spec:
            node["verify"] = {key: copy.deepcopy(value) for key, value in spec["verify"].items()
                              if key in {"command", "files", "appx_family"}}
        if kind == "package":
            for key in ("provider", "package", "url", "minimum_version"):
                if key in spec:
                    node[key] = spec[key]
            if platform == "windows" and spec["provider"] != "manual":
                node["install_timeout_minutes"] = spec.get("install_timeout_minutes", INSTALL_MINUTES)
            if spec.get("elevated_install"):
                node.update(elevated_install=True, interactive=True, elevation="uac-per-operation")
            node["detail"] = spec.get("url") or f"{spec['provider']}@{spec['package']}"
        elif kind == "os-app":
            node["launch"] = spec["launch"]
            node["args"] = [spec["launch"]]
            node["detail"] = spec["launch"]
        elif isinstance(kind, str) and kind.endswith("-profile-snippet"):
            source, order = spec.get("source"), spec.get("order")
            if (not isinstance(source, dict) or source.get("type") not in sources.FILE_TYPES or not isinstance(order, int)
                    or isinstance(order, bool) or order < 0):
                raise ValueError(f"Configuration '{config_id}' requires a source and numeric order.")
            loader_kind = kind.removesuffix("-snippet") + "-loader"
            loaders = [dep for dep in node["depends_on"]
                       if config_defs.get(dep, {}).get(platform, {}).get("kind") == loader_kind]
            if len(loaders) != 1:
                raise ValueError(f"Snippet '{config_id}' must require exactly one {loader_kind}.")
            node["args"] = [sources.bundle_path(source), str(order)]
        elif isinstance(kind, str) and kind.endswith("-profile-loader"):
            node["members"] = []
        elif traits.get("section") == "Readiness checks":
            node["args"] = readiness_args(config_id, spec, platform, config_defs)
        elif node["supported"]:
            node["args"] = consumer_args(platform, config_id, spec, config_defs)
            if kind == "opencode-agentconfigs":
                if node["args"]:
                    node["probe_requires"] = node["depends_on"].copy()
                    node["detail"] = f"OpenCode global instructions and skills from {node['args'][0]}"
                else:
                    node["detail"] = "Uninstall the OpenCode integration only; keep OpenCode and AgentConfigs installed"
            if kind == "wsl-distribution":
                node["make_default"] = spec.get("make_default", False)
                node["detail"] = f"WSL 2: {spec['distribution']}" + (" (default)" if node["make_default"] else "")
        if kind == "path-item" and platform != "windows":
            loaders = [dep for dep in node["depends_on"]
                       if str(config_defs.get(dep, {}).get(platform, {}).get("kind", "")).endswith("-profile-loader")]
            if not loaders:
                raise ValueError(f"path-item '{config_id}' must require at least one shell loader.")
            node["path_members"] = [
                {"id": config_id, "source": f"generated/path/{config_id}.{config_defs[dep][platform]['kind'].split('-')[0]}",
                 "order": 0, "loader": dep, "content": path_snippet(spec["directory"])}
                for dep in loaders]
        if kind in MANUAL_STEPS:
            node["manual_step"] = MANUAL_STEPS[kind]
        follow_up = follow_up_note(kind, spec)
        if follow_up:
            node["follow_up"] = follow_up
        if not node["supported"]:
            node["detail"] = (spec.get("unsupported_note")
                               or f"configuration kind '{kind}' has no {platform} consumer")
        nodes[config_id] = node

    if {"opencode.agentconfigs", "opencode.uninstall-agentconfigs"} <= nodes.keys():
        raise ValueError("Select either opencode.agentconfigs for normal use or opencode.uninstall-agentconfigs to disable it")
    if sum(node.get("make_default", False) for node in nodes.values()) > 1:
        raise ValueError("Only one WSL distribution can be the default.")
    for config_id, node in nodes.items():
        spec = config_defs[config_id][platform]
        if node["kind"] == "pinned-apps" and node["supported"]:
            node["depends_on"] = list(dict.fromkeys(
                node["depends_on"] + pinned_app_edges(platform, config_id, spec, nodes, config_defs)))
        if str(node["kind"]).endswith("-profile-loader"):
            snippet_kind = node["kind"].removesuffix("-loader") + "-snippet"
            path_members = [
                {key: member[key] for key in ("id", "source", "order")}
                for other in nodes.values() for member in other.get("path_members", [])
                if member["loader"] == config_id]
            node["members"] = sorted([
                {"id": item, "source": other["args"][0], "order": int(other["args"][1]) + bool(path_members)}
                for item, other in nodes.items()
                if other["kind"] == snippet_kind and config_id in other["depends_on"]
            ] + path_members, key=lambda member: (member["order"], member["id"]))

    for node in nodes.values():
        if node["kind"] == "clear-apps" and node["supported"]:
            finish_clear_apps(node, config_defs[node["id"]][platform], nodes)
        if node["kind"] == "explorer-pins" and node["supported"]:
            node["depends_on"] = list(dict.fromkeys(node["depends_on"] + explorer_pin_edges(
                explorer_pin_folders(node["id"], config_defs[node["id"]][platform]), nodes, config_defs, platform)))
        if node["kind"] == "setup-launcher" and node["supported"]:
            if not re.fullmatch(r"[A-Za-z0-9_-]+", profile_id):
                raise ValueError("Profile ID contains unsupported characters.")
            node["args"] = [profile_id]
            node["detail"] = f"desktop launcher for profile {profile_id}"

    if any(node["kind"] == exports.STORE_KIND for node in nodes.values()):
        exports.add_to_plan(nodes, config_defs, platform, ROOT, hostname or profile_hostname(profile_id))
    for config_id, node in nodes.items():
        for dependency in node["depends_on"]:
            if not node["export_only"] and nodes.get(dependency, {}).get("export_only"):
                raise ValueError(f"'{config_id}' cannot require '{dependency}', which --apply ignores.")
    for config_id, stage in staging.assign_stages(nodes).items():
        nodes[config_id]["stage"] = stage
    order = topological_order(nodes)
    return {
        "schema_version": EXECUTION_PLAN_SCHEMA_VERSION,
        "profile": profile_id,
        "platform": platform,
        "nodes": [nodes[identifier] for identifier in order],
    }


def effective_source(spec: dict) -> Any:
    """The source after a profile's source_path."""
    source = spec.get("source")
    if spec.get("kind") in {"ssh-identity", "managed-file"} and isinstance(source, dict):
        return {**source, "path": spec.get("source_path", source.get("path"))}
    return source


def follow_up_note(kind: str, spec: dict) -> str:
    """What is left on another machine once this step has changed something."""
    if kind == "ssh-identity" and spec.get("mode", "existing") == "generate":
        return "register this machine's new SSH public key on the hub and other devices"
    return ""


def profile_hostname(profile_id: str) -> str | None:
    path = ROOT / "profiles" / f"{profile_id}.json"
    if not re.fullmatch(r"[A-Za-z0-9_-]+", profile_id) or not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8")).get("identity", {}).get("hostname")


def check_export_paths(profile: dict, config_ids: list[str], config_defs: dict[str, dict]) -> None:
    """A unique export's path is used by no other profile."""
    platform = profile["identity"]["operating_system"]
    own = exports.effective_locations(config_ids, config_defs, platform)
    if not own:
        return
    name = profile.get("id", "(this profile)")
    found = {name: own}
    catalog, groups = load_configuration_catalogs()
    for path in sorted((ROOT / "profiles").glob("*.json")):
        if path.stem == name:
            continue
        try:
            other = json.loads(path.read_text(encoding="utf-8"))
            definitions = apply_configuration_layers(catalog, other)
            selected = resolve_selection(
                other.get("configuration_includes", []), other.get("configuration_groups", []),
                other.get("configuration_excludes", []), groups, set(catalog))
            target = other["identity"]["operating_system"]
            # With prerequisites: ssh.identity, for one, is only ever required.
            closed, pending = set(selected), list(selected)
            while pending:
                for item in (definitions.get(pending.pop(), {}).get(target) or {}).get("requires", []):
                    if item not in closed:
                        closed.add(item)
                        pending.append(item)
            found[path.stem] = exports.effective_locations(sorted(closed), definitions, target)
        except (ValueError, KeyError):
            # A profile that doesn't build yet fails its own build, not this one.
            continue
    exports.check_unique(found)


# An absolute Windows folder: a drive (C:\ or C:\Users), a UNC share, or a path
# that starts with an environment variable such as %USERPROFILE%.
EXPLORER_FOLDER = re.compile(r"(?:[A-Za-z]:\\|\\\\[^\\/:*?\"<>|]+\\[^\\/:*?\"<>|]+|%[A-Za-z0-9_()]+%)"
                             r"(?:[^/:*?\"<>|\x00-\x1f]*)")


def explorer_pin_folders(config_id: str, spec: dict) -> list[str]:
    """The profile's ordered Quick access folders, validated."""
    folders = spec.get("folders")
    if not isinstance(folders, list) or not folders:
        raise ValueError(f"Configuration '{config_id}' needs a folders list in the profile's configuration_settings.")
    seen = set()
    for folder in folders:
        if not isinstance(folder, str) or not EXPLORER_FOLDER.fullmatch(folder) or ".." in folder.split("\\"):
            raise ValueError(f"Configuration '{config_id}' folder {folder!r} must be an absolute Windows path "
                             "(C:\\..., \\\\server\\share or %VARIABLE%\\...).")
        key = folder.rstrip("\\").lower() or folder.lower()
        if key in seen:
            raise ValueError(f"Configuration '{config_id}' lists {folder!r} twice.")
        seen.add(key)
    return folders


def explorer_pin_edges(folders: list[str], nodes: dict[str, dict], config_defs: dict[str, dict],
                       platform: str) -> list[str]:
    """A pinned drive letter that a selected share mapping provides waits for that mapping."""
    letters = {folder[0].upper() for folder in folders if re.match(r"[A-Za-z]:\\", folder)}
    return [identifier for identifier, node in nodes.items() if node["kind"] == "smb-share-mount"
            and str(config_defs[identifier][platform].get("drive_letter", "")).upper() in letters]


WALLPAPER_FITS = ("fill", "fit", "stretch", "center", "tile", "span")
WALLPAPER_TYPES = (".jpg", ".jpeg", ".png", ".bmp")


def wallpaper_source(config_id: str, spec: dict) -> dict:
    """The one wallpaper file the profile names, under the catalog's source root."""
    image, root, fit = spec.get("image"), spec.get("root"), spec.get("fit", "fill")
    if not isinstance(image, str) or not image:
        raise ValueError(f"Configuration '{config_id}' needs an image in the profile's configuration_settings "
                         f"(a path under the '{root}' source root).")
    if not image.lower().endswith(WALLPAPER_TYPES):
        raise ValueError(f"Configuration '{config_id}' image must be one of: {', '.join(WALLPAPER_TYPES)}.")
    if fit not in WALLPAPER_FITS:
        raise ValueError(f"Configuration '{config_id}' fit must be one of: {', '.join(WALLPAPER_FITS)}.")
    source = {"type": "external-file", "root": root, "path": image}
    sources.validate_source(source)
    return source


def protected_removal(provider: str, package: str) -> bool:
    family = "winget" if provider.startswith("winget") else provider
    return any(fnmatch.fnmatchcase(package.lower(), pattern.lower())
               for pattern in PROTECTED_REMOVALS.get(family, ()))


def finish_clear_apps(node: dict, spec: dict, nodes: dict[str, dict]) -> None:
    """Validate the removal settings against the whole plan and record what it keeps."""
    config_id = node["id"]
    remove, dropped = spec.get("remove", []), spec.get("remove_dropped_packages", False)
    if not isinstance(remove, list) or not all(isinstance(item, str) for item in remove):
        raise ValueError(f"'{config_id}' remove must be a list of provider:package IDs.")
    if not isinstance(dropped, bool):
        raise ValueError(f"'{config_id}' remove_dropped_packages must be true or false.")
    keep = sorted({f"{other['provider']}:{other['package']}" for other in nodes.values()
                   if other["kind"] == "package" and other.get("provider") in REMOVABLE_PROVIDERS
                   and other.get("package")}, key=str.lower)
    kept = {item.lower() for item in keep}
    chocolatey_kept = {item.split(":", 1)[1].lower() for item in keep if item.startswith("chocolatey:")}
    entries, seen = [], set()
    for item in remove:
        provider, _, package = item.partition(":")
        if provider not in REMOVABLE_PROVIDERS or not WINGET_ID.fullmatch(package):
            raise ValueError(f"'{config_id}' remove entry '{item}' must be winget:, winget-msstore: or "
                             "chocolatey: followed by an exact package ID.")
        if item.lower() in seen:
            raise ValueError(f"'{config_id}' lists '{item}' twice in remove.")
        seen.add(item.lower())
        if protected_removal(provider, package):
            raise ValueError(f"'{config_id}' may not remove '{item}': Windows or other apps depend on it.")
        if item.lower() in kept:
            raise ValueError(f"'{config_id}' may not remove '{item}': the profile also installs it.")
        base = package.lower().rsplit(".", 1)
        if provider == "chocolatey" and len(base) == 2 and base[1] in {"install", "portable"} \
                and base[0] in chocolatey_kept:
            raise ValueError(f"'{config_id}' may not remove '{item}': the selected Chocolatey package "
                             f"'{package.rsplit('.', 1)[0]}' depends on it.")
        entries.append({"provider": provider, "package": package})
    protected = {family: list(patterns) for family, patterns in PROTECTED_REMOVALS.items()}
    # A provider change for a still-selected app is not authorization to
    # uninstall its previous package (which may own a Linux filesystem).
    selected = sorted(other["id"] for other in nodes.values() if other["kind"] in {"package", "wsl-distribution"})
    node["args"] = [json.dumps({"remove": entries, "remove_dropped_packages": dropped, "keep": keep,
                                "selected": selected,
                                "protected": protected}, separators=(",", ":"))]
    node["detail"] = "OneDrive" + "".join(f", {item}" for item in remove) + (
        ", packages dropped from the profile" if dropped else "")


def write_execution_plan(payload: Path, plan: dict) -> Path:
    path = payload / "execution-plan.json"
    with path.open("w", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(plan, indent=2) + "\n")
    return path


def load_configuration_catalogs() -> tuple[dict[str, dict], dict[str, list[str]]]:
    config_root = ROOT / "catalog" / "configs"
    configurations: dict[str, dict] = {}
    if config_root.exists():
        for path in sorted(config_root.rglob("*.yaml")):
            document = load_yaml(path)
            entries = document.get("configurations")
            if not isinstance(entries, dict):
                raise ValueError(f"{path.relative_to(ROOT)} must have a configurations mapping.")
            duplicates = configurations.keys() & entries.keys()
            if duplicates:
                raise ValueError(
                    f"Configuration IDs are defined more than once: {', '.join(sorted(duplicates))}"
                )
            configurations.update(entries)

    groups: dict[str, list[str]] = {}
    for group_path in sorted((ROOT / "catalog" / "groups").glob("*.yaml")):
        entries = load_yaml(group_path)
        duplicates = groups.keys() & entries.keys()
        if duplicates:
            raise ValueError(f"Group names are defined more than once: {', '.join(sorted(duplicates))}")
        if any(not isinstance(members, list) or not all(isinstance(item, str) for item in members)
               for members in entries.values()):
            raise ValueError("Every configuration group must be a list of configuration IDs.")
        groups.update(entries)
    for identifier in configurations:
        if (not isinstance(identifier, str) or "." not in identifier
                or _has_control_characters(identifier) or any(character.isspace() for character in identifier)):
            raise ValueError(f"Catalog ID '{identifier}' must contain a dot.")
    return configurations, groups


def validate_test_profile_selection(
    profile: dict, config_ids: list[str], config_defs: dict[str, dict],
) -> None:
    """Test profiles select exactly their declared subjects and requires closure."""
    tested = profile.get("test_profile_for")
    if tested is None:
        return
    tested = [tested] if isinstance(tested, str) else tested
    if (not isinstance(tested, list) or not tested
            or not all(isinstance(item, str) and item in config_defs for item in tested)
            or len(set(tested)) != len(tested)):
        raise ValueError("test_profile_for must name unique cataloged configurations.")
    direct = profile.get("configuration_includes", [])
    selected_groups = profile.get("configuration_groups", [])
    if selected_groups:
        _, groups = load_configuration_catalogs()
        direct = resolve_selection(direct, selected_groups, [], groups, set(config_defs))
    if set(direct) != set(tested):
        raise ValueError("A test profile selects only what test_profile_for names, plus requirements.")
    platform = profile["identity"]["operating_system"]
    expected: set[str] = set()

    def visit(identifier: str) -> None:
        if identifier in expected:
            return
        expected.add(identifier)
        for dependency in config_defs[identifier][platform].get("requires", []):
            visit(dependency)

    for identifier in tested:
        visit(identifier)
    if set(config_ids) != expected:
        raise ValueError("A test profile selects only what test_profile_for names, plus requirements.")


def resolve_machine_selections(profile: dict) -> tuple[list[str], dict[str, dict]]:
    config_ids, configs, _ = resolve_machine_selections_with_sources(profile)
    return config_ids, configs


def resolve_machine_selections_with_sources(
    profile: dict,
) -> tuple[list[str], dict[str, dict], dict[str, list[str]]]:
    if any(key in profile for key in ("application_groups", "application_includes", "application_excludes")):
        raise ValueError("Legacy application_* profile fields are not supported; use configuration_*.")
    configs, config_groups = load_configuration_catalogs()
    configs = apply_configuration_layers(configs, profile)
    target = profile.get("identity", {}).get("operating_system")
    if target not in PLATFORMS:
        raise ValueError("Profile identity must name a supported operating_system.")
    config_ids, config_sources = resolve_selection_with_sources(
        profile.get("configuration_includes", []),
        profile.get("configuration_groups", []),
        profile.get("configuration_excludes", []),
        config_groups,
        set(configs),
        "direct profile include",
    )
    config_exclusions = set(profile.get("configuration_excludes", []))
    visiting: set[str] = set()
    visited: set[str] = set()
    selected = set(config_ids)

    def visit(config_id: str, reason: str | None = None) -> None:
        if config_id not in configs:
            raise ValueError(f"Unknown required configuration '{config_id}'.")
        if config_id in config_exclusions:
            raise ValueError(f"Required configuration '{config_id}' is explicitly excluded.")
        if reason:
            reasons = config_sources.setdefault(config_id, [])
            if reason not in reasons:
                reasons.append(reason)
        if config_id in visiting:
            raise ValueError(f"Configuration dependency cycle contains '{config_id}'.")
        if config_id in visited:
            return
        spec = configs[config_id].get(target)
        if not isinstance(spec, dict):
            raise ValueError(
                f"Configuration '{config_id}' has no {target} definition "
                f"(selected via {', '.join(config_sources.get(config_id, []))}). "
                "Add it to configuration_excludes to build without it.")
        validate_configuration_spec(target, config_id, spec)
        selected.add(config_id)
        visiting.add(config_id)
        for dependency in spec.get("requires", []):
            visit(dependency, f"configuration {config_id}")
        if spec.get("kind") == "pinned-apps" and (target, "pinned-apps") in CONSUMERS:
            for pins in pinned_app_lists(target, config_id, spec, configs).values():
                for pin in pins:
                    if configs[pin][target]["kind"] == "os-app":
                        visit(pin, f"pinned by {config_id}")
        visiting.remove(config_id)
        visited.add(config_id)

    for config_id in config_ids:
        visit(config_id)
    for config_id in selected:
        spec = configs[config_id][target]
        if spec.get("kind") == "pinned-apps" and (target, "pinned-apps") in CONSUMERS:
            for pins in pinned_app_lists(target, config_id, spec, configs).values():
                for pin in pins:
                    if pin not in selected:
                        raise ValueError(f"Configuration '{config_id}' pins '{pin}', which the profile does not select.")
    validate_test_profile_selection(profile, sorted(selected), configs)
    check_export_paths(profile, sorted(selected), configs)
    return sorted(selected), configs, {key: sorted(value) for key, value in config_sources.items()}


def build_selection_tables(
    config_ids: list[str],
    configurations: dict[str, dict],
    config_sources: dict[str, list[str]],
    platform: str,
) -> Table:
    """Create a reviewable summary of the resolved profile selections."""
    config_table = Table(title=f"Selected configurations for {platform}")
    config_table.add_column("Section")
    config_table.add_column("Configuration ID")
    config_table.add_column("Selected via")
    config_table.add_column("Kind")
    config_table.add_column("Payload source", overflow="fold")
    for config_id in sorted(config_ids, key=lambda item: (
        CONSUMERS.get((platform, configurations[item].get(platform, {}).get("kind")), {}).get("section", "Configurations"),
        item,
    )):
        platform_definition = configurations[config_id].get(platform, {})
        pins = [f"{surface}: {', '.join(map(str, platform_definition[surface]))}"
                for surface in ("taskbar", "start_menu")
                if isinstance(platform_definition.get(surface), list)]
        source = effective_source(platform_definition)
        if platform_definition.get("kind") == "ssh-identity":
            source = (None if platform_definition.get("mode", "existing") == "generate"
                      else {**source, "path": platform_definition.get("source_path", source.get("path"))})
            source_text = "generate new identity" if platform_definition.get("mode", "existing") == "generate" \
                else source_description(source)
        else:
            source_text = source_description(source)
        config_table.add_row(
            CONSUMERS.get((platform, platform_definition.get("kind")), {}).get("section", "Configurations"),
            config_id,
            ", ".join(config_sources.get(config_id, [])),
            str(platform_definition.get("kind", "NO PLATFORM DEFINITION")),
            "; ".join(pins) or source_text or str(platform_definition.get("url")
                                  or platform_definition.get("package", "—")),
        )
    return config_table


def source_description(source: Any) -> str:
    if not source:
        return ""
    sources.validate_source(source)
    if source["type"] == "repo-file":
        return "repo-file: " + source["path"]
    if source["type"] == "external-file":
        return f"external-file: {source['root']}/{source['path']}"
    return source["type"]


def build_readiness_table(plan: dict) -> Table:
    """List selected readiness configurations, including explicit requirements."""
    table = Table(title=f"Readiness checks for {plan['platform']} (probed on the target)")
    table.add_column("Check ID")
    table.add_column("Selected via")
    table.add_column("Check")
    table.add_column("Notes")
    for node in plan["nodes"]:
        if node.get("section") != "Readiness checks":
            continue
        notes = []
        if not node.get("supported"):
            notes.append("UNSUPPORTED")
        if node.get("advisory"):
            notes.append("advisory (warns, never blocks)")
        if node.get("interactive"):
            notes.append("interactive")
        table.add_row(
            node["name"],
            ", ".join(node.get("selected_via", [])),
            str(node.get("kind") or "—"),
            ", ".join(notes) or "—",
        )
    return table


def build_stage_table(plan: dict) -> Table:
    """Stages 1 and 2: everything the operator has to wait for."""
    table = Table(title="While you are present (the rest needs no one on Windows)")
    table.add_column("Stage")
    table.add_column("Steps, in order", overflow="fold")
    for stage, label in ((staging.PREPARE, "1 Prepare"), (staging.SESSION, "2 1Password")):
        table.add_row(label, ", ".join(node["id"] for node in plan["nodes"]
                                       if node["stage"] == stage and not node["export_only"]) or "-")
    return table


def needs_export_source(config_id: str, spec: dict, exporting: list[str]) -> bool:
    if spec.get("kind") == "ssh-identity" and spec.get("mode", "existing") == "generate":
        return False
    # Optional restore files are looked for only in a profile that exports.
    return spec.get("kind") == "managed-file" or exports.is_required(spec) or config_id in exporting


def external_inputs(config_ids, config_defs, platform):
    """Map configurations to build-host roots without touching any of those roots."""
    exporting = exports.active(config_ids, config_defs, platform)
    inputs = {}
    for key in config_ids:
        spec = config_defs[key].get(platform, {})
        if "export" in spec:
            if not needs_export_source(key, spec, exporting):
                continue
            source = exports.location(spec)
        elif spec.get("kind") == "desktop-wallpaper":
            source = wallpaper_source(key, spec)
        elif spec.get("kind") == "ssh-identity" and spec.get("mode") == "generate":
            continue
        else:
            source = effective_source(spec)
        if isinstance(source, dict) and source.get("type") == "external-file":
            sources.validate_source(source)
            inputs[key] = source["root"]
    return inputs


def review_external_inputs(inputs, allow_partial, non_interactive, offline=False):
    while True:
        if inputs and not offline:
            CONSOLE.print("Checking external folders: " + ", ".join(sorted(set(inputs.values()))))
        unavailable = set(inputs.values()) if offline else sources.unavailable_roots(ROOT, inputs.values())
        omitted = {key: root for key, root in inputs.items() if root in unavailable}
        if not omitted:
            return {}
        lines = [f"{root}: " + ", ".join(sorted(k for k, r in omitted.items() if r == root))
                 for root in sorted(unavailable)]
        CONSOLE.print(Panel.fit(
            "\n".join(lines) + "\n\nThese configurations will remain unresolved. "
            "A partial bundle cannot restore them after a reset.",
            title="Offline: skipping all external sources" if offline else "External sources unavailable",
            border_style="yellow"))
        if offline or allow_partial:
            return omitted
        if non_interactive:
            raise ValueError("External sources unavailable. Reconnect or explicitly pass --allow-partial.")
        choice = Prompt.ask("Retry, build partial, or cancel", choices=["retry", "partial", "cancel"],
                            default="cancel")
        if choice == "partial":
            return omitted
        if choice == "cancel":
            return None


def export_payload(config_id: str, spec: dict, config_ids: list[str], config_defs: dict[str, dict],
                   platform: str, before_export: bool = False) -> list[dict]:
    """Exported files that this bundle carries for the install side."""
    if not needs_export_source(config_id, spec, exports.active(config_ids, config_defs, platform)):
        return []
    return exports.saved_files(ROOT, config_id, spec, before_export)


def external_groups(inputs, config_defs, platform, before_export=False):
    """Resolve build-host mappings locally. All share I/O belongs to the workers."""
    groups = {}
    for key, root in inputs.items():
        spec = config_defs[key][platform]
        if root not in groups:
            groups[root] = {"base": str(sources.configured_root(ROOT, root)), "tasks": {}}
        if "export" in spec:
            task = {"export_spec": spec, "before_export": before_export}
        else:
            source = wallpaper_source(key, spec) if spec.get("kind") == "desktop-wallpaper" else effective_source(spec)
            task = {"source": source, "bin_script": spec.get("kind") == "bin-script", "entry": spec.get("entry")}
            if spec.get("exclude"):
                task["exclude"] = spec["exclude"]
        groups[root]["tasks"][key] = task
    return groups


def print_export_review(config_ids: list[str], config_defs: dict[str, dict], platform: str,
                        reviewed: dict) -> None:
    exporting = exports.active(config_ids, config_defs, platform)
    saved = {key for result in reviewed.values() for key, paths in result["paths"].items() if paths}
    unsaved, secrets = [], []
    for config_id in config_ids:
        spec = config_defs[config_id].get(platform, {})
        if "export" not in spec:
            continue
        if config_id in saved:
            if exports.holds_secret(spec):
                secrets.append(config_id)
        elif config_id in exporting or exports.is_required(spec):
            unsaved.append(config_id)
    if unsaved:
        CONSOLE.print(Panel.fit(
            "\n".join(unsaved) + "\n\nThis bundle can export them but cannot restore them after a reset.\n"
            "Run -Export on the machine, then build again.", title="Not exported yet", border_style="yellow"))
    if secrets:
        CONSOLE.print(Panel.fit(
            "\n".join(secrets) + "\n\nDelete the bundle, its archive and any copies once the machine is installed.",
            title="This bundle contains private keys", border_style="red"))


def safe_copy_selected_config(
    config_id: str, definition: dict, platform: str, payload: Path,
    config_ids: list[str] | None = None, config_defs: dict[str, dict] | None = None,
    before_export: bool = False,
) -> list[str]:
    platform_spec = definition.get(platform)
    if not isinstance(platform_spec, dict):
        raise ValueError(f"Configuration '{config_id}' has no definition for {platform}.")
    if platform_spec.get("kind") == "desktop-wallpaper":
        return sources.copy_source(ROOT, wallpaper_source(config_id, platform_spec), payload)
    if "export" in platform_spec:
        saved = export_payload(config_id, platform_spec, config_ids or [config_id],
                               config_defs or {config_id: definition}, platform, before_export)
        return [name for item in saved for name in sources.copy_source(ROOT, item, payload)]
    source_value = effective_source(platform_spec)
    if source_value is None and "source" not in platform_spec:
        return []
    if platform_spec.get("kind") == "ssh-identity" and platform_spec.get("mode") == "generate":
        return []
    return sources.copy_source(ROOT, source_value, payload,
                               bin_script=platform_spec.get("kind") == "bin-script",
                               entry=platform_spec.get("entry"), exclude=platform_spec.get("exclude", ()))


def source_revision() -> tuple[str | None, str]:
    if not (ROOT / ".git").exists():
        return None, "not-a-git-checkout"
    try:
        revision = subprocess.run(
            ["git", "-C", str(ROOT), "rev-parse", "--verify", "HEAD"],
            check=True, capture_output=True, text=True,
        ).stdout.strip()
        changes = subprocess.run(
            ["git", "-C", str(ROOT), "status", "--porcelain", "--untracked-files=all"],
            check=True, capture_output=True, text=True,
        ).stdout
        return revision, "dirty" if changes.strip() else "clean"
    except (OSError, subprocess.CalledProcessError):
        return None, "git-metadata-unavailable"


def commit_distribution(
    staged_payload: Path,
    staged_archive: Path,
    staged_checksum: Path,
    build_dir: Path,
    archive: Path,
    checksum_path: Path,
    stage_parent: Path,
    allow_overwrite: bool,
    version: str,
    current_version: str,
) -> None:
    staged_pairs = (
        (staged_payload, build_dir),
        (staged_archive, archive),
        (staged_checksum, checksum_path),
    )
    backup_dir = stage_parent / "previous"
    backup_dir.mkdir()
    backups: list[tuple[Path, Path]] = []
    installed: list[Path] = []
    version_temp: Path | None = None
    try:
        for _, destination in staged_pairs:
            if destination.exists():
                if not allow_overwrite:
                    raise FileExistsError(f"Refusing to overwrite without approval: {destination}")
                backup = backup_dir / destination.name
                os.replace(destination, backup)
                backups.append((backup, destination))

        for source, destination in staged_pairs:
            os.replace(source, destination)
            installed.append(destination)

        if version != current_version:
            version_temp = ROOT / f".VERSION-{uuid.uuid4().hex}.tmp"
            version_temp.write_text(version, encoding="ascii")
            os.replace(version_temp, VERSION_PATH)
            version_temp = None
    except Exception:
        if version_temp and version_temp.exists():
            version_temp.unlink()
        for destination in reversed(installed):
            if destination.is_dir():
                shutil.rmtree(destination, ignore_errors=True)
            elif destination.exists():
                destination.unlink()
        for backup, destination in reversed(backups):
            os.replace(backup, destination)
        raise


def copy_bundle_sources(
    payload: Path, profile_id: str, profile_path: Path, platform: str, selected_configs: list[str],
    config_defs: dict[str, dict],
    config_sources: dict[str, list[str]] | None = None,
    before_export: bool = False,
    omitted: dict[str, str] | None = None,
    staged_external: dict[str, list[str]] | None = None,
) -> list[str]:
    omitted = omitted or {}
    vendor_extfd.stage(payload)
    for directory in ("catalog", "profiles", "platforms", "schemas", "docs"):
        (payload / directory).mkdir(parents=True, exist_ok=True)
    platform_output = payload / "platforms" / platform
    platform_output.mkdir(parents=True, exist_ok=True)

    profile_data = json.loads(profile_path.read_text(encoding="utf-8"))
    identity = profile_data.get("identity", {})
    if identity.get("operating_system") != platform:
        raise ValueError(f"Profile identity does not match target platform '{platform}'.")
    if platform == "windows":
        shutil.copy2(
            ROOT / "platforms" / "windows" / "configuremachine.ps1",
            payload / "configuremachine.ps1",
        )
        command = f"{WINDOWS_RUN} -Profile {profile_id}"
        first_run, audit_run, apply_run = (
            f"{command} -DryRun", f"{command} -Audit", f"{command} -Apply"
        )
        export_note = (
            "\nBefore resetting this machine, save what a reinstall can't recreate. The audit's\n"
            f"Exports section then says whether it is safe to reset:\n\n```text\n{command} -Export\n```\n")
        bootstrap_run = f"{command} -Bootstrap"
    else:
        export_note = ""
        shutil.copy2(
            ROOT / "platforms" / platform / "configuremachine.sh",
            payload / "configuremachine.sh",
        )
        if platform == "linux":
            target_lines = [
                f"TARGET_PROFILE={shlex.quote(profile_id)}",
                f"TARGET_OS={shlex.quote(platform)}",
                f"TARGET_ARCH={shlex.quote(str(identity.get('architecture', '')))}",
                f"TARGET_HOSTNAME={shlex.quote(str(identity.get('hostname') or ''))}",
            ]
            with (payload / "platform-target.sh").open(
                "w", encoding="utf-8", newline="\n"
            ) as stream:
                stream.write("\n".join(target_lines) + "\n")
        command = f"bash ~/mcfg/configuremachine.sh --profile {profile_id}"
        first_run, audit_run, apply_run = (
            f"{command} --dry-run", f"{command} --audit", f"{command} --apply"
        )
        bootstrap_run = "bash ~/mcfg/configuremachine.sh --bootstrap"
    bundle_readme = f"""# MachineConfigs distribution

Profile: `{profile_id}`
Target: `{platform}`

This archive contains an expanded configuration bundle for the selected profile.
Review the profile, `BUILD-MANIFEST.json` and `execution-plan.json` before running it.
See `docs/specs/extfd.md` for the one-time laptop migration before first apply,
the approved Linux release, and standalone updates. `docs/features/external-files.md`
lists cache locations and commands.

The bundle directory is intended to be installed as `~/mcfg` on Unix-like
systems and as `mcfg` in the user profile on Windows; run the commands below
from the home directory. Prerequisite and
machine identity checks always run first. Bootstrap-only:

```text
{bootstrap_run}
```

Applications, configurations and readiness checks form one dependency-ordered
pool. Review the plan without probing or changing anything:

```text
{first_run}
```

Report where this machine stands against the bundle (read-only; runs live
readiness probes but never reads secrets):

```text
{audit_run}
```

Converge as much of the pool as possible. Each node runs only when its
prerequisites are satisfied; everything else is reported, never upgraded or removed:

```text
{apply_run}
```
{export_note}"""
    if omitted:
        bundle_readme = ("**Partial build. Rebuild with external sources available before reinstalling.**\n\n"
                         "Missing payloads: " + ", ".join(sorted(omitted)) + "\n\n" + bundle_readme)
    (payload / "README.md").write_text(bundle_readme, encoding="utf-8")
    shutil.copy2(profile_path, payload / "profiles" / f"{profile_id}.json")
    shutil.copy2(ROOT / "schemas" / "profile.schema.json", payload / "schemas")
    shutil.copy2(ROOT / "docs" / "architecture.md", payload / "docs")
    for guide in ("specs/extfd.md", "features/external-files.md", "specs/export.md"):
        target = payload / "docs" / guide
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / "docs" / guide, target)
    platform_guide = ROOT / "docs" / f"{platform}-bootstrap.md"
    if platform_guide.is_file():
        shutil.copy2(platform_guide, payload / "docs")

    ignore_caches = shutil.ignore_patterns("__pycache__", "*.pyc")
    shutil.copytree(ROOT / "catalog", payload / "catalog", dirs_exist_ok=True)
    shutil.copytree(
        ROOT / "platforms" / platform, platform_output, dirs_exist_ok=True,
        ignore=shutil.ignore_patterns(
            "bootstrap.sh", "configuremachine.sh", "configuremachine.ps1", "__pycache__", "*.pyc",
            # Never stage a leftover copy of the retired Windows Script Host launcher.
            "Start-WireGuardEndpointNotifier.js",
        ),
    )
    shutil.copytree(
        ROOT / "platforms" / "shared",
        payload / "platforms" / "shared",
        dirs_exist_ok=True,
        ignore=ignore_caches,
    )

    copied_config_files: list[str] = []
    for config_id in selected_configs:
        if config_id in omitted:
            continue
        if config_id == "extfd.command":
            copied_config_files.extend((vendor_extfd.RUNTIME / name).as_posix() for name in vendor_extfd.FILES)
            continue
        if staged_external is not None and config_id in staged_external:
            copied_config_files.extend(staged_external[config_id])
            continue
        if isinstance(config_defs[config_id].get(platform), dict):
            copied_config_files.extend(
                safe_copy_selected_config(config_id, config_defs[config_id], platform, payload,
                                          selected_configs, config_defs, before_export)
            )
    plan = build_execution_plan(
        profile_id,
        platform,
        selected_configs,
        config_defs,
        config_sources,
        identity.get("hostname"),
    )
    for node in plan["nodes"]:
        if node["id"] in omitted:
            root = omitted[node["id"]]
            # Keep the ID and edges so dependency checks and --only still work.
            node.update(supported=False, unavailable_root=root,
                        detail=f"Partial build: source root '{root}' omitted; rebuild online with sources available.")
        if any(member["id"] in omitted for member in node.get("members", [])):
            node.update(supported=False, detail="Partial build: missing profile snippet; keeping existing loader.")
        for member in node.get("path_members", []):
            generated = payload / member["source"]
            generated.parent.mkdir(parents=True, exist_ok=True)
            generated.write_text(member["content"], encoding="utf-8", newline="\n")
    plan["extfd_version"] = vendor_extfd.VERSION
    plan["complete_selection"] = not (omitted or profile_data.get("partial_profile")
                                      or profile_data.get("test_profile_for"))
    write_execution_plan(payload, plan)
    return copied_config_files


def enumerate_usb_volumes() -> list[dict[str, str]]:
    if os.name == "nt":
        script = r"""
$items = @(
  foreach ($disk in (Get-Disk | Where-Object { $_.BusType -eq 'USB' })) {
    foreach ($partition in (Get-Partition -DiskNumber $disk.Number -ErrorAction SilentlyContinue)) {
      $volume = $partition | Get-Volume -ErrorAction SilentlyContinue
      if ($volume -and $volume.DriveLetter) {
        [pscustomobject]@{
          root = "$($volume.DriveLetter):\"
          label = [string]$volume.FileSystemLabel
          disk = [string]$disk.Number
          size = [string]$volume.Size
        }
      }
    }
  }
)
ConvertTo-Json -InputObject $items -Compress
"""
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-Command", script],
            capture_output=True, text=True,
        )
        if result.returncode != 0:
            raise RuntimeError(result.stderr.strip() or "Could not enumerate USB volumes.")
        parsed = json.loads(result.stdout or "[]")
        return parsed if isinstance(parsed, list) else ([parsed] if parsed else [])

    candidates: list[Path] = []
    if sys.platform == "darwin":
        candidates = [path for path in Path("/Volumes").iterdir() if path.is_dir()]
    elif sys.platform.startswith("linux"):
        for base in (Path("/media") / os.environ.get("USER", ""), Path("/run/media") / os.environ.get("USER", "")):
            if base.is_dir():
                candidates.extend(path for path in base.iterdir() if path.is_dir())
    return [{"root": str(path), "label": path.name, "disk": "mounted", "size": ""} for path in candidates]


# How to start the Windows configurator from the home directory. RemoteSigned
# applies to this one process: a fresh Windows blocks all scripts, and the
# machine's own execution policy is never changed.
WINDOWS_RUN = r"powershell -NoProfile -ExecutionPolicy RemoteSigned -File mcfg\configuremachine.ps1"
ARCHITECTURE_ALIASES = {
    "arm64": "arm64", "aarch64": "arm64",
    "x64": "x64", "amd64": "x64", "x86_64": "x64",
    "x86": "x86", "i386": "x86", "i686": "x86",
}


def render_windows_installer(archive_name: str, expected_hash: str, expected_arch: str,
                             profile_id: str, remove_upload: bool = False) -> str:
    """PowerShell that verifies and installs an archive lying next to it.

    Used for USB and LOCAL and, with remove_upload, as the uploaded half of SCP
    delivery. The caller validates every value.
    """
    cleanup = """    Remove-Item -LiteralPath $archive, $PSCommandPath -Force -ErrorAction SilentlyContinue
""" if remove_upload else ""
    return f"""[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
$archive = Join-Path $PSScriptRoot '{archive_name}'
$homePath = $env:USERPROFILE
$destination = Join-Path $homePath 'mcfg'
$stage = Join-Path $homePath ('.mcfg-stage-' + [guid]::NewGuid().ToString('N'))
$backup = Join-Path $homePath ('mcfg.previous-' + [guid]::NewGuid().ToString('N'))
$oldMoved = $false
try {{
    $expectedHash = '{expected_hash}'
    $actualHash = (Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($actualHash -ne $expectedHash) {{ throw 'Archive checksum mismatch.' }}
    if ($env:OS -ne 'Windows_NT') {{ throw 'This installer requires Windows; no changes were made.' }}
    $reportedArch = if ($env:PROCESSOR_ARCHITEW6432) {{ $env:PROCESSOR_ARCHITEW6432 }} else {{ $env:PROCESSOR_ARCHITECTURE }}
    $actualArch = switch ($reportedArch.ToUpperInvariant()) {{
        'AMD64' {{ 'x64' }}
        'ARM64' {{ 'arm64' }}
        'X86' {{ 'x86' }}
        default {{ $reportedArch.ToLowerInvariant() }}
    }}
    if ($actualArch -ne '{expected_arch}') {{ throw "This bundle requires {expected_arch}; detected $actualArch. No changes were made." }}
    New-Item -ItemType Directory -Path $stage | Out-Null
    # Windows' own tar: with Git on PATH, `tar` may be GNU tar, which reads C: as a host.
    & "$env:SystemRoot\\System32\\tar.exe" -xzf $archive -C $stage
    if ($LASTEXITCODE -ne 0) {{ throw 'Could not extract the distribution.' }}
    if (-not (Test-Path -LiteralPath (Join-Path $stage 'BUILD-MANIFEST.json') -PathType Leaf) -or
        -not (Test-Path -LiteralPath (Join-Path $stage 'configuremachine.ps1') -PathType Leaf)) {{
        throw 'Archive is missing the Windows runner or build manifest.'
    }}
    if (Test-Path -LiteralPath $destination) {{
        $item = Get-Item -LiteralPath $destination -Force
        if (-not $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {{
            throw 'Refusing to replace a non-directory or reparse-point ~/mcfg.'
        }}
        Move-Item -LiteralPath $destination -Destination $backup
        $oldMoved = $true
    }}
    Move-Item -LiteralPath $stage -Destination $destination
}} catch {{
    if ($oldMoved -and -not (Test-Path -LiteralPath $destination)) {{
        Move-Item -LiteralPath $backup -Destination $destination
    }}
    throw
}} finally {{
{cleanup}    if (Test-Path -LiteralPath $stage) {{ Remove-Item -LiteralPath $stage -Recurse -Force }}
}}
Write-Output "Installed and checksum-verified to $destination. Configuration was not run."
if ($oldMoved) {{ Write-Output "Previous directory retained at $backup." }}
Write-Output 'Review the bundle, then run from your home directory: {WINDOWS_RUN} -Profile {profile_id} -DryRun'
"""


def render_usb_installer(
    archive_name: str, expected_hash: str, platform: str, profile_id: str,
    architecture: str,
) -> tuple[str, str]:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", profile_id):
        raise ValueError("Profile ID contains unsupported characters.")
    if not re.fullmatch(r"[A-Za-z0-9._-]+\.tar\.gz", archive_name):
        raise ValueError("Archive filename contains unsupported characters.")
    if not re.fullmatch(r"[0-9a-f]{64}", expected_hash):
        raise ValueError("Invalid expected SHA-256.")

    version_match = re.search(r"-v(\d+)\.(\d+)\.(\d+)\.tar\.gz$", archive_name)
    if not version_match:
        raise ValueError("Archive filename does not contain a semantic version.")
    major, minor, patch = version_match.groups()
    version_label = f"{minor}-{patch}" if major == "0" else f"{major}-{minor}-{patch}"
    expected_arch = ARCHITECTURE_ALIASES.get(architecture.lower())
    if expected_arch is None:
        raise ValueError(f"Unsupported target architecture for USB installation: {architecture}")
    if platform == "windows":
        script = render_windows_installer(archive_name, expected_hash, expected_arch, profile_id)
        return f"install{version_label}.ps1", script

    if platform not in {"macos", "linux"}:
        raise ValueError(f"USB installation is not supported for {platform}.")
    expected_runner = "configuremachine.sh"
    if platform == "macos":
        macos_target_validation = f"""if [ "$(uname -s)" != Darwin ]; then
  echo "This installer requires macOS; no changes were made." >&2
  exit 8
fi
ACTUAL_ARCH="$(uname -m)"
case "$ACTUAL_ARCH" in
  arm64|aarch64) ACTUAL_ARCH=arm64 ;;
  x86_64|amd64) ACTUAL_ARCH=x64 ;;
  i386|i686) ACTUAL_ARCH=x86 ;;
esac
[ "$ACTUAL_ARCH" = "{expected_arch}" ] || {{
  echo "This bundle requires {expected_arch}; detected $ACTUAL_ARCH. No changes were made." >&2
  exit 8
}}
"""
    else:
        macos_target_validation = f"""if [ "$(uname -s)" != Linux ]; then
  echo "This installer requires Linux; no changes were made." >&2
  exit 8
fi
ACTUAL_ARCH="$(uname -m)"
case "$ACTUAL_ARCH" in
  arm64|aarch64) ACTUAL_ARCH=arm64 ;;
  x86_64|amd64|x64) ACTUAL_ARCH=x64 ;;
  i386|i686|x86) ACTUAL_ARCH=x86 ;;
esac
[ "$ACTUAL_ARCH" = "{expected_arch}" ] || {{
  echo "This bundle requires {expected_arch}; detected $ACTUAL_ARCH. No changes were made." >&2
  exit 8
}}
"""
    script = f"""#!/bin/bash
set -euo pipefail

USB_DIR="$(cd "$(dirname "$0")" && pwd)"
ARCHIVE="$USB_DIR/{archive_name}"
EXPECTED_HASH="{expected_hash}"
if command -v shasum >/dev/null 2>&1; then
  ACTUAL_HASH="$(shasum -a 256 "$ARCHIVE" | awk '{{print $1}}')"
elif command -v sha256sum >/dev/null 2>&1; then
  ACTUAL_HASH="$(sha256sum "$ARCHIVE" | awk '{{print $1}}')"
else
  echo "No SHA-256 utility found; refusing installation." >&2
  exit 2
fi
[ "$ACTUAL_HASH" = "$EXPECTED_HASH" ] || {{
  echo "Archive checksum mismatch; refusing installation." >&2
  exit 3
}}

{macos_target_validation}
DESTINATION="$HOME/mcfg"
STAGE="$(mktemp -d "$HOME/.mcfg-stage.XXXXXX")"
BACKUP=""
INSTALLED=0
cleanup() {{
  if [ -n "$STAGE" ] && [ -d "$STAGE" ]; then rm -rf "$STAGE"; fi
  if [ "$INSTALLED" -eq 0 ] && [ -n "$BACKUP" ] && [ -d "$BACKUP" ] && [ ! -e "$DESTINATION" ]; then
    mv "$BACKUP" "$DESTINATION"
  fi
}}
trap cleanup EXIT HUP INT TERM

if tar -tzf "$ARCHIVE" | awk '
  /^\\// || /(^|\\/)\\.\\.($|\\/)/ {{ bad=1 }}
  END {{ exit bad }}
'; then
  :
else
  echo "Archive contains an unsafe path; refusing extraction." >&2
  exit 4
fi
tar -xzf "$ARCHIVE" -C "$STAGE"
[ -f "$STAGE/BUILD-MANIFEST.json" ] && [ -f "$STAGE/{expected_runner}" ] || {{
  echo "Archive is missing its target runner or build manifest." >&2
  exit 5
}}
chmod 755 "$STAGE/{expected_runner}"

if [ -e "$DESTINATION" ] || [ -L "$DESTINATION" ]; then
  [ -d "$DESTINATION" ] && [ ! -L "$DESTINATION" ] || {{
    echo "Refusing to replace a non-directory or symlink at $DESTINATION." >&2
    exit 6
  }}
  BACKUP="$HOME/mcfg.previous-$(date +%Y%m%d%H%M%S)-$$"
  [ ! -e "$BACKUP" ] || {{ echo "Backup path already exists: $BACKUP" >&2; exit 6; }}
  mv "$DESTINATION" "$BACKUP"
fi
if mv "$STAGE" "$DESTINATION"; then
  STAGE=""
  INSTALLED=1
else
  echo "Could not install the bundle; attempting to restore the previous directory." >&2
  exit 7
fi
echo "Installed and checksum-verified to $DESTINATION. Configuration was not run."
if [ -n "$BACKUP" ]; then echo "Previous directory retained at $BACKUP."; fi
echo "Review the bundle, then run: bash ~/mcfg/configuremachine.sh --profile {profile_id} --dry-run"
"""
    return f"install{version_label}.sh", script


def deliver_usb(
    archive: Path, expected_hash: str, selected_root: str | None,
    platform: str, profile_id: str, architecture: str,
) -> str:
    if selected_root:
        destination_root = Path(selected_root).expanduser().resolve()
        if not destination_root.is_dir():
            raise ValueError(f"USB destination is not a mounted directory: {selected_root}")
    else:
        volumes = enumerate_usb_volumes()
        if not volumes:
            raise ValueError("No mounted USB volumes found. Mount one and retry, or use SCP.")
        table = Table(title="Mounted USB volumes")
        table.add_column("#", justify="right")
        table.add_column("Volume")
        table.add_column("Path")
        for index, volume in enumerate(volumes, start=1):
            table.add_row(str(index), volume.get("label") or "(no label)", volume["root"])
        CONSOLE.print(table)
        choice = Prompt.ask(
            "Select a USB volume",
            choices=[str(index) for index in range(1, len(volumes) + 1)],
        )
        destination_root = Path(volumes[int(choice) - 1]["root"])
    installer_name, installer_contents = render_usb_installer(
        archive.name,
        expected_hash,
        platform,
        profile_id,
        architecture,
    )
    checksum_name = f"{archive.name}.sha256"
    destinations = [destination_root / archive.name, destination_root / checksum_name,
                    destination_root / installer_name]
    existing = [str(path) for path in destinations if path.exists()]
    if existing:
        raise FileExistsError(
            "Refusing to overwrite existing USB artifact(s): " + ", ".join(existing)
        )
    copied: list[Path] = []
    try:
        shutil.copy2(archive, destinations[0])
        copied.append(destinations[0])
        copied.append(destinations[1])
        destinations[1].write_text(
            f"{expected_hash}  {archive.name}\n", encoding="ascii"
        )
        copied.append(destinations[2])
        destinations[2].write_text(installer_contents, encoding="utf-8", newline="\n")
        if platform != "windows":
            destinations[2].chmod(0o755)
    except Exception:
        for path in reversed(copied):
            path.unlink(missing_ok=True)
        raise
    CONSOLE.print(f"[green]Copied archive:[/] {destinations[0]}")
    CONSOLE.print(f"[green]Copied checksum:[/] {destinations[1]}")
    CONSOLE.print(f"[green]USB installer:[/] {destinations[2]}")
    CONSOLE.print(f"Run the installer from the target machine; it verifies SHA-256 and does not run configuration.")
    return str(destination_root)


def remote_run_commands(target: str, profile_id: str, platform: str = "macos") -> list[str]:
    """Commands that ssh into the target and run the delivered configurator.

    `-t` gives the remote run a terminal, so sudo, `op signin` and the
    WireGuard walkthrough can still prompt. Both values are validated, so the
    printed commands can be pasted as-is into PowerShell or a POSIX shell.
    """
    if not re.fullmatch(r"[A-Za-z0-9._@:-]+", target):
        raise ValueError("SSH target contains unsupported characters.")
    if not re.fullmatch(r"[A-Za-z0-9._-]+", profile_id):
        raise ValueError("Profile ID contains unsupported characters.")
    if platform == "windows":
        # An SSH session starts in the home directory, in cmd or PowerShell.
        return [f"ssh -t {target} '{WINDOWS_RUN} -Profile {profile_id} -{mode}'" for mode in ("Apply", "Audit")]
    return [
        f"ssh -t {target} 'bash ~/mcfg/configuremachine.sh --profile {profile_id} --{mode}'"
        for mode in ("apply", "audit")
    ]


def validate_local_target(identity: dict, output_root: Path) -> Path:
    """Reject a mismatched profile before publishing build outputs."""
    system = host_platform.system()
    local_os = {"Windows": "windows", "Darwin": "macos", "Linux": "linux"}.get(system)
    machine = host_platform.machine()
    arch = ARCHITECTURE_ALIASES.get(machine.lower())
    hostname = socket.gethostname()
    if not local_os or local_os != identity.get("operating_system"):
        raise ValueError(f"LOCAL requires a profile matching the current OS ({system}).")
    if not arch or arch != ARCHITECTURE_ALIASES.get(identity["architecture"].lower()):
        raise ValueError(f"LOCAL requires a profile matching the current architecture ({machine}).")
    if not hostname or hostname.casefold() != (identity.get("hostname") or "").casefold():
        raise ValueError(f"LOCAL requires a profile matching the current hostname ({hostname}).")
    destination = Path.home() / "mcfg"
    if output_root.resolve().is_relative_to(destination.resolve()) or ROOT.is_relative_to(destination.resolve()):
        raise ValueError("LOCAL requires the repository and build output to be outside ~/mcfg.")
    return destination


def deliver_local(archive: Path, expected_hash: str, profile_id: str, identity: dict) -> None:
    """Run the same verified, staged installer used on removable media."""
    destination = validate_local_target(identity, archive.parent)
    platform = identity["operating_system"]
    name, script = render_usb_installer(archive.name, expected_hash, platform, profile_id,
                                        identity["architecture"])
    with tempfile.TemporaryDirectory(prefix=".mcfg-local-", dir=destination.parent) as folder:
        installer = Path(folder) / name
        installer.write_text(script, encoding="ascii", newline="\n")
        shutil.copyfile(archive, installer.parent / archive.name)
        command = (["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "RemoteSigned", "-File"]
                   if platform == "windows" else ["bash"])
        home_key = "USERPROFILE" if platform == "windows" else "HOME"
        subprocess.run([*command, str(installer)], cwd=destination.parent, check=True,
                       env={**os.environ, home_key: str(destination.parent)})


def deliver_scp(archive: Path, expected_hash: str, target: str | None,
                profile_id: str = "mack", platform: str = "macos", architecture: str = "arm64",
                non_interactive: bool = False) -> str:
    target = target or Prompt.ask("SSH host (configured alias or user@host)")
    if not re.fullmatch(r"[A-Za-z0-9._@:-]+", target):
        raise ValueError("SSH target contains unsupported characters.")
    run_commands = remote_run_commands(target, profile_id, platform)
    if not re.fullmatch(r"[0-9a-f]{64}", expected_hash):
        raise ValueError("Invalid expected SHA-256.")
    if not re.fullmatch(r"[A-Za-z0-9._-]+\.tar\.gz", archive.name):
        raise ValueError("Archive filename contains unsupported characters.")

    # BatchMode forbids every prompt: password, key passphrase and new host key.
    # A fresh target has no authorized key yet, so only automation sets it.
    ssh_options = [
        "-o", f"BatchMode={'yes' if non_interactive else 'no'}", "-o", "ConnectTimeout=10",
        "-o", "ServerAliveInterval=10", "-o", "ServerAliveCountMax=3",
    ]
    token = uuid.uuid4().hex
    if not non_interactive:
        CONSOLE.print("Without an SSH key on the target, ssh asks for your password twice: to upload, then to install.")
    if platform == "windows":
        _scp_install_windows(archive, expected_hash, target, profile_id, architecture, ssh_options, token)
        _print_scp_result(target, run_commands, "A previous directory, if any, was retained (named above).")
        return target
    upload_name = f".mcfg-upload-{token}.tar.gz"
    backup_name = f"mcfg.previous-{token}"
    remote_archive = f"{target}:~/{upload_name}"
    subprocess.run(["scp", *ssh_options, str(archive), remote_archive], check=True)
    remote_command = (
        "set -eu; "
        f'archive="$HOME/{upload_name}"; '
        f'backup="$HOME/{backup_name}"; '
        'stage="$(mktemp -d "$HOME/.mcfg-stage.XXXXXX")"; '
        'cleanup() { rm -f "$archive"; if [ -n "${stage:-}" ] && [ -d "$stage" ]; then rm -rf "$stage"; fi; }; '
        "trap cleanup EXIT HUP INT TERM; "
        'if command -v shasum >/dev/null 2>&1; then actual=$(shasum -a 256 "$archive" | awk \'{print $1}\'); '
        'elif command -v sha256sum >/dev/null 2>&1; then actual=$(sha256sum "$archive" | awk \'{print $1}\'); '
        'else echo "No SHA-256 utility found." >&2; exit 2; fi; '
        f'test "$actual" = "{expected_hash}" || {{ echo "Archive checksum mismatch." >&2; exit 3; }}; '
        'tar -xzf "$archive" -C "$stage"; '
        'test -f "$stage/configuremachine.sh" && test -f "$stage/BUILD-MANIFEST.json" || '
        '{ echo "Archive is missing the target entrypoint or build manifest." >&2; exit 4; }; '
        'chmod 755 "$stage/configuremachine.sh"; '
        'if [ -e "$HOME/mcfg" ] || [ -L "$HOME/mcfg" ]; then '
        '[ -d "$HOME/mcfg" ] && [ ! -L "$HOME/mcfg" ] || '
        '{ echo "$HOME/mcfg exists but is not a regular directory; refusing replacement." >&2; exit 5; }; '
        f'test ! -e "$backup" && mv "$HOME/mcfg" "$backup"; '
        'fi; '
        'if mv "$stage" "$HOME/mcfg"; then stage=""; '
        'else '
        f'if [ -d "$backup" ] && [ ! -e "$HOME/mcfg" ]; then mv "$backup" "$HOME/mcfg"; fi; '
        'exit 6; fi'
    )
    subprocess.run(["ssh", *ssh_options, target, remote_command], check=True)
    _print_scp_result(target, run_commands,
                      f"The previous directory, if any, was retained as ~/{backup_name}.")
    return target


def _scp_install_windows(archive: Path, expected_hash: str, target: str, profile_id: str,
                         architecture: str, ssh_options: list[str], token: str) -> None:
    """Upload the archive and its installer, then run the installer.

    The remote shell may be cmd or PowerShell, so the remote command is one
    plain `powershell -File`. The installer deletes both uploads when it ends.
    Uploads use a home-relative name: Windows OpenSSH may not expand `~`.
    """
    expected_arch = ARCHITECTURE_ALIASES.get(architecture.lower())
    if expected_arch is None:
        raise ValueError(f"Unsupported target architecture for SCP delivery: {architecture}")
    archive_name, installer_name = f".mcfg-upload-{token}.tar.gz", f".mcfg-install-{token}.ps1"
    with tempfile.TemporaryDirectory(prefix="mcfg-scp-") as folder:
        installer = Path(folder) / installer_name
        installer.write_text(
            render_windows_installer(archive_name, expected_hash, expected_arch, profile_id, remove_upload=True),
            encoding="ascii", newline="\n")
        # Both files in one connection, so a password is asked for only once.
        upload = Path(folder) / archive_name
        shutil.copyfile(archive, upload)
        subprocess.run(["scp", *ssh_options, str(upload), str(installer), f"{target}:."], check=True)
    subprocess.run(
        ["ssh", *ssh_options, target,
         f"powershell -NoProfile -NonInteractive -ExecutionPolicy RemoteSigned -File {installer_name}"],
        check=True)


def _print_scp_result(target: str, run_commands: list[str], kept: str) -> None:
    CONSOLE.print(f"[green]Installed and checksum-verified:[/] {target}:~/mcfg")
    CONSOLE.print(kept)
    CONSOLE.print("Configuration was not run. To run it on the target from here:")
    CONSOLE.print(f"  {run_commands[0]}", soft_wrap=True, markup=False, highlight=False)
    CONSOLE.print("Read-only report only:")
    CONSOLE.print(f"  {run_commands[1]}", soft_wrap=True, markup=False, highlight=False)


def repeat_build_command(
    profile_id: str,
    version: str,
    delivery: str,
    output_root: Path,
    *,
    usb_drive: str | None = None,
    ssh_target: str | None = None,
    overwrite: bool = False,
    non_interactive: bool = False,
    bump: str | None = None,
    before_export: bool = False,
    allow_partial: bool = False,
    offline: bool = False,
) -> str:
    """Rebuild command. A bump choice repeats as -Bump, not as the version it produced."""
    values = [
        ("-Profile", profile_id),
        ("-Bump", bump) if bump else ("-Version", version),
        ("-Delivery", delivery),
        ("-OutputRoot", str(output_root)),
    ]
    if delivery == "usb" and usb_drive:
        values.append(("-UsbDrive", usb_drive))
    if delivery == "scp" and ssh_target:
        values.append(("-SshTarget", ssh_target))
    quote = lambda value: "'" + value.replace("'", "''") + "'"
    command = ".\\Build-Distribution.ps1 " + " ".join(
        f"{flag} {quote(value)}" for flag, value in values
    )
    if overwrite:
        command += " -Overwrite"
    if non_interactive:
        command += " -NonInteractive"
    if before_export:
        command += " -BeforeExport"
    if offline:
        command += " -Offline"
    elif allow_partial:
        command += " -AllowPartial"
    return command


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build a profile-specific MachineConfigs distribution and optionally deliver it."
    )
    parser.add_argument("--profile", help="Machine profile ID; prompts if omitted.")
    version_group = parser.add_mutually_exclusive_group()
    version_group.add_argument("--version", help="Explicit target version, e.g. 1.2.3.")
    version_group.add_argument("--bump", choices=("major", "minor", "patch"), help="Bump a VERSION component.")
    parser.add_argument("--delivery", type=str.lower, choices=("finish", "usb", "scp", "local"),
                        help="Post-build delivery; local installs to ~/mcfg without running configuration.")
    parser.add_argument("--usb-drive", help="Mounted USB destination path; prompts for a volume if omitted.")
    parser.add_argument("--ssh-target", help="SSH alias or user@host for SCP delivery.")
    parser.add_argument("--output-root", type=Path, help="Distribution output directory (default: ./dist).")
    parser.add_argument("--overwrite", action="store_true", help="Authorize replacing an existing build with the same version.")
    parser.add_argument("--allow-partial", action="store_true",
                        help="Allow unavailable external roots; affected configurations remain unresolved.")
    parser.add_argument("--offline", action="store_true",
                        help="Skip all external payloads without probing their source folders.")
    parser.add_argument("--before-export", action="store_true",
                        help="Build the bundle that will export this machine: saved keys may be absent.")
    parser.add_argument("--non-interactive", action="store_true", help="Require all build and delivery choices from CLI.")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        profiles = load_profiles()
        profile_id = args.profile
        if profile_id is None:
            if args.non_interactive:
                raise ValueError("--profile is required with --non-interactive.")
            profile_id = choose_profile(profiles)
        if profile_id not in profiles:
            raise ValueError(f"Unknown profile '{profile_id}'. Available profiles: {', '.join(profiles)}")

        profile_path = profiles[profile_id]
        profile = json.loads(profile_path.read_text(encoding="utf-8"))
        if profile.get("id") != profile_id:
            raise ValueError(f"Profile ID in {profile_path.name} does not match its filename.")
        identity = profile.get("identity", {})
        platform = identity.get("operating_system")
        architecture = identity.get("architecture")
        if platform not in ("macos", "windows", "linux") or not architecture:
            raise ValueError("Profile must specify a supported operating_system and architecture.")
        platform_source = ROOT / "platforms" / platform
        entrypoint_name = "configuremachine.ps1" if platform == "windows" else "configuremachine.sh"
        if not (platform_source / entrypoint_name).is_file():
            raise ValueError(f"Platform runner is not available yet: {platform}")

        config_ids, config_defs, config_sources = (
            resolve_machine_selections_with_sources(profile)
        )
        current_version = VERSION_PATH.read_text(encoding="ascii").strip()
        validate_version(current_version)
        bump_part: str | None = None
        if args.version:
            version = args.version
            requested_parts = validate_version(version)
            if requested_parts < validate_version(current_version):
                raise ValueError("Target version cannot be older than the current VERSION.")
        elif args.bump:
            version = bump_version(current_version, args.bump)
            bump_part = args.bump
        elif args.non_interactive:
            raise ValueError("Specify --version or --bump with --non-interactive.")
        else:
            version, bump_part = choose_version(current_version)

        bundle_name = f"{profile_id}-{platform}-{architecture}-v{version}"
        output_root = (args.output_root or ROOT / "dist").expanduser().resolve()
        build_dir = output_root / bundle_name
        archive = output_root / f"{bundle_name}.tar.gz"
        checksum_path = Path(f"{archive}.sha256")
        existing_outputs = [path for path in (build_dir, archive, checksum_path) if path.exists()]
        allow_overwrite = args.overwrite
        if existing_outputs and not allow_overwrite:
            CONSOLE.print("[yellow]A build already exists for this profile and version:[/]")
            for path in existing_outputs:
                CONSOLE.print(f"  {path}")
            if args.non_interactive:
                raise FileExistsError("Use --overwrite to authorize replacing these build artifacts.")
            allow_overwrite = Confirm.ask(
                "Overwrite the existing build? The previous build will be restored if this build fails.",
                default=False,
            )
            if not allow_overwrite:
                CONSOLE.print("Build cancelled; existing artifacts were left unchanged.")
                return 0

        delivery = args.delivery
        if delivery is None:
            if args.non_interactive:
                raise ValueError("Specify --delivery finish|usb|scp|local with --non-interactive.")
            delivery = Prompt.ask(
                "Delivery (Enter=finish, u=USB, s=SCP, l=LOCAL)",
                choices=("finish", "u", "s", "l"),
                default="finish",
            )
            delivery = {"u": "usb", "s": "scp", "l": "local"}.get(delivery, delivery)
        if delivery == "local":
            destination = validate_local_target(identity, output_root)
            CONSOLE.print(f"LOCAL installs to {destination}; a previous directory will be retained as a backup.",
                          markup=False)
        if args.non_interactive and delivery == "usb" and not args.usb_drive:
            raise ValueError("--usb-drive is required for non-interactive USB delivery.")
        if args.non_interactive and delivery == "scp" and not args.ssh_target:
            raise ValueError("--ssh-target is required for non-interactive SCP delivery.")

        CONSOLE.print(Panel.fit(
            f"Profile: [bold]{profile_id}[/]\nTarget: [bold]{platform}/{architecture}[/]\n"
            f"Version: [bold]{version}[/]\n"
            f"Configurations: {len(config_ids)}\n"
            f"Delivery: {delivery}" + ("\nOffline: skip all external payloads" if args.offline else ""),
            title="Build plan",
        ))
        configuration_table = build_selection_tables(
            config_ids,
            config_defs,
            config_sources,
            platform,
        )
        CONSOLE.print(configuration_table)
        review_plan = build_execution_plan(
            profile_id, platform, config_ids, config_defs, config_sources, identity.get("hostname"))
        CONSOLE.print(build_readiness_table(review_plan))
        CONSOLE.print(build_stage_table(review_plan))
        inputs = external_inputs(config_ids, config_defs, platform)
        omitted = review_external_inputs(inputs, args.allow_partial, args.non_interactive, offline=args.offline)
        if omitted is None:
            CONSOLE.print("Build cancelled. No outputs changed.")
            return 1
        available = [key for key in config_ids if key not in omitted]
        groups = external_groups({k: v for k, v in inputs.items() if k not in omitted},
                                 config_defs, platform, args.before_export)
        reviewed = external.run(groups, CONSOLE.print)
        print_export_review(available, config_defs, platform, reviewed)
        external_review = external.provenance(reviewed)
        if external_review:
            table = Table(title="External payload review")
            table.add_column("Root / bundle file")
            table.add_column("SHA-256")
            for root in external_review:
                for entry in root["files"]:
                    table.add_row(entry["path"], entry["sha256"])
            CONSOLE.print(table)
        if not args.non_interactive and not CONSOLE.input("Continue with this build? (Y/n) ").strip().lower() in ("", "y", "yes"):
            CONSOLE.print("Build cancelled.")
            return 1

        output_root.mkdir(parents=True, exist_ok=True)
        stage_parent = Path(tempfile.mkdtemp(prefix=f".{bundle_name}.stage-", dir=output_root))
        payload = stage_parent / "payload"
        payload.mkdir()
        try:
            staged = external.run(groups, CONSOLE.print, payload=payload, approved=reviewed)
            copied_config_files = copy_bundle_sources(
                payload, profile_id, profile_path, platform, config_ids, config_defs,
                config_sources,
                args.before_export,
                omitted,
                {key: paths for result in staged.values() for key, paths in result["paths"].items()},
            )
            hashed_files = []
            for path in sorted(item for item in payload.rglob("*") if item.is_file()):
                hashed_files.append({
                    "path": path.relative_to(payload).as_posix(),
                    "sha256": file_hash(path),
                })
            external.verify_staged(external_review, hashed_files)
            revision, tree_state = source_revision()
            manifest = {
                "schema_version": 1,
                "profile": profile_id,
                "version": version,
                "extfd_version": vendor_extfd.VERSION,
                "platform": platform,
                "architecture": architecture,
                "configurations": config_ids,
                "configuration_files": sorted(copied_config_files),
                "source_revision": revision,
                "source_tree_state": tree_state,
                "build_machine": socket.gethostname(),
                "external_sources": external_review,
                "partial": bool(omitted),
                "offline": args.offline,
                "omitted_payloads": omitted,
                "before_export": args.before_export,
                "built_at_utc": datetime.now(timezone.utc).isoformat(),
                "files": hashed_files,
            }
            (payload / "BUILD-MANIFEST.json").write_text(
                json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
            )

            staged_archive = stage_parent / archive.name
            staged_checksum = stage_parent / checksum_path.name
            with tarfile.open(staged_archive, "w:gz") as tar:
                tar.add(payload, arcname=".")
            archive_hash = file_hash(staged_archive)
            staged_checksum.write_text(
                f"{archive_hash}  {archive.name}\n", encoding="ascii"
            )
            commit_distribution(
                payload,
                staged_archive,
                staged_checksum,
                build_dir,
                archive,
                checksum_path,
                stage_parent,
                allow_overwrite,
                version,
                current_version,
            )
        finally:
            shutil.rmtree(stage_parent, ignore_errors=True)

        if omitted:
            CONSOLE.print(f"[yellow]PARTIAL BUILD: {len(omitted)} payloads omitted. "
                          "Reconnect and rebuild before a reset.[/]")
        CONSOLE.print(f"[green]Expanded bundle:[/] {build_dir}")
        CONSOLE.print(f"[green]Archive:[/] {archive}")
        CONSOLE.print(f"SHA-256: [bold]{archive_hash}[/]")
        CONSOLE.print(f"Checksum file: {checksum_path}")

        usb_drive_for_repeat = None
        ssh_target_for_repeat = None
        if delivery == "usb":
            usb_drive_for_repeat = deliver_usb(
                archive, archive_hash, args.usb_drive, platform, profile_id,
                architecture,
            )
        elif delivery == "scp":
            ssh_target_for_repeat = deliver_scp(
                archive, archive_hash, args.ssh_target, profile_id, platform, architecture,
                args.non_interactive)
        elif delivery == "local":
            deliver_local(archive, archive_hash, profile_id, identity)
        else:
            CONSOLE.print(f"Build complete. Distribution directory: {build_dir}")
        CONSOLE.print("Repeat this build from the repository root:")
        CONSOLE.print(repeat_build_command(
            profile_id,
            version,
            delivery,
            output_root,
            usb_drive=usb_drive_for_repeat,
            ssh_target=ssh_target_for_repeat,
            overwrite=allow_overwrite,
            non_interactive=args.non_interactive,
            bump=bump_part,
            before_export=args.before_export,
            allow_partial=args.allow_partial or bool(omitted),
            offline=args.offline,
        ))
        return 0
    except (OSError, ValueError, KeyError, yaml.YAMLError, subprocess.CalledProcessError, RuntimeError) as error:
        CONSOLE.print(f"[red]Build failed:[/] {error}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
