"""Bounded, parallel review and staging of external build inputs."""
import hashlib
import json
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

if __name__ == "__main__":
    # The worker runs under -I -S. Only import the builder's own helpers.
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import exports
import sources


def file_hash(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def selected_files(base, key, task):
    if "export_spec" in task:
        saved = exports.saved_files_at(base, key, task["export_spec"], task["before_export"])
        return [(base / item["path"], sources.bundle_path(item)) for item in saved]
    return sources.files_at(base, **task)


def scan(base, tasks, notify, payload=None, approved=None):
    """One logical root per worker. Never send file contents to the parent."""
    paths, hashes = {}, {}
    revision = state = None
    for key, task in tasks.items():
        notify(key)
        if not paths and not base.is_dir():
            raise ValueError("Source folder became unavailable. Reconnect and retry.")
        files = selected_files(base, key, task)
        paths[key] = [relative for _, relative in files]
        if payload is not None:
            if paths[key] != approved[key]:
                raise ValueError("External files changed since review. Review the build again.")
            sources.copy_files(files, payload)
        else:
            for local, relative in files:
                if relative not in hashes:
                    hashes[relative] = file_hash(local)
            if state is None and (files or "export_spec" not in task):
                revision, state = sources.git_state(base)
    return {"paths": paths, "revision": revision, "state": state, "hashes": hashes}


def _worker():
    job = json.load(sys.stdin)
    try:
        result = scan(Path(job["base"]), job["tasks"],
                      lambda key: print(json.dumps({"active": key}), flush=True),
                      Path(job["payload"]) if job["payload"] else None, job["approved"])
        print(json.dumps({"result": result}))
    except (OSError, ValueError, RuntimeError) as exc:
        print(json.dumps({"error": str(exc)}))


def _exchange(process, root, job, events):
    # A stalled SMB call can even delay pipe EOF after kill on Windows. Keep
    # all blocking pipe I/O and reaping off the launcher's main thread.
    try:
        with process.stdin:
            json.dump(job, process.stdin)
        with process.stdout:
            for line in process.stdout:
                events.put((root, json.loads(line)))
        events.put((root, {"exit": process.wait()}))
    except (OSError, ValueError, TypeError) as exc:
        events.put((root, {"error": f"Worker communication failed: {exc}"}))


def run(groups, report, *, payload=None, approved=None, timeout=60):
    """Run independent roots concurrently, with a deadline per configuration."""
    if (payload is None) != (approved is None):
        raise ValueError("Staging requires the reviewed external files.")
    events = queue.Queue()
    running, active, deadlines, results = {}, {}, {}, {}
    phase = "Copying" if payload is not None else "Reviewing"
    start = time.monotonic()
    next_update = start + 5
    try:
        for root, group in groups.items():
            job = {**group, "payload": str(payload) if payload else None,
                   "approved": approved[root]["paths"] if approved is not None else None}
            process = subprocess.Popen(
                [sys.executable, "-I", "-S", "-B", __file__],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8")
            running[root] = process
            active[root] = next(iter(group["tasks"]))
            deadlines[root] = time.monotonic() + timeout
            threading.Thread(target=_exchange, args=(process, root, job, events), daemon=True).start()

        while running:
            now = time.monotonic()
            if now >= next_update:
                report(f"{phase} external files ({now - start:.0f}s), still working on: "
                       + ", ".join(sorted(active.values())))
                next_update = now + 5
            for root, deadline in deadlines.items():
                if now >= deadline:
                    raise TimeoutError(f"{phase} {active[root]} ({root}) timed out after {timeout}s. "
                                       "Check the share and retry. No build was published.")
            try:
                root, event = events.get(timeout=min(next_update, *deadlines.values()) - now)
            except queue.Empty:
                continue
            if "active" in event:
                active[root] = event["active"]
                deadlines[root] = time.monotonic() + timeout
                report(f"{phase} {active[root]} ({root})")
            elif "result" in event:
                if event["result"]["paths"].keys() != groups[root]["tasks"].keys():
                    raise RuntimeError(f"Incomplete external file scan for {root}.")
                results[root] = event["result"]
            elif "error" in event:
                raise ValueError(f"{active[root]} ({root}): {event['error']}")
            elif "exit" in event:
                if event["exit"] != 0 or root not in results:
                    raise RuntimeError(f"External worker failed for {active[root]} ({root}).")
                del running[root], active[root], deadlines[root]
    finally:
        for process in running.values():
            if process.poll() is None:
                process.kill()
        # Give Windows a bounded chance to release staging file handles before
        # cleanup. A blocked SMB request can outlive TerminateProcess.
        for process in running.values():
            try:
                process.wait(timeout=0.25)
            except subprocess.TimeoutExpired:
                pass
    return results


def provenance(results):
    return [{"root": root, "revision": result["revision"], "state": result["state"],
             "files": [{"path": path, "sha256": digest}
                       for path, digest in sorted(result["hashes"].items())]}
            for root, result in sorted(results.items()) if result["state"] is not None]


def verify_staged(review, hashed_files):
    expected = {item["path"]: item["sha256"] for root in review for item in root["files"]}
    actual = {item["path"]: item["sha256"] for item in hashed_files if item["path"].startswith("external/")}
    if actual != expected:
        raise ValueError("External files changed since review. Review the build again.")


if __name__ == "__main__":
    _worker()
