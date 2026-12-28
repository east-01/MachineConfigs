"""Prepared-content API for callers which already own a reviewed input set."""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import hmac
import os
from pathlib import Path
from typing import Optional

import extfd_content as content
import extfd_fs as fs
from extfd_deploy import Deployment, observe
from extfd_store import Store, empty_state, encode, relative

API_VERSION = 1


@dataclass
class Request:
    """Describe one mapping. Stage means pinned, supplied or first-live content."""

    rid: str
    config: dict
    stage: Optional[content.Stage] = field(default=None, repr=False)


def configuration(destination: Path, *, kind: str = "file", delivery: str = "snapshot",
                  source: Optional[Path] = None, **policies: object) -> dict:
    """Construct the same policy document used by register."""
    result = dict(destination=str(destination), source=str(source) if source else None,
                  kind=kind, delivery=delivery, policy="overlay", allow_empty_prune=False,
                  retention=5, confidential=False, mode=None, dir_mode=None, uid=None,
                  gid=None, acl=False, preserve=False)
    result.update(policies)
    return result


def validate_stage(config: dict, stage: content.Stage) -> None:
    """Validate prepared membership before any path is joined or persisted."""
    tree = config["kind"] == "directory"
    names = list(stage.files) + stage.directories
    if not tree:
        fs.require(not stage.directories and names == ([] if config["kind"] == "metadata" else ["."]),
                   "invalid prepared file")
    fs.require(len(names) <= content.MAX_ENTRIES and all(type(v) is bytes for v in stage.files.values())
               and sum(map(len, stage.files.values())) <= content.LIMIT, "invalid prepared payload")
    directories = set(stage.directories)
    for name in names:
        relative(name, tree)
        fs.require(not content.excluded(name, config.get("exclude", ())), "excluded member in payload")
        fs.require("/" not in name or name.rsplit("/", 1)[0] in directories, "missing parent member")
    fs.require(len(set(map(fs.folded, names))) == len(names), "duplicate prepared members")
    if config["delivery"] == "supplied":
        fs.require(stage.files["."], "empty supplied input refused")


def prepare(store: Store, request: Request) -> tuple[Deployment, bool]:
    """Preview a proposed entry in a locked store without publishing changes."""
    rid, config, stage = request.rid, request.config, request.stage
    old = store.entries.get(rid)
    pinned = content.load_pin(store, old) if old and old["pin"] else None
    if pinned and pinned.release:
        fs.require(stage and stage.release and config["source"] == old["config"]["source"],
                   "cannot detach or redirect an enrolled extfd release")
    if stage and stage.release:
        fs.require(not store.system and config["kind"] == "directory" and config["delivery"] == "snapshot"
                   and config["source"] and not config["confidential"] and config["policy"] == "overlay"
                   and not config.get("exclude"), "invalid extfd release policy")
        if old:
            fs.require(pinned and (pinned.release or old["config"]["source"] is None),
                       "only a bundled extfd snapshot can enroll in release updates")
            stage = content.prefer_release(pinned, stage, bundle=True)
        else:
            content.release_version(stage)
    enroll = bool(pinned and not pinned.release and stage and stage.release)
    entry, changed = store.registration(rid, config, enroll)
    state = store.baseline(old) if old else empty_state()
    if config["delivery"] == "live":
        if state["revision"] or stage is None:
            stage = content.stage_source(Path(config["source"]), config["kind"] == "directory",
                                         store.system, None, config.get("exclude", ()))
    elif config["delivery"] == "none":
        stage = content.Stage()
    if stage is None:
        raise fs.Refused("external content required")
    validate_stage(config, stage)
    if pinned and entry["pin"] and not enroll and pinned != stage:
        entry, changed = store.registration(rid, config, True)
    store.entries[rid] = entry
    return Deployment(store, rid, stage, initial=None if old else state), changed


def converge(requests: list[Request], *, writing: bool, system: bool = False,
             approval: Optional[str] = None) -> dict:
    """Preflight all requests under one lock; commit independently verified resources."""
    fs.require(requests and len({r.rid for r in requests}) == len(requests), "empty or duplicate request")
    store = Store(system)
    with store.open(writing, create=True):
        if not store.key:
            store.key = os.urandom(32)
        plans = [prepare(store, request) for request in requests]
        previews = [plan.execute(False, None, False, False) for plan, _ in plans]
        blocked = any(row["status"] == "blocked" for row in previews)
        conflicts = any(row["status"] == "conflict" for row in previews)
        review = hashlib.sha256(encode([plan.review for plan, _ in plans])).hexdigest()
        if approval is not None and (not conflicts or not hmac.compare_digest(approval, review)):
            raise fs.Refused("stale approval; repeat inspection")
        if blocked or (conflicts and not approval):
            return dict(status="blocked" if blocked else "conflict", results=previews,
                        review=None if blocked else review)
        changed = any(change or plan.changed or plan.pending for plan, change in plans)
        if not writing or not changed:
            return dict(status="pending" if changed else "current", results=previews)
        for plan, change in plans:
            if change and plan.entry["pin"]:
                store.write(store.path(plan.entry, plan.entry["pin"]), plan.stage.document())
            if plan.initial:
                store.write(store.path(plan.entry, "state"), empty_state())
        if any(change for _, change in plans):
            store.commit()
        results = [plan.execute(True, preview.get("review"), False, False)
                   for (plan, _), preview in zip(plans, previews)]
        return dict(status="applied", results=results)


def verify_retained(store: Store, rid: str) -> None:
    """Stop a retirement if a retained resource has become unresolved."""
    fs.require(rid in store.entries, "missing retained registration")
    entry = store.entries[rid]
    config = entry["config"]
    stage = None
    if entry["pin"]:
        stage = content.load_pin(store, entry)
        if stage.release:
            candidate = content.published_release(Path(config["source"]), None)
            fs.require(content.prefer_release(stage, candidate, bundle=False) == stage,
                       "extfd release update pending")
    elif config["delivery"] == "supplied":
        # No authoritative input is available here. Check the last committed
        # fingerprint and permissions only; never adopt a changed local file.
        local = observe(Path(config["destination"]), False, store, config["confidential"])
        fs.require(local.data is not None, "missing supplied resource")
        stage = content.Stage({".": local.data})
    plan, changed = prepare(store, Request(rid, config, stage))
    fs.require(not (changed or plan.changed or plan.pending), "retained resource is unresolved")


def retire(owner: str, desired: set[str], *, writing: bool, system: bool = False,
           require_current: bool = False) -> list[str]:
    """List or archive only obsolete registrations in an exact owner namespace."""
    fs.require(owner and "." not in owner and all(r.partition(".")[0] == owner for r in desired),
               "invalid owner reconciliation")
    store = Store(system)
    with store.open(writing):
        obsolete = sorted(rid for rid in store.entries if rid.partition(".")[0] == owner and rid not in desired)
        if obsolete and writing:
            if require_current:
                for rid in sorted(desired):
                    verify_retained(store, rid)
            for rid in obsolete:
                fs.require(not store.pending(store.entries[rid]), "interrupted deployment; resolve first")
                store.archives.append({"id": rid, "entry": store.entries.pop(rid)})
            store.commit()
        return obsolete
