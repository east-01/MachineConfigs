#!/usr/bin/env python3
"""Validate catalogs and profiles (requires PyYAML)."""
import json
import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "distpy"))
sys.path.insert(0, str(ROOT / "platforms" / "shared"))
import build  # noqa: E402
from runner.providers import valid_program_file  # noqa: E402
applications = {}
app_files = sorted((ROOT / "catalog/apps").glob("*.yaml"))
assert app_files, "catalog/apps/ must contain at least one YAML application catalog."
for app_path in app_files:
    catalog = yaml.safe_load(app_path.read_text(encoding="utf-8"))
    assert isinstance(catalog, dict) and isinstance(catalog.get("applications"), dict), app_path
    entries = catalog["applications"]
    assert list(entries) == sorted(entries), f"Application IDs must be alphabetized in {app_path.name}."
    assert not (applications.keys() & entries.keys()), f"Duplicate app IDs in {app_path.name}"
    applications.update(entries)
verification_catalog = yaml.safe_load(
    (ROOT / "catalog/verification.yaml").read_text(encoding="utf-8")
)
groups = yaml.safe_load((ROOT / "catalog/application-groups.yaml").read_text(encoding="utf-8"))
profile = json.loads((ROOT / "profiles/mack.json").read_text(encoding="utf-8"))
verification = verification_catalog["verification"]
assert list(verification) == sorted(verification), "Verification IDs must be alphabetized."
assert "rustdesk" in applications
assert applications["onepassword-cli"]["windows"] == "winget@AgileBits.1Password.CLI"
assert applications["onepassword-cli"]["macos"] == "homebrew-cask@1password-cli"
assert "onepassword-cli" in groups["core"]
assert applications["chocolatey"]["windows"] == "winget@Chocolatey.Chocolatey"
assert groups["win-essentials"] == ["chocolatey"]
assert set(verification) <= applications.keys(), "Verification references unknown applications."
assert "review_required" not in profile
assert "install_1password_prerequisites" not in profile
assert "wireguard" in profile["application_excludes"]
assert "roles" not in profile and "modules" not in profile
assert {"application_includes", "application_excludes"} <= profile.keys()
assert {"configuration_groups", "configuration_includes", "configuration_excludes"} <= profile.keys()
assert set(profile["application_groups"]) <= groups.keys()
for group_id, members in groups.items():
    assert isinstance(members, list), group_id
    assert set(members) <= applications.keys(), group_id
for app_id, definition in applications.items():
    dependencies = definition.get("depends_on", [])
    assert isinstance(dependencies, list), app_id
    assert set(dependencies) <= applications.keys(), app_id
for app_id, targets in applications.items():
    assert isinstance(targets, dict), f"Application must map platforms: {app_id}"
    assert set(targets) <= {"macos", "windows", "linux", "depends_on", "requires_configurations"}, app_id
    assert {"macos", "windows", "linux"} <= set(targets), app_id
    for platform in ("macos", "windows", "linux"):
        target = targets[platform]
        assert platform in {"macos", "windows", "linux"}, (app_id, platform)
        assert target is None or (
            isinstance(target, str)
            and (target.startswith("https://") or "@" in target)
        ), (app_id, platform, target)
        if isinstance(target, str) and "@" in target:
            provider, package_id = target.split("@", 1)
            assert provider in {
                "homebrew-formula", "homebrew-cask", "winget", "winget-msstore",
                "chocolatey", "apt",
            }, (app_id, platform, provider)
            assert package_id.strip(), (app_id, platform, target)
for app_id, platforms in verification.items():
    assert set(platforms) == {"macos", "windows", "linux"}, app_id
    for platform, record in platforms.items():
        assert platform in {"macos", "windows", "linux"}, (app_id, platform)
        if record is None:
            continue
        assert isinstance(record, dict), (app_id, platform, record)
        assert record.get("status") in {
            "verified", "manual", "pending-verification", "unsupported"
        }, (app_id, platform, record)
        assert set(record) <= {"status", "command", "files", "evidence", "note"}, (app_id, platform)
        if "command" in record:
            assert record["status"] == "verified" and isinstance(record["command"], str)
            assert record["command"].strip(), (app_id, platform)
        if "evidence" in record:
            assert isinstance(record["evidence"], str) and record["evidence"].startswith("https://")
        if record["status"] == "verified":
            assert record.get("command") or record.get("files"), (app_id, platform, record)
            # Vendors rarely document install paths; a note then says where one was seen.
            assert record.get("evidence") or (not record.get("command") and record.get("note")), (
                app_id, platform, record)
        if "files" in record:
            assert record["status"] == "verified" and isinstance(record["files"], list) and record["files"]
            for pattern in record["files"]:
                assert valid_program_file(pattern, platform), (app_id, platform, pattern)
configurations = {}
for config_path in sorted((ROOT / "catalog/configs").glob("*.yaml")):
    document = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    assert isinstance(document, dict) and isinstance(document.get("configurations"), dict)
    assert not (configurations.keys() & document["configurations"].keys()), (
        f"Duplicate configuration IDs in {config_path.name}"
    )
    configurations.update(document["configurations"])
