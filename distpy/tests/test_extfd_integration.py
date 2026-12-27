"""A real extfd registry and real deployment operations, confined to fixture roots."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from extfd_fixture import ROOT, isolated, r
from runner import engine
from runner.adapter import Adapter
from runner.model import CONVERGED, DRIFT, FAILED, MISSING, NodeReport, Result

sys.path[:0] = [str(ROOT / "platforms/windows"), str(ROOT / "distpy")]
import build
import migrate_extfd
import vendor_extfd


class Fixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.bundle = self.root / "bundle"
        self.bundle.mkdir()
        self.enter = isolated(self.root)
        self.enter.__enter__()
        self.addCleanup(self.enter.__exit__, None, None, None)
        self.adapter = Adapter(self.bundle)
        self.adapter.platform = "windows" if os.name == "nt" else "linux"

    def mapping(self, key="machineconfigs.fixture"):
        return r.api.Request(key, r.api.configuration(self.root / key), r.content.Stage({".": b"reviewed"}))


class IntegrationTests(Fixture):
    def test_human_summary_and_json_members(self):
        request = self.mapping()
        row = dict(id=request.rid, status="applied", items=[dict(member=".", action="metadata")])
        result = r.translate(dict(status="applied", results=[row]), [request])
        self.assertEqual(result.detail, "Adjusted permissions on machineconfigs.fixture")
        node = dict(id="test", kind="test", depends_on=[])
        report, = engine.apply([node], Mock(probe=Mock(return_value=Result(MISSING)),
                                             apply=Mock(return_value=result)))
        self.assertEqual(report.as_dict()["extfd"][0]["items"], row["items"])
        row["items"] = [dict(member=f"file{n}", action="install") for n in range(17)]
        row["backups"] = ["receipt"]
        result = r.translate(dict(status="applied", results=[row]), [request])
        self.assertIn("Installed 17 files", result.detail)
        self.assertIn("receipt", result.detail)
        self.assertEqual(len(result.operations[0]["items"]), 17)
        row.update(status="conflict", items=[dict(member=f"edit{n}", action="drift") for n in range(4)])
        result = r.translate(dict(status="conflict", results=[row], review="transient"))
        self.assertTrue(all(f"edit{n}" in result.detail for n in range(4)))
        self.assertNotIn("transient", json.dumps(result.operations))

    def test_current_live_probe_avoids_an_immediate_repeated_scan(self):
        source = self.bundle / "profiles"
        source.mkdir()
        (source / "sync.prf").write_bytes(b"fixture")
        node = dict(id="unison.profiles", kind="unison-profiles", args=["profiles"],
                    depends_on=[], refresh_on_apply=True, runtime_source=str(source))
        self.assertEqual(self.adapter.apply(node).status, CONVERGED)
        with patch.object(r.content, "stage_source", wraps=r.content.stage_source) as stage:
            report, = engine.apply([node], self.adapter)
        self.assertEqual(report.status, CONVERGED)
        self.assertEqual(report.action, "already in place")
        self.assertEqual(sum(call.args[3] is None for call in stage.call_args_list), 1)

    def test_bootstrap_uses_locked_runtime_without_a_share_or_installed_command(self):
        vendor_extfd.stage(self.bundle)
        node = dict(id="extfd.command", kind="bin-script", args=["config/shared/extfd", "extfd", "extfd.py"])
        with patch.dict(os.environ, {"PATH": ""}):
            self.assertEqual(self.adapter.probe(node).status, MISSING)
            self.assertFalse((self.root / "Registry").exists())
            outcome = self.adapter.apply(node)
            self.assertEqual(outcome.status, CONVERGED, outcome.detail)
        requests = r.user_requests(self.bundle, self.adapter.platform, node)
        launcher = Path(requests[-1].config["destination"])
        command = ["cmd.exe", "/d", "/c", str(launcher)] if os.name == "nt" else [str(launcher)]
        run = subprocess.run([*command, "--version"], cwd=self.root, capture_output=True, text=True, timeout=20)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout.strip(), "extfd " + r.VERSION)
        if os.name == "nt":
            from windows_guard import GUARD
            run = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                                  GUARD + "\n& $env:FIXTURE_EXTFD --version\nexit $LASTEXITCODE"],
                                 env=dict(os.environ, FIXTURE_EXTFD=str(launcher)), cwd=self.root,
                                 capture_output=True, text=True, timeout=20)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual(run.stdout.strip(), "extfd " + r.VERSION)
        shutil.rmtree(self.bundle)
        # Start the installed interpreter payload in another process, with
        # only the OS registry location redirected to the disposable fixture.
        script = Path(requests[0].config["destination"]) / "extfd_api.py"
        script.unlink()
        run = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import extfd, extfd_store
extfd_store.roots = lambda system: (Path.cwd() / "Registry", Path.cwd() / "State")
sys.exit(extfd.main(["update", sys.argv[2]]))
""", str(script.parent), requests[0].rid], cwd=self.root, capture_output=True, text=True, timeout=30)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(script.read_bytes(), (r.RUNTIME / script.name).read_bytes())

    def test_disconnected_cache_then_standalone_update_and_prune(self):
        profile = json.loads((ROOT / "profiles/laptop.json").read_bytes())
        selection = build.resolve_machine_selections_with_sources(profile)
        plan = build.build_execution_plan("laptop", "windows", *selection)
        node = next(n for n in plan["nodes"] if n["id"] == "agents.configs")
        self.assertEqual(node["runtime_source"], r"Z:\Documents\AgentConfigs")
        self.assertEqual(r.identities(node), ["machineconfigs.agentconfigs"])
        source = self.root / "offline"
        node["runtime_source"] = str(source)
        initial = self.bundle / node["args"][0]
        initial.mkdir(parents=True)
        (initial / "AGENTS.md").write_bytes(b"initial")
        (initial / "old").write_bytes(b"old")
        request, = r.user_requests(self.bundle, self.adapter.platform, node)
        destination = Path(request.config["destination"])
        self.assertEqual(self.adapter.apply(node).status, CONVERGED)
        self.assertEqual(self.adapter.probe(node).status, FAILED)
        self.assertEqual((destination / "AGENTS.md").read_bytes(), b"initial")
        (destination / "local").write_bytes(b"unmanaged")
        (source / ".git").mkdir(parents=True)
        (source / ".git/config").write_bytes(b"excluded")
        (source / "edit.tmp").touch()
        (source / "AGENTS.md").write_bytes(b"new")
        (destination / "old").write_bytes(b"edited")
        blocked = self.adapter.probe(node)
        self.assertEqual(blocked.status, DRIFT)
        self.assertFalse(blocked.replaceable)
        self.assertEqual((destination / "AGENTS.md").read_bytes(), b"initial")
        (destination / "old").write_bytes(b"old")
        shutil.rmtree(self.bundle)
        self.assertEqual(r.extfd.main(["update", request.rid]), 0)
        self.assertEqual({p.name for p in destination.iterdir()}, {"AGENTS.md", "local"})
        self.assertEqual((destination / "AGENTS.md").read_bytes(), b"new")

    def test_staged_consent_expires_on_source_or_local_change(self):
        file = self.bundle / "snippet"
        file.write_bytes(b"first")
        node = dict(id="test.snippet", kind="bash-profile-snippet", args=["snippet"],
                    depends_on=[], stage=3, replace_on_drift=True)
        adapter = Adapter(self.bundle)
        adapter.platform = "linux"
        request, = r.user_requests(self.bundle, adapter.platform, node)
        target = Path(request.config["destination"])
        target.parent.mkdir(parents=True)
        target.write_bytes(b"my edits")
        def approve(item, result):
            self.assertTrue(result.review)
            file.write_bytes(b"changed after approval")
            return True
        report, = engine.apply([node], adapter, ask=approve)
        self.assertEqual(report.status, DRIFT)
        self.assertEqual(target.read_bytes(), b"my edits")
        token = adapter.probe(node).review
        target.write_bytes(b"later edits")
        self.assertEqual(adapter.deploy_resource(node, True, token).status, FAILED)
        self.assertEqual(target.read_bytes(), b"later edits")

    def test_reconcile_only_complete_verified_selection_and_exact_namespace(self):
        old, unrelated = self.mapping(), self.mapping("machineconfigs2.other")
        r.api.converge([old, unrelated], writing=True)
        node = dict(id="package.test", kind="package", supported=True)
        plan = dict(platform="windows", complete_selection=True, extfd_version=r.VERSION, nodes=[node])
        manifest = dict(extfd_version=r.VERSION, partial=False, configurations=[node["id"]])
        report = NodeReport(node, CONVERGED)
        for fields, reports, writing in (({"partial": True}, [report], True), ({"offline": True}, [report], True),
                                         ({}, [], True), ({}, [NodeReport(node, FAILED)], True), ({}, [report], False)):
            (self.bundle / "BUILD-MANIFEST.json").write_text(json.dumps(dict(manifest, **fields)))
            r.reconcile(self.bundle, plan, reports, writing)
            self.assertEqual(r.api.retire("machineconfigs", set(), writing=False), [old.rid])
        self.assertEqual(r.reconcile(self.bundle, plan, [report], True).status, CONVERGED)
        store = r.storage.Store(False)
        with store.open(False):
            self.assertEqual(list(store.entries), [unrelated.rid])
            self.assertEqual(store.archives[0]["id"], old.rid)
            self.assertEqual(store.baseline(store.archives[0]["entry"])["revision"], 1)
        self.assertEqual(Path(old.config["destination"]).read_bytes(), b"reviewed")

    def test_linux_cannot_retire_user_entries_if_protected_reconciliation_fails(self):
        old = self.mapping()
        r.api.converge([old], writing=True)
        node = dict(id="package.test", kind="package", supported=True)
        plan = dict(platform="linux", complete_selection=True, extfd_version=r.VERSION, nodes=[node])
        manifest = dict(extfd_version=r.VERSION, partial=False, configurations=[node["id"]])
        (self.bundle / "BUILD-MANIFEST.json").write_text(json.dumps(manifest))
        adapter = Mock()
        adapter.system_reconcile.side_effect = ValueError("unavailable")
        with self.assertRaisesRegex(ValueError, "unavailable"):
            r.reconcile(self.bundle, plan, [NodeReport(node, CONVERGED)], True, adapter)
        self.assertEqual(r.api.retire("machineconfigs", set(), writing=False), [old.rid])

    def test_binary_confidential_input_never_pinned_or_logged(self):
        payload = b"\x00fixture-secret\xff\n"
        req = r.api.Request("machineconfigs.secret", r.api.configuration(
            self.root / "secret", delivery="supplied", confidential=True), r.content.Stage({".": payload}))
        report = r.api.converge([req], writing=True)
        self.assertEqual((self.root / "secret").read_bytes(), payload)
        self.assertNotIn("fixture-secret", repr((req, report, r.translate(report))))
        for path in (self.root / "State").glob("*.json"):
            self.assertNotIn(r.content.pack(payload).encode(), path.read_bytes())
            self.assertNotIn(hashlib.sha256(payload).hexdigest().encode(), path.read_bytes())
        req.stage = None
        with self.assertRaises(r.fs.Refused):
            r.api.converge([req], writing=True)
        self.assertEqual((self.root / "secret").read_bytes(), payload)

    def test_release_hash_and_privilege_guards(self):
        with patch.object(vendor_extfd, "LOCK", self.bundle / "fake.lock"):
            vendor_extfd.LOCK.write_text("{}")
            with self.assertRaisesRegex(ValueError, "reviewed lock"):
                vendor_extfd.stage(self.bundle)
        with self.assertRaises(ValueError):
            r.system_requests(self.bundle, {"kind": "managed-file", "runtime_source": "/mutable"})
        req, = r.system_requests(self.bundle, dict(kind="managed-directory", id="serverbackups.metrics-directory",
            args=["/var/lib/example", "root", "root", "0755", "preserve"]))
        self.assertTrue(req.config["preserve"])
        self.assertEqual(req.config["delivery"], "none")

    def test_linux_dropin_selection_preflight_and_activation(self):
        # Map only test destinations into a disposable user registry; no sudo.
        names = ["demo@.service", "second.service"]
        node = dict(id="serverbackups.metrics-dropins", kind="systemd-dropins",
                    args=["dropins", ",".join(names)])
        target = self.root / "units"
        for name in names:
            source = self.bundle / "dropins" / (name + ".d/machineconfigs-metrics.conf")
            source.parent.mkdir(parents=True)
            source.write_bytes(b"[Service]\n")
        with self.assertRaises(ValueError):
            r.system_requests(self.bundle, dict(node, args=["dropins", "../unsafe.service"]))
        requests = r.system_requests(self.bundle, node)
        for request in requests:
            config = request.config
            self.assertEqual((config["mode"], config["uid"], config["gid"]), (0o644, 0, 0))
            local = target / Path(config["destination"]).relative_to(Path("/etc/systemd/system"))
            request.config = r.api.configuration(local)
        second = Path(requests[1].config["destination"])
        second.parent.mkdir(parents=True)
        second.write_bytes(b"local changes")
        unrelated = second.parent / "unrelated.conf"
        unrelated.touch()
        result = r.api.converge(requests, writing=True)
        self.assertEqual(result["status"], "conflict")
        self.assertFalse(Path(requests[0].config["destination"]).exists())
        r.api.converge(requests, writing=True, approval=result["review"])
        self.assertEqual(r.api.converge(requests, writing=False)["status"], "current")
        self.assertTrue(unrelated.is_file())
        deploy = runpy.run_path(str(ROOT / "platforms/linux/consumers/approved.py"))["deploy"]
        store = r.storage.Store(False)
        with patch.object(r, "system_requests", return_value=requests), \
                patch.object(r.storage, "Store", return_value=store), \
                patch.object(r.api, "converge", return_value=result) as operation, \
                patch.object(subprocess, "run") as run:
            deploy(r, node, "apply", "-")
            run.assert_not_called()
            operation.return_value = {"status": "current", "results": []}
            self.assertEqual(r.translate(deploy(r, node, "verify", "-")).status, MISSING)
            run.assert_not_called()
            run.side_effect = subprocess.CalledProcessError(1, "systemctl")
            self.assertEqual(r.translate(deploy(r, node, "apply", "-")).status, FAILED)
            self.assertEqual(r.translate(deploy(r, node, "verify", "-")).status, MISSING)
            run.side_effect = None
            deploy(r, node, "apply", "-")
            self.assertEqual(run.call_args.args[0], ["/usr/bin/systemctl", "daemon-reload"])
            self.assertTrue(operation.call_args.kwargs["system"])
            run.reset_mock()
            for mode in ("verify", "apply"):
                self.assertEqual(r.translate(deploy(r, node, mode, "-")).status, CONVERGED)
            run.assert_not_called()


