"""Export (docs/specs/export.md): builder, runner and readiness, on temporary folders only."""
import copy
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "distpy"), str(ROOT / "platforms" / "shared")]
import build  # noqa: E402
import exports  # noqa: E402
from runner import cli, exporting  # noqa: E402
from runner.model import BLOCKED, CONVERGED, DRIFT, MISSING, SKIPPED, WARNING, NodeReport, Result  # noqa: E402

PRIVATE = b"PRIVATE-KEY-FIXTURE-never-in-a-report"


def load(name):
    spec = importlib.util.spec_from_file_location(f"export_test_{name}", ROOT / "platforms" / "windows" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def profile(name):
    return json.loads((ROOT / "profiles" / f"{name}.json").read_text(encoding="utf-8"))


def planned(data):
    ids, configs, selected = build.resolve_machine_selections_with_sources(data)
    plan = build.build_execution_plan(data["id"], "windows", ids, configs, selected, data["identity"]["hostname"])
    return ids, configs, {node["id"]: node for node in plan["nodes"]}, plan


class BuilderTests(unittest.TestCase):
    def test_export_and_install_use_the_same_folder(self):
        for name in ("winvm", "desktop"):
            _, _, nodes, _ = planned(profile(name))
            with self.subTest(profile=name):
                ssh = nodes["ssh.identity"]
                self.assertEqual(ssh["args"][1], f"external/machine-secrets/{ssh['export']['path']}")
                self.assertEqual(ssh["export"]["path"], f"sshkeys/{name}")
                tunnel = nodes["wireguard.talos-tunnel"]
                self.assertEqual(tunnel["args"][8], f"external/machine-secrets/{tunnel['export']['path']}")
                settings = nodes["unison.settings"]
                self.assertEqual(settings["args"][0], "external/{root}/{path}/{file}".format(
                    root=settings["export"]["root"], path=settings["export"]["path"],
                    file=settings["export"]["files"][0]))

    def test_the_store_is_never_a_prerequisite_of_apply(self):
        for name in ("winvm", "desktop"):
            _, _, nodes, _ = planned(profile(name))
            for node in nodes.values():
                self.assertNotIn("export.store", node["depends_on"], node["id"])
                if node.get("export"):
                    self.assertEqual(node["export_depends_on"], ["export.store"])

    def test_a_unique_path_is_never_derived_from_the_profile(self):
        data = profile("winvm")
        del data["configuration_settings"]["wireguard.talos-tunnel"]["export_path"]
        with self.assertRaisesRegex(ValueError, "set export_path"):
            planned(data)
        data = profile("winvm")
        del data["configuration_settings"]["unison.settings"]
        with self.assertRaisesRegex(ValueError, "set source_path"):
            planned(data)

    def test_two_profiles_cannot_share_or_nest_a_unique_path(self):
        for path in ("wireguard/desktop", "WIREGUARD/Desktop", "wireguard/desktop/inner"):
            data = profile("winvm")
            data["configuration_settings"]["wireguard.talos-tunnel"]["export_path"] = path
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "share the export path"):
                planned(data)

    def test_a_required_only_configuration_is_compared_across_profiles(self):
        # ssh.identity joins through requires, never through a group.
        data = profile("winvm")
        data["configuration_settings"]["ssh.identity"]["source_path"] = "sshkeys/desktop"
        with self.assertRaisesRegex(ValueError, "share the export path"):
            planned(data)

    def test_a_managed_file_installs_without_an_export_store(self):
        data = profile("winvm")
        data["configuration_includes"].remove("export.store")
        ids, configs, _, _ = planned(data)
        with tempfile.TemporaryDirectory() as folder, patch("sources.resolve_root", return_value=Path(folder)):
            saved = Path(folder) / "unison" / "winvm"
            saved.mkdir(parents=True)
            (saved / "config.ini").write_text("x")
            spec = configs["unison.settings"]["windows"]
            self.assertEqual(len(build.export_payload("unison.settings", spec, ids, configs, "windows")), 1)

    def test_without_a_store_nothing_exports_and_placeholders_are_allowed(self):
        data = profile("winvm")
        data["configuration_includes"].remove("export.store")
        del data["configuration_settings"]["wireguard.talos-tunnel"]["export_path"]
        _, _, nodes, _ = planned(data)
        self.assertFalse([node for node in nodes.values() if node.get("export")])

    def test_export_blocks_are_validated(self):
        spec = build.apply_configuration_layers(build.load_configuration_catalogs()[0], {})["ssh.identity"]["windows"]
        for change in ({"unique": False}, {"from": r"%USERPROFILE%\..\x"}, {"from": "relative"},
                       {"files": ["id_ed25519", "../x"]}, {"root": "machine-secrets"}, {"private_key": "k"},
                       {"from": "%TEMP%\\x"}, {"other": 1}):
            changed = copy.deepcopy(spec)
            changed["export"].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                exports.validate("windows", "ssh.identity", changed)
        with self.assertRaisesRegex(ValueError, "no macos export"):
            exports.validate("macos", "ssh.identity", spec)

    def test_only_named_files_are_bundled_never_the_backups(self):
        ids, configs, _, _ = planned(profile("winvm"))
        with tempfile.TemporaryDirectory() as folder:
            saved = Path(folder) / "secrets" / "sshkeys" / "winvm"
            (saved / "backup" / "20260101").mkdir(parents=True)
            (saved / "backup" / "20260101" / "id_ed25519").write_bytes(b"older key")
            for name in ("id_ed25519", "id_ed25519.pub"):
                (saved / name).write_bytes(b"fixture")
            payload = Path(folder) / "payload"
            with patch("sources.resolve_root", return_value=Path(folder) / "secrets"):
                copied = build.safe_copy_selected_config(
                    "ssh.identity", configs["ssh.identity"], "windows", payload, ids, configs)
            self.assertEqual(sorted(copied), ["external/machine-secrets/sshkeys/winvm/id_ed25519",
                                              "external/machine-secrets/sshkeys/winvm/id_ed25519.pub"])
            self.assertFalse(list(payload.rglob("backup")))

    def test_before_export_is_the_only_way_to_build_without_saved_keys(self):
        ids, configs, _, _ = planned(profile("winvm"))
        with tempfile.TemporaryDirectory() as folder, patch("sources.resolve_root", return_value=Path(folder)):
            spec = configs["ssh.identity"]["windows"]
            with self.assertRaisesRegex(ValueError, "BeforeExport"):
                exports.saved_files(ROOT, "ssh.identity", spec)
            self.assertEqual(exports.saved_files(ROOT, "ssh.identity", spec, before_export=True), [])
            # What enrollment can do without is optional.
            tunnel = configs["wireguard.talos-tunnel"]["windows"]
            self.assertEqual(exports.saved_files(ROOT, "wireguard.talos-tunnel", tunnel), [])
            partial = Path(folder) / "wireguard" / "winvm"
            partial.mkdir(parents=True)
            (partial / "TalosVPN.client.json").write_text("{}")
            with self.assertRaisesRegex(ValueError, "only partly exported"):
                exports.saved_files(ROOT, "wireguard.talos-tunnel", tunnel, before_export=True)

    def test_repeat_command_keeps_before_export(self):
        command = build.repeat_build_command("winvm", "1.2.3", "finish", Path("dist"), before_export=True)
        self.assertTrue(command.endswith(" -BeforeExport"))