configuration_groups = yaml.safe_load(
    (ROOT / "catalog/configuration-groups.yaml").read_text(encoding="utf-8")
)
for group_id, members in configuration_groups.items():
    assert set(members) <= configurations.keys(), f"Unknown config in group {group_id}"
for config_id, definition in configurations.items():
    assert set(definition) <= {"common", "windows", "macos", "linux"}, (
        f"{config_id}: only common and OS keys are allowed")
    common = definition.get("common", {})
    assert isinstance(common, dict), config_id
    assert not ({"kind", "requires", "source"} & common.keys()), (
        f"{config_id}: common holds OS-independent settings only")
    for platform in ("windows", "macos", "linux"):
        platform_spec = definition.get(platform)
        if not platform_spec:
            continue
        assert platform_spec.get("kind"), config_id
        source = platform_spec.get("source")
        if isinstance(source, str):
            assert (ROOT / "config" / source).is_file(), config_id
        elif platform_spec["kind"] not in {
            "ssh-authorized-keys", "smb-share-mount", "wireguard-client-tunnel",
            "remote-login", "power-settings", "wireguard-endpoint-switch", "pinned-apps",
            "strip-onedrive", "wsl", "remote-shutdown",
        }:
            if platform_spec["kind"] != "readiness-check":
                raise AssertionError(f"Unexpected non-file source for {config_id}/{platform}")
        if platform_spec["kind"] == "readiness-check":
            assert platform_spec.get("check") in {
                "wireguard-path", "onepassword-session", "filevault-unattended-boot",
                "execution-policy",
            }, (config_id, platform)
            assert platform_spec.get("advisory", False) in (True, False), (config_id, platform)
        requirements = platform_spec.get("requires", {})
        assert isinstance(requirements, dict), (config_id, platform)
        assert set(requirements) <= {"applications", "configurations", "readiness_checks"}
        assert set(requirements.get("applications", [])) <= applications.keys(), config_id
        assert set(requirements.get("configurations", [])) <= configurations.keys(), config_id
        assert set(requirements.get("readiness_checks", [])) <= configurations.keys(), config_id
        for check_id in requirements.get("readiness_checks", []):
            assert (configurations[check_id].get(platform) or {}).get("kind") == "readiness-check", (
                config_id, check_id)
assert configurations["ssh.authorized_keys"]["macos"] == {
    "kind": "ssh-authorized-keys",
    "requires": {"applications": ["onepassword-cli"], "readiness_checks": ["onepassword.session"]},
    "source": {
        "type": "onepassword-field",
        "vault": "MachineConfigs",
        "item": "ssh_authorized_keys",
        "field": "content",
    },
}
assert configurations["ssh.config"]["macos"] == {
    "kind": "ssh-config",
    "source": "ssh/extended.conf",
}
assert configurations["smb.storage"]["macos"]["kind"] == "smb-share-mount"
assert configurations["smb.storage"]["macos"]["server"] == "10.13.0.10"
assert configurations["smb.storage"]["macos"]["share"] == "storage"
assert "wireguard.talos-tunnel" in configurations
assert "wireguard-tools" in configurations["smb.storage"]["macos"]["requires"]["applications"]
assert "wireguard" not in configurations["smb.storage"]["macos"]["requires"]["applications"]
assert configurations["smb.storage"]["macos"]["requires"]["readiness_checks"] == [
    "onepassword.session", "wireguard.smb-path"
]
assert configurations["wireguard.smb-path"]["macos"]["requires"]["configurations"] == [
    "wireguard.talos-tunnel", "wireguard.endpoint-switch"]
assert configurations["wireguard.smb-path"]["macos"]["tunnel"] == "wireguard.talos-tunnel"
talos = configurations["wireguard.talos-tunnel"]["common"]
assert talos["tunnel_name"] == "TalosVPN" and len(talos["tunnel_name"]) <= 15
assert talos["endpoint_host"] == "vpn.wg.emullen.net" and talos["endpoint_port"] == 51821
assert talos["allowed_ips"] == ["10.8.0.0/24", "10.13.0.0/24"]
switch = configurations["wireguard.endpoint-switch"]
assert switch["common"]["tunnel"] == "wireguard.talos-tunnel"
assert {platform: spec["kind"] for platform, spec in switch.items() if platform != "common"} == {
    "macos": "wireguard-endpoint-switch", "windows": "wireguard-endpoint-switch",
    "linux": "wireguard-endpoint-switch",
}
assert configuration_groups["wireguard"] == ["wireguard.talos-tunnel", "wireguard.endpoint-switch"]
assert "wireguard" in profile["configuration_groups"]
assert profile["configuration_settings"]["wireguard.talos-tunnel"] == {
    "allowed_ips": ["10.8.0.0/24", "10.13.0.0/24"],
}
launch_targets = yaml.safe_load(
    (ROOT / "catalog/launch-targets.yaml").read_text(encoding="utf-8"))["launch_targets"]
