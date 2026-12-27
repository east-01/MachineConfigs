"""Per-user apply journal. Only fixed metadata and verification receipts go on disk."""
from __future__ import annotations

import hashlib
import json
import os
import platform
import socket
import tempfile
import time
import uuid
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import cached_property
from pathlib import Path

from .model import CONVERGED, MANUAL, STATUSES, NodeReport
from .plan import PlanError, load_plan

SCHEMA = 1
PENDING = ("running", "restart")
# Positive list: new consumers, live readiness, credentials and destructive
# operations always run until explicitly reviewed for reuse.
STABLE = {"package", "os-app", "power-settings", "system-theme", "taskbar-settings",
          "desktop-wallpaper", "explorer-pins", "pinned-apps", "disable-settings-sync"}


def directory(target):
    if target == "windows":
        if not os.environ.get("LOCALAPPDATA"):
            raise PlanError("LOCALAPPDATA is unavailable; cannot locate MachineConfigs state.")
        return Path(os.environ["LOCALAPPDATA"]) / "MachineConfigs/state"
    if target == "macos":
        return Path.home() / "Library/Application Support/MachineConfigs/state"
    xdg = Path(os.environ.get("XDG_STATE_HOME", ""))
    return (xdg if xdg.is_absolute() else Path.home() / ".local/state") / "machineconfigs"


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def identity(target):
    """Bind local receipts to an OS installation, without saving raw identifiers."""
    if target == "windows":
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography",
                            0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
            installation = winreg.QueryValueEx(key, "MachineGuid")[0]
    elif target == "linux":
        installation = Path("/etc/machine-id").read_text().strip()
    else:
        installation = Path("/").stat().st_birthtime
    if not installation:
        raise PlanError("Cannot establish the OS installation identity.")
    return digest([target, socket.gethostname().lower(), platform.machine(), installation, str(Path.home())])


def now():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def acquire(stream, shared=False):
    try:
        stream.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBRLCK if shared else msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
    except OSError:
        return False
    return True  # Closing the descriptor releases the lock, including on process death.


def fingerprints(plan, files):
    code = digest({k: v for k, v in files.items() if k.startswith(("platforms/", "configuremachine."))})
    result = {}
    for node in plan["nodes"]:
        inputs = list(node.get("args", []))
        for key in ("members", "path_members"):
            inputs.extend(item["source"] for item in node.get(key, []))
        paths = [s for s in inputs if s.startswith(("config/", "external/", "generated/"))]
        payload = {name: sha for name, sha in files.items()
                   if any(name == p or name.startswith(p + "/") for p in paths)}
        deps = [result[key] for key in node.get("depends_on", [])]
        result[node["id"]] = digest([code, node, payload, deps])
    return result


def restart_needed(report):
    return "restart windows" in (report.detail + " " + report.action).lower()


def manual_package(node):
    return (node["kind"] == "package" and node.get("supported", True)
            and not any(node.get(k) for k in ("verify", "refresh_on_apply", "advisory",
                                               "replace_on_drift", "session", "export_only")))


def can_confirm(node, result):
    # Provider-backed packages still need a live installation record. An
    # installer URL without a catalog check has no machine-readable evidence.
    return (manual_package(node) and result.status == MANUAL
            and (result.present or node.get("provider") == "manual"))


def atomic_write(path, data):
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.stem}-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, separators=(",", ":"))
            handle.flush()
            os.fsync(handle.fileno())
        # Windows readers can briefly deny replacement while status is open.
        for attempt in range(4):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:
                if os.name != "nt" or attempt == 3:
                    raise
                time.sleep(0.025)
    finally:
        Path(tmp).unlink(missing_ok=True)


def manual_source(node):
    # Only the identity and installation target matter to a human check. Do
    # not store installer URLs, command output or the full plan in history.
    return digest([node.get(k) for k in ("id", "provider", "package", "url", "minimum_version")])


