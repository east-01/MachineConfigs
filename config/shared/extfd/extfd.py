#!/usr/bin/env python3
"""Standalone, one-way deployment of externally managed files and directories."""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import re
import sys
from typing import BinaryIO, Optional

if __name__ == "__main__":
    sys.dont_write_bytecode = True
    if sys.flags.isolated:
        sys.path.insert(0, str(Path(__file__).resolve().parent))

import extfd_content as content
import extfd_fs as fs
from extfd_deploy import Deployment
from extfd_store import (DIGEST, SEGMENT, Store, empty_state, identifier,
                         require, validate)

VERSION = "0.2.1"
WRITERS = ("register", "unregister", "update", "apply", "restore")
EXIT = {"pending": 1, "conflict": 4, "blocked": 4, "failed": 5, "interrupted": 5}


def parser() -> argparse.ArgumentParser:
    """Expose only options meaningful for the selected command."""
    common = argparse.ArgumentParser(add_help=False, argument_default=argparse.SUPPRESS,
                                     allow_abbrev=False)
    common.add_argument("--scope", choices=("user", "system"))
    common.add_argument("--json", action="store_true", help="emit one JSON report")
    root = argparse.ArgumentParser(prog="extfd", description=__doc__, parents=[common],
                                   allow_abbrev=False)
    root.add_argument("--version", action="version", version="extfd " + VERSION)
    commands = root.add_subparsers(dest="command", required=True)
    descriptions = {
        "register": "declare a complete mapping",
        "unregister": "retire a mapping, keeping installed files and history",
        "list": "list registered resources",
        "show": "show one registration",
        "status": "inspect local records only",
        "check": "inspect actual content without changing it",
        "diff": "preview one resource and ordinary text differences",
        "update": "retrieve and deploy current authoritative content",
        "apply": "deploy, optionally using initial or externally supplied content",
        "history": "inspect backups and retired generations",
        "restore": "restore one reviewed backup without advancing the baseline",
    }
    for name, help_text in descriptions.items():
        cmd = commands.add_parser(name, parents=[common], help=help_text,
                                  description=help_text, allow_abbrev=False)
        if name in ("status", "check", "update", "apply", "list"):
            cmd.add_argument("--owner", help="exact namespace before the first dot")
            if name != "list":
                cmd.add_argument("id", nargs="?")
        else:
            cmd.add_argument("id")
        if name in WRITERS:
            cmd.add_argument("--dry-run", action="store_true")
        if name in ("check", "diff", "apply", "update", "register"):
            cmd.add_argument("--timeout", type=float, metavar="SECONDS",
                             help="source wait limit (default 30s for files, 180s for directory scans)")
        if name in ("check", "diff", "apply", "update"):
            cmd.add_argument("--stdin", action="store_true", help="read raw supplied file bytes")
            cmd.add_argument("--length", type=int, help="expected validated input byte count")
            cmd.add_argument("--allow-empty", action="store_true")
            cmd.add_argument("--initial", metavar="PATH", help="first live deployment only")
        if name in ("apply", "update", "restore"):
            auth = cmd.add_mutually_exclusive_group()
            auth.add_argument("--approve", metavar="REVIEW", help="exact inspected conflict token")
            auth.add_argument("--ask", action="store_true", help="prompt on a terminal for replacement")
        if name == "restore":
            cmd.add_argument("--version", required=True, metavar="BACKUP")
        if name == "register":
            cmd.add_argument("--destination", required=True)
            cmd.add_argument("--source")
            cmd.add_argument("--kind", choices=("directory", "file", "metadata"))
            cmd.add_argument("--delivery", choices=("live", "snapshot", "supplied"))
            cmd.add_argument("--policy", choices=("overlay", "prune"), default="overlay")
            cmd.add_argument("--exclude", action="append", default=[], metavar="GLOB",
                             help="skip matching basenames at every depth (repeatable)")
            cmd.add_argument("--allow-empty-prune", action="store_true")
            cmd.add_argument("--refresh-snapshot", action="store_true")
            cmd.add_argument("--confidential", action="store_true")
            cmd.add_argument("--retention", type=int, default=5)
            cmd.add_argument("--mode", type=octal, help="Unix file mode (octal)")
            cmd.add_argument("--dir-mode", type=octal, help="Unix directory mode (octal)")
            cmd.add_argument("--uid", type=int)
            cmd.add_argument("--gid", type=int)
            cmd.add_argument("--private-acl", dest="acl", action="store_true")
            cmd.add_argument("--private-file-acl", action="store_true",
                             help="Windows tree: protect managed files without propagating directory ACLs")
            cmd.add_argument("--preserve", action="store_true",
                             help="metadata only: leave existing directory metadata alone")
    return root