class FakeMachine:
    """An adapter whose only real effects are the temporary folders."""

    def __init__(self, install="install-1", store=CONVERGED, key=PRIVATE):
        self.install, self.store, self.key = install, store, key
        self.calls = []

    def probe(self, node):
        return Result(self.store if node["id"] == "export.store" else CONVERGED, "probed")

    def apply(self, node):
        raise AssertionError("export never applies")

    replace = apply

    def install_id(self):
        return self.install

    def host_facts(self):
        return {"host": "test"}

    def unmanaged_inventory(self, nodes):
        return None

    def begin(self, mode, nodes, interactive):
        self.calls.append(("begin", mode, [node["id"] for node in nodes]))

    def export_key_matches(self, node, local, saved):
        return saved == self.key

    def read_export_key(self, node, local):
        self.calls.append(("key",))
        if self.key is None:
            return None, Result(SKIPPED, "administrator approval was declined")
        return self.key, Result(CONVERGED, "key read")


class ExportRunTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.local, self.secrets = self.base / "local", self.base / "secrets"
        self.local.mkdir()
        self.secrets.mkdir()
        self.store = {"id": "export.store", "name": "export.store", "kind": "export-store", "export_only": True,
                      "roots": {"machine-secrets": str(self.secrets)}, "depends_on": ["smb.storage"]}
        self.share = {"id": "smb.storage", "name": "smb.storage", "kind": "smb-share-mount"}
        self.item = {"id": "unison.settings", "name": "unison.settings", "kind": "managed-file",
                     "export_depends_on": ["export.store"],
                     "export": {"root": "machine-secrets", "path": "unison/vm", "from": str(self.local),
                                "files": ["config.ini"]}}
        self.saved = self.secrets / "unison" / "vm" / "config.ini"
        self.machine = FakeMachine()

    def nodes(self):
        return [self.item, self.share, self.store]

    def pool(self):
        return {node["id"]: NodeReport(node, self.machine.probe(node).status) for node in (self.share, self.store)}

    def run_export(self, ask=None, interactive=True):
        reports = exporting.run(self.nodes(), self.machine, self.pool(), "vm", {"version": "1"}, {"host": "t"},
                                interactive=interactive, ask=ask)
        return {report.id: report for report in reports}[self.item["id"]]

    def audit(self):
        reports = exporting.audit(self.nodes(), self.machine, self.pool(), "vm")
        return {report.id: report for report in reports}[self.item["id"]]

    def never(self, *args):
        raise AssertionError("must not ask")

    def test_export_writes_then_audit_says_current(self):
        (self.local / "config.ini").write_bytes(b"one")
        self.assertEqual(self.audit().status, MISSING)
        self.assertFalse(self.saved.exists(), "audit writes nothing")
        self.assertEqual(self.run_export(self.never).status, CONVERGED)
        self.assertEqual(self.saved.read_bytes(), b"one")
        self.assertEqual(self.audit().status, CONVERGED)

    def test_this_installs_older_copy_is_replaced_without_asking(self):
        (self.local / "config.ini").write_bytes(b"one")
        self.run_export()
        (self.local / "config.ini").write_bytes(b"two")
        self.assertIn("older copy", self.audit().detail)
        self.assertEqual(self.run_export(self.never).status, CONVERGED)
        self.assertEqual(self.saved.read_bytes(), b"two")
        backup, = (self.saved.parent / "backup").rglob("config.ini")
        self.assertEqual(backup.read_bytes(), b"one")

    def test_a_collision_needs_consent_and_is_backed_up(self):
        self.saved.parent.mkdir(parents=True)
        self.saved.write_bytes(b"theirs")
        (self.local / "config.ini").write_bytes(b"mine")
        self.assertEqual(self.audit().status, DRIFT)
        for ask, interactive in ((None, True), (lambda *a: False, True), (self.never, False)):
            self.assertEqual(self.run_export(ask, interactive).status, DRIFT)
            self.assertEqual(self.saved.read_bytes(), b"theirs")
        self.assertEqual(self.run_export(lambda *a: True).status, CONVERGED)
        self.assertEqual(self.saved.read_bytes(), b"mine")
        backup, = (self.saved.parent / "backup").rglob("config.ini")
        self.assertEqual(backup.read_bytes(), b"theirs")

    def test_an_earlier_installations_copy_asks(self):
        (self.local / "config.ini").write_bytes(b"one")
        self.run_export()
        self.machine = FakeMachine(install="install-2")
        (self.local / "config.ini").write_bytes(b"after reinstall")
        self.assertEqual(self.run_export(None).status, DRIFT)
        self.assertEqual(self.saved.read_bytes(), b"one")

    def test_nothing_to_export_is_converged(self):
        report = self.run_export(self.never)
        self.assertEqual((report.status, report.detail), (CONVERGED, "nothing to export"))
        self.assertEqual(list(self.secrets.iterdir()), [])

    def test_a_partial_local_set_is_never_exported(self):
        self.item["export"]["files"] = ["config.ini", "other.ini"]
        (self.local / "config.ini").write_bytes(b"one")
        self.assertIn("incomplete", self.run_export().detail)
        self.assertFalse(self.saved.exists())

    def test_an_unreachable_store_blocks(self):
        (self.local / "config.ini").write_bytes(b"one")
        self.machine.store = MISSING
        self.assertEqual(self.run_export().status, BLOCKED)
        self.assertEqual(list(self.secrets.iterdir()), [])

    def test_the_store_path_cannot_escape_its_root(self):
        self.item["export"]["path"] = "../outside"
        (self.local / "config.ini").write_bytes(b"one")
        self.assertNotEqual(self.run_export().status, CONVERGED)
        self.assertFalse((self.base / "outside").exists())

    def tunnel(self):
        self.item = {"id": "wireguard.tunnel", "name": "wireguard.tunnel", "kind": "wireguard-client-tunnel",
                     "export_depends_on": ["export.store"],
                     "export": {"root": "machine-secrets", "path": "wireguard/vm", "from": str(self.local),
                                "files": ["T.client.json"], "private_key": "T.key"}}
        (self.local / "T.client.json").write_text('{"public_key": "P", "address": "10.8.0.2/32"}')
        return self.secrets / "wireguard" / "vm"

    def test_the_key_is_saved_but_never_reported_or_recorded(self):
        saved = self.tunnel()
        report = self.run_export()
        self.assertEqual(report.status, CONVERGED, report.detail)
        self.assertEqual((saved / "T.key").read_bytes(), PRIVATE)
        record = (self.secrets / "exports" / "vm.json").read_text()
        for text in (json.dumps(report.as_dict()), record):
            self.assertNotIn(PRIVATE.decode(), text)
        self.assertEqual(self.machine.calls[0], ("begin", "export", ["wireguard.tunnel"]))

    def test_a_current_copy_is_still_checked_against_the_running_tunnel(self):
        saved = self.tunnel()
        self.run_export()
        self.machine.calls.clear()
        report = self.run_export()
        self.assertEqual(report.status, CONVERGED)
        self.assertIn(("key",), self.machine.calls)
        self.assertFalse((saved / "backup").exists(), "nothing changed, so nothing is rewritten")
        # The tunnel changed in the WireGuard app: the read fails, so it isn't safe.
        self.machine.read_export_key = lambda node, local: (None, Result(DRIFT, "not the recorded key"))
        self.assertEqual(self.run_export().status, DRIFT)

    def test_an_address_changed_outside_machineconfigs_is_not_safe(self):
        self.tunnel()
        self.run_export()
        self.machine.export_state_problem = lambda node, local: Result(MISSING, "changed outside")
        self.assertEqual(self.audit().status, MISSING)

    def test_a_restored_record_with_another_key_order_is_current(self):
        self.tunnel()
        self.run_export()
        (self.local / "T.client.json").write_text('{\r\n  "address": "10.8.0.2/32",\r\n  "public_key": "P"\r\n}')
        self.machine.install = "install-2"
        self.assertEqual(self.audit().status, CONVERGED)

    def test_declined_elevation_writes_nothing(self):
        saved = self.tunnel()
        self.machine.key = None
        self.machine.export_key_matches = lambda *args: False
        self.assertEqual(self.run_export().status, SKIPPED)
        self.assertFalse(saved.exists())

    def test_questions_come_before_elevation(self):
        saved = self.tunnel()
        saved.mkdir(parents=True)
        (saved / "T.key").write_bytes(b"someone else's")
        self.assertEqual(self.run_export(lambda *a: False).status, DRIFT)
        self.assertEqual(self.machine.calls, [])

    def cli(self, *args):
        nodes = [{**node, "stage": 3, "depends_on": node.get("depends_on", [])}
                 for node in (self.item, self.share, self.store)]
        (self.base / "execution-plan.json").write_text(json.dumps(
            {"schema_version": 3, "profile": "vm", "platform": "windows", "nodes": nodes}))
        out, err = io.StringIO(), io.StringIO()
        code = cli.main(["--root", str(self.base), "--platform", "windows", "--profile", "vm", *args],
                        adapter=self.machine, out=out, err=err)
        return code, out.getvalue(), err.getvalue()

    def test_command_line_audit_export_audit(self):
        (self.local / "config.ini").write_bytes(b"one")
        code, out, _ = self.cli("--audit", "--non-interactive")
        self.assertEqual(code, 0, "exports never count toward the audit's result")
        self.assertIn("Safe to reset: no (unison.settings)", out)
        code, out, err = self.cli("--export", "--non-interactive")
        self.assertEqual(code, 0, out + err)
        self.assertIn("Safe to reset: yes", out)
        code, out, _ = self.cli("--audit", "--non-interactive", "--json")
        document = json.loads(out)
        self.assertEqual((code, document["schema_version"], document["exports"]["safe_to_reset"]), (0, 5, True))
        self.assertNotIn("export.store", [item["id"] for item in document["nodes"]])

    def test_a_limited_run_does_not_vouch_for_the_machine(self):
        (self.local / "config.ini").write_bytes(b"one")
        code, out, _ = self.cli("--export", "--only", "unison.settings")
        self.assertEqual(code, 0, out)
        self.assertIn("not judged", out)
        self.assertNotIn("Safe to reset: yes", out)

    def test_blocked_export_names_the_root_cause_and_fails(self):
        (self.local / "config.ini").write_bytes(b"one")
        self.machine.probe = lambda node: Result(MISSING, "share is down")
        code, out, _ = self.cli("--export")
        self.assertEqual(code, 4)
        self.assertIn("smb.storage [MISSING]: share is down", out)

    def test_no_store_never_means_safe(self):
        check = {"id": "unison.reset-ready", "kind": "unison-reset-ready", "export_only": True}
        self.assertFalse(exporting.safe_to_reset([NodeReport(check, CONVERGED)]))

    def test_audit_only_reports_the_ordinary_closure(self):
        (self.local / "config.ini").write_bytes(b"one")
        self.machine.probe = lambda node: Result(CONVERGED if node["id"] == "unison.settings" else MISSING, "x")
        code, out, _ = self.cli("--audit", "--only", "unison.settings", "--json", "--non-interactive")
        document = json.loads(out)
        self.assertEqual((code, [item["id"] for item in document["nodes"]]), (0, ["unison.settings"]))

    def test_list_and_apply_leave_the_export_checks_out(self):
        self.assertNotIn("export.store", self.cli("--list")[1])
        self.assertEqual(self.cli("--apply", "--only", "export.store")[0], 2)