class ManualHistory:
    """Human checks survive bundle changes. Only the apply lock holder writes."""
    def __init__(self, folder, machine, plan):
        self.path = folder / "manual-verifications.json"
        self.machine = machine
        self.profile = plan["profile"]
        self.nodes = {n["id"]: n for n in plan["nodes"]}
        self.fresh = set()

    def load(self, legacy):
        self.fresh.clear()
        if self.path.is_symlink():
            raise PlanError("Refusing linked manual-verifications.json.")
        try:
            data = json.loads(self.path.read_bytes())
        except FileNotFoundError:
            data = {"schema": 1, "machine": self.machine, "profiles": {}}
        except ValueError as exc:
            raise PlanError("Invalid manual-verifications.json. Inspect it before continuing.") from exc
        if not (isinstance(data, dict) and data.get("schema") == 1 and isinstance(data.get("machine"), str)
                and isinstance(data.get("profiles"), dict)
                and all(isinstance(entries, dict) and all(
                    isinstance(r, dict) and all(isinstance(r.get(k), str) and r[k]
                                               for k in ("provider", "source", "verified", "version"))
                    for r in entries.values()) for entries in data["profiles"].values())):
            raise PlanError("Unknown or invalid manual-verifications.json. Inspect it before continuing.")
        self.profiles = data["profiles"] if data["machine"] == self.machine else {}
        self.dirty = self.profile not in self.profiles
        self.entries = self.profiles.setdefault(self.profile, {})
        if self.dirty:
            for node, verified, version in legacy():
                self.record(node, verified, version)

    def record(self, node, verified, version):
        self.entries[node["id"]] = dict(provider=node["provider"], source=manual_source(node),
                                         verified=verified, version=version)
        self.dirty = True

    def save(self):
        if self.dirty:
            atomic_write(self.path, dict(schema=1, machine=self.machine, profiles=self.profiles))
            self.dirty = False

    def verified(self, node):
        entry = self.entries.get(node["id"])
        if (entry and manual_package(node) and entry["provider"] == node.get("provider")
                and entry["source"] == manual_source(node)):
            return entry["verified"]
        return None

    def forget(self, key):
        if self.entries.pop(key, None) is not None:
            self.dirty = True

    def dropped(self):
        return sorted(self.entries.keys() - self.nodes.keys())

    def reconcile(self, scope, full):
        for key in list(self.entries):
            node = self.nodes.get(key)
            if node and (not self.verified(node) or (full and key in scope)):
                self.forget(key)
        self.save()


