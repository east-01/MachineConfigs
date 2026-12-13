#!/usr/bin/env python3
"""Build and deliver a profile-specific MachineConfigs archive."""
from __future__ import annotations

import argparse
import hashlib
import copy
import heapq
import ipaddress
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml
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


def load_application_catalog() -> tuple[dict[str, Any], dict[str, list[str]]]:
    app_root = ROOT / "catalog" / "apps"
    applications: dict[str, Any] = {}
    app_files = sorted(app_root.glob("*.yaml")) if app_root.exists() else []
    if not app_files:
        raise ValueError("catalog/apps/ must contain at least one YAML application catalog.")
    for path in app_files:
        catalog = load_yaml(path)
        entries = catalog.get("applications")
        if not isinstance(entries, dict):
            raise ValueError(f"{path.relative_to(ROOT)} must have an applications mapping.")
        duplicates = applications.keys() & entries.keys()
        if duplicates:
            raise ValueError(
                f"Application IDs are defined more than once: {', '.join(sorted(duplicates))}"
            )
        applications.update(entries)
    groups = load_yaml(ROOT / "catalog" / "application-groups.yaml")
    if any(not isinstance(members, list) for members in groups.values()):
        raise ValueError("Every application group must be a list of logical application IDs.")
    return applications, groups


def load_verification_catalog() -> dict[str, dict]:
    document = load_yaml(ROOT / "catalog" / "verification.yaml")
    entries = document.get("verification")
    if not isinstance(entries, dict):
        raise ValueError("catalog/verification.yaml must contain a verification mapping.")
    return entries


def application_configurations(platform: str | None, definition: dict) -> list[str]:
    """Configurations an application needs on this OS (for example WSL for Docker)."""
    required = definition.get("requires_configurations", {})
    if not isinstance(required, dict) or not all(isinstance(ids, list) for ids in required.values()):
        raise ValueError("requires_configurations must map an OS to a list of configuration IDs.")
    return list(required.get(platform, []))


