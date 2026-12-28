"""Translate reviewed configuration intent to the bundled extfd prepared API."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
import shlex
import sys
from typing import Optional

from .model import CONVERGED, DRIFT, FAILED, MISSING, WARNING, Result
from . import extfd_release
from .extfd_release import RUNTIME_FILES, VERSION

RUNTIME = Path(__file__).resolve().parents[3] / "config/shared/extfd"
if any(not (RUNTIME / name).is_file() or (RUNTIME / name).is_symlink() for name in RUNTIME_FILES):
    raise ImportError("incomplete bundled extfd runtime")
sys.path.insert(0, str(RUNTIME))
try:
    import extfd
    import extfd_api as api
    import extfd_content as content
    import extfd_fs as fs
    import extfd_store as storage
finally:
    sys.path.pop(0)

SYSTEM = {"managed-directory", "systemd-units", "systemd-dropins"}
USER = {"bin-script", "managed-file", "external-directory", "unison-profiles", "ssh-config",
        "powershell-profile-snippet", "bash-profile-snippet", "zsh-profile-snippet"}
HEADER = b"# Managed by MachineConfigs; edit the source payload instead.\n"


def compatible() -> None:
    """Reject another installation or API before opening the registry."""
    modules = (extfd, api, content, fs, storage, sys.modules["extfd_deploy"])
    if fs.WINDOWS:
        modules += (fs.win,)
    if (extfd.VERSION != VERSION or api.API_VERSION != 1 or
            (RUNTIME / "VERSION").read_text(encoding="ascii").strip() != VERSION or
            any(Path(m.__file__).resolve().parent != RUNTIME for m in modules)):
        raise ValueError("incompatible extfd runtime; rebuild the distribution")


def validate_release(root: Path, plan: dict) -> None:
    """Check the bundled runtime and plan before any operation or consent."""
    compatible()
    manifest = extfd_release.verify(root)
    if (plan.get("extfd_version") != VERSION or manifest.get("extfd_version") != VERSION
            or manifest.get("profile") != plan["profile"] or manifest.get("platform") != plan["platform"]):
        raise ValueError("incompatible extfd release or profile")
    for owner in ("user", "system"):
        ids = [rid for node in plan["nodes"] if node.get("supported")
               for rid in scoped_ids(plan["platform"], node, owner)]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate extfd identity")


def scope(platform: str, node: dict) -> Optional[str]:
    """Keep privileged file nodes out of the user registry."""
    kind = node["kind"]
    if platform == "linux" and kind in SYSTEM | {"managed-file"}:
        return "system"
    if kind in USER or (kind == "path-item" and platform != "windows"):
        return "user"
    return None


def resource_id(node: dict) -> str:
    """Preserve catalog IDs except where a stable logical role spans targets."""
    key = node["id"]
    if key == "agents.configs":
        key = "agentconfigs"
    elif key in {"serverbackups.golth-policy", "serverbackups.talos-policy"}:
        key = "serverbackups.policy"
    elif node["kind"] == "bin-script":
        key = "scripts." + node["args"][1]
    rid = "machineconfigs." + key
    storage.identifier(rid)
    return rid


def identities(node: dict) -> list[str]:
    """Resolve all independent destinations without touching any source."""
    rid = resource_id(node)
    kind = node["kind"]
    if kind == "bin-script":
        return [rid, rid + ".shim"]
    if kind == "path-item":
        return [rid + "." + item["source"].rsplit(".", 1)[1] for item in node["path_members"]]
    if kind in {"systemd-units", "systemd-dropins"}:
        return [rid + "." + name.encode("utf-8").hex() for name in node["args"][1].split(",")]
    return [rid]


def scoped_ids(platform: str, node: dict, owner: str) -> list[str]:
    """Specialized secure-file consumers register one supplied file per field."""
    if scope(platform, node) == owner:
        return identities(node)
    if owner == "system" and node["kind"] == "onepassword-secure-files":
        return [resource_id(node) + "." + field for field in json.loads(node["args"][0])["files"]]
    return []


def stage(root: Path, relative: str, tree: bool = False, exclude: tuple = ()) -> content.Stage:
    """Read only declared bundle bytes and validate the manifest before pinning."""
    if not relative or not all(fs.component(p) for p in relative.split("/")):
        raise ValueError("unsafe bundle source")
    data = content.stage_source(root / relative, tree, False, 30, exclude)
    manifest = root / "BUILD-MANIFEST.json"
    if manifest.is_file():
        entries = json.loads(manifest.read_bytes())["files"]
        names = {item["path"]: item["sha256"] for item in entries
                 if (item["path"].startswith(relative + "/") if tree else item["path"] == relative)}
        actual = {(relative + "/" + name if tree else relative): hashlib.sha256(value).hexdigest()
                  for name, value in data.files.items()}
        if actual != names:
            raise ValueError(f"bundle contents differ from manifest: {relative}")
    return data


def shim(platform: str, script: Path) -> bytes:
    """Use the bootstrapped interpreter, retaining argument and exit semantics."""
    if platform == "windows":
        base = Path(os.environ["LOCALAPPDATA"]) / "MachineConfigs"
        relative = str(script.relative_to(base)).replace("%", "%%")
        flags = "-I -S -B " if script.name == "extfd.py" else ""
        lines = ["@echo off", "setlocal DisableDelayedExpansion"]
        candidates = (("py", "py -3"), ("python3", "python3"), ("python", "python"))
        for label, python in candidates:
            lines.extend([f'{python} -c "import sys; sys.exit(0 if sys.version_info >= (3,9) else 1)" >nul 2>nul',
                          f"if not errorlevel 1 goto {label}"])
        lines.extend(["echo Python 3.9+ is required. 1>&2", "exit /b 2"])
        for label, python in candidates:
            lines.extend([":" + label, f'{python} {flags}"%~dp0..\\{relative}" %*', "exit /b %errorlevel%"])
        return ("\r\n".join(lines) + "\r\n").encode("utf-8")
    python = "/usr/bin/python3" if platform == "macos" else "python3"
    flags = "-I -S -B " if script.name == "extfd.py" else ""
    return f'#!/bin/sh\nexec {python} {flags}{shlex.quote(script.as_posix())} "$@"\n'.encode()


def user_requests(root: Path, platform: str, node: dict) -> list[api.Request]:
    """Prepare user mappings, including transformed fragments and generated shims."""
    compatible()
    ids = identities(node)
    args, kind = node.get("args", []), node["kind"]
    home = Path.home()
    windows = platform == "windows"
    base = Path(os.environ["LOCALAPPDATA"]) / "MachineConfigs" if windows else home / ".config/machineconfigs"
    private = {"acl": True} if fs.WINDOWS else {"mode": 0o600}

    def make(rid: str, dest: Path, data: Optional[content.Stage], *, tree: bool = False,
             live: bool = False, executable: bool = False) -> api.Request:
        """Translate file metadata without storing transient source paths."""
        policies = dict(private)
        if not fs.WINDOWS and executable:
            policies["mode"] = 0o700
        if tree:
            # Propagating a new inheritable DACL through an existing tree can
            # change unrelated children (including Unison archives). Retain it.
            if fs.WINDOWS:
                policies["acl"] = False
                policies["file_acl"] = True
            else:
                policies["dir_mode"] = 0o700
            policies["exclude"] = node.get("exclude", [])
            if kind == "external-directory":
                policies["policy"] = "prune"
        source = Path(node["runtime_source"]) if live else None
        config = api.configuration(dest, kind="directory" if tree else "file",
                                   delivery="live" if live else "snapshot", source=source, **policies)
        return api.Request(rid, config, data)

    if kind == "path-item":
        return [make(rid, base / rid.rsplit(".", 1)[1] / "snippets" / (node["id"] + ".snippet"),
                     stage(root, member["source"])) for rid, member in zip(ids, node["path_members"])]
    live = bool(node.get("runtime_source"))
    tree = kind in {"external-directory", "unison-profiles"} or (kind == "bin-script" and bool(args[2]))
    if kind == "managed-file" and live and not (root / args[0]).exists():
        raise ValueError("saved copy unavailable; existing destination retained")
    data = stage(root, args[0], tree, tuple(node.get("exclude", ("__pycache__", "*.pyc") if tree else ())))
    if kind == "bin-script":
        source, command, entry = args
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", command) or (entry and entry not in data.files):
            raise ValueError("invalid bundled command entry")
        scripts = base / ("Scripts" if windows else "scripts") / command
        script = scripts / (entry or Path(source).name)
        launcher = base / "bin" / (command + (".cmd" if windows else ""))
        payload = make(ids[0], scripts if tree else script, data, tree=tree, live=live, executable=True)
        if "release_source" in node:
            if (node["id"] != "extfd.command" or args != ["config/shared/extfd", "extfd", "extfd.py"]
                    or live or content.release_version(data) != VERSION):
                raise ValueError("invalid extfd release enrollment")
            # The publisher is used by standalone updates only. mcfg always
            # supplies the reviewed bundle; extfd retains a newer accepted pin.
            payload.config["source"] = str(fs.absolute(node["release_source"]))
            data.release = True
        return [payload,
                make(ids[1], launcher, content.Stage({".": shim(platform, script)}), executable=True)]
    if kind == "external-directory":
        if not data.files:
            raise ValueError("empty AgentConfigs bundle")
        from . import agentconfigs
        dest = agentconfigs.destination(platform, node)
    elif kind == "unison-profiles":
        dest = home / ".unison"
        if not data.files:
            raise ValueError("empty Unison profiles bundle")
    elif kind == "managed-file":
        dest = Path(os.path.expandvars(args[1]))
        if "%" in str(dest):
            raise ValueError("unresolved destination")
    elif kind == "ssh-config":
        dest = home / ".ssh/config.d/machineconfigs-extended.conf"
        original = data.files["."]
        if windows:
            original = original.decode("utf-8-sig").encode("utf-8")
        data = content.Stage({".": HEADER + original})
    elif kind.endswith("-profile-snippet"):
        shell = kind.split("-")[0]
        dest = (base / "PowerShell/Snippets" / (node["id"] + ".snippet.ps1") if windows
                else base / shell / "snippets" / (node["id"] + ".snippet"))
    else:
        raise ValueError("unsupported user mapping")
    return [make(ids[0], dest, data, tree=tree, live=live)]


def optional_destination(root: Path, node: dict, manifest: dict) -> Optional[Path]:
    """Recognize an optional Windows export only when both inventories and disk omit it."""
    if node["kind"] != "managed-file" or not node.get("runtime_source") or not node.get("export"):
        return None
    source, target = node["args"]
    export = node["export"]
    name, = export["files"]
    if (source != f"external/{export['root']}/{export['path']}/{name}"
            or PureWindowsPath(target) != PureWindowsPath(export["from"]) / name
            or not all(fs.component(part) for part in source.split("/"))):
        raise ValueError("inconsistent plan mapping")
    present = fs.inspect(root / source, False) is not None
    if any(row["path"] == source for row in manifest["files"]):
        if not present:
            raise ValueError("manifest-listed file missing")
        return None
    if source in manifest["configuration_files"]:
        raise ValueError("missing manifest checksum")
    if present:
        raise ValueError("unlisted file present in bundle")
    destination = os.path.expandvars(target)
    if "%" in destination:
        raise ValueError("unresolved destination")
    return fs.absolute(destination)


def missing_export(node: dict, destination: Path) -> Result:
    """Never infer ownership from local bytes or retire mappings on an incomplete export."""
    store = storage.Store(False)
    with store.open(False):
        local = fs.inspect_local(destination, False, False)
        record = fs.inspect_local(Path(str(destination) + ".sha256"), False, False)
        if local or record or resource_id(node) in store.entries:
            return Result(MISSING, "Saved copy unavailable; local evidence retained. "
                          "Review the existing settings and export or restore a saved copy before rebuilding.")
    return Result(WARNING, f"No optional export of {destination.name} in this bundle; "
                  "nothing deployed. Export the settings and rebuild when available.", verified=True)


def describe_changes(row: dict, destination: Optional[Path]) -> str:
    """Summarize routine work; always identify conflicts and removals individually."""
    groups = {}
    for item in row["items"]:
        member = item["member"]
        label = (destination.name if destination else row["id"]) if member == "." else member
        groups.setdefault(item["action"], []).append(label)
    applied = row["status"] in ("applied", "restored")
    verbs = {
        "metadata": ("Adjust permissions on", "Adjusted permissions on"),
        "mkdir": ("Create", "Created"), "install": ("Install", "Installed"),
        "update": ("Update", "Updated"), "adopt": ("Record baseline for", "Recorded baseline for"),
        "prune": ("Remove obsolete file", "Removed obsolete file"),
        "forget": ("Forget absent file", "Forgot absent file"),
        "modified-prune": ("Cannot remove edited file", "Cannot remove edited file"),
        "drift": ("Local edits in", "Replaced"), "conflict": ("Conflict in", "Replaced"),
        "unknown": ("Unknown origin for", "Replaced"),
    }
    changes = []
    for action, names in groups.items():
        verb = verbs.get(action, (action, action))[applied]
        if len(names) > 2 and action in ("mkdir", "install", "update", "metadata", "adopt"):
            unit = {"mkdir": "directories", "metadata": "items"}.get(action, "files")
            changes.append(f"{verb} {len(names)} {unit}")
        else:
            changes.append(f"{verb} {', '.join(name if name.isprintable() else repr(name) for name in names)}")
    return "; ".join(changes) or row["status"]


def translate(report: dict, requests=()) -> Result:
    """Preserve review evidence and backup receipts without exposing payloads."""
    status = {"pending": MISSING, "current": CONVERGED, "applied": CONVERGED,
              "conflict": DRIFT, "blocked": DRIFT, "failed": FAILED}[report["status"]]
    destinations = {req.rid: Path(req.config["destination"]) for req in requests}
    details, operations = [], []
    for row in report["results"]:
        message = describe_changes(row, destinations.get(row["id"]))
        operations.append({"id": row["id"], "status": row["status"],
                           "items": [{"action": i["action"], "member": i["member"]} for i in row["items"]],
                           "backups": row.get("backups", [])})
        if row.get("interrupted"):
            message += "; interrupted transaction"
        if row.get("backups"):
            message += "; backup versions " + ", ".join(row["backups"])
        if message != "current":
            details.append(message)
    if not details:
        details.append({"current": "Verified by extfd", "pending": "Refresh registration",
                        "applied": "Updated registration"}.get(report["status"], report["status"]))
    if report.get("activation"):
        details.append(report["activation"])
    return Result(status, "; ".join(details), review=report.get("review"), operations=operations,
                  replaceable=report["status"] != "blocked",
                  verified=report["status"] in ("applied", "current"))


def system_requests(root: Path, node: dict) -> list[api.Request]:
    """Derive every privileged target and payload solely from the reviewed plan."""
    compatible()
    if "runtime_source" in node or scope("linux", node) != "system":
        raise ValueError("unsupported privileged resource")
    args, kind = node["args"], node["kind"]
    ids = identities(node)
    if kind == "managed-directory":
        path, owner, group, mode, policy = args
        if (owner, group) != ("root", "root") or policy not in ("strict", "preserve"):
            raise ValueError("invalid directory ownership")
        config = api.configuration(Path(path), kind="metadata", delivery="none", uid=0, gid=0,
                                   dir_mode=int(mode, 8), preserve=policy == "preserve")
        return [api.Request(ids[0], config)]
    if kind == "managed-file":
        source, target, mode, owner, group = args
        if (owner, group) != ("root", "root"):
            raise ValueError("root ownership required")
        files = [(source, Path(target), int(mode, 8))]
    else:
        files = []
        for name in args[1].split(","):
            if not re.fullmatch(r"[a-zA-Z0-9_@.-]+\.[a-z]+", name):
                raise ValueError("invalid unit filename")
            suffix = name if kind == "systemd-units" else name + ".d/machineconfigs-metrics.conf"
            files.append((args[0] + "/" + suffix, Path("/etc/systemd/system") / suffix, 0o644))
    return [api.Request(rid, api.configuration(target, mode=mode, uid=0, gid=0), stage(root, source))
            for rid, (source, target, mode) in zip(ids, files)]


def user_operation(root: Path, platform: str, node: dict, writing: bool,
                   approval: Optional[str] = None) -> Result:
    """Run the bundled engine directly under the current Python interpreter."""
    try:
        if platform == "windows" and node["kind"] == "managed-file" and node.get("export"):
            manifest = json.loads((root / "BUILD-MANIFEST.json").read_bytes())
            destination = optional_destination(root, node, manifest)
            if destination is not None:
                return missing_export(node, destination)
        requests = user_requests(root, platform, node)
        if node["kind"] == "external-directory":
            from . import agentconfigs
            result = agentconfigs.relocate(root, platform, node, requests[0], writing, approval)
            if result is not None:
                return result
        if fs.WINDOWS and platform == "windows" and node["kind"] == "ssh-config" and node["id"] == "ssh.config":
            from . import ssh_owner
            result = ssh_owner.repair(requests[0], writing, approval)
            if result is not None:
                return result
        return translate(api.converge(requests, writing=writing, approval=approval), requests)
    except (ValueError, OSError, fs.Refused) as error:
        return Result(FAILED, f"extfd {node['id']}: {error}; check extfd status and history before retrying")


def complete_selection(plan: dict, manifest: dict) -> bool:
    """Neither missing inputs nor a partial profile imply deselection."""
    return (plan.get("complete_selection") is True and manifest.get("partial") is False
            and not (manifest.get("before_export") or manifest.get("offline") or manifest.get("omitted_payloads"))
            and manifest.get("extfd_version") == plan.get("extfd_version") == VERSION
            and bool(plan["nodes"]) and set(manifest["configurations"]) == {n["id"] for n in plan["nodes"]}
            and all(node["supported"] for node in plan["nodes"]))


def desired(plan: dict, system: bool) -> set[str]:
    """Include confidential supplied mappings in the protected scope only."""
    owner = "system" if system else "user"
    return {rid for node in plan["nodes"] if not node.get("export_only")
            for rid in scoped_ids(plan["platform"], node, owner)}


def reconcile(root: Path, plan: dict, reports: list, writing: bool, adapter=None) -> Result:
    """Retire only an exact owner's obsolete mappings after a verified full run."""
    compatible()
    manifest = json.loads((root / "BUILD-MANIFEST.json").read_bytes())
    if not complete_selection(plan, manifest):
        return Result(CONVERGED, "Incomplete selection: registrations retained")
    nodes = [n for n in plan["nodes"] if not n.get("export_only")]
    complete = (len(reports) == len(nodes) and
                {r.id for r in reports if r.status == CONVERGED} == {n["id"] for n in nodes})
    retired = writing and complete
    wanted = desired(plan, False)
    obsolete = []
    if plan["platform"] == "linux":
        # Check both registries before either commit. Each writer rechecks its
        # own scope under lock; the two privilege scopes cannot commit atomically.
        if retired:
            store = storage.Store(False)
            with store.open(False):
                for rid in sorted(wanted):
                    api.verify_retained(store, rid)
                for rid, entry in store.entries.items():
                    if rid.startswith("machineconfigs.") and rid not in wanted and store.pending(entry):
                        raise ValueError("interrupted user deployment; resolve first")
        obsolete = adapter.system_reconcile(retired)
    obsolete.extend(api.retire("machineconfigs", wanted, writing=retired, require_current=True))
    if not obsolete:
        return Result(CONVERGED, "No obsolete mappings")
    return Result(CONVERGED if retired else MISSING,
                  ("Retired: " if retired else "Retained obsolete registrations: ") + ", ".join(obsolete))