class Journal:
    def __init__(self, folder, root, plan, machine):
        self.path = folder / "apply.json"
        self.lock = folder / "apply.lock"
        self.history = ManualHistory(folder, machine, plan)
        self.plan = plan
        self.machine = machine
        raw = (root / "BUILD-MANIFEST.json").read_bytes()
        manifest = json.loads(raw)
        if not isinstance(manifest, dict):
            raise PlanError("Invalid build manifest.")
        self.version = manifest.get("version")
        if (not isinstance(self.version, str) or not self.version or
                manifest.get("profile") != plan["profile"] or manifest.get("platform") != plan["platform"]):
            raise PlanError("The build manifest does not match this profile and platform.")
        self.bundle = hashlib.sha256(raw).hexdigest()
        self.plan_hash = digest(plan)
        self.root = str(root)
        items = manifest.get("files")
        if not isinstance(items, list) or any(
                not isinstance(item, dict) or not isinstance(item.get("path"), str)
                or not isinstance(item.get("sha256"), str) for item in items):
            raise PlanError("Missing or invalid manifest file list. Rebuild the bundle.")
        self.files = {item["path"]: item["sha256"] for item in items}
        self.auto = any(n["id"] == "mcfg.auto-resume" and n.get("supported", True) for n in plan["nodes"])
        self.data = {}

    @cached_property
    def keys(self):
        return fingerprints(self.plan, self.files)

    def load(self):
        try:
            data = json.loads(self.path.read_bytes())
        except FileNotFoundError:
            self.data = {}
            self.history.load(self.legacy_manual)
            return
        except ValueError as exc:
            raise PlanError("Invalid apply journal. Inspect apply.json before starting a new apply.") from exc
        if not (isinstance(data, dict) and data.get("schema") == SCHEMA
                and data.get("phase") in (*PENDING, "finished", "cancelled")
                and all(isinstance(data.get(k), str) for k in (
                    "id", "machine", "profile", "root", "bundle", "plan", "version", "updated"))
                and all(type(data.get(k)) is bool for k in ("full", "interactive", "automatic"))
                and isinstance(data.get("only"), list) and all(isinstance(i, str) for i in data["only"])
                and isinstance(data.get("results"), dict)
                and all(s in (*STATUSES, "PENDING", "RUNNING") for s in data["results"].values())
                and isinstance(data.get("receipts"), dict)
                and isinstance(data.get("manual_pending", {}), dict)
                and isinstance(data.get("removal_review", []), list)
                and all(isinstance(i, str) for i in data.get("removal_review", []))
                and all(isinstance(value, str) for value in data.get("manual_pending", {}).values())
                and all(isinstance(r, dict) and all(isinstance(r.get(k), str)
                        for k in ("fingerprint", "verified", "run")) and type(r.get("manual", False)) is bool
                        for r in data["receipts"].values())):
            raise PlanError("Unknown or invalid apply journal. Inspect apply.json before continuing.")
        self.data = data
        self.history.load(self.legacy_manual)

    def legacy_manual(self):
        """Prove old receipts against their original plan before changing keys."""
        d = self.data
        if d.get("machine") != self.machine or d.get("profile") != self.plan["profile"]:
            return
        receipts = {k: r for k, r in d["receipts"].items() if r.get("manual")}
        if not receipts:
            return
        original = self
        if d["bundle"] != self.bundle or d["plan"] != self.plan_hash:
            # Delivery keeps the prior bundle beside mcfg. Read data only;
            # never import or execute code from a previous installation.
            root = Path(self.root)
            for backup in root.parent.glob(root.name + ".previous-*"):
                try:
                    if backup.is_symlink() or file_hash(backup / "BUILD-MANIFEST.json") != d["bundle"]:
                        continue
                    plan = load_plan(backup / "execution-plan.json")
                    if digest(plan) != d["plan"] or plan.get("platform") != self.plan["platform"]:
                        continue
                    original = Journal(self.path.parent, backup, plan, self.machine)
                    break
                except (OSError, ValueError):
                    continue
        for node in original.plan["nodes"]:
            entry = receipts.get(node["id"])
            if (entry and manual_package(node) and node.get("provider")
                    and entry["fingerprint"] == original.keys[node["id"]]):
                yield node, entry["verified"], d["version"]

    @contextmanager
    def exclusive(self):
        self.path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        if self.lock.is_symlink() or self.path.is_symlink():
            raise PlanError("Refusing linked MachineConfigs state.")
        with self.lock.open("a+b") as stream:
            if not acquire(stream):
                raise PlanError("An apply is already running. Use mcfg status.")
            self.load()
            yield

    def save(self):
        self.data["updated"] = now()
        atomic_write(self.path, self.data)

    def matches(self):
        d = self.data
        return (d.get("machine") == self.machine and d.get("profile") == self.plan["profile"]
                and d.get("version") == self.version and d.get("bundle") == self.bundle
                and d.get("plan") == self.plan_hash and d.get("root") == self.root)

    def resume(self, automatic):
        if self.data.get("phase") not in PENDING:
            raise PlanError("There is no interrupted apply to resume.")
        if not self.matches():
            raise PlanError("Machine or bundle changed since interruption. Review and run mcfg apply.")
        if automatic and (not self.auto or not self.data["automatic"]):
            raise PlanError("Automatic recovery is disabled. Use mcfg resume.")
        for name, expected in self.files.items():
            path = (Path(self.root) / name).resolve()
            if not path.is_relative_to(self.root) or file_hash(path) != expected:
                raise PlanError("Bundle files changed. Review and run mcfg apply.")
        return self.data["only"], self.data["full"], self.data["interactive"]

    def cancel(self):
        if self.data.get("phase") not in PENDING:
            raise PlanError("There is no pending recovery to cancel.")
        self.data.update(phase="cancelled", automatic=False)
        self.save()

    def compatible(self):
        return (self.data.get("version") == self.version and self.data.get("machine") == self.machine
                and self.data.get("profile") == self.plan["profile"])

    def pending_packages(self, nodes):
        if self.data.get("machine") != self.machine or self.data.get("profile") != self.plan["profile"]:
            return []
        pending = self.data.get("manual_pending", {})
        # Older journals only have the most recent apply's results.
        legacy = "manual_pending" not in self.data and self.matches()
        if not pending and not legacy:
            return []
        return [n for n in nodes if manual_package(n) and not self.history.verified(n) and (
            pending.get(n["id"]) in (manual_source(n), self.keys[n["id"]])
            or (legacy and self.data["results"].get(n["id"]) == MANUAL))]

    def confirm_package(self, node, result):
        if not can_confirm(node, result) or not self.pending_packages([node]):
            raise PlanError("Only pending manual packages can be confirmed.")
        key = node["id"]
        self.history.record(node, now(), self.version)
        self.history.save()
        self.history.fresh.add(key)
        self.data.get("manual_pending", {}).pop(key, None)
        if key in self.data["results"]:
            self.data["results"][key] = CONVERGED
        self.save()

    def manual_receipt(self, node, result):
        if can_confirm(node, result):
            return self.history.verified(node)
        return None

    def removal_review(self):
        dropped = set(self.history.dropped())
        if self.data.get("machine") == self.machine and self.data.get("profile") == self.plan["profile"]:
            dropped.update(self.data.get("removal_review", []))
        return sorted(dropped - self.history.nodes.keys())

    def start(self, nodes, only, full, interactive, resume=False, automatic=False):
        old = self.data
        if resume and set(old["results"]) != {n["id"] for n in nodes}:
            raise PlanError("Saved scope changed. Review and run mcfg apply.")
        receipts = {}
        if self.compatible():
            receipts = {k: r for k, r in old["receipts"].items()
                        if not r.get("manual") and self.keys.get(k) == r["fingerprint"]}
        self.history.reconcile({n["id"] for n in nodes}, full)
        review = self.removal_review() if only or resume else self.history.dropped()
        pending = {n["id"]: manual_source(n) for n in self.pending_packages(self.plan["nodes"])}
        run_id = old["id"] if resume else uuid.uuid4().hex
        self.data = dict(schema=SCHEMA, id=run_id, machine=self.machine, profile=self.plan["profile"],
                         version=self.version, bundle=self.bundle, plan=self.plan_hash, root=self.root,
                         phase="running", only=only, full=full, interactive=interactive,
                         removal_review=review,
                         automatic=self.auto and interactive and not automatic,
                         results={n["id"]: "PENDING" for n in nodes}, receipts=receipts, manual_pending=pending)
        self.reusable = set()
        for n in nodes:
            key = n["id"]
            entry = receipts.get(key)
            if self.history.verified(n):
                # Providers must still prove presence on each apply. A review
                # accepted just now already probed this package in this run.
                if n["provider"] == "manual" or key in self.history.fresh:
                    self.reusable.add(key)
                receipts.pop(key, None)
            elif (entry and (not full or entry["run"] == run_id)
                    and n["kind"] in STABLE and n.get("supported", True)
                    and not any(n.get(t) for t in ("refresh_on_apply", "advisory", "replace_on_drift", "session"))):
                self.reusable.add(key)
            else:
                receipts.pop(key, None)
        self.restart = False
        self.save()

    def cached(self, node):
        return node["id"] in self.reusable

    def before(self, node, blocked):
        key = node["id"]
        if self.cached(node) and not blocked:
            manual = self.history.verified(node)
            if manual:
                return NodeReport(node, CONVERGED, f"verified {manual}", action="cached", manually_verified=True)
            entry = self.data["receipts"][key]
            return NodeReport(node, CONVERGED, f"verified {entry['verified']}", action="cached")
        self.data["receipts"].pop(key, None)
        self.data["results"][key] = "RUNNING"
        self.save()
        return None

    def after(self, report):
        self.data["results"][report.id] = report.status
        if can_confirm(report.node, report):
            self.data["manual_pending"][report.id] = manual_source(report.node)
        else:
            self.data["manual_pending"].pop(report.id, None)
        if report.id == "mcfg.auto-resume" and report.status != CONVERGED:
            self.data["automatic"] = False
        if restart_needed(report):
            self.restart = True
        elif report.status == CONVERGED and report.action != "cached":
            self.data["receipts"][report.id] = dict(
                fingerprint=self.keys[report.id], verified=now(), run=self.data["id"])
        self.save()

    def finish(self):
        self.data["phase"] = "restart" if self.restart else "finished"
        if not self.restart:
            self.data["automatic"] = False
        self.save()
        # Keep the advisory in status until the next profile-wide apply.
        # A limited run never consumes a profile removal.
        if not self.restart and not self.data["only"]:
            for key in self.history.dropped():
                self.history.forget(key)
            self.history.save()

    def status(self):
        self.load()
        d = self.data
        phase = d.get("phase", "never run")
        if phase == "running":
            phase = "interrupted"
            if self.lock.exists():
                with self.lock.open("rb") as stream:
                    if not acquire(stream, shared=True):
                        phase = "running"
        results = d.get("results", {})
        pending = [n["id"] for n in self.pending_packages(self.plan["nodes"])]
        if d and not self.matches():
            action = "Bundle or machine changed. Review and run mcfg apply."
        elif phase in ("interrupted", "restart"):
            action = ("Restart first. " if phase == "restart" else "") + (
                "Recovery enabled at login. " if d["automatic"] else "") + "Use mcfg resume or mcfg cancel."
        elif phase == "running":
            action = "Apply in progress."
        elif pending:
            action = "Run mcfg verify to review manual packages."
            if any(s != CONVERGED and key not in pending for key, s in results.items()):
                action += " Run mcfg apply for other outstanding work."
        elif not d or phase == "cancelled" or any(s != CONVERGED for s in results.values()):
            action = "Review outstanding work; run mcfg apply or mcfg audit."
        else:
            action = "Use mcfg audit for live checks."
        manual = {n["id"]: timestamp for n in self.plan["nodes"] if (timestamp := self.history.verified(n))}
        return dict(profile=self.plan["profile"], platform=self.plan["platform"], version=self.version,
                    last_profile=d.get("profile"), last_version=d.get("version"), updated=d.get("updated"),
                    phase=phase, only=d.get("only", []), summary=dict(Counter(results.values())),
                    results=results, next_action=action, manual_pending=pending,
                    manually_verified=manual, removal_review=self.removal_review(),
                    verified={**{k: r["verified"] for k, r in d.get("receipts", {}).items()
                                 if k in results and not r.get("manual")},
                              **{k: v for k, v in manual.items() if results.get(k) == CONVERGED}})


def file_hash(path):
    sha = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            sha.update(block)
    return sha.hexdigest()


def render_status(doc):
    lines = [f"MachineConfigs v{doc['version']} | {doc['profile']} ({doc['platform']})",
             f"Saved apply: {doc['phase']}"]
    if doc["updated"]:
        lines.append(f"Last checkpoint: {doc['updated']} | {doc['last_profile']} v{doc['last_version']}")
        if doc["only"]:
            lines.append("Limited to: " + ", ".join(doc["only"]))
        lines.append("  ".join(f"{n} {s}" for s, n in doc["summary"].items()))
        lines.extend(f"  {key}: {s}" for key, s in doc["results"].items() if s != CONVERGED)
    if doc.get("removal_review"):
        lines.append("Removal review (no longer selected): " + ", ".join(doc["removal_review"]))
    lines.append(doc["next_action"])
    return "\n".join(lines)