def octal(value: str) -> int:
    """Parse an explicit Unix permission mask."""
    if not re.fullmatch("[0-7]{3,4}", value):
        raise argparse.ArgumentTypeError("expected three or four octal digits")
    return int(value, 8)


def options(argv: Optional[list[str]]) -> argparse.Namespace:
    """Reject options that could be silently misapplied across a bulk run."""
    args = parser().parse_args(argv)
    for key in ("id", "owner", "scope", "json", "dry_run", "stdin", "initial",
                "approve", "ask", "length", "allow_empty"):
        if not hasattr(args, key):
            setattr(args, key, None)
    if args.id is not None:
        identifier(args.id)
    if args.owner is not None:
        require(re.fullmatch(SEGMENT, args.owner) and args.id is None, "use one ID or one owner")
    if args.stdin or args.initial is not None or args.approve is not None or args.ask:
        require(args.id, "delivery and approval options require a single resource")
    if args.approve is not None:
        require(DIGEST.fullmatch(args.approve), "invalid review token")
    require(not args.stdin or (args.initial is None and not args.ask), "incompatible stdin options")
    require(args.stdin or (args.length is None and not args.allow_empty), "expected --stdin")
    if getattr(args, "timeout", None) is not None:
        require(math.isfinite(args.timeout) and 0 < args.timeout <= 3600, "invalid timeout")
    args.writing = args.command in WRITERS and not args.dry_run
    return args


def register(store: Store, args: argparse.Namespace) -> dict:
    """Register policies and pin snapshots only on explicit request."""
    old = store.entries.get(args.id)
    kind = args.kind
    if not kind:
        if old:
            kind = old["config"]["kind"]
        elif args.delivery == "supplied":
            kind = "file"
        elif args.source:
            kind = content.source_kind(fs.absolute(args.source), store.system, args.timeout or content.FILE_TIMEOUT)
        else:
            raise fs.Invalid("specify --kind metadata or provide a source")
    delivery = args.delivery or ("none" if kind == "metadata" else "live")
    config = {field: getattr(args, field) for field in (
        "destination", "source", "policy", "allow_empty_prune", "retention",
        "confidential", "mode", "dir_mode", "uid", "gid", "acl", "preserve")}
    config.update(kind=kind, delivery=delivery)
    if args.exclude:
        config["exclude"] = sorted(set(args.exclude))
    if args.private_file_acl:
        config["file_acl"] = True
    require(delivery != "snapshot" or args.source, "snapshot registration requires --source")
    validate(config, store.system)
    entry, changed = store.registration(args.id, config, args.refresh_snapshot)
    if not changed:
        return {"id": args.id, "status": "unchanged"}
    fs.inspect_local(Path(config["destination"]), kind != "file", store.system)
    if store.system and config["source"]:
        content.bounded(lambda: fs.inspect(Path(config["source"]), kind == "directory", True),
                        args.timeout or content.FILE_TIMEOUT)
    if entry["pin"] and (not old or entry["pin"] != old["pin"]):
        stage = content.stage_source(Path(args.source), kind == "directory", store.system, args.timeout,
                                     args.exclude)
        if args.writing:
            store.write(store.path(entry, entry["pin"]), stage.document())
    if args.writing:
        if not old:
            store.write(store.path(entry, "state"), empty_state())
        store.entries[args.id] = entry
        store.commit()
    return {"id": args.id, "status": "registered" if args.writing else "pending"}


def incoming(store: Store, entry: dict, args: argparse.Namespace, stream: BinaryIO) -> content.Stage:
    """Resolve exactly one delivery policy, never falling back to cached bytes."""
    config = entry["config"]
    delivery = config["delivery"]
    if args.stdin and delivery != "supplied":
        raise fs.Refused("stdin requires supplied delivery")
    if args.initial is not None:
        if delivery != "live" or store.baseline(entry)["revision"]:
            raise fs.Refused("initial content requires a never-deployed live resource")
        path = fs.absolute(args.initial)
        for other in store.entries.values():
            require(not fs.overlaps(path, Path(other["config"]["destination"])),
                    "initial source overlaps a destination")
        require(not any(fs.overlaps(path, root) for root in (store.config, store.state)),
                "initial source overlaps storage")
    elif delivery == "none":
        return content.Stage()
    elif delivery == "supplied":
        if not args.stdin:
            raise fs.Refused("external input required")
        return content.supplied(stream, args.length, args.allow_empty)
    elif delivery == "snapshot":
        return content.load_pin(store, entry)
    else:
        path = Path(config["source"])
    return content.stage_source(path, config["kind"] == "directory", store.system, args.timeout,
                                config.get("exclude", ()))


