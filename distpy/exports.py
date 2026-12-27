"""Build-time half of export: one folder for both directions.

An `export:` block names the local files; the effective root/path is the one
install reads from. See docs/specs/export.md.
"""
import re
import stat
from pathlib import Path, PureWindowsPath

import sources

STORE_KIND = "export-store"
RECORD_ROOT = "machine-secrets"
RECORD_FOLDER = "exports"
# (platform, kind) -> what that kind's export may and must do.
#   always_unique: the data is secret, so the path must be machine-specific
#   required:      install cannot work without the exported files
#   private_key:   the key is not a file; the adapter reads it from the running tunnel
KINDS = {
    ("windows", "ssh-identity"): {"always_unique": True, "required": True},
    ("windows", "wireguard-client-tunnel"): {"always_unique": True, "private_key": True},
    ("windows", "managed-file"): {},
}
LOCAL_PATH = re.compile(
    r"(?:%(?:USERPROFILE|APPDATA|LOCALAPPDATA|ProgramData)%|[A-Za-z]:)(?:\\[^\\/:*?\"<>|%\x00-\x1f]+)+",
    re.IGNORECASE)
FILE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def valid_local_path(value) -> bool:
    # No part ends in a dot or space: that also covers '.' and '..'.
    return (isinstance(value, str) and bool(LOCAL_PATH.fullmatch(value))
            and not any(part.endswith((".", " ")) for part in value.split("\\")))


def _file_name(value) -> bool:
    return isinstance(value, str) and bool(FILE_NAME.fullmatch(value)) and not value.endswith(".")


def validate(platform: str, config_id: str, spec: dict) -> None:
    """Shape only. Machine-specific paths need a profile; see effective_locations."""
    block = spec.get("export")
    if block is None:
        if "export_path" in spec:
            raise ValueError(f"Configuration '{config_id}' sets export_path but has no export block.")
        return
    kind = spec.get("kind")
    rules = KINDS.get((platform, kind))
    if rules is None:
        raise ValueError(f"Configuration '{config_id}': kind '{kind}' has no {platform} export implementation.")
    where = f"Configuration '{config_id}' export"
    if not isinstance(block, dict) or block.keys() - {"unique", "from", "files", "root", "path", "private_key"}:
        raise ValueError(f"{where} has unknown fields.")
    if (not isinstance(block.get("unique", False), bool)
            or (rules.get("always_unique") and block.get("unique") is not True)):
        raise ValueError(f"{where} must set unique: true.")
    if kind == "managed-file":
        if block.keys() - {"unique"}:
            raise ValueError(f"{where} takes only unique: source and destination already name both ends.")
    else:
        names = block.get("files")
        if not valid_local_path(block.get("from")):
            raise ValueError(f"{where} needs a safe absolute 'from' folder.")
        if not isinstance(names, list) or not names:
            raise ValueError(f"{where} needs a list of plain file names.")
        every = names + ([block["private_key"]] if "private_key" in block else [])
        if not all(map(_file_name, every)) or len({name.lower() for name in every}) != len(every):
            raise ValueError(f"{where} has an invalid or repeated file name.")
        if bool(rules.get("private_key")) != ("private_key" in block):
            raise ValueError(f"{where}: private_key belongs to, and is required by, wireguard-client-tunnel.")
        if kind == "ssh-identity":
            identity = spec.get("identity", "id_ed25519")
            if names != [identity, f"{identity}.pub"]:
                raise ValueError(f"{where} files must be the identity and its .pub.")
        if kind == "wireguard-client-tunnel" and names != [f"{spec.get('tunnel_name')}.client.json"]:
            raise ValueError(f"{where} files must be the tunnel's client record.")
    source = spec.get("source")
    if isinstance(source, dict) and source.get("type") == "external-file":
        if {"root", "path"} & block.keys() or "export_path" in spec:
            raise ValueError(f"{where} uses the source's root and path; it cannot name another.")
    else:
        sources.validate_source({"type": "external-file", "root": block.get("root"),
                                 "path": spec.get("export_path", block.get("path"))})


def location(spec: dict) -> dict:
    """The external-file location that both export and install use."""
    block, source = spec["export"], spec.get("source")
    if isinstance(source, dict) and source.get("type") == "external-file":
        return {**source, "path": spec.get("source_path", source["path"])}
    return {"type": "external-file", "root": block["root"], "path": spec.get("export_path", block["path"])}


def files(spec: dict) -> list:
    """Exactly the exported files, never a whole folder.

    A folder copy would also bundle backup/, which holds earlier private keys.
    """
    where = location(spec)
    if spec["kind"] == "managed-file":
        return [where]
    block = spec["export"]
    names = block["files"] + ([block["private_key"]] if "private_key" in block else [])
    return [{**where, "path": f"{where['path']}/{name}"} for name in names]


def is_required(spec: dict) -> bool:
    """Install cannot work without the saved files."""
    return (bool(KINDS.get(("windows", spec.get("kind")), {}).get("required"))
            and spec.get("mode", "existing") != "generate")


def holds_secret(spec: dict) -> bool:
    return bool(KINDS.get(("windows", spec.get("kind")), {}).get("always_unique"))