@unittest.skipUnless(os.name == "nt", "Windows migrated SSH ownership")
class SSHOwnerTests(Fixture):
    def setUp(self):
        super().setUp()
        from runner import ssh_owner
        self.owner = ssh_owner
        self.node = dict(id="ssh.config", kind="ssh-config", args=["source"], stage=3,
                         depends_on=[], replace_on_drift=True, refresh_on_apply=True)
        (self.bundle / "source").write_bytes(b"# synthetic fragment\n")
        self.adapter.probe_configuration = Mock(return_value=Result(CONVERGED))
        self.request, = r.user_requests(self.bundle, "windows", self.node)
        self.target = Path(self.request.config["destination"])
        self.assertEqual(self.adapter.apply(self.node).status, CONVERGED)
        self.original = self.target.read_bytes()
        r.fs.win.set_acl(self.target, False, False, f"D:P(A;;FA;;;{r.fs.win.user_sid()})")
        self.store = r.storage.Store(False)
        with self.store.open(True):
            rid = self.request.rid
            entry = self.store.entries[rid]
            self.receipt = self.store.path(entry, "legacy-" + hashlib.sha256(b".").hexdigest())
            digest = hashlib.sha256(self.original).hexdigest()
            self.store.write(self.receipt, dict(id=rid, member=".", record=r.content.pack(digest.encode())))
        # A normal test process cannot assign Administrators as the owner.
        # Simulate just that initial descriptor and exercise real handle I/O.
        self.descriptor = f"O:BAD:PAI(A;;FA;;;{r.fs.win.user_sid()})"
        security = r.fs.win.security
        override = patch.object(r.fs.win, "security", side_effect=lambda path:
                                self.descriptor if path == self.target and self.descriptor else security(path))
        override.start()
        self.addCleanup(override.stop)

    def test_only_explicit_consent_repairs_the_exact_migrated_fragment(self):
        before = self.adapter.probe(self.node)
        self.assertEqual(before.status, DRIFT)
        self.assertTrue(before.ownership_repair)
        with patch.object(self.owner, "transfer") as transfer:
            for report, in (engine.audit([self.node], self.adapter),
                            engine.apply([self.node], self.adapter, interactive=False),
                            engine.apply([self.node], self.adapter, ask=lambda *_: False)):
                self.assertEqual(report.status, DRIFT)
            transfer.assert_not_called()
        actual = self.owner.set_owner
        def transfer(handle, sid):
            actual(handle, sid)  # Reassign the same user in this disposable fixture.
            self.descriptor = None
        with patch.object(self.owner, "set_owner", side_effect=transfer) as action:
            result, = engine.apply([self.node], self.adapter, ask=lambda *_: True)
        self.assertEqual(result.status, CONVERGED, result.detail)
        self.assertEqual(result.action, "repaired ownership")
        action.assert_called_once()
        self.assertTrue(r.fs.win.protected(r.fs.win.security(self.target), False, False))
        self.assertEqual(self.target.read_bytes(), self.original)
        self.assertTrue(self.receipt.is_file())
        self.assertEqual(self.adapter.probe(self.node).status, CONVERGED)
        self.assertEqual(self.adapter.deploy_resource(self.node, True, before.review).status, FAILED)

    def test_stale_consent_and_untrusted_evidence_never_change_owner(self):
        token = self.adapter.probe(self.node).review
        with patch.object(self.owner, "set_owner") as action:
            self.descriptor = self.descriptor.replace(":PAI", ":P")
            self.assertEqual(self.adapter.deploy_resource(self.node, True, token).status, FAILED)
            self.target.write_bytes(b"edited locally")
            self.assertEqual(self.adapter.probe(self.node).status, FAILED)
            self.target.write_bytes(self.original)
            self.descriptor += "(A;;FA;;;WD)"
            self.assertEqual(self.adapter.probe(self.node).status, FAILED)
            self.descriptor = self.descriptor.split("(A;;FA;;;WD)")[0]
            self.receipt.rename(self.receipt.with_suffix(".held"))
            self.assertEqual(self.adapter.probe(self.node).status, FAILED)
            action.assert_not_called()