EXECUTION_PLAN_SCHEMA_VERSION = 1
SNIPPET_KINDS = {"bash-profile-snippet", "zsh-profile-snippet", "powershell-profile-snippet"}
SECRET_BACKED_KINDS = {"ssh-authorized-keys", "smb-share-mount", "wireguard-client-tunnel", "remote-shutdown"}
# Kinds with no payload file to copy into the bundle.
NO_PAYLOAD_KINDS = SECRET_BACKED_KINDS | {
    "readiness-check", "remote-login", "power-settings", "wireguard-endpoint-switch", "pinned-apps",
    "strip-onedrive", "wsl",
}
PLATFORMS = ("macos", "windows", "linux")
# Keys a profile's `configuration_settings` may override, per kind. Anything
# else (kind, requires, 1Password references) stays catalog-owned.
OVERRIDABLE_SETTINGS: dict[str, set[str]] = {
    "wireguard-client-tunnel": {"allowed_ips", "endpoint_host", "endpoint_port", "keepalive_seconds"},
    "wireguard-endpoint-switch": {
        "lan_endpoint", "relay_endpoint", "probe_address", "cooldown_seconds", "verification_seconds",
    },
    "power-settings": {"settings"},
    "pinned-apps": {"taskbar", "start_menu"},
    "remote-shutdown": {"allowed_from"},
}
# Package managers that are catalog applications themselves. A selected app
# that installs through one gets it as a prerequisite.
PROVIDER_APPLICATIONS = {"windows": {"chocolatey": "chocolatey"}}
# Where each OS can pin apps (`taskbar` is the Dock on macOS).
PIN_SURFACES = {"macos": ("taskbar",), "windows": ("taskbar", "start_menu")}
# Launch target formats in catalog/launch-targets.yaml.
LAUNCH_TARGET_PATTERNS = {
    "macos": re.compile(r"app@/(?:[^/\x00-\x1f]+/)*[^/\x00-\x1f]+\.app"),
    "windows": re.compile(r"aumid@[^\x00-\x20]+|link@(?:%[A-Za-z]+%|[A-Za-z]:)\\[^\x00-\x1f]+\.lnk"),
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
#   interactive:      the consumer prompts the operator
#   elevation:        the consumer elevates individual operations itself
#   refresh_on_apply: the desired content lives outside the bundle, so --apply
#                     re-runs the idempotent consumer even when the probe passes
CONSUMERS: dict[tuple[str, str], dict] = {
    ("macos", "bash-profile-snippet"): {},
    ("macos", "zsh-profile-snippet"): {},
    ("macos", "ssh-authorized-keys"): {"refresh_on_apply": True},
    ("macos", "ssh-config"): {},
    ("macos", "smb-share-mount"): {},
    ("macos", "wireguard-client-tunnel"): {"interactive": True, "elevation": "sudo-per-operation"},
    ("macos", "remote-login"): {"interactive": True, "elevation": "sudo-per-operation"},
    ("macos", "power-settings"): {"interactive": True, "elevation": "sudo-per-operation"},
    ("macos", "wireguard-endpoint-switch"): {"interactive": True, "elevation": "sudo-per-operation"},
    ("macos", "pinned-apps"): {},
    ("linux", "bash-profile-snippet"): {},
    ("windows", "powershell-profile-snippet"): {},
    ("windows", "ssh-authorized-keys"): {
        "interactive": True, "elevation": "uac-per-operation", "refresh_on_apply": True},
    ("windows", "ssh-config"): {},
    ("windows", "smb-share-mount"): {},
    ("windows", "wireguard-client-tunnel"): {"interactive": True, "elevation": "uac-per-operation"},
    ("windows", "remote-login"): {"interactive": True, "elevation": "uac-per-operation"},
    ("windows", "power-settings"): {"interactive": True, "elevation": "uac-per-operation"},
    ("windows", "wireguard-endpoint-switch"): {"interactive": True, "elevation": "uac-per-operation"},
    ("windows", "pinned-apps"): {"interactive": True, "elevation": "uac-per-operation"},
    ("windows", "strip-onedrive"): {"interactive": True, "elevation": "uac-per-operation"},
    ("windows", "wsl"): {"interactive": True, "elevation": "uac-per-operation"},
    ("windows", "remote-shutdown"): {
        "interactive": True, "elevation": "uac-per-operation", "refresh_on_apply": True},
}
SUPPORTED_CONFIG_KINDS: dict[str, set[str]] = {}
for (_platform, _kind) in CONSUMERS:
    SUPPORTED_CONFIG_KINDS.setdefault(_platform, set()).add(_kind)
# Power settings each OS's consumer knows how to set (macOS: pmset names;
# Windows: minutes while plugged in, 0 = never).
POWER_SETTINGS = {
    "macos": {"sleep", "womp", "autorestart", "displaysleep", "disksleep", "powernap", "tcpkeepalive"},
    "windows": {"sleep", "hibernate", "displaysleep"},
}
SUPPORTED_READINESS_CHECKS = {
    "macos": {"wireguard-path", "onepassword-session", "filevault-unattended-boot"},
    "linux": set(),
    "windows": {"wireguard-path", "onepassword-session", "execution-policy"},
}
INTERACTIVE_CHECKS = {"onepassword-session"}
NODE_TYPE_RANK = {"application": 0, "readiness": 1, "configuration": 1}


def node_id(node_type: str, logical_id: str) -> str:
    prefix = {"application": "app", "configuration": "config", "readiness": "check"}[node_type]
    return f"{prefix}:{logical_id}"


def topological_order(nodes: dict[str, dict]) -> list[str]:
    """Order a mixed app/config/readiness graph dependency-first.

    Independent nodes are ordered deterministically: applications first, then
    configurations and readiness checks, then by ID.
    """
    for identifier, node in nodes.items():
        for dependency in node.get("depends_on", []):
            if dependency not in nodes:
                raise ValueError(f"Node '{identifier}' depends on unresolved node '{dependency}'.")
    remaining = {identifier: set(node.get("depends_on", [])) for identifier, node in nodes.items()}
    dependents: dict[str, list[str]] = {identifier: [] for identifier in nodes}
    for identifier, dependencies in remaining.items():
        for dependency in dependencies:
            dependents[dependency].append(identifier)

    def priority(identifier: str) -> tuple[int, str]:
        return NODE_TYPE_RANK[nodes[identifier]["type"]], identifier

    ready = [priority(identifier) for identifier, deps in remaining.items() if not deps]
    heapq.heapify(ready)
    ordered: list[str] = []
    while ready:
        _, identifier = heapq.heappop(ready)
        ordered.append(identifier)
        for dependent in dependents[identifier]:
            remaining[dependent].discard(identifier)
            if not remaining[dependent]:
                heapq.heappush(ready, priority(dependent))
    if len(ordered) != len(nodes):
        cyclic = sorted(set(nodes) - set(ordered))
        raise ValueError(f"Dependency cycle among: {', '.join(cyclic)}.")
    return ordered


def provider_application(platform: str | None, definition: dict) -> str | None:
    """The catalog application that installs this one's package, if any."""
    target = definition.get(platform) if platform else None
    provider = target.split("@", 1)[0] if isinstance(target, str) and "@" in target else None
    return PROVIDER_APPLICATIONS.get(platform or "", {}).get(provider or "")


def application_install_order(app_ids: list[str], applications: dict[str, dict]) -> list[str]:
    """Return the selected app closure in dependency-first order."""
    nodes = {
        app_id: {
            "type": "application",
            "depends_on": list(applications[app_id].get("depends_on", [])),
        }
        for app_id in app_ids
    }
    for app_id, node in nodes.items():
        for dependency in node["depends_on"]:
            if dependency not in nodes:
                raise ValueError(f"Application dependency '{dependency}' was not resolved.")
    return topological_order(nodes)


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


def load_launch_targets() -> dict[str, dict]:
    entries = load_yaml(ROOT / "catalog" / "launch-targets.yaml").get("launch_targets")
    if not isinstance(entries, dict):
        raise ValueError("catalog/launch-targets.yaml must contain a launch_targets mapping.")
    for target_id, entry in entries.items():
        if not isinstance(entry, dict) or not {"macos", "windows"} <= set(entry) <= {
            "macos", "windows", "os_provided"
        } or entry.get("os_provided", True) is not True:
            raise ValueError(f"Launch target '{target_id}' needs macos and windows values.")
        for platform, pattern in LAUNCH_TARGET_PATTERNS.items():
            value = entry[platform]
            if value is not None and not (isinstance(value, str) and pattern.fullmatch(value)):
                raise ValueError(f"Launch target '{target_id}' has an invalid {platform} value.")
    return entries


def pinned_app_lists(platform: str, config_id: str, spec: dict,
                     launch_targets: dict[str, dict]) -> dict[str, list[str]]:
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
        unknown = [item for item in ids if item not in launch_targets]
        if unknown:
            raise ValueError(f"Configuration '{config_id}' {surface} has no launch target for: "
                             f"{', '.join(unknown)} (see catalog/launch-targets.yaml).")
    return lists


def pinned_apps_args(platform: str, config_id: str, spec: dict) -> list[str]:
    launch_targets = load_launch_targets()
    lists = pinned_app_lists(platform, config_id, spec, launch_targets)
    args = []
    for surface, ids in lists.items():
        for app_id in ids:
            target = launch_targets[app_id][platform]
            if target is None:
                raise ValueError(f"Configuration '{config_id}' pins '{app_id}', whose {platform} "
                                 "launch target is not determined yet.")
            # macOS has one surface and one target type; Windows has two of each.
            args.append(f"{app_id}={target.split('@', 1)[1]}" if platform == "macos"
                        else f"{surface}:{app_id}={target}")
    return args


def pinned_app_edges(platform: str, config_id: str, spec: dict, nodes: dict[str, dict]) -> list[str]:
    """Prerequisites of a pin list: its selected, package-installed apps.

    Pinning never installs, so an unselected app is an error. Manual installs
    cannot be proven present by the runner; the consumer checks them itself.
    """
    launch_targets = load_launch_targets()
    edges: list[str] = []
    for ids in pinned_app_lists(platform, config_id, spec, launch_targets).values():
        for app_id in ids:
            if launch_targets[app_id].get("os_provided"):
                continue
            identifier = node_id("application", app_id)
            if identifier not in nodes:
                raise ValueError(f"Configuration '{config_id}' pins '{app_id}', "
                                 "which the profile does not select.")
            target = nodes[identifier].get("target")
            if isinstance(target, str) and not target.startswith("https://") and identifier not in edges:
                edges.append(identifier)
    return edges


def consumer_args(platform: str, config_id: str, spec: dict, config_defs: dict[str, dict]) -> list[str]:
    """Validate a configuration definition and return its consumer arguments.

    Arguments exclude mode, kind and configuration ID, which the runner adds.
    Only references are emitted; secret values are fetched on the target.
    """
    kind = spec.get("kind")
    source = spec.get("source")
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
    if kind in {"remote-login", "strip-onedrive", "wsl"}:
        return []
    if kind == "pinned-apps":
        return pinned_apps_args(platform, config_id, spec)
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
        if not isinstance(source, str):
            raise ValueError(f"Configuration '{config_id}' requires a source payload.")
        return [f"config/{source}"]
    if kind == "smb-share-mount":
        if not isinstance(source, dict) or source.get("type") != "onepassword-field":
            raise ValueError(f"Configuration '{config_id}' has an invalid SMB credential reference.")
        _require_text(source, ("vault", "item", "username_field", "password_field"),
                      f"Configuration '{config_id}' has an invalid SMB credential reference.")
        server, share = spec.get("server"), spec.get("share")
        if not isinstance(server, str) or not isinstance(share, str):
            raise ValueError(f"Configuration '{config_id}' requires an SMB server and share.")
        requirements = spec.get("requires", {}) if isinstance(spec.get("requires"), dict) else {}
        tunnel_name = None
        for check in requirements.get("readiness_checks", []):
            check_spec = config_defs.get(check, {}).get(platform)
            if isinstance(check_spec, dict) and check_spec.get("check") == "wireguard-path":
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
        return [tunnel["tunnel_name"], tunnel["endpoint_host"], str(tunnel["endpoint_port"]),
                ",".join(allowed_ips), str(keepalive),
                source["vault"], source["item"], source["field"]]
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
    check = spec.get("check")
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
    if check in ("onepassword-session", "filevault-unattended-boot", "execution-policy"):
        return []
    raise ValueError(f"Readiness check '{check_id}' has unknown check type '{check}'.")


def build_execution_plan(
    profile_id: str,
    platform: str,
    app_ids: list[str],
    config_ids: list[str],
    config_defs: dict[str, dict],
    application_defs: dict[str, dict],
    verification_defs: dict[str, dict],
    app_sources: dict[str, list[str]] | None = None,
    config_sources: dict[str, list[str]] | None = None,
) -> dict:
    """Resolve the selection into one dependency-ordered pool of nodes."""
    app_sources = app_sources or {}
    config_sources = config_sources or {}
    nodes: dict[str, dict] = {}
    aliases: dict[str, str] = {}

    for app_id in app_ids:
        if app_id not in application_defs:
            raise ValueError(f"Unknown application '{app_id}'.")
        definition = application_defs[app_id]
        platforms = verification_defs.get(app_id, {})
        dependencies = list(definition.get("depends_on", []))
        manager = provider_application(platform, definition)
        # Selection adds the manager to the closure; it is absent only in partial plans.
        if manager and manager != app_id and manager in app_ids and manager not in dependencies:
            dependencies.append(manager)
        nodes[node_id("application", app_id)] = {
            "id": node_id("application", app_id),
            "type": "application",
            "name": app_id,
            "selected_via": list(app_sources.get(app_id, [])),
            "depends_on": [node_id("application", dep) for dep in dependencies]
            # Like the manager above, absent only in partial plans.
            + [f"config-ref:{dep}" for dep in application_configurations(platform, definition) if dep in config_ids],
            "target": definition.get(platform),
            "verification": platforms.get(platform) if isinstance(platforms, dict) else None,
        }

    def requirement_edges(owner: str, spec: dict) -> tuple[list[str], list[str]]:
        requirements = spec.get("requires", {}) if isinstance(spec, dict) else {}
        if not isinstance(requirements, dict):
            raise ValueError(f"'{owner}' has invalid requires.")
        edges = []
        for app_id in requirements.get("applications", []):
            if node_id("application", app_id) not in nodes:
                raise ValueError(f"'{owner}' requires unresolved application '{app_id}'.")
            edges.append(node_id("application", app_id))
        config_edges = list(requirements.get("configurations", []))
        checks = list(requirements.get("readiness_checks", []))
        return edges + [f"config-ref:{dep}" for dep in config_edges], checks

    pending_checks: list[tuple[str, str]] = []
    snippet_groups: dict[str, dict] = {}
    for config_id in config_ids:
        spec = config_defs[config_id].get(platform)
        if not isinstance(spec, dict):
            identifier = node_id("configuration", config_id)
            nodes[identifier] = {
                "id": identifier,
                "type": "configuration",
                "name": config_id,
                "selected_via": list(config_sources.get(config_id, [])),
                "depends_on": [],
                "kind": None,
                "supported": False,
                "detail": f"no {platform} definition is cataloged",
            }
            aliases[config_id] = identifier
            continue
        kind = spec.get("kind")
        edges, checks = requirement_edges(f"configuration {config_id}", spec)
        pending_checks.extend((check, config_id) for check in checks)
        edges.extend(f"check-ref:{check}" for check in checks)
        if kind in SNIPPET_KINDS and kind in SUPPORTED_CONFIG_KINDS.get(platform, set()):
            source, order = spec.get("source"), spec.get("order")
            if not isinstance(source, str) or not isinstance(order, int) or order < 0:
                raise ValueError(f"Configuration '{config_id}' requires a source and numeric order.")
            identifier = node_id("configuration", f"{kind}s")
            group = snippet_groups.setdefault(kind, {
                "id": identifier,
                "type": "configuration",
                "name": f"{kind}s",
                "selected_via": [],
                "depends_on": [],
                "kind": kind,
                "supported": True,
                "members": [],
                "interactive": False,
                "elevation": "none",
            })
            group["members"].append({"id": config_id, "source": f"config/{source}", "order": order})
            for reason in config_sources.get(config_id, []):
                label = f"{config_id}: {reason}"
                if label not in group["selected_via"]:
                    group["selected_via"].append(label)
            group["depends_on"].extend(edge for edge in edges if edge not in group["depends_on"])
            aliases[config_id] = identifier
            continue
        if kind == "pinned-apps":
            edges.extend(edge for edge in pinned_app_edges(platform, config_id, spec, nodes)
                         if edge not in edges)
        identifier = node_id("configuration", config_id)
        traits = CONSUMERS.get((platform, kind), {})
        node = {
            "id": identifier,
            "type": "configuration",
            "name": config_id,
            "selected_via": list(config_sources.get(config_id, [])),
            "depends_on": edges,
            "kind": kind,
            "supported": kind in SUPPORTED_CONFIG_KINDS.get(platform, set()),
            "interactive": bool(traits.get("interactive")),
            "elevation": traits.get("elevation", "none"),
            "refresh_on_apply": bool(traits.get("refresh_on_apply")),
        }
        if node["supported"]:
            node["args"] = consumer_args(platform, config_id, spec, config_defs)
        else:
            node["detail"] = (spec.get("unsupported_note")
                              or f"configuration kind '{kind}' has no {platform} consumer")
        nodes[identifier] = node
        aliases[config_id] = identifier

    for group in snippet_groups.values():
        group["members"].sort(key=lambda member: (member["order"], member["id"]))
        nodes[group["id"]] = group

    check_owners: dict[str, set[str]] = {}
    for check_id, owner in pending_checks:
        check_owners.setdefault(check_id, set()).add(f"configuration {owner}")
    seen_checks: set[str] = set()
    while pending_checks:
        check_id, owner = pending_checks.pop(0)
        check_owners.setdefault(check_id, set()).add(
            owner if owner.startswith("readiness ") else f"configuration {owner}"
        )
        if check_id in seen_checks:
            continue
        seen_checks.add(check_id)
        if check_id not in config_defs:
            raise ValueError(f"Configuration '{owner}' requires unknown readiness check '{check_id}'.")
        spec = config_defs[check_id].get(platform)
        identifier = node_id("readiness", check_id)
        if not isinstance(spec, dict) or spec.get("kind") != "readiness-check":
            nodes[identifier] = {
                "id": identifier, "type": "readiness", "name": check_id,
                "selected_via": sorted(check_owners[check_id]), "depends_on": [],
                "check": None, "supported": False,
                "detail": f"no {platform} readiness check is cataloged",
            }
            continue
        edges, nested = requirement_edges(f"readiness check {check_id}", spec)
        pending_checks.extend((nested_id, f"readiness {check_id}") for nested_id in nested)
        edges.extend(f"check-ref:{nested_id}" for nested_id in nested)
        check = spec.get("check")
        supported = check in SUPPORTED_READINESS_CHECKS.get(platform, set())
        node = {
            "id": identifier,
            "type": "readiness",
            "name": check_id,
            "selected_via": sorted(check_owners[check_id]),
            "depends_on": edges,
            "check": check,
            "supported": supported,
            "interactive": check in INTERACTIVE_CHECKS,
            "elevation": "none",
            "advisory": spec.get("advisory") is True,
        }
        if supported:
            node["args"] = readiness_args(check_id, spec, platform, config_defs)
        else:
            node["detail"] = f"readiness check '{check}' is not implemented for {platform}"
        nodes[identifier] = node

    # Resolve symbolic configuration/readiness references to node IDs.
    for identifier, node in nodes.items():
        resolved: list[str] = []
        for edge in node["depends_on"]:
            if edge.startswith("config-ref:"):
                target_config = edge.split(":", 1)[1]
                if target_config not in aliases:
                    raise ValueError(f"'{identifier}' requires unresolved configuration '{target_config}'.")
                edge = aliases[target_config]
            elif edge.startswith("check-ref:"):
                edge = node_id("readiness", edge.split(":", 1)[1])
            if edge != identifier and edge not in resolved:
                resolved.append(edge)
        node["depends_on"] = resolved

    order = topological_order(nodes)
    return {
        "schema_version": EXECUTION_PLAN_SCHEMA_VERSION,
        "profile": profile_id,
        "platform": platform,
        "nodes": [nodes[identifier] for identifier in order],
    }


def write_execution_plan(payload: Path, plan: dict) -> Path:
    path = payload / "execution-plan.json"
    with path.open("w", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(plan, indent=2) + "\n")
    return path


def load_configuration_catalogs() -> tuple[dict[str, dict], dict[str, list[str]]]:
    config_root = ROOT / "catalog" / "configs"
    configurations: dict[str, dict] = {}
    if config_root.exists():
        for path in sorted(config_root.glob("*.yaml")):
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

    group_path = ROOT / "catalog" / "configuration-groups.yaml"
    groups: dict[str, list[str]] = {}
    if group_path.exists():
        groups = load_yaml(group_path)
        if any(not isinstance(members, list) for members in groups.values()):
            raise ValueError("Every configuration group must be a list of configuration IDs.")
    return configurations, groups


def resolve_machine_selections(profile: dict) -> tuple[list[str], list[str], dict[str, dict]]:
    app_ids, config_ids, configs, _, _ = resolve_machine_selections_with_sources(profile)
    return app_ids, config_ids, configs


def resolve_machine_selections_with_sources(
    profile: dict,
) -> tuple[list[str], list[str], dict[str, dict], dict[str, list[str]], dict[str, list[str]]]:
    applications, app_groups = load_application_catalog()
    app_ids, app_sources = resolve_selection_with_sources(
        profile.get("application_includes", []),
        profile.get("application_groups", []),
        profile.get("application_excludes", []),
        app_groups,
        set(applications),
        "direct profile include",
    )

    configs, config_groups = load_configuration_catalogs()
    configs = apply_configuration_layers(configs, profile)
    # Walk only the profile's own OS: another OS's requirements (for example
    # the Windows WireGuard app) must not join, or conflict with, this closure.
    target = profile.get("identity", {}).get("operating_system")
    walk_platforms = (target,) if target in PLATFORMS else PLATFORMS
    config_ids, config_sources = resolve_selection_with_sources(
        profile.get("configuration_includes", []),
        profile.get("configuration_groups", []),
        profile.get("configuration_excludes", []),
        config_groups,
        set(configs),
        "direct profile include",
    )
    # Configuration dependencies are explicit and transitive. Exclusions are
    # authoritative: a required excluded item makes the selection invalid.
    app_exclusions = set(profile.get("application_excludes", []))
    config_exclusions = set(profile.get("configuration_excludes", []))
    pending_configs = list(config_ids)
    # Readiness checks are not selected configurations, but their own
    # requirements (for example the tunnel a path check needs) join the closure.
    seen_checks: set[str] = set()
    def close_configurations() -> None:
        while pending_configs:
            config_id = pending_configs.pop()
            for platform in walk_platforms:
                spec = configs[config_id].get(platform)
                requirements = spec.get("requires", {}) if isinstance(spec, dict) else {}
                for check_id in requirements.get("readiness_checks", []) if isinstance(requirements, dict) else []:
                    if check_id not in configs:
                        raise ValueError(f"Configuration '{config_id}' requires unknown readiness check '{check_id}'.")
                    if check_id in config_exclusions:
                        raise ValueError(f"Required readiness check '{check_id}' is explicitly excluded.")
                    if check_id not in seen_checks:
                        seen_checks.add(check_id)
                        pending_configs.append(check_id)
            for platform in walk_platforms:
                spec = configs[config_id].get(platform)
                requirements = spec.get("requires", {}) if isinstance(spec, dict) else {}
                if not isinstance(requirements, dict):
                    raise ValueError(f"Configuration '{config_id}' has invalid requires.")
                for app_id in requirements.get("applications", []):
                    if app_id not in applications:
                        raise ValueError(f"Configuration '{config_id}' requires unknown application '{app_id}'.")
                    if app_id in app_exclusions:
                        raise ValueError(f"Required application '{app_id}' is explicitly excluded.")
                    reason = f"{'readiness' if config_id in seen_checks else 'configuration'} {config_id}"
                    if app_id not in app_ids:
                        app_ids.append(app_id)
                    app_sources.setdefault(app_id, [])
                    if reason not in app_sources[app_id]:
                        app_sources[app_id].append(reason)
                for dependency in requirements.get("configurations", []):
                    if dependency not in configs:
                        raise ValueError(f"Configuration '{config_id}' requires unknown configuration '{dependency}'.")
                    if dependency in config_exclusions:
                        raise ValueError(f"Required configuration '{dependency}' is explicitly excluded.")
                    reason = f"{'readiness' if config_id in seen_checks else 'configuration'} {config_id}"
                    if dependency not in config_ids:
                        config_ids.append(dependency)
                        pending_configs.append(dependency)
                    config_sources.setdefault(dependency, [])
                    if reason not in config_sources[dependency]:
                        config_sources[dependency].append(reason)

    # Resolve application-to-application dependencies and detect cycles.
    visiting: set[str] = set()
    visited: set[str] = set()
    def visit_app(app_id: str) -> None:
        if app_id in visiting:
            raise ValueError(f"Application dependency cycle contains '{app_id}'.")
        if app_id in visited:
            return
        visiting.add(app_id)
        dependencies = applications[app_id].get("depends_on", [])
        if not isinstance(dependencies, list):
            raise ValueError(f"Application '{app_id}' has invalid depends_on.")
        manager = provider_application(target, applications[app_id])
        if manager and manager != app_id and manager not in dependencies:
            dependencies = [*dependencies, manager]
        for dependency in dependencies:
            if dependency not in applications:
                raise ValueError(f"Application '{app_id}' requires unknown application '{dependency}'.")
            if dependency in app_exclusions:
                raise ValueError(f"Required application '{dependency}' is explicitly excluded.")
            reason = f"application {app_id}"
            if dependency not in app_ids:
                app_ids.append(dependency)
            app_sources.setdefault(dependency, [])
            if reason not in app_sources[dependency]:
                app_sources[dependency].append(reason)
            visit_app(dependency)
        visiting.remove(app_id)
        visited.add(app_id)
    # Configurations can pull in applications and the other way round; repeat
    # until neither adds anything.
    while True:
        close_configurations()
        for app_id in list(app_ids):
            visit_app(app_id)
        for app_id in app_ids:
            for dependency in application_configurations(target, applications[app_id]):
                if dependency not in configs:
                    raise ValueError(f"Application '{app_id}' requires unknown configuration '{dependency}'.")
                if dependency in config_exclusions:
                    raise ValueError(f"Required configuration '{dependency}' is explicitly excluded.")
                if dependency not in config_ids:
                    config_ids.append(dependency)
                    pending_configs.append(dependency)
                reasons = config_sources.setdefault(dependency, [])
                if f"application {app_id}" not in reasons:
                    reasons.append(f"application {app_id}")
        if not pending_configs:
            break
    app_ids.sort()
    config_ids.sort()
    return app_ids, config_ids, configs, app_sources, config_sources


def build_selection_tables(
    app_ids: list[str],
    config_ids: list[str],
    applications: dict[str, dict],
    configurations: dict[str, dict],
    app_sources: dict[str, list[str]],
    config_sources: dict[str, list[str]],
    platform: str,
) -> tuple[Table, Table]:
    """Create a reviewable summary of the resolved profile selections."""
    app_table = Table(
        title=f"Selected applications for {platform} (not installed by the builder)"
    )
    app_table.add_column("Application ID")
    app_table.add_column("Selected via")
    app_table.add_column("Platform target", overflow="fold")
    for app_id in app_ids:
        target = applications[app_id].get(platform)
        app_table.add_row(
            app_id,
            ", ".join(app_sources.get(app_id, [])),
            target if target is not None else "UNSUPPORTED / no target",
        )

    config_table = Table(title=f"Selected configuration payloads for {platform}")
    config_table.add_column("Configuration ID")
    config_table.add_column("Selected via")
    config_table.add_column("Kind")
    config_table.add_column("Payload source", overflow="fold")
    for config_id in config_ids:
        platform_definition = configurations[config_id].get(platform, {})
        pins = [f"{surface}: {', '.join(map(str, platform_definition[surface]))}"
                for surface in ("taskbar", "start_menu")
                if isinstance(platform_definition.get(surface), list)]
        config_table.add_row(
            config_id,
            ", ".join(config_sources.get(config_id, [])),
            str(platform_definition.get("kind", "NO PLATFORM DEFINITION")),
            "; ".join(pins) or str(platform_definition.get("source", "—")),
        )
    return app_table, config_table


def build_readiness_table(plan: dict) -> Table:
    """List the readiness checks the selection pulls in through `requires`.

    They never appear in the profile itself, so without this table the build
    review would hide them.
    """
    table = Table(title=f"Readiness checks for {plan['platform']} (probed on the target)")
    table.add_column("Check ID")
    table.add_column("Selected via")
    table.add_column("Check")
    table.add_column("Notes")
    for node in plan["nodes"]:
        if node["type"] != "readiness":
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
            str(node.get("check") or "—"),
            ", ".join(notes) or "—",
        )
    return table