assert list(launch_targets) == sorted(launch_targets), "Launch target IDs must be alphabetized."
for target_id, entry in launch_targets.items():
    # A typo in an application ID must not pass as an OS-provided app.
    assert (target_id in applications) != entry.get("os_provided", False), target_id
    # One app, one path: the Dock and the file check must agree.
    mac_files = ((verification.get(target_id) or {}).get("macos") or {}).get("files")
    if mac_files and entry.get("macos"):
        assert entry["macos"].split("@", 1)[1] in mac_files, target_id
for profile_path in sorted((ROOT / "profiles").glob("*.json")):
    other = json.loads(profile_path.read_text(encoding="utf-8"))
    # A test profile exercises one feature on a real machine and skips the
    # baseline groups; it must say what it tests and select nothing else.
    # test_profile_for names one configuration, or a list when one machine
    # tests several features at once.
    test_of = other.get("test_profile_for")
    if test_of is not None:
        tested = [test_of] if isinstance(test_of, str) else test_of
        assert (isinstance(tested, list) and tested and len(set(tested)) == len(tested)
                and all(isinstance(item, str) and item in configurations for item in tested)), (
            f"{profile_path.name}: test_profile_for must name cataloged configurations")
        assert not other.get("application_groups") and not other.get("application_includes"), (
            f"{profile_path.name}: a test profile selects no applications")
        assert not other.get("configuration_groups") and other.get("configuration_includes") == tested, (
            f"{profile_path.name}: a test profile selects only the configurations it tests")
    else:
        assert "wireguard" in other.get("configuration_groups", []), (
            f"{profile_path.name}: every installation includes the wireguard group")
    if other["identity"]["operating_system"] == "windows" and test_of is None:
        assert "windows-base" in other["configuration_groups"], (
            f"{profile_path.name}: every Windows installation includes the windows-base group")
    assert set(other.get("configuration_settings", {})) <= configurations.keys(), profile_path.name
    # The rules of schemas/profile.schema.json, then a full plan: a profile
    # that cannot be built must not pass validation.
    name, identity = profile_path.name, other["identity"]
    assert other["schema_version"] == 1 and other["id"] == profile_path.stem, name
    assert re.fullmatch(r"[a-z0-9-]+", other["id"]), name
    assert identity["operating_system"] in {"macos", "windows", "linux"}, (name, identity["operating_system"])
    assert identity["architecture"] in {"arm64", "x64", "x86"}, (name, identity["architecture"])
    assert isinstance(identity["hostname"], str) and identity["hostname"], name
    if identity["operating_system"] == "windows":
        # Windows 11 exists only for these, and NetBIOS names end at 15 characters.
        assert identity["architecture"] != "x86" and len(identity["hostname"]) <= 15, name
    for key in ("application_groups", "application_includes", "application_excludes",
                "configuration_groups", "configuration_includes", "configuration_excludes"):
        assert all(isinstance(item, str) for item in other.get(key, [])), (name, key)
    app_ids, config_ids, config_defs, app_sources, config_sources = (
        build.resolve_machine_selections_with_sources(other))
    plan = build.build_execution_plan(
        other["id"], identity["operating_system"], app_ids, config_ids, config_defs,
        applications, verification, app_sources, config_sources)
    for node in plan["nodes"]:
        if node["type"] == "application":
            assert node["target"], f"{name}: {node['name']} has no {identity['operating_system']} target"
assert (ROOT / "config/ssh/extended.conf").is_file()
assert configurations["bash.example"]["macos"]["kind"] == "bash-profile-snippet"
assert configurations["zsh.example"]["macos"]["kind"] == "zsh-profile-snippet"
assert (ROOT / "config/unix/bash/profile/example.sh").is_file()
assert (ROOT / "config/unix/zsh/profile/example.zsh").is_file()
# The Dock order is the operator's to edit or drop, so it is not fixed here.
assert set(profile["configuration_includes"]) - {"desktop.pinned-apps"} == {
    "bash.example", "power.always-on", "smb.storage", "ssh.authorized_keys", "ssh.config",
    "ssh.remote-login", "zsh.example",
}
assert configurations["power.always-on"]["macos"] == {
    "kind": "power-settings", "settings": {"sleep": 0, "womp": 1, "autorestart": 1},
}
for app_id, definition in applications.items():
    for platform, required in definition.get("requires_configurations", {}).items():
        for config_id in required:
            assert configurations[config_id].get(platform), (app_id, platform, config_id)
# A kind names an intent; every OS that lists a configuration uses the same kind.
for config_id, definition in configurations.items():
    kinds = {spec.get("kind") for platform, spec in definition.items()
             if platform != "common" and isinstance(spec, dict)}
    assert len(kinds) <= 1, f"{config_id} uses different kinds per OS: {sorted(map(str, kinds))}"
    assert not any(str(kind).startswith(("macos-", "windows-", "linux-")) for kind in kinds), (
        f"{config_id}: kinds name intents, not platforms")
assert configurations["ssh.remote-login"]["macos"] == {
    "kind": "remote-login",
    "requires": {"readiness_checks": ["filevault.unattended-boot"]},
}
assert configurations["filevault.unattended-boot"]["macos"]["advisory"] is True
print(
    f"PASS: YAML catalogs loaded; {len(applications)} logical apps; "
    f"{len(configurations)} configuration payloads."
)
