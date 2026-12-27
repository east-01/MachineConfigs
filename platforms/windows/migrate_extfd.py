"""One-time laptop sidecar import. No deployment, source refresh or elevation."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import dataclass
import errno
import hashlib
import json
from pathlib import Path
import platform
import re
import socket
import sys
import traceback

ROOT = Path(__file__).resolve().parents[2]
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / "platforms/shared"))
from runner import extfd_release
from runner.plan import PlanError, load_plan


class MigrationError(ValueError):
    """Only messages constructed here are suitable for display."""


def reason(error: Exception) -> str:
    """Never forward arbitrary exception text, paths, JSON keys or file bytes."""
    if isinstance(error, OSError):
        return errno.errorcode.get(error.errno, "filesystem error")
    if isinstance(error, UnicodeError):
        return "invalid text encoding"
    if isinstance(error, json.JSONDecodeError):
        return f"invalid JSON at line {error.lineno}, column {error.colno}"
    if isinstance(error, PlanError):
        return "invalid execution plan; verify the schema, nodes and dependencies"
    if isinstance(error, (KeyError, TypeError, IndexError, AttributeError)):
        return "missing or malformed required field"
    known = {
        "incompatible extfd release", "incompatible extfd release or profile",
        "incompatible extfd runtime; rebuild the distribution", "duplicate extfd identity",
        "incomplete or unexpected extfd runtime files", "redirected extfd runtime",
        "saved copy unavailable; existing destination retained", "unsafe bundle source",
        "inconsistent plan mapping", "manifest-listed file missing", "missing manifest checksum",
        "unlisted file present in bundle",
        "invalid bundled command entry", "empty Unison profiles bundle", "unresolved destination",
        "invalid sidecar", "invalid sidecar length", "invalid resource ID", "unsafe absolute path",
        "linked path refused", "reparse point refused", "non-regular or hard-linked file refused",
        "directory expected", "local fixed volume required", "overlapping resource paths",
        "mapping overlaps extfd storage", "source overlaps destination", "metadata integrity failure",
        "missing private storage", "insecure storage permissions", "invalid baseline",
        "corrupt metadata", "missing deployment history", "invalid transaction",
        "scope does not match process privileges", "destination changed during inspection",
        "destination has alternate streams; manual review required", "source unavailable or incomplete",
        "source unavailable or changed", "source changed during staging", "source timed out",
        "unregister before changing destination, kind or confidentiality",
        "resolve interrupted deployment first",
    }
    message = str(error)
    if message in known:
        return message
    if message.startswith(("bundle contents differ from manifest:", "unverified distribution file:")):
        return "distribution file failed manifest verification"
    return "validation or operation failed; use --traceback for the code location"


@contextmanager
def operation(resource: str, action: str):
    """Attach the innermost operation to a failure, preserving its original stack."""
    try:
        yield
    except MigrationError:
        raise
    except Exception as error:
        raise MigrationError(f"{resource}: {action}: {reason(error)} ({type(error).__name__})") from error


def show_trace(error: Exception) -> None:
    """Frame locations only: no source text, local variables or exception repr."""
    print("Traceback (sanitized, most recent call last):", file=sys.stderr)
    for frame, line in traceback.walk_tb((error.__cause__ or error).__traceback__):
        code = frame.f_code
        print(f"  {Path(code.co_filename).name}:{line} in {code.co_name}", file=sys.stderr)


@dataclass(frozen=True)
class Unexported:
    """An optional live file without reviewed bytes is never a deployment request."""
    rid: str
    destination: Path


def installed(root: Path) -> list:
    """Limit discovery to mappings built for the validated laptop."""
    with operation("distribution", "verify manifest, plan and extfd runtime"):
        manifest = extfd_release.verify(root)
        expected = {item["path"]: item["sha256"] for item in manifest["files"]}
        if root != ROOT:
            # A checkout preview must resolve the same deployments as this release.
            files = ["config/shared/extfd/" + name for name in extfd_release.RUNTIME_FILES]
            files.extend("platforms/shared/runner/" + name for name in
                         ("__init__.py", "extfd_release.py", "plan.py", "model.py", "resources.py"))
            for relative in files:
                if hashlib.sha256((ROOT / relative).read_bytes()).hexdigest() != expected[relative]:
                    raise MigrationError("distribution: verify runtime: checkout differs from installed release")
        from runner import resources as r
        plan = load_plan(root / "execution-plan.json")
        r.validate_release(root, plan)
    with operation("laptop", "verify profile, identity and selection"):
        raw = (root / "profiles/laptop.json").read_bytes()
        if hashlib.sha256(raw).hexdigest() != expected["profiles/laptop.json"]:
            raise MigrationError("laptop: verify profile: installed profile differs from manifest")
        identity = json.loads(raw)["identity"]
        if plan["profile"] != "laptop" or plan["platform"] != "windows":
            raise MigrationError("laptop: verify profile: requires the Windows laptop distribution")
        if platform.system() != "Windows" or identity["operating_system"] != "windows":
            raise MigrationError("laptop: verify identity: Windows required")
        if platform.machine().lower() not in ("amd64", "x86_64") or identity["architecture"] != "x64":
            raise MigrationError("laptop: verify identity: x64 architecture required")
        if socket.gethostname().casefold() != identity["hostname"].casefold():
            raise MigrationError("laptop: verify identity: hostname differs from profile")
        if not r.complete_selection(plan, manifest):
            raise MigrationError("laptop: verify selection: requires a complete, supported, online build")
    requests = []
    for node in plan["nodes"]:
        if (not node["supported"] or r.scope("windows", node) != "user"
                or node["id"] in ("agents.configs", "extfd.command")):
            continue
        with operation(node["id"], "prepare installed mapping"):
            absent = r.optional_destination(root, node, manifest)
            if absent:
                requests.append(Unexported(r.resource_id(node), absent))
            else:
                requests.extend(r.user_requests(root, "windows", node))
    return requests


def legacy(path: Path) -> bytes:
    """Read only single-link regular sidecars with an exact SHA-256 record."""
    from runner import resources as r
    from extfd_deploy import observe
    info = r.fs.inspect_local(path, False, False)
    if not info:
        return b""
    if info.st_size > 66:
        raise ValueError("invalid sidecar length")
    data = observe(path, False, r.storage.Store(False), False).data
    if not data or not re.fullmatch(rb"[A-Fa-f0-9]{64}(?:\r?\n)?", data):
        raise ValueError("invalid sidecar")
    return data


def migrate(requests: list, writing: bool, *, diagnostic: bool = False) -> list[dict]:
    """Import historical hashes without inferring a baseline from current bytes."""
    from runner import resources as r
    from extfd_deploy import observe
    reports = []
    with operation("extfd", "locate user registry"):
        store = r.storage.Store(False)
    with operation("extfd", "open and verify user registry"), store.open(writing, create=writing):
        for request in requests:
            if isinstance(request, Unexported):
                with operation(request.rid, "inspect optional export evidence"):
                    local = r.fs.inspect_local(request.destination, False, False)
                    record = r.fs.inspect_local(Path(str(request.destination) + ".sha256"), False, False)
                    existing = local is not None or record is not None or request.rid in store.entries
                    reports.append(dict(id=request.rid, operation="inspect optional export",
                                        status="unresolved; retained" if existing else "not deployed",
                                        reason="optional export absent from bundle",
                                        destination_present=local is not None, sidecar_present=record is not None,
                                        registered=request.rid in store.entries))
                continue
            rid, config, stage = request.rid, request.config, request.stage
            if (not rid.startswith("machineconfigs.") or config["confidential"]
                    or config["delivery"] not in ("snapshot", "live") or not stage):
                reports.append(dict(id=rid, operation="check eligibility", status="unresolved mapping",
                                    reason="requires a non-confidential MachineConfigs live or snapshot payload"))
                continue
            with operation(rid, "validate staged content"):
                r.api.validate_stage(config, stage)
            with operation(rid, "check registration and historical baseline"):
                entry, changed = store.registration(rid, config, False)
                incompatible = changed and rid in store.entries
                if incompatible or store.pending(entry):
                    reports.append(dict(id=rid, operation="check registration",
                                        status="incompatible or interrupted registration",
                                        reason="mapping differs" if incompatible else "pending transaction"))
                    continue
                state = r.storage.empty_state() if changed else store.baseline(entry)
            records = {}
            for name in sorted(stage.files):
                path = Path(config["destination"]) / name
                sidecar = Path(str(path) + ".sha256")
                row = dict(id=rid, member=name)
                reports.append(row)
                try:
                    action = "read legacy sidecar"
                    data = legacy(sidecar)
                    action = "inspect destination"
                    current = observe(path, False, store, False).digest
                except (OSError, ValueError, r.fs.Refused) as error:
                    row.update(status="unsafe or malformed; retained", operation=action, reason=reason(error))
                    if diagnostic:
                        show_trace(error)
                    continue
                if not data:
                    if name in state["files"]:
                        row.update(status="already recorded", drift=current != state["files"][name])
                    else:
                        row.update(status="no sidecar")
                    continue
                digest = data.strip().decode("ascii").lower()
                if state["revision"] and state["files"].get(name) != digest:
                    row.update(status="existing baseline differs; retained")
                    continue
                if not current:
                    row.update(status="missing destination; retained")
                    continue
                row.update(status="import" if writing else "would import", drift=current != digest)
                records[name] = (digest, data, sidecar, row)
            if not records or not writing:
                continue
            with operation(rid, "import and verify historical baseline"):
                if not state["revision"]:
                    now = r.content.now()
                    state.update(revision=1, time=now, files={k: v[0] for k, v in records.items()},
                                 deployments=[dict(revision=1, time=now, members=len(records))])
                    if changed and entry["pin"]:
                        store.write(store.path(entry, entry["pin"]), stage.document())
                    store.write(store.path(entry, "state"), state)
                    if changed:
                        store.entries[rid] = entry
                        store.commit()
                if (store.read(store.registry)["active"][rid] != entry or store.baseline(entry) != state):
                    raise MigrationError(f"{rid}: verify registration: baseline mismatch; sidecars retained")
                if entry["pin"]:
                    r.content.load_pin(store, entry)
            for name, (digest, data, sidecar, row) in records.items():
                with operation(rid, "archive and verify legacy sidecar"):
                    archive = store.path(entry, "legacy-" + hashlib.sha256(name.encode()).hexdigest())
                    document = dict(id=rid, member=name, record=r.content.pack(data))
                    if not r.fs.inspect(archive, False):
                        store.write(archive, document)
                    if (store.read(archive) != document or legacy(sidecar) != data
                            or store.baseline(entry)["files"][name] != digest):
                        raise MigrationError(f"{rid}: verify archive: evidence changed; original retained")
                with operation(rid, "remove verified legacy sidecar"):
                    sidecar.unlink()
                row.update(status="archived", archive=archive.name)
    return reports


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--dry-run", action="store_true")
    parser.add_argument("--traceback", action="store_true", help="show sanitized stack locations on stderr")
    parser.add_argument("--installed", action="store_true",
                        help="preview the installed ~/mcfg bundle from a matching checkout (dry-run only)")
    args = parser.parse_args(argv)
    if args.installed and args.apply:
        parser.error("--installed is read-only; use --dry-run")
    try:
        root = Path.home() / "mcfg" if args.installed else ROOT
        reports = migrate(installed(root), args.apply, diagnostic=args.traceback)
    except Exception as error:
        detail = str(error) if isinstance(error, MigrationError) else reason(error)
        print(f"Migration stopped: {detail}", file=sys.stderr)
        if args.traceback:
            show_trace(error)
        return 2
    print(json.dumps(reports, indent=2))
    return int(any(row.get("drift") or row["status"] not in
                   ("already recorded", "archived", "would import", "not deployed") for row in reports))


if __name__ == "__main__":
    sys.exit(main())
