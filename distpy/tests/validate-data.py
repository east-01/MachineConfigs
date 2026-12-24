#!/usr/bin/env python3
"""Validate unified configuration catalogs and build every machine profile."""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "distpy"))
import build  # noqa: E402

configurations, groups = build.load_configuration_catalogs()
build.sources.load_roots(ROOT)
assert configurations, "catalog/configs/ must contain configuration catalogs."
for path in sorted((ROOT / "catalog/configs").rglob("*.yaml")):
    entries = build.load_yaml(path)["configurations"]
    assert list(entries) == sorted(entries), f"Configuration IDs must be alphabetized in {path.name}."
for group, members in groups.items():
    assert set(members) <= configurations.keys(), f"Unknown configuration in group {group}."

effective = build.apply_configuration_layers(configurations, {})
for config_id, definition in configurations.items():
    assert isinstance(config_id, str) and "." in config_id, config_id
    assert isinstance(definition, dict) and set(definition) <= {"common", *build.PLATFORMS}, config_id
    kinds = set()
    for platform in build.PLATFORMS:
        if platform not in definition:
            continue
        spec = effective[config_id][platform]
        assert isinstance(spec, dict) and isinstance(spec.get("kind"), str) and spec["kind"], (
            config_id, platform)
        kinds.add(spec["kind"])
        assert not {"depends_on", "requires_configurations", "check"} & spec.keys(), (config_id, platform)
        build.validate_configuration_spec(platform, config_id, spec)
        requirements = spec.get("requires", [])
        assert len(requirements) == len(set(requirements)), (config_id, platform, "duplicate requires")
        for dependency in requirements:
            assert dependency in configurations, (config_id, platform, dependency)
            assert isinstance(effective[dependency].get(platform), dict), (
                config_id, platform, dependency, "requirement has no matching OS block")
        source = spec.get("source")
        if isinstance(source, dict) and source["type"] == "repo-file":
            build.sources.source_files(ROOT, source)
        assert isinstance(spec.get("advisory", False), bool), (config_id, platform)
        if spec["kind"].endswith("-profile-snippet"):
            loader_kind = spec["kind"].removesuffix("-snippet") + "-loader"
            assert sum(effective[dep][platform]["kind"] == loader_kind for dep in requirements) == 1, (
                config_id, platform, "snippet must require its shell loader")
        if spec["kind"] == "path-item" and platform != "windows":
            assert any(effective[dep][platform]["kind"].endswith("-profile-loader") for dep in requirements), (
                config_id, platform, "path-item requires a shell loader")
        if (platform, spec["kind"]) in build.CONSUMERS and spec["kind"] not in {
            # Pin lists come from the profile; profiles that use them are built below.
            "package", "os-app", "pinned-apps", "explorer-pins", "desktop-wallpaper",
        } and not spec["kind"].endswith(("-profile-loader", "-profile-snippet")):
            if build.CONSUMERS[(platform, spec["kind"])].get("section") == "Readiness checks":
                build.readiness_args(config_id, spec, platform, effective)
            else:
                build.consumer_args(platform, config_id, spec, effective)
    assert len(kinds) == 1, f"{config_id} must have one kind across its OS blocks: {kinds}"
    assert not any(kind.startswith(("macos-", "windows-", "linux-")) for kind in kinds), (
        f"{config_id}: kinds name intents, not platforms")

# Detect cycles even in configurations no current profile selects.
for platform in build.PLATFORMS:
    build.topological_order({
        identifier: {"depends_on": definition[platform].get("requires", [])}
        for identifier, definition in effective.items() if platform in definition
    })

for profile_path in sorted((ROOT / "profiles").glob("*.json")):
    profile_text = profile_path.read_text(encoding="utf-8")
    if profile_text.strip() == "TODO":
        # Retired profile placeholders are not profile documents.
        continue
    profile = json.loads(profile_text)
    name, identity = profile_path.name, profile["identity"]
    assert profile["schema_version"] == 2 and profile["id"] == profile_path.stem, name
    assert re.fullmatch(r"[a-z0-9-]+", profile["id"]), name
    assert identity["operating_system"] in build.PLATFORMS, name
    assert identity["architecture"] in {"arm64", "x64", "x86"}, name
    assert isinstance(identity["hostname"], str) and identity["hostname"], name
    assert isinstance(profile.get("partial_profile", False), bool), name
    assert not {"application_groups", "application_includes", "application_excludes"} & profile.keys(), name
    if identity["operating_system"] == "windows":
        assert identity["architecture"] != "x86" and len(identity["hostname"]) <= 15, name
    for key in ("configuration_groups", "configuration_includes", "configuration_excludes"):
        assert isinstance(profile.get(key, []), list), (name, key)
        assert all(isinstance(item, str) for item in profile.get(key, [])), (name, key)
    assert set(profile.get("configuration_settings", {})) <= configurations.keys(), name
    # The shared resolver below validates test-profile subjects and their
    # exact requires closure, including exclusions and derived pin nodes.
    if profile.get("test_profile_for") is None and not profile.get("partial_profile", False):
        assert "wireguard" in profile.get("configuration_groups", []), name
        if identity["operating_system"] == "windows":
            assert "windows-base" in profile.get("configuration_groups", []), name
    identifiers, definitions, sources = build.resolve_machine_selections_with_sources(profile)
    plan = build.build_execution_plan(
        profile["id"], identity["operating_system"], identifiers, definitions, sources)
    assert plan["schema_version"] == 3 and all("type" not in node for node in plan["nodes"]), name

print(f"PASS: YAML catalogs and profiles validated; {len(configurations)} configurations.")