def safe_copy_selected_config(
    config_id: str, definition: dict, platform: str, payload: Path
) -> list[str]:
    platform_spec = definition.get(platform)
    if not isinstance(platform_spec, dict):
        raise ValueError(f"Configuration '{config_id}' has no definition for {platform}.")
    # Secret-backed configurations carry only references. Their values are
    # fetched on the target machine and must never enter distributions.
    if platform_spec.get("kind") in NO_PAYLOAD_KINDS:
        return []
    source_value = platform_spec.get("source")
    if isinstance(source_value, dict):
        raise ValueError(
            f"Configuration '{config_id}' source is data, not a distributable payload path."
        )
    if not isinstance(source_value, str) or not source_value:
        raise ValueError(f"Configuration '{config_id}' has no source path for {platform}.")
    config_root = (ROOT / "config").resolve()
    source = (config_root / source_value).resolve()
    try:
        relative = source.relative_to(config_root)
    except ValueError as error:
        raise ValueError(f"Configuration source escapes config/: {source_value}") from error
    if not source.exists():
        raise ValueError(f"Configuration source does not exist: config/{source_value}")
    destination = payload / "config" / relative
    destination.parent.mkdir(parents=True, exist_ok=True)
    if source.is_dir():
        shutil.copytree(source, destination, dirs_exist_ok=True)
        return [f"config/{relative.as_posix()}/{path.relative_to(source).as_posix()}" for path in source.rglob("*") if path.is_file()]
    shutil.copy2(source, destination)
    return [f"config/{relative.as_posix()}"]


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