def history(store: Store, rid: str) -> dict:
    """List backup metadata for active and archived generations."""
    generations = [archive["entry"] for archive in store.archives if archive["id"] == rid]
    active = store.entries.get(rid)
    if active:
        generations.append(active)
    require(generations, "unknown resource")
    versions = []
    for entry in reversed(generations):
        for version in content.backup_ids(store, entry):
            record, _ = content.read_backup(store, entry, version)
            versions.append(dict(record, generation=entry["generation"], active=entry == active))
    return {"id": rid, "status": "history", "backups": versions,
            "deployments": store.baseline(active)["deployments"] if active else [],
            "generations": [e["generation"] for e in generations]}


def operate(store: Store, rid: str, args: argparse.Namespace, stream: BinaryIO) -> dict:
    """Run one command while holding the scope lock."""
    if args.command == "register":
        return register(store, args)
    if args.command == "history":
        return history(store, rid)
    require(rid in store.entries, "unknown resource")
    entry = store.entries[rid]
    config = entry["config"]
    if args.command == "unregister":
        require(not store.pending(entry), "resolve interrupted deployment first")
        if args.writing:
            store.archives.append({"id": rid, "entry": store.entries.pop(rid)})
            store.commit()
        return {"id": rid, "status": "unregistered" if args.writing else "pending"}
    if args.command == "list":
        return {"id": rid, "status": "registered", "kind": config["kind"],
                "destination": config["destination"]}
    if args.command == "show":
        return {"id": rid, "status": "registered", **entry}
    if args.command == "status":
        state, pending = store.baseline(entry), store.pending(entry)
        return {"id": rid, "status": "interrupted" if pending else (
            "recorded" if state["revision"] else "never-deployed"),
            "revision": state["revision"], "time": state["time"], "transaction": pending,
            "members": len(state["files"]), "delivery": config["delivery"]}
    restore = None
    if args.command == "restore":
        restore, data = content.read_backup(store, entry, args.version)
        stage = content.Stage({restore["member"]: data})
    else:
        stage = incoming(store, entry, args, stream)
    plan = Deployment(store, rid, stage, restore)
    return plan.execute(args.writing, args.approve, args.ask, args.command == "diff")


def emit(results: list[dict], code: int, structured: bool) -> None:
    """Keep reports machine-readable and escape control characters on terminals."""
    if structured:
        print(json.dumps({"version": VERSION, "exit": code, "results": results}, sort_keys=True))
        return
    if not results:
        print("No matching resources.")
    for result in results:
        print(f"{result.get('id', 'extfd')}: {result['status']}")
        for key, value in result.items():
            if key == "items":
                for item in value:
                    print(f"  {item['action']}: {ascii(item['member'])}")
                    for line in item.get("diff", "").splitlines():
                        print("    " + ascii(line)[1:-1])
                continue
            if key not in ("id", "status") and value is not None:
                text = json.dumps(value, ensure_ascii=True) if not isinstance(value, str) else ascii(value)[1:-1]
                print(f"  {key}: {text}")


def main(argv: Optional[list[str]] = None, stream: Optional[BinaryIO] = None) -> int:
    """Process independent resource failures and stop on shared safety errors."""
    results = []
    code = 0
    structured = "--json" in (sys.argv[1:] if argv is None else argv)
    try:
        args = options(argv)
        store = Store(args.scope == "system")
        with store.open(args.writing, args.command == "register"):
            ids = [args.id] if args.id else [
                rid for rid in sorted(store.entries)
                if not args.owner or rid.partition(".")[0] == args.owner]
            for rid in ids:
                try:
                    result = operate(store, rid, args, stream if stream is not None else sys.stdin.buffer)
                except fs.Invalid:
                    raise
                except fs.Refused as exc:
                    result = {"id": rid, "status": "failed", "error": str(exc)}
                except OSError as exc:
                    result = {"id": rid, "status": "failed", "error": "filesystem operation failed",
                              "errno": exc.errno, "winerror": getattr(exc, "winerror", None)}
                results.append(result)
                code = max(code, EXIT.get(result["status"], 0))
    except (fs.Refused, OSError) as exc:
        message = str(exc) if isinstance(exc, fs.Refused) else "scope storage inaccessible"
        results.append({"status": "fatal", "error": message})
        code = 6
    except KeyboardInterrupt:
        results.append({"status": "interrupted"})
        code = 130
    emit(results, code, structured)
    return code


if __name__ == "__main__":
    sys.exit(main())
