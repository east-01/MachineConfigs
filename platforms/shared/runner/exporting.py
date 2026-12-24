"""Export: copy what a reinstall can't recreate back to the folder install reads.

Two passes: the engine probes the pool (the export store included), then the
items here are written, gated only on their `export_depends_on`. Nothing here
changes the machine's configuration, and nothing in the store is deleted: a
replaced file is first copied to `backup/`. See docs/specs/export.md.

File contents can be private keys. They stay in memory and in the files
themselves; never put them in a Result, a log or the export record.
"""
from __future__ import annotations

import hashlib
import json
import os
import stat
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence

from .model import (
    BLOCKED, CONVERGED, DRIFT, FAILED, MISSING, SATISFIED, SKIPPED, NodeReport, Result,
)

RECORD_ROOT = "machine-secrets"
RECORD_SCHEMA = 1


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _linked(path: Path) -> bool:
    try:
        info = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


def _under(root: Path, relative: str) -> Path:
    """root/relative, refusing traversal and links below the root."""
    path = root
    for part in relative.split("/"):
        if part in ("", ".", "..") or "\\" in part or ":" in part:
            raise ValueError(f"unsafe store path {relative!r}")
        path = path / part
        if _linked(path):
            raise ValueError(f"{path} is a link; review it manually")
    return path


def _read(path: Path) -> Optional[bytes]:
    if _linked(path):
        raise ValueError(f"{path} is a link; review it manually")
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _same(name: str, left: bytes, right: bytes) -> bool:
    if left == right:
        return True
    if name.lower().endswith(".json"):
        # A reinstall writes the same record with its own key order and spacing.
        try:
            return json.loads(left.decode("utf-8-sig")) == json.loads(right.decode("utf-8-sig"))
        except ValueError:
            pass
    return False


