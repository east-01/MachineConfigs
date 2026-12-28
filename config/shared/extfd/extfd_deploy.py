"""Three-way comparison and resource-wide preflight, commit and recovery."""
from __future__ import annotations

from dataclasses import dataclass, field
import difflib
import hashlib
import hmac
from pathlib import Path
import sys
from typing import Optional

import extfd_content as content
import extfd_fs as fs
from extfd_fs import Refused
from extfd_store import Store, encode

CONFLICTS = {"drift", "conflict", "unknown"}
WRITES = {"install", "update", "restore"} | CONFLICTS


@dataclass
class Observation:
    """A verified local object; raw bytes never enter reports or review tokens."""

    digest: Optional[str] = None
    meta: Optional[dict] = None
    data: Optional[bytes] = field(default=None, repr=False)


def observe(path: Path, directory: bool, store: Store, secret: bool) -> Observation:
    """Read and validate a destination object without following links."""
    before = fs.inspect_local(path, directory, store.system)
    if not before:
        return Observation()
    meta = fs.metadata(path, before)
    if directory:
        meta.pop("mtime")
        return Observation(meta=meta)
    if before.st_size > content.LIMIT:
        raise Refused("destination exceeds backup limit")
    if fs.WINDOWS and fs.win.extra_streams(path):
        raise Refused("destination has alternate streams; manual review required")
    with path.open("rb") as stream:
        data = stream.read(before.st_size + 1)
    after = fs.inspect(path, False, store.system)
    if (not after or len(data) != before.st_size or before.st_ino != after.st_ino
            or fs.metadata(path, after) != meta):
        raise Refused("destination changed during inspection")
    return Observation(store.fingerprint(data, secret), meta, data)


def compare(source: str, current: Optional[str], previous: Optional[str]) -> str:
    """Classify content independently of metadata and replacement permission."""
    if current is None:
        return "install"
    if current == source:
        return "unchanged" if current == previous else "adopt"
    if previous is None:
        return "unknown"
    if current == previous:
        return "update"
    return "drift" if previous == source else "conflict"


def difference(before: bytes, after: bytes) -> str:
    """Produce a bounded UTF-8 diff or a binary summary."""
    if max(len(before), len(after)) > 128 * 1024 or b"\0" in before or b"\0" in after:
        return "binary or large content differs"
    try:
        old = before.decode().splitlines(keepends=True)
        new = after.decode().splitlines(keepends=True)
    except UnicodeDecodeError:
        return "binary content differs"
    return "".join(difflib.unified_diff(old, new, "installed", "requested"))


@dataclass
class Item:
    """One member of a fully inspected resource plan."""

    name: str
    path: Path
    directory: bool
    local: Observation
    action: str
    wanted: dict
    incoming: Optional[bytes] = field(default=None, repr=False)

    def report(self, diff: bool, secret: bool) -> dict:
        """Expose actionable classifications without revealing secret content."""
        result = {"member": self.name, "action": self.action}
        if diff and not secret and not self.directory and self.action in WRITES | {"prune"}:
            result["diff"] = difference(self.local.data or b"", self.incoming or b"")
        return result


