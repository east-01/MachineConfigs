"""Per-operation entry point in an administrator-installed, root-only release."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import runpy
import stat
import subprocess
import sys

ROOT = Path("/opt/machineconfigs/approved")


def trusted(path: Path) -> None:
    """Reject writable, redirected or foreign-owned release components."""
    for part in [*reversed(path.parents), path]:
        info = part.lstat()
        if info.st_uid or info.st_mode & 0o022 or stat.S_ISLNK(info.st_mode):
            raise ValueError("untrusted approved release")


def approved_node(digest: str, identifier: str) -> dict:
    """Check machine, reviewed manifest, code and plan before reading any secrets."""
    trusted(ROOT)
    if ROOT.stat().st_mode & 0o077:
        raise ValueError("release must be private")
    trusted(ROOT / "BUILD-MANIFEST.json")
    manifest = (ROOT / "BUILD-MANIFEST.json").read_bytes()
    if hashlib.sha256(manifest).hexdigest() != digest:
        raise ValueError("release mismatch")
    doc = json.loads(manifest)
    if doc["platform"] != "linux" or doc.get("extfd_version") != "0.3.0":
        raise ValueError("wrong platform or runtime")
    expected = {row["path"]: row["sha256"] for row in doc["files"]}
    for name in ("execution-plan.json", "profiles/" + doc["profile"] + ".json",
                 "platforms/linux/consumers/system-config.py", "platforms/linux/consumers/approved.py"):
        if name not in expected:
            raise ValueError("missing review record")
    for name, checksum in expected.items():
        if not name.startswith(("platforms/", "config/shared/extfd/", "profiles/", "execution-plan.json")):
            continue
        if ".." in Path(name).parts or Path(name).is_absolute():
            raise ValueError("invalid review path")
        path = ROOT / name
        trusted(path)
        if hashlib.sha256(path.read_bytes()).hexdigest() != checksum:
            raise ValueError("release content changed")
    identity = json.loads((ROOT / "profiles" / (doc["profile"] + ".json")).read_bytes())["identity"]
    actual = {"x86_64": "x64", "aarch64": "arm64"}.get(os.uname().machine)
    if (identity["hostname"].casefold() != os.uname().nodename.casefold()
            or actual != identity["architecture"] or identity["operating_system"] != "linux"):
        raise ValueError("machine mismatch")
    plan = json.loads((ROOT / "execution-plan.json").read_bytes())
    if (plan["platform"] != "linux" or plan["profile"] != doc["profile"]
            or plan.get("extfd_version") != doc["extfd_version"] or doc["architecture"] != actual):
        raise ValueError("plan mismatch")
    if identifier == "extfd.reconcile":
        return {"kind": "registry", "plan": plan, "manifest": doc}
    node, = (item for item in plan["nodes"] if item["id"] == identifier)
    if not node["supported"] or node["elevation"] != "sudo-per-operation":
        raise ValueError("operation not approved")
    return node


def main() -> None:
    """Perform exactly one approved operation; never accept paths from the caller."""
    digest, mode, identifier, approval = sys.argv[1:]
    if os.geteuid() != 0 or mode not in ("verify", "apply"):
        raise ValueError("invalid operation")
    node = approved_node(digest, identifier)
    os.environ.clear()
    os.environ["PATH"] = "/usr/sbin:/usr/bin:/sbin:/bin"
    sys.path.insert(0, str(ROOT / "platforms/shared"))
    from runner import extfd_release
    extfd_release.verify(ROOT)
    from runner import resources
    resources.compatible()
    if node["kind"] == "registry":
        plan = node["plan"]
        if not resources.complete_selection(plan, node["manifest"]):
            raise ValueError("partial system selection")
        obsolete = resources.api.retire("machineconfigs", resources.desired(plan, True),
                                        writing=mode == "apply", system=True, require_current=True)
        print(json.dumps({"obsolete": obsolete}))
        return
    if node["kind"] in {"onepassword-secure-files", "onepassword-item-import", "systemd-unit-state"}:
        consumer = runpy.run_path(str(ROOT / "platforms/linux/consumers/system-config.py"))
        if node["kind"] == "systemd-unit-state":
            consumer["unit_state"](mode, node["args"][0])
            return
        spec = json.loads(node["args"][0])
        if node["kind"] == "onepassword-item-import":
            if mode == "verify":
                consumer["restricted_files"](spec["state_directory"], ",".join(spec["state_files"]))
                return
            importer = approved_node(digest, "serverbackups.importer")
            request, = resources.system_requests(ROOT, importer)
            program = Path(request.config["destination"])
            trusted(program)
            if (str(program) != spec["executable"] or program.read_bytes() != request.stage.files["."]
                    or not program.is_file() or program.stat().st_nlink != 1):
                raise ValueError("unreviewed importer")
            # Inherit only the protected stdin stream; the adapter suppresses output.
            os.execv(str(program), [str(program), *spec["arguments"]])
        if mode == "verify":
            consumer["restricted_files"](spec["destination"], ",".join(spec["files"].values()))
        else:
            consumer["secure_item_files"](spec["destination"], json.dumps(spec["files"]), identifier)
        return
    print(json.dumps(deploy(resources, node, mode, approval)))


def deploy(resources, node: dict, mode: str, approval: str) -> dict:
    """Keep the systemd activation receipt separate from file convergence."""
    requests = resources.system_requests(ROOT, node)
    result = resources.api.converge(requests, writing=mode == "apply", system=True,
                                    approval=None if approval == "-" else approval)
    if node["kind"] not in {"systemd-units", "systemd-dropins"} or result["status"] not in ("current", "applied"):
        return result
    store = resources.storage.Store(True)
    with store.open(mode == "apply"):
        revisions = {}
        for request in requests:
            entry = store.entries[request.rid]
            if entry["config"] != request.config or resources.content.load_pin(store, entry) != request.stage:
                raise ValueError("deployment changed before activation")
            resources.api.verify_retained(store, request.rid)
            revisions[request.rid] = [entry["generation"], store.baseline(entry)["revision"]]
        receipt = store.path(store.entries[requests[0].rid], "machineconfigs-systemd")
        if resources.fs.inspect(receipt, False, store.system) and store.read(receipt) == revisions:
            return result
        if mode == "verify":
            return dict(result, status="pending", activation="systemd daemon-reload pending")
        try:
            subprocess.run(["/usr/bin/systemctl", "daemon-reload"], check=True, stdout=subprocess.DEVNULL,
                           timeout=90)
            store.write(receipt, revisions)
        except (OSError, subprocess.SubprocessError, resources.fs.Refused):
            return dict(result, status="failed", activation="systemd reload or receipt failed; retry apply")
    return result


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.exit("Approved system operation failed; check release, ownership and journal.")