def _write(path: Path, data: bytes) -> None:
    """Replace atomically, then read back."""
    temporary = path.parent / f".export-{uuid.uuid4().hex}"
    try:
        with open(temporary, "xb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()
    if path.read_bytes() != data:
        raise OSError(f"{path} did not read back with the content that was written")


class Record:
    """<machine-secrets>/exports/<profile>.json: what this install wrote. No secret values."""

    def __init__(self, root: str, profile: str, install_id: str) -> None:
        self.root, self.profile, self.install_id = Path(root), profile, install_id
        self.items: Dict[str, dict] = {}
        self.previous: Dict[str, dict] = {}
        try:
            document = json.loads(_under(self.root, f"exports/{profile}.json").read_text(encoding="utf-8"))
            # Only this installation's own copies may be replaced without asking.
            if (document.get("schema_version") == RECORD_SCHEMA and document.get("profile") == profile
                    and document.get("install_id") == install_id):
                self.previous = {item["id"]: item for item in document["items"]}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass

    def wrote(self, node: dict, name: str, data: bytes) -> bool:
        item, export = self.previous.get(node["id"], {}), node["export"]
        return (item.get("root") == export["root"] and item.get("path") == export["path"]
                and item.get("files", {}).get(name) == digest(data))

    def add(self, node: dict, saved: Dict[str, bytes]) -> None:
        self.items[node["id"]] = {
            "id": node["id"], "root": node["export"]["root"], "path": node["export"]["path"],
            "files": {name: digest(data) for name, data in saved.items()}}

    def save(self, bundle: dict, facts: dict) -> Path:
        path = _under(self.root, f"exports/{self.profile}.json")
        path.parent.mkdir(exist_ok=True)
        document = {
            "schema_version": RECORD_SCHEMA, "profile": self.profile, "install_id": self.install_id,
            "bundle": bundle, "host": facts,
            "exported_at_utc": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
            "items": sorted({**self.previous, **self.items}.values(), key=lambda item: item["id"]),
        }
        _write(path, (json.dumps(document, indent=2) + "\n").encode("utf-8"))
        return path


class Item:
    """One exporting node: what is here, what is saved, and what to do about it."""

    def __init__(self, node: dict, adapter, roots: Dict[str, str], record: Record) -> None:
        self.node, self.adapter, self.roots, self.record = node, adapter, roots, record
        self.export = node["export"]
        self.key: Optional[str] = self.export.get("private_key")
        self.local: Dict[str, bytes] = {}
        self.saved: Dict[str, bytes] = {}
        self.key_current = False
        self.nothing = False
        self.collision = False
        self.folder: Optional[Path] = None

    def inspect(self) -> Result:
        try:
            return self._inspect()
        except (OSError, ValueError) as error:
            return Result(FAILED, f"could not check the export: {error}")

    def _inspect(self) -> Result:
        names = self.export["files"]
        source = Path(os.path.expandvars(self.export["from"]))
        if "%" in str(source):
            return Result(FAILED, f"cannot resolve {self.export['from']} on this machine")
        for name in names:
            data = _read(source / name)
            if data is not None:
                self.local[name] = data
        if not self.local:
            self.nothing = True
            check = getattr(self.adapter, "nothing_to_export", None)
            return (check(self.node) if check else None) or Result(CONVERGED, "nothing to export")
        absent = [name for name in names if name not in self.local]
        if absent:
            return Result(FAILED, f"{', '.join(absent)} is missing in {source}; an export would be incomplete")

        self.folder = _under(Path(self.roots[self.export["root"]]), self.export["path"])
        every = names + ([self.key] if self.key else [])
        for name in every:
            data = _read(self.folder / name)
            if data is not None:
                self.saved[name] = data
        if self.key:
            check = getattr(self.adapter, "export_state_problem", None)
            problem = check(self.node, self.local) if check else None
            if problem:
                return problem
        if self.key and self.key in self.saved:
            self.key_current = self.adapter.export_key_matches(self.node, self.local, self.saved[self.key])

        stale = [name for name in every if not self._current(name)]
        if not stale:
            return Result(CONVERGED, f"current copy at {self.folder}")
        present = [name for name in stale if name in self.saved]
        if not present:
            what = f"not saved yet: {', '.join(stale)}" if self.saved else "not exported"
            return Result(MISSING, f"{what} ({self.folder})")
        if all(self.record.wrote(self.node, name, self.saved[name]) for name in present):
            return Result(MISSING, f"this machine's older copy is at {self.folder}; -Export replaces it")
        self.collision = True
        return Result(DRIFT, f"{self.folder} holds different files that this machine did not write")

    def _current(self, name: str) -> bool:
        if name not in self.saved:
            return False
        return self.key_current if name == self.key else _same(name, self.local[name], self.saved[name])

    def needs_key(self) -> bool:
        # Always read from the running tunnel: its record alone can be out of date.
        return bool(self.key)

    def write(self) -> Result:
        assert self.folder is not None
        wanted = {name: data for name, data in self.local.items() if not self._current(name)}
        if self.needs_key():
            secret, result = self.adapter.read_export_key(self.node, self.local)
            if secret is None:
                return result
            if not self.key_current:
                wanted[self.key] = secret
            if not wanted:
                self.record.add(self.node, self.saved)
                return Result(CONVERGED, f"current copy at {self.folder}, checked against the running tunnel")
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            replaced = [name for name in wanted if name in self.saved]
            note = ""
            if replaced:
                stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
                backup = _under(self.folder, f"backup/{stamp}-{uuid.uuid4().hex[:6]}")
                backup.mkdir(parents=True)
                for name in replaced:
                    _write(backup / name, self.saved[name])
                note = f"; earlier copy in {backup}"
            for name, data in wanted.items():
                _write(_under(self.folder, name), data)
                self.saved[name] = data
        except (OSError, ValueError) as error:
            return Result(FAILED, f"could not write {self.folder}: {error}")
        self.record.add(self.node, self.saved)
        return Result(CONVERGED, f"exported to {self.folder}{note}")


def export_nodes(nodes: Sequence[dict]) -> List[dict]:
    return [node for node in nodes if node.get("export")]


def _report(node: dict, result: Result, action: str = "") -> NodeReport:
    detail = result.detail
    hint = node.get("export", {}).get("hint")
    if hint and result.status == CONVERGED and not detail.startswith("nothing to export"):
        detail += f"; {hint}"
    return NodeReport({**node, "section": "Exports"}, result.status, detail, action=action)


def _blocked(node: dict, pool: Dict[str, NodeReport]) -> Optional[NodeReport]:
    blockers = [key for key in node.get("export_depends_on", [])
                if key not in pool or not pool[key].satisfied]
    if not blockers:
        return None
    report = _report(node, Result(BLOCKED, f"blocked by {', '.join(blockers)}"), "not attempted")
    report.blocked_by = blockers
    return report


def _item(node: dict, adapter, by_id: Dict[str, dict], records: Dict[str, Record], profile: str) -> Item:
    store = node["export_depends_on"][0]
    roots = by_id[store]["roots"]
    if store not in records:
        identify = getattr(adapter, "install_id", None)
        records[store] = Record(roots[RECORD_ROOT], profile, identify() if identify else "")
    return Item(node, adapter, roots, records[store])


def _checks(nodes: Sequence[dict], pool: Dict[str, NodeReport]) -> List[NodeReport]:
    return [pool[node["id"]] for node in nodes if node.get("export_only") and node["id"] in pool]


def audit(nodes: Sequence[dict], adapter, pool: Dict[str, NodeReport], profile: str) -> List[NodeReport]:
    """Is a current copy of every export in the store? Writes nothing."""
    by_id, records = {node["id"]: node for node in nodes}, {}
    reports = _checks(nodes, pool)
    for node in export_nodes(nodes):
        blocked = _blocked(node, pool)
        reports.append(blocked or _report(node, _item(node, adapter, by_id, records, profile).inspect()))
    return reports


def run(nodes: Sequence[dict], adapter, pool: Dict[str, NodeReport], profile: str, bundle: dict, facts: dict,
        interactive: bool = True, ask: Optional[Callable[[dict, Result], bool]] = None,
        log: Optional[Callable[[str], None]] = None) -> List[NodeReport]:
    """Write every export: questions first, then elevation, then the writes."""
    by_id: Dict[str, dict] = {node["id"]: node for node in nodes}
    records: Dict[str, Record] = {}
    finished: Dict[str, NodeReport] = {}
    writing: List[Item] = []
    current: List[Item] = []
    for node in export_nodes(nodes):
        blocked = _blocked(node, pool)
        if blocked:
            finished[node["id"]] = blocked
            continue
        item = _item(node, adapter, by_id, records, profile)
        result = item.inspect()
        if result.status in SATISFIED and not item.nothing and item.needs_key():
            writing.append(item)
        elif result.status in SATISFIED:
            finished[node["id"]] = _report(node, result, "already exported")
            if not item.nothing:
                current.append(item)
        elif item.collision:
            if interactive and ask is not None and ask(node, result):
                writing.append(item)
            else:
                finished[node["id"]] = _report(node, result, "left as they are")
        elif result.status == MISSING and not item.nothing:
            writing.append(item)
        else:
            finished[node["id"]] = _report(node, result, "not attempted")

    keyed = [item.node for item in writing if item.needs_key()]
    begin = getattr(adapter, "begin", None)
    if keyed and begin:
        begin("export", keyed, interactive)
    for item in writing:
        if log:
            log(f"==> export {item.node['id']}")
        try:
            result = item.write()
        except Exception as error:  # one failed export must not stop the others
            result = Result(FAILED, f"export error: {type(error).__name__}: {error}")
        action = "exported" if result.status == CONVERGED else "skipped" if result.status == SKIPPED else "attempted"
        finished[item.node["id"]] = _report(item.node, result, action)

    for item in current:
        item.record.add(item.node, item.saved)
    for record in records.values():
        if not record.items:
            continue
        try:
            path = record.save(bundle, facts)
            if log:
                log(f"Export record: {path}")
        except (OSError, ValueError) as error:
            for key in record.items:
                if finished[key].status == CONVERGED:
                    finished[key].status = FAILED
                    finished[key].detail += f"; the export record could not be written: {error}"
    return _checks(nodes, pool) + [finished[node["id"]] for node in export_nodes(nodes)]


def safe_to_reset(reports: Sequence[NodeReport]) -> bool:
    # Without an export store nothing here checked what a reset erases.
    return any(report.node.get("roots") for report in reports) and all(report.status in SATISFIED for report in reports)