class MigrationTests(Fixture):
    def setUp(self):
        super().setUp()
        self.req = self.mapping()
        self.path = Path(self.req.config["destination"])
        self.path.write_bytes(b"local edits")
        self.record = Path(str(self.path) + ".sha256")
        self.digest = hashlib.sha256(b"historical").hexdigest()
        self.record.write_bytes(self.digest.upper().encode() + b"\r\n")

    def test_diagnostic_trace_shows_operation_without_raw_errors_or_content(self):
        for flags in ([], ["--traceback"]):
            out, err = io.StringIO(), io.StringIO()
            with patch.object(migrate_extfd, "installed", return_value=[self.req]), \
                    patch.object(r.storage.Store, "registration", side_effect=ValueError("sensitive example")), \
                    redirect_stdout(out), redirect_stderr(err):
                self.assertEqual(migrate_extfd.main(["--dry-run", *flags]), 2)
            self.assertEqual(out.getvalue(), "")
            diagnostic = err.getvalue()
            self.assertIn("machineconfigs.fixture: check registration and historical baseline", diagnostic)
            self.assertIn("ValueError", diagnostic)
            self.assertEqual("Traceback (sanitized" in diagnostic, bool(flags))
            if flags:
                self.assertIn("migrate_extfd.py:", diagnostic)
            for private in ("sensitive example", str(self.root), self.digest, "local edits"):
                self.assertNotIn(private, diagnostic)
            self.assertFalse((self.root / "State").exists())

    def test_preview_malformed_sidecar_reports_safe_reason(self):
        self.record.write_bytes(b"private example")
        row, = migrate_extfd.migrate([self.req], False)
        self.assertEqual(row["operation"], "read legacy sidecar")
        self.assertEqual(row["reason"], "invalid sidecar")
        self.assertNotIn("private example", json.dumps(row))
        self.assertEqual(self.record.read_bytes(), b"private example")
        self.assertFalse((self.root / "Registry").exists())

    def test_historical_baseline_preserves_drift_and_repeat_is_safe(self):
        before = self.record.read_bytes()
        preview, = migrate_extfd.migrate([self.req], False)
        self.assertTrue(preview["drift"])
        self.assertFalse((self.root / "State").exists())
        row, = migrate_extfd.migrate([self.req], True)
        self.assertEqual(row["status"], "archived")
        self.assertFalse(self.record.exists())
        self.assertEqual(self.path.read_bytes(), b"local edits")
        store = r.storage.Store(False)
        with store.open(False):
            self.assertEqual(store.baseline(store.entries[self.req.rid])["files"]["."], self.digest)
            self.assertEqual(r.content.unpack(store.read(store.state / row["archive"])["record"]), before)
        self.assertEqual(r.api.converge([self.req], writing=False)["status"], "conflict")
        row, = migrate_extfd.migrate([self.req], True)
        self.assertEqual(row["status"], "already recorded")
        self.assertTrue(row["drift"])

    def test_matching_sidecar_permits_only_a_later_reviewed_refresh(self):
        self.path.write_bytes(b"historical")
        row, = migrate_extfd.migrate([self.req], True)
        self.assertFalse(row["drift"])
        self.assertEqual(self.path.read_bytes(), b"historical")
        self.assertEqual(r.api.converge([self.req], writing=False)["status"], "pending")
        self.assertEqual(r.extfd.main(["update", self.req.rid]), 0)
        self.assertEqual(self.path.read_bytes(), b"reviewed")
        self.assertEqual(r.api.converge([self.req], writing=False)["status"], "current")

    def test_invalid_missing_and_interrupted_archive(self):
        with patch.object(r.storage.Store, "baseline", side_effect=ValueError("verification failed")):
            with self.assertRaises(ValueError):
                migrate_extfd.migrate([self.req], True)
        self.assertTrue(self.record.exists())
        self.assertEqual(migrate_extfd.migrate([self.req], True)[0]["status"], "archived")
        self.record.write_bytes(b"bad")
        self.assertIn("malformed", migrate_extfd.migrate([self.req], True)[0]["status"])
        self.record.write_bytes(b"0" * 64)
        self.assertIn("differs", migrate_extfd.migrate([self.req], True)[0]["status"])
        self.assertTrue(self.record.exists())
        other = self.mapping("machineconfigs.missing")
        self.assertEqual(migrate_extfd.migrate([other], True)[0]["status"], "no sidecar")
        self.assertEqual(r.api.retire("machineconfigs", set(), writing=False), [self.req.rid])