def saved_files(repo: Path, config_id: str, spec: dict, before_export: bool = False) -> list:
    return saved_files_at(sources.resolve_root(repo, location(spec)), config_id, spec, before_export)


def saved_files_at(base: Path, config_id: str, spec: dict, before_export: bool) -> list:
    """The files to bundle: all of them, or none when nothing was exported yet."""
    wanted, found = files(spec), []
    checked = set()
    for item in wanted:
        _, info = sources.inspect_source(base, item, checked)
        if info is None:
            continue
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f"Export location is not a file: {sources.bundle_path(item)}")
        found.append(item)
    if found and len(found) != len(wanted):
        missing = [sources.bundle_path(item) for item in wanted if item not in found]
        raise ValueError(f"'{config_id}' is only partly exported; missing {', '.join(missing)}. Run -Export again.")
    if not found and not before_export and is_required(spec):
        raise ValueError(
            f"Source does not exist: {sources.bundle_path(location(spec))}. To build the bundle that will "
            "export it from the machine, add -BeforeExport (--before-export).")
    return found


def active(config_ids, config_defs, platform: str) -> list:
    """Exporting configurations. Exporting is on when the profile selects an export store."""
    specs = {key: config_defs.get(key, {}).get(platform) or {} for key in config_ids}
    if not any(spec.get("kind") == STORE_KIND for spec in specs.values()):
        return []
    return sorted(key for key, spec in specs.items() if "export" in spec)


def effective_locations(config_ids, config_defs, platform: str) -> dict:
    """{id: (root, path)} of the unique exports; refuses the catalog's placeholder."""
    found = {}
    for key in active(config_ids, config_defs, platform):
        spec = config_defs[key][platform]
        if not spec["export"].get("unique"):
            continue
        where = location(spec)
        parts = where["path"].lower().split("/")
        if "default" in parts:
            external = (spec.get("source") or {}).get("type") == "external-file"
            raise ValueError(
                f"'{key}' exports data unique to one machine: set {'source_path' if external else 'export_path'} "
                f"for it in the profile's configuration_settings (now '{where['path']}').")
        if where["root"] == RECORD_ROOT and parts[0] == RECORD_FOLDER:
            raise ValueError(f"'{key}' cannot export into the export-record folder.")
        found[key] = (where["root"], where["path"])
    return found


def check_unique(per_profile: dict) -> None:
    """per_profile: {profile: effective_locations}. No two may be equal or nested."""
    entries = [(profile, key, root, path.lower() + "/")
               for profile, found in sorted(per_profile.items())
               for key, (root, path) in sorted(found.items())]
    for index, (profile, key, root, path) in enumerate(entries):
        for other, other_key, other_root, other_path in entries[index + 1:]:
            if root == other_root and (path.startswith(other_path) or other_path.startswith(path)):
                raise ValueError(
                    f"'{key}' in profile {profile} and '{other_key}' in profile {other} share the export path "
                    f"{root}/{path.rstrip('/')}; unique exports need their own.")


def target_roots(repo: Path, hostname: str, names) -> dict:
    machines = sources.load_roots(repo)["machines"]
    machine = next((value for key, value in machines.items() if key.lower() == hostname.lower()), {})
    result = {}
    for name in sorted(set(names) | {RECORD_ROOT}):
        folder = machine.get("roots", {}).get(name)
        if not folder or not PureWindowsPath(folder).is_absolute():
            raise ValueError(f"Export needs target {hostname!r}, root {name!r} in distpy/source-roots.json.")
        result[name] = folder
    return result


def add_to_plan(nodes: dict, config_defs: dict, platform: str, repo: Path, hostname) -> None:
    stores = sorted(key for key, node in nodes.items() if node["kind"] == STORE_KIND)
    if not stores:
        return
    if len(stores) != 1:
        raise ValueError("A profile selects at most one export store.")
    if not hostname:
        raise ValueError("Export needs the target's hostname.")
    exporting = active(list(nodes), config_defs, platform)
    where = {key: location(config_defs[key][platform]) for key in exporting}
    nodes[stores[0]]["roots"] = target_roots(repo, hostname, [item["root"] for item in where.values()])
    for key in exporting:
        spec = config_defs[key][platform]
        block, path = spec["export"], where[key]["path"]
        folder, names = block.get("from"), block.get("files")
        if spec["kind"] == "managed-file":
            folder, name = spec["destination"].rsplit("\\", 1)
            path, _, saved_as = path.rpartition("/")
            if not path or saved_as.lower() != name.lower():
                raise ValueError(f"'{key}' needs a source inside a folder, named like its destination ({name}).")
            names = [name]
        data = {"root": where[key]["root"], "path": path, "from": folder, "files": list(names),
                "unique": bool(block.get("unique"))}
        if "private_key" in block:
            data["private_key"] = block["private_key"]
        if spec["kind"] == "ssh-identity" and spec.get("mode", "existing") == "generate":
            data["hint"] = f'set "{key}" to "mode": "existing" in the profile before building the reinstall bundle'
        nodes[key]["export"] = data
        # Never depends_on: the tunnel is itself a prerequisite of the share.
        nodes[key]["export_depends_on"] = [stores[0]]