class Deployment:
    """An in-memory plan bound to one locked registration and baseline."""

    def __init__(self, store: Store, rid: str, stage: content.Stage,
                 restore: Optional[dict] = None, *, initial: Optional[dict] = None):
        """Plan all members before considering any destructive action."""
        self.store = store
        self.rid = rid
        self.entry = store.entries[rid]
        self.config = self.entry["config"]
        self.secret = self.config["confidential"]
        self.root = Path(self.config["destination"])
        fs.inspect_local(self.root, self.config["kind"] != "file", store.system)
        self.state = store.baseline(self.entry) if initial is None else initial
        self.initial = initial is not None
        self.backups: list[str] = []
        self.restored = store.restored(self.entry)
        self.pending = store.pending(self.entry)
        self.restore = restore
        self.stage = stage
        self.items: list[Item] = []
        self.total = 0
        self.manifest = stage.fingerprints(store, self.secret)
        self.files = self.state["files"].copy()
        self.plan()
        history_change = (not self.state["revision"] or self.files != self.state["files"]
                          or bool(self.restored)
                          or self.state["directories"] != self.stage.directories)
        self.changed = ((not self.restore and history_change)
                        or any(item.action != "unchanged" for item in self.items))
        self.review = self.token()

    def add(self, name: str, directory: bool, removed: bool = False) -> None:
        """Inspect one member and choose a content or metadata action."""
        path = self.root if name == "." else self.root / name
        local = observe(path, directory, self.store, self.secret)
        if local.data:
            self.total += len(local.data)
            if self.total > content.LIMIT:
                raise Refused("destination tree exceeds backup limit")
        wanted = fs.desired(self.config, directory, local.meta)
        incoming = self.stage.files.get(name)
        previous = self.state["files"].get(name)
        if directory:
            action = "mkdir" if local.meta is None else "unchanged"
        elif removed:
            if local.meta is None:
                action = "forget"
            elif local.digest == previous:
                action = "prune"
            else:
                action = "modified-prune"
            self.files.pop(name)
        else:
            action = compare(self.manifest[name], local.digest, previous)
            if self.restore:
                wanted = self.restore["metadata"]
                if action in ("install", "update"):
                    action = "restore"
                elif action == "adopt":
                    action = "unchanged"
            else:
                self.files[name] = self.manifest[name]
        if local.meta and action in ("adopt", "unchanged") and not fs.matches(
                local.meta, wanted, directory, self.store.system):
            action = "metadata"
        if fs.WINDOWS and local.meta and action not in ("unchanged", "adopt"):
            if not fs.win.owned(local.meta["security"], self.store.system):
                raise Refused("cannot change foreign-owned Windows object")
            if directory and action == "metadata" and any(path.iterdir()):
                raise Refused("cannot propagate ACL changes through a populated directory")
        self.items.append(Item(name, path, directory, local, action, wanted, incoming))

    def plan(self) -> None:
        """Reject ambiguous trees and incomplete or unsafe pruning requests."""
        tree = self.config["kind"] == "directory"
        if self.config["kind"] != "file" and not self.restore:
            self.add(".", True)
        names = set(self.manifest) | set(self.stage.directories) | set(self.files)
        if len({fs.folded(name) for name in names}) != len(names):
            raise Refused("case or Unicode collision with managed membership")
        if set(self.files).intersection(self.stage.directories):
            raise Refused("file-to-directory transition requires manual review")
        if tree:
            self.check_spelling()
        for name in self.stage.directories:
            self.add(name, True)
        for name in sorted(self.manifest):
            self.add(name, False)
        if tree and self.config["policy"] == "prune" and not self.restore:
            obsolete = {name for name in self.files if name not in self.manifest
                        and not content.excluded(name, self.config.get("exclude", ()))}
            if obsolete and not self.manifest and not self.config["allow_empty_prune"]:
                raise Refused("empty source cannot authorize pruning")
            for name in sorted(obsolete):
                self.add(name, False, removed=True)
        if tree and not self.restore:
            for name in sorted(self.restored - set(self.manifest) - set(self.state["files"])):
                if fs.inspect(self.root / name, False, self.store.system):
                    raise Refused(f"restored member absent upstream: {name}; move it or review the source")

    def check_spelling(self) -> None:
        """Reject a differently spelled unmanaged alias at any managed level."""
        cache: dict[Path, dict[str, set[str]]] = {}
        members = set(self.manifest) | set(self.stage.directories)
        if self.config["policy"] == "prune" and not self.restore:
            members.update(self.files)
        for member in members:
            parent = self.root
            for part in member.split("/"):
                if parent not in cache:
                    cache[parent] = {}
                    if fs.inspect(parent, True, self.store.system):
                        for child in parent.iterdir():
                            cache[parent].setdefault(fs.folded(child.name), set()).add(child.name)
                if cache[parent].get(fs.folded(part), {part}) != {part}:
                    raise Refused("destination name collision")
                parent /= part

    def token(self) -> str:
        """Bind approval to the operation, configuration, manifest and observations."""
        observations = [[i.name, i.action, i.local.digest, i.local.meta] for i in self.items]
        identity = [self.config, None if self.initial else self.entry["generation"]]
        context = [self.store.system, self.rid, identity, self.state, self.restore, sorted(self.restored),
                   self.manifest, self.stage.directories, observations]
        return hashlib.sha256(encode(context)).hexdigest()

    def recheck(self, item: Item) -> None:
        """Invalidate approval if anything relevant changed since preflight."""
        if observe(item.path, item.directory, self.store, self.secret) != item.local:
            raise Refused("destination changed after inspection; review again")

    def execute(self, writing: bool, approval: Optional[str], prompt: bool, diff: bool) -> dict:
        """Return a plan or execute only an approved, conflict-free operation."""
        conflicts = [i for i in self.items if i.action in CONFLICTS]
        blocked = any(i.action == "modified-prune" for i in self.items)
        result = {"id": self.rid, "status": "current", "items": [
            item.report(diff, self.secret) for item in self.items if item.action != "unchanged"]}
        if self.pending:
            result["interrupted"] = self.pending
        if diff and self.secret:
            result["diff"] = "suppressed"
        if approval and (not conflicts or not hmac.compare_digest(self.review, approval)):
            raise Refused("stale or inapplicable authorization; review again")
        if blocked:
            return dict(result, status="blocked", error="modified files cannot be pruned")
        if conflicts:
            result["review"] = self.review
            result["backup"] = "disabled: confidential" if self.secret else "required"
            if writing and prompt and sys.stdin.isatty():
                for item in conflicts:
                    print(f"{self.rid}: {item.name!r}: {item.action}", file=sys.stderr)
                print(f"Backup: {result['backup']}. Replace these files? [yes/N] ",
                      file=sys.stderr, end="", flush=True)
                if sys.stdin.readline().strip() == "yes":
                    approval = self.review
            if not writing or not approval:
                return dict(result, status="conflict")
        if not self.changed and not self.pending:
            return result
        if not writing:
            return dict(result, status="pending")
        self.commit()
        return dict(result, status="restored" if self.restore else "applied", backups=self.backups)

    def commit(self) -> None:
        """Journal intent, back up all affected bytes, apply, verify, then publish."""
        store, entry = self.store, self.entry
        if self.stage.release:
            # The prepared API already published its pin. Standalone updates
            # reach this point only after conflict checks and any required consent.
            pinned = content.load_pin(store, entry)
            if pinned != self.stage:
                fs.require(pinned.release, "extfd release enrollment required")
                content.prefer_release(pinned, self.stage, bundle=False)
                entry, _ = store.registration(self.rid, self.config, True)
                store.write(store.path(entry, entry["pin"]), self.stage.document())
                store.entries[self.rid] = self.entry = entry
                store.commit()
            # Keep the entry point and version marker until the modules are ready.
            self.items.sort(key=lambda item: {"extfd.py": 1, "VERSION": 2}.get(item.name, 0))
        journal = store.path(entry, "transaction")
        store.write(journal, {"operation": "restore" if self.restore else "apply",
                              "revision": self.state["revision"], "time": content.now(),
                              "review": self.review})
        restored_path = store.path(entry, "restored")
        if self.restore and self.config["kind"] == "directory":
            absent = set(self.manifest) - set(self.state["files"])
            if absent:
                store.write(restored_path, {"members": sorted(self.restored | absent)})
        backed_up = False
        for item in self.items:
            if (not self.secret and item.local.data is not None
                    and item.action in WRITES | {"prune"}):
                self.backups.append(content.backup(store, entry, item.name, item.local.data, item.local.meta))
                backed_up = True
        for item in self.items:
            self.recheck(item)
        for item in self.items:
            self.apply_member(item)
        for item in self.items:
            self.verify(item)
        if not self.restore and self.changed:
            record = {"revision": self.state["revision"] + 1, "time": content.now(),
                      "members": len(self.files)}
            store.write(store.path(entry, "state"), {
                "revision": record["revision"], "time": record["time"],
                "files": self.files, "directories": self.stage.directories,
                "deployments": (self.state["deployments"] + [record])[-20:]})
        if self.restored and not self.restore:
            restored_path.unlink()
        if backed_up or self.pending:
            content.trim(store, entry)
        journal.unlink()
        fs.sync_directory(journal.parent)

    def apply_member(self, item: Item) -> None:
        """Apply a single verified action without recursively deleting anything."""
        system = self.store.system
        if item.action in ("unchanged", "adopt", "forget"):
            return
        self.recheck(item)
        if item.action == "prune":
            item.path.unlink()
            fs.sync_directory(item.path.parent)
        elif item.action == "mkdir":
            fs.parents(item.path.parent, system)
            fs.mkdir(item.path, system)
            fs.enforce(item.path, True, item.wanted, system)
        elif item.action == "metadata":
            fs.enforce(item.path, item.directory, item.wanted, system)
        elif item.action in WRITES and item.incoming is not None:
            fs.parents(item.path.parent, system)
            fs.atomic(item.path, item.incoming, system, item.wanted,
                      lambda: self.recheck(item), restore_time=bool(self.restore))
        else:
            raise Refused("unsupported action")

    def verify(self, item: Item) -> None:
        """Check every authoritative member before advancing deployment history."""
        actual = observe(item.path, item.directory, self.store, self.secret)
        if item.action in ("prune", "forget"):
            if actual.meta is not None:
                raise Refused("prune verification failed")
        elif (actual.meta is None or actual.data != item.incoming
              or not fs.matches(actual.meta, item.wanted, item.directory, self.store.system)):
            raise Refused("deployment verification failed")