def file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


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
    config_defs: dict[str, dict], app_ids: list[str] | None = None,
    application_defs: dict[str, dict] | None = None,
    verification_defs: dict[str, dict] | None = None,
    app_sources: dict[str, list[str]] | None = None,
    config_sources: dict[str, list[str]] | None = None,
) -> list[str]:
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
        bootstrap_run = f"{command} -Bootstrap"
    else:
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
"""
    (payload / "README.md").write_text(bundle_readme, encoding="utf-8")
    shutil.copy2(profile_path, payload / "profiles" / f"{profile_id}.json")
    shutil.copy2(ROOT / "schemas" / "profile.schema.json", payload / "schemas")
    shutil.copy2(ROOT / "docs" / "architecture.md", payload / "docs")
    platform_guide = ROOT / "docs" / f"{platform}-bootstrap.md"
    if platform_guide.is_file():
        shutil.copy2(platform_guide, payload / "docs")

    ignore_caches = shutil.ignore_patterns("__pycache__", "*.pyc")
    shutil.copytree(ROOT / "catalog", payload / "catalog", dirs_exist_ok=True)
    shutil.copytree(
        ROOT / "platforms" / platform, platform_output, dirs_exist_ok=True,
        ignore=shutil.ignore_patterns(
            "bootstrap.sh", "configuremachine.sh", "configuremachine.ps1", "__pycache__", "*.pyc"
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
        if isinstance(config_defs[config_id].get(platform), dict):
            copied_config_files.extend(
                safe_copy_selected_config(config_id, config_defs[config_id], platform, payload)
            )
    if application_defs is None:
        application_defs, _ = load_application_catalog()
    plan = build_execution_plan(
        profile_id,
        platform,
        app_ids or [],
        selected_configs,
        config_defs,
        application_defs,
        verification_defs if verification_defs is not None else load_verification_catalog(),
        app_sources,
        config_sources,
    )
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

    Used from USB media and, with remove_upload, as the uploaded half of SCP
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
Write-Output 'Review the bundle, then run: {WINDOWS_RUN} -Profile {profile_id} -DryRun'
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
    return command


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build a profile-specific MachineConfigs distribution and optionally deliver it."
    )
    parser.add_argument("--profile", help="Machine profile ID; prompts if omitted.")
    version_group = parser.add_mutually_exclusive_group()
    version_group.add_argument("--version", help="Explicit target version, e.g. 1.2.3.")
    version_group.add_argument("--bump", choices=("major", "minor", "patch"), help="Bump a VERSION component.")
    parser.add_argument("--delivery", choices=("finish", "usb", "scp"), help="Post-build delivery choice; prompts if omitted.")
    parser.add_argument("--usb-drive", help="Mounted USB destination path; prompts for a volume if omitted.")
    parser.add_argument("--ssh-target", help="SSH alias or user@host for SCP delivery.")
    parser.add_argument("--output-root", type=Path, help="Distribution output directory (default: ./dist).")
    parser.add_argument("--overwrite", action="store_true", help="Authorize replacing an existing build with the same version.")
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

        app_ids, config_ids, config_defs, app_sources, config_sources = (
            resolve_machine_selections_with_sources(profile)
        )
        application_catalog, _ = load_application_catalog()
        verification_catalog = load_verification_catalog()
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
                raise ValueError("Specify --delivery finish|usb|scp with --non-interactive.")
            delivery = Prompt.ask(
                "Delivery (Enter=finish, u=USB, s=SCP)",
                choices=("finish", "u", "s"),
                default="finish",
            )
            delivery = {"u": "usb", "s": "scp"}.get(delivery, delivery)
        if args.non_interactive and delivery == "usb" and not args.usb_drive:
            raise ValueError("--usb-drive is required for non-interactive USB delivery.")
        if args.non_interactive and delivery == "scp" and not args.ssh_target:
            raise ValueError("--ssh-target is required for non-interactive SCP delivery.")

        CONSOLE.print(Panel.fit(
            f"Profile: [bold]{profile_id}[/]\nTarget: [bold]{platform}/{architecture}[/]\n"
            f"Version: [bold]{version}[/]\nApplications: {len(app_ids)}\n"
            f"Configurations: {len(config_ids)}\n"
            f"Delivery: {delivery}",
            title="Build plan",
        ))
        application_table, configuration_table = build_selection_tables(
            app_ids,
            config_ids,
            application_catalog,
            config_defs,
            app_sources,
            config_sources,
            platform,
        )
        CONSOLE.print(application_table)
        CONSOLE.print(configuration_table)
        CONSOLE.print(build_readiness_table(build_execution_plan(
            profile_id, platform, app_ids, config_ids, config_defs,
            application_catalog, verification_catalog, app_sources, config_sources,
        )))
        if not args.non_interactive and not CONSOLE.input("Continue with this build? (Y/n) ").strip().lower() in ("", "y", "yes"):
            CONSOLE.print("Build cancelled.")
            return 1

        output_root.mkdir(parents=True, exist_ok=True)
        stage_parent = Path(tempfile.mkdtemp(prefix=f".{bundle_name}.stage-", dir=output_root))
        payload = stage_parent / "payload"
        payload.mkdir()
        try:
            copied_config_files = copy_bundle_sources(
                payload, profile_id, profile_path, platform, config_ids, config_defs,
                app_ids, application_catalog, verification_catalog, app_sources,
                config_sources,
            )
            hashed_files = []
            for path in sorted(item for item in payload.rglob("*") if item.is_file()):
                hashed_files.append({
                    "path": path.relative_to(payload).as_posix(),
                    "sha256": file_hash(path),
                })
            revision, tree_state = source_revision()
            manifest = {
                "schema_version": 1,
                "profile": profile_id,
                "version": version,
                "platform": platform,
                "architecture": architecture,
                "applications": app_ids,
                "configurations": config_ids,
                "configuration_files": sorted(copied_config_files),
                "source_revision": revision,
                "source_tree_state": tree_state,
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
        ))
        return 0
    except (OSError, ValueError, KeyError, yaml.YAMLError, subprocess.CalledProcessError, RuntimeError) as error:
        CONSOLE.print(f"[red]Build failed:[/] {error}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