class ReadinessTests(unittest.TestCase):
    NOW = datetime(2026, 12, 16, 12, tzinfo=timezone.utc)

    def setUp(self):
        self.module = load("readiness")
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        environment = patch.dict(os.environ, {"LOCALAPPDATA": str(self.base / "l"), "APPDATA": str(self.base / "r")})
        environment.start()
        self.addCleanup(environment.stop)

    def configured(self):
        (self.base / "r" / "unisonw").mkdir(parents=True)
        (self.base / "r" / "unisonw" / "config.ini").write_text("x")
        command = self.base / "unisonw.cmd"
        command.write_text("")
        which = patch.object(self.module.shutil, "which", return_value=str(command))
        which.start()
        self.addCleanup(which.stop)

    def check(self, *runs, code=0):
        profiles = {f"p{index}": {"ME": run} for index, run in enumerate(runs)}
        return self.module.check_unison(24, lambda *a, **k: (code, json.dumps({"profiles": profiles}), "hub down"),
                                        self.NOW, "me")

    def test_spooled_records_are_missing_even_with_the_hub_down(self):
        self.configured()
        (self.base / "l" / "unisonw").mkdir(parents=True)
        (self.base / "l" / "unisonw" / "spool.jsonl").write_text("{}\n{}\n")
        result = self.check(code=2)
        self.assertEqual(result.status, MISSING)
        self.assertIn("2 spooled ledger records", result.detail)

    def test_age_and_result_of_the_last_sync(self):
        self.configured()
        recent = {"time": "2026-12-16T09:00:00Z", "result": "complete"}
        self.assertEqual(self.check(recent).status, CONVERGED)
        self.assertIn("3 days ago", self.check(recent, {**recent, "time": "2026-12-13T12:00:00Z"}).detail)
        self.assertEqual(self.check({**recent, "result": "failed"}).status, WARNING)
        self.assertEqual(self.check().status, WARNING)
        self.assertEqual(self.check(code=2).status, WARNING)

    @unittest.skipUnless(os.name == "nt", "Windows paths")
    def test_the_store_must_be_off_this_machine_and_writable(self):
        roots = {"machine-secrets": str(self.base)}
        result = self.module.check_store(roots, local=lambda path: True)
        self.assertIn("a reset erases", result.detail)
        self.assertEqual(self.module.check_store(roots, local=lambda path: False).status, CONVERGED)
        self.assertEqual(self.module.check_store(roots, writable=lambda path: False, local=lambda path: False).status,
                         MISSING)
        self.assertEqual(self.module.check_store({"x": str(self.base / "absent")}).status, MISSING)
        self.assertTrue(self.module.can_add_files(self.base))
        system = Path(os.environ.get("SystemRoot", r"C:\Windows"))
        self.assertTrue(self.module.on_this_machines_system_drive(system))


if __name__ == "__main__":
    unittest.main()
