"""Tests for the platform-agnostic runner core, adapters and consumer contract."""
import base64
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "platforms" / "shared"))

from runner import cli, engine, plan as plan_module, providers, report  # noqa: E402
from runner.model import (  # noqa: E402
    BLOCKED, CONVERGED, DRIFT, FAILED, MANUAL, MISSING, SKIPPED, UNSUPPORTED,
    WARNING, Result,
)
from runner import process  # noqa: E402


def node(identifier, depends_on=(), **extra):
    return {"id": identifier, "kind": "test-kind", "name": identifier,
            "section": "Configurations", "depends_on": list(depends_on), "selected_via": [], **extra}


class FakeAdapter:
    """Scripted adapter: probe results per node, flipping to CONVERGED after apply."""

    def __init__(self, states, apply_results=None, unmanaged=None, test_results=None):
        self.states = dict(states)
        self.apply_results = apply_results or {}
        self.applied = []
        self.probed = []
        self.tested = []
        self.test_results = test_results or {}
        self.unmanaged = unmanaged

    def host_facts(self):
        return {"host": "test-host"}

    def probe(self, node):
        self.probed.append(node["id"])
        status, detail, *present = self.states.get(node["id"], (CONVERGED, "ok"))
        return Result(status, detail, present=bool(present and present[0]))

    def apply(self, node):
        self.applied.append(node["id"])
        outcome = self.apply_results.get(node["id"], Result(CONVERGED, "applied"))
        if outcome is not None and outcome.status == CONVERGED:
            self.states[node["id"]] = (CONVERGED, "now present")
        return outcome

    def live_test(self, node):
        self.tested.append(node["id"])
        outcome = self.test_results.get(node["id"], Result(CONVERGED, "signed in"))
        if isinstance(outcome, Exception):
            raise outcome
        if outcome is not None and outcome.status == CONVERGED:
            self.states[node["id"]] = (CONVERGED, "session ok")
        return outcome

    def replace(self, node):
        outcome = self.apply(node)
        if outcome is not None and outcome.status == CONVERGED:
            outcome.detail = "backup: /managed/backup/old.123"
        return outcome

    def unmanaged_inventory(self, nodes):
        return self.unmanaged


class ProcessTests(unittest.TestCase):
    def test_failed_apply_reports_the_consumers_last_stderr_line(self):
        script = ("import sys; sys.stderr.write('op: item not found\\n');"
                  "sys.stderr.write('Unresolved WireGuard setup: could not retrieve the server public key.\\n');"
                  "sys.exit(4)")
        with patch.object(process.sys, "stderr", io.StringIO()) as forwarded:
            result = process.consumer_apply([sys.executable, "-c", script])
        self.assertEqual(result.status, MISSING)
        self.assertEqual(result.detail, "Unresolved WireGuard setup: could not retrieve the server public key. (exit 4)")
        self.assertIn("op: item not found", forwarded.getvalue())  # still shown to the operator

    def test_successful_apply_and_missing_binary(self):
        with patch.object(process.sys, "stderr", io.StringIO()):
            self.assertEqual(process.consumer_apply([sys.executable, "-c", "pass"]).status, CONVERGED)
            missing = process.consumer_apply(["definitely-not-a-real-binary-mcfg"])
        self.assertEqual(missing.status, FAILED)
        self.assertIn("not available", missing.detail)

    def test_replacement_preserves_backup_receipt_and_failure(self):
        with patch.object(process, "capture", return_value=(
                0, "Backed up current file to /managed/backup/old.\nInstalled.\n", "")):
            result = process.consumer_replace(["consumer", "replace"])
        self.assertEqual(result.status, CONVERGED)
        self.assertIn("/managed/backup/old", result.detail)
        with patch.object(process, "capture", return_value=(5, "", "symlink refused")):
            self.assertEqual(process.consumer_replace(["consumer", "replace"]).status, DRIFT)

    def test_noisy_stdout_does_not_hide_stderr_failure_or_deadlock(self):
        script = ("import sys; sys.stdout.write('x' * 200000); sys.stdout.flush(); "
                  "sys.stderr.write('specific failure\\n'); sys.exit(4)")
        with patch.object(process.sys, "stderr", io.StringIO()) as forwarded, \
                patch.object(process.sys, "stdout", io.StringIO()) as stdout:
            result = process.consumer_apply([sys.executable, "-c", script])
        self.assertEqual(result.status, MISSING)
        self.assertIn("specific failure", result.detail)
        self.assertEqual(stdout.getvalue(), "")
        self.assertIn("x" * 1024, forwarded.getvalue())

    def test_json_stdout_survives_real_package_and_consumer_children(self):
        script = textwrap.dedent("""
            import sys
            from pathlib import Path
            sys.path.insert(0, sys.argv[1])
            from runner import cli, process, providers
            from runner.adapter import Adapter
            from runner.model import Result, CONVERGED, MISSING
            root, mode = Path(sys.argv[2]), sys.argv[3]
            state = {"installed": False}
            child = [sys.executable, "-c",
                     "import sys; print('CHILD_OUTPUT'); sys.stderr.write('CHILD_DIAGNOSTIC\\\\n')"]
            def capture(argv, **kwargs):
                if "list" in argv:
                    return (0, "git 1.0", "") if state["installed"] else (1, "", "")
                return 0, "", ""
            def install(argv, env=None):
                state["installed"] = True
                return process.interactive(child, env=env)
            class TestAdapter(Adapter):
                platform = "macos"
                def host_facts(self):
                    return {}
                def unmanaged_inventory(self, nodes):
                    return []
                def probe_configuration(self, node):
                    return Result(CONVERGED if state["installed"] else MISSING, "consumer")
                def apply_configuration(self, node):
                    state["installed"] = True
                    return process.consumer_apply(child)
            adapter = TestAdapter(root)
            adapter.providers = [providers.HomebrewProvider(capture, install, lambda _: "brew")]
            raise SystemExit(cli.main(["--root", str(root), "--platform", "macos", "--profile", "test",
                                       "--apply", "--json"], adapter=adapter))
        """)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for kind in ("package", "custom-consumer"):
                item = node("test.item", kind=kind)
                if kind == "package":
                    item.update(provider="homebrew-formula", package="git", reapply_on_failed=False)
                (root / "execution-plan.json").write_text(json.dumps({
                    "schema_version": 3, "profile": "test", "platform": "macos", "nodes": [item]}))
                with self.subTest(kind=kind):
                    result = subprocess.run(
                        [sys.executable, "-c", script, str(ROOT / "platforms/shared"), str(root), kind],
                        capture_output=True, text=True, timeout=30)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    document = json.loads(result.stdout)
                    self.assertTrue(document["converged"])
                    self.assertNotIn("CHILD_OUTPUT", result.stdout)
                    self.assertIn("CHILD_OUTPUT", result.stderr)
                    self.assertIn("CHILD_DIAGNOSTIC", result.stderr)


class EngineTests(unittest.TestCase):
    def test_audit_never_applies_and_reports_blocked_with_observed_state(self):
        nodes = [node("package.op"), node("ssh.keys", ["package.op"])]
        adapter = FakeAdapter({"package.op": (MISSING, "not installed"),
                               "ssh.keys": (MISSING, "no file")})
        reports = engine.audit(nodes, adapter)
        self.assertEqual(adapter.applied, [])
        self.assertEqual([r.status for r in reports], [MISSING, BLOCKED])
        self.assertEqual(reports[1].blocked_by, ["package.op"])
        self.assertIn("no file", reports[1].observed)

    def test_audit_reports_converged_even_when_a_dependency_is_not_ready(self):
        nodes = [node("wireguard.path"), node("network.smb", ["wireguard.path"])]
        adapter = FakeAdapter({"wireguard.path": (MISSING, "no handshake"),
                               "network.smb": (CONVERGED, "keychain ok")})
        statuses = [r.status for r in engine.audit(nodes, adapter)]
        self.assertEqual(statuses, [MISSING, CONVERGED])

    def test_apply_converges_dependencies_first_then_dependents(self):
        nodes = [node("package.op"), node("ssh.keys", ["package.op"])]
        adapter = FakeAdapter({"package.op": (MISSING, ""), "ssh.keys": (MISSING, "")})
        reports = engine.apply(nodes, adapter)
        self.assertEqual(adapter.applied, ["package.op", "ssh.keys"])
        self.assertEqual([r.status for r in reports], [CONVERGED, CONVERGED])

    def test_failure_blocks_only_transitive_dependents(self):
        nodes = [
            node("package.a"), node("test.b", ["package.a"]), node("test.c", ["test.b"]),
            node("package.independent"),
        ]
        adapter = FakeAdapter(
            {"package.a": (MISSING, ""), "test.b": (MISSING, ""), "test.c": (MISSING, ""),
             "package.independent": (MISSING, "")},
            apply_results={"package.a": Result(FAILED, "brew install failed")},
        )
        reports = {r.id: r for r in engine.apply(nodes, adapter)}
        self.assertEqual(reports["package.a"].status, FAILED)
        self.assertEqual(reports["test.b"].status, BLOCKED)
        self.assertEqual(reports["test.c"].status, BLOCKED)
        self.assertEqual(reports["test.c"].blocked_by, ["test.b"])
        self.assertEqual(reports["package.independent"].status, CONVERGED)
        self.assertEqual(adapter.applied, ["package.a", "package.independent"])

    def test_drift_is_never_applied(self):
        nodes = [node("ssh.config")]
        adapter = FakeAdapter({"ssh.config": (DRIFT, "fragment modified")})
        reports = engine.apply(nodes, adapter)
        self.assertEqual(adapter.applied, [])
        self.assertEqual(reports[0].status, DRIFT)
        self.assertIn("refused", reports[0].action)

    def test_converged_nodes_are_left_alone_unless_marked_for_refresh(self):
        nodes = [node("test.a"), node("ssh.keys", refresh_on_apply=True)]
        adapter = FakeAdapter({})
        reports = engine.apply(nodes, adapter)
        self.assertEqual(adapter.applied, ["ssh.keys"])
        self.assertEqual(reports[0].action, "already in place")

    def test_non_interactive_skips_prompting_nodes(self):
        nodes = [node("wireguard.tunnel", interactive=True)]
        adapter = FakeAdapter({"wireguard.tunnel": (MISSING, "no config")})
        reports = engine.apply(nodes, adapter, interactive=False)
        self.assertEqual(reports[0].status, SKIPPED)
        self.assertEqual(adapter.applied, [])

    def test_installed_but_unchecked_is_manual_and_still_gates_dependents_open(self):
        nodes = [node("package.firefox"), node("test.prefs", ["package.firefox"])]
        adapter = FakeAdapter({"package.firefox": (MANUAL, "installed; verify manually", True),
                               "test.prefs": (MISSING, "")})
        reports = engine.apply(nodes, adapter)
        self.assertEqual([r.status for r in reports], [MANUAL, CONVERGED])
        self.assertEqual(reports[0].action, "already in place; verify manually")
        self.assertNotIn("package.firefox", adapter.applied)
        # Manual items are reviewed by hand; they do not hold back convergence.
        self.assertTrue(report.is_converged(reports))
        self.assertEqual(report.root_causes(reports), [])
        self.assertEqual([r.id for r in report.manual_review(reports)], ["package.firefox"])
        audited = engine.audit(nodes, FakeAdapter({"package.firefox": (MANUAL, "installed", True),
                                                   "test.prefs": (MISSING, "")}))
        self.assertEqual([r.status for r in audited], [MANUAL, MISSING])

    def test_manual_install_that_is_absent_still_blocks_dependents(self):
        nodes = [node("package.xcode"), node("test.cli", ["package.xcode"])]
        adapter = FakeAdapter({"package.xcode": (MANUAL, "manual installation: https://x"),
                               "test.cli": (MISSING, "")})
        reports = engine.apply(nodes, adapter)
        self.assertEqual([r.status for r in reports], [MANUAL, BLOCKED])
        self.assertEqual(adapter.applied, [])
        self.assertFalse(report.is_converged(reports))  # the blocked dependent holds it back
        self.assertEqual([r.id for r in report.root_causes(reports)], [])
        self.assertEqual([r.id for r in report.manual_review(reports)], ["package.xcode"])

    def test_no_remediation_keeps_status_and_says_so(self):
        nodes = [node("wireguard.path")]
        adapter = FakeAdapter({"wireguard.path": (MISSING, "no handshake")},
                              apply_results={"wireguard.path": None})
        result = engine.apply(nodes, adapter)[0]
        self.assertEqual(result.status, MISSING)
        self.assertEqual(result.action, "no automatic remediation")

    def test_warning_never_blocks_and_still_counts_as_converged(self):
        nodes = [node("filevault.boot", advisory=True), node("ssh.config", ["filevault.boot"])]
        adapter = FakeAdapter({"filevault.boot": (WARNING, "FileVault is On."),
                               "ssh.config": (MISSING, "sshd off")})
        reports = engine.apply(nodes, adapter)
        self.assertEqual([r.status for r in reports], [WARNING, CONVERGED])
        self.assertEqual(adapter.applied, ["ssh.config"])  # advisory node is never applied
        self.assertIn("advisory", reports[0].action)
        self.assertTrue(report.is_converged(reports))
        self.assertEqual(report.root_causes(reports), [])

    def test_advisory_probe_failure_degrades_to_warning(self):
        class Broken(FakeAdapter):
            def probe(self, node):
                if node["id"] == "filevault.boot":
                    raise RuntimeError("fdesetup missing")
                return super().probe(node)
        nodes = [node("filevault.boot", advisory=True), node("ssh.config", ["filevault.boot"])]
        reports = engine.audit(nodes, Broken({}))
        self.assertEqual([r.status for r in reports], [WARNING, CONVERGED])
        self.assertIn("could not be checked", reports[0].detail)

    def test_unsupported_plan_nodes_are_not_probed(self):
        nodes = [node("test.x", supported=False, detail="no consumer")]
        adapter = FakeAdapter({})
        self.assertEqual(engine.audit(nodes, adapter)[0].status, UNSUPPORTED)
        self.assertEqual(adapter.probed, [])

    def test_probe_exceptions_become_failed_not_crashes(self):
        class Broken(FakeAdapter):
            def probe(self, node):
                raise RuntimeError("boom")
        self.assertEqual(engine.audit([node("package.a")], Broken({}))[0].status, FAILED)

    def test_dry_run_classifies_statically(self):
        reports = engine.plan_only([
            node("package.xcode", detail="manual installation: https://developer.apple.com/xcode/"),
            node("package.none", supported=False, detail="no consumer"),
            node("package.git", detail="homebrew-formula: git"),
        ])
        self.assertEqual([r.status for r in reports], ["PLANNED", UNSUPPORTED, "PLANNED"])
        self.assertEqual(reports[-1].detail, "homebrew-formula: git")


class AuditTestOrSkipTests(unittest.TestCase):
    """An interactive readiness check is tested or skipped, never just failed."""

    SESSION = "onepassword.session"

    def nodes(self):
        return [node("package.op"), node(self.SESSION, ["package.op"], interactive=True, live_testable=True),
                node("ssh.keys", ["package.op", self.SESSION])]

    def audit(self, adapter, answer=None):
        asked = []

        def ask(item, result):
            asked.append((item["id"], result.detail))
            return answer

        reports = engine.audit(self.nodes(), adapter, ask=None if answer is None else ask)
        self.assertEqual(adapter.applied, [])  # audit never applies
        return {r.id: r for r in reports}, asked

    def test_signed_in_is_not_asked_about(self):
        reports, asked = self.audit(FakeAdapter({}), answer=True)
        self.assertEqual((reports[self.SESSION].status, asked), (CONVERGED, []))

    def test_skip_is_reported_but_converged(self):
        for answer, reason in ((False, "skipped by operator"), (None, "no prompt possible")):
            with self.subTest(reason=reason):
                adapter = FakeAdapter({self.SESSION: (MISSING, "signed out")})
                reports, _ = self.audit(adapter, answer)
                session = reports[self.SESSION]
                self.assertEqual((session.status, session.detail), (SKIPPED, f"not tested ({reason})"))
                self.assertEqual(session.observed, "MISSING: signed out")
                self.assertEqual(adapter.tested, [])
                self.assertTrue(report.is_converged(list(reports.values())))
                self.assertEqual(report.root_causes(list(reports.values())), [])

    def test_skip_does_not_hide_a_missing_dependent(self):
        reports, _ = self.audit(FakeAdapter({self.SESSION: (MISSING, "signed out"),
                                             "ssh.keys": (MISSING, "no file")}), answer=False)
        self.assertEqual(reports["ssh.keys"].status, MISSING)
        self.assertFalse(report.is_converged(list(reports.values())))
        self.assertEqual([r.id for r in report.root_causes(list(reports.values()))], ["ssh.keys"])

    def test_successful_test_is_reprobed(self):
        adapter = FakeAdapter({self.SESSION: (MISSING, "signed out")})
        reports, asked = self.audit(adapter, answer=True)
        self.assertEqual(asked, [(self.SESSION, "signed out")])
        self.assertEqual((reports[self.SESSION].status, reports[self.SESSION].detail),
                         (CONVERGED, "session ok"))
        self.assertFalse(reports[self.SESSION].waived)

    def test_failed_test_is_not_converged(self):
        for outcome, status in ((Result(MISSING, "sign-in failed"), MISSING), (None, MISSING),
                                (RuntimeError("boom"), FAILED)):
            with self.subTest(outcome=outcome):
                reports, _ = self.audit(FakeAdapter({self.SESSION: (MISSING, "signed out")},
                                                    test_results={self.SESSION: outcome}), answer=True)
                self.assertEqual(reports[self.SESSION].status, status)
                self.assertFalse(report.is_converged(list(reports.values())))

    def test_setup_problems_are_never_skippable(self):
        for states, status in (({"package.op": (MISSING, ""), self.SESSION: (MISSING, "no op")}, BLOCKED),
                               ({self.SESSION: (FAILED, "bad override")}, FAILED)):
            with self.subTest(status=status):
                reports, asked = self.audit(FakeAdapter(states), answer=False)
                self.assertEqual((reports[self.SESSION].status, asked), (status, []))
                self.assertFalse(report.is_converged(list(reports.values())))

    def test_only_interactive_readiness_checks_are_asked_about(self):
        nodes = [node("wireguard.path"), node("wireguard.tunnel", interactive=True)]
        adapter = FakeAdapter({"wireguard.path": (MISSING, ""), "wireguard.tunnel": (MISSING, "")})
        reports = engine.audit(nodes, adapter, ask=lambda *_: self.fail("asked"))
        self.assertEqual([r.status for r in reports], [MISSING, MISSING])

    def test_apply_non_interactive_skip_still_is_not_converged(self):
        reports = engine.apply(self.nodes(), FakeAdapter({self.SESSION: (MISSING, "signed out")}),
                               interactive=False)
        self.assertEqual(reports[1].status, SKIPPED)
        self.assertFalse(report.is_converged(reports))
        self.assertEqual([r.id for r in report.root_causes(reports)], [self.SESSION])


class Terminal(io.StringIO):
    def isatty(self):
        return True


class TraitAndReplacementTests(unittest.TestCase):
    def test_failed_no_reapply_node_is_blocked_by_failed_prerequisite(self):
        for kind in ("package", "invented-kind"):
            with self.subTest(kind=kind):
                nodes = [
                    node("package.chocolatey", kind=kind, reapply_on_failed=False),
                    node("package.rustdesk", ["package.chocolatey"], kind=kind, reapply_on_failed=False),
                    node("test.downstream", ["package.rustdesk"], kind=kind),
                    node("test.independent", kind=kind, reapply_on_failed=False),
                ]
                adapter = FakeAdapter({
                    "package.chocolatey": (FAILED, "manager installation failed"),
                    "package.rustdesk": (FAILED, "chocolatey tooling is unavailable"),
                    "test.downstream": (MISSING, "not configured"),
                    "test.independent": (FAILED, "installed, but verification failed"),
                })
                reports = engine.apply(nodes, adapter)
                self.assertEqual([item.status for item in reports], [FAILED, BLOCKED, BLOCKED, FAILED])
                self.assertEqual(reports[1].blocked_by, ["package.chocolatey"])
                self.assertEqual(reports[1].observed, "FAILED: chocolatey tooling is unavailable")
                self.assertEqual(reports[1].action, "not attempted")
                self.assertEqual([item.id for item in report.root_causes(reports)],
                                 ["package.chocolatey", "test.independent"])
                self.assertEqual(adapter.applied, [], "failed installed nodes must never be reinstalled")

    def test_manual_and_unsupported_classification_survives_failed_prerequisite(self):
        for status in (MANUAL, UNSUPPORTED):
            with self.subTest(status=status):
                nodes = [node("test.root", reapply_on_failed=False),
                         node("test.child", ["test.root"], reapply_on_failed=False)]
                adapter = FakeAdapter({"test.root": (FAILED, "failed"),
                                       "test.child": (status, "outside automation")})
                reports = engine.apply(nodes, adapter)
                self.assertEqual(reports[1].status, status)
                self.assertEqual(adapter.applied, [])

    def test_engine_never_even_reads_kind_or_type(self):
        class NoBehaviorDiscriminator(dict):
            def get(self, key, default=None):
                if key in {"kind", "type", "check", "target"}:
                    raise AssertionError(f"engine inspected {key}")
                return super().get(key, default)
            def __getitem__(self, key):
                if key in {"kind", "type", "check", "target"}:
                    raise AssertionError(f"engine inspected {key}")
                return super().__getitem__(key)
        item = NoBehaviorDiscriminator(node("test.item", detail="plan detail",
                                            live_testable=True, reapply_on_failed=False))
        self.assertEqual(engine.plan_only([item])[0].detail, "plan detail")
        adapter = FakeAdapter({"test.item": (MISSING, "live test")})
        self.assertEqual(engine.audit([item], adapter, ask=lambda *_: True)[0].status, CONVERGED)
        adapter = FakeAdapter({"test.item": (FAILED, "broken")})
        self.assertEqual(engine.apply([item], adapter)[0].status, FAILED)
        item["replace_on_drift"] = True
        adapter = FakeAdapter({"test.item": (DRIFT, "edited")})
        self.assertEqual(engine.apply([item], adapter, ask=lambda *_: True)[0].status, CONVERGED)

    def test_report_sections_follow_traits_not_kinds(self):
        reports = engine.audit([node("one.item", kind="package", section="Configurations"),
                                node("two.item", kind="unknown", section="Applications")], FakeAdapter({}))
        document = report.build_document("audit", {}, reports, {}, {}, None, "now")
        text = report.render_text(document, reports, color=False)
        applications, configurations = text.split("Applications\n", 1)[1].split("Configurations\n", 1)
        self.assertIn("two.item", applications)
        self.assertNotIn("one.item", applications)
        self.assertIn("one.item", configurations)

    def test_engine_behavior_uses_traits_not_kind_or_type(self):
        for kind in ("package", "onepassword-session", "invented-kind"):
            with self.subTest(kind=kind):
                item = node("test.item", kind=kind, reapply_on_failed=False)
                adapter = FakeAdapter({"test.item": (FAILED, "invalid")})
                self.assertEqual(engine.apply([item], adapter)[0].status, FAILED)
                self.assertEqual(adapter.applied, [])
                item["reapply_on_failed"] = True
                self.assertEqual(engine.apply([item], adapter)[0].status, CONVERGED)
                item["live_testable"] = True
                adapter = FakeAdapter({"test.item": (MISSING, "not tested")})
                self.assertEqual(engine.audit([item], adapter, ask=lambda *_: True)[0].status, CONVERGED)
                self.assertEqual(adapter.tested, ["test.item"])

    def test_replace_requires_consent_trait_and_interactivity(self):
        for trait, interactive, answer, expected in (
            (True, True, True, CONVERGED), (True, True, False, DRIFT),
            (True, True, None, DRIFT), (True, False, True, DRIFT),
            (False, True, True, DRIFT),
        ):
            with self.subTest(trait=trait, interactive=interactive, answer=answer):
                item = node("ssh.config", replace_on_drift=trait)
                adapter = FakeAdapter({"ssh.config": (DRIFT, "edited")})
                asked = []
                def ask(*_):
                    asked.append(True)
                    return answer
                result = engine.apply([item], adapter, interactive=interactive,
                                      ask=ask if answer is not None else None)[0]
                self.assertEqual(result.status, expected)
                self.assertEqual(bool(adapter.applied), expected == CONVERGED)
                if expected == CONVERGED:
                    self.assertIn("/managed/backup/old.123", result.detail)
                    self.assertEqual(adapter.probed, ["ssh.config", "ssh.config"])
                if not trait or not interactive:
                    self.assertFalse(asked)

    def test_audit_never_replaces_or_prompts(self):
        item = node("ssh.config", replace_on_drift=True)
        adapter = FakeAdapter({"ssh.config": (DRIFT, "edited")})
        result = engine.audit([item], adapter, ask=lambda *_: self.fail("prompted"))[0]
        self.assertEqual(result.status, DRIFT)
        self.assertIn("--apply", result.detail)
        self.assertFalse(adapter.applied)

    def test_replacement_refusal_and_failed_reprobe_stay_unresolved(self):
        item = node("ssh.config", replace_on_drift=True)
        adapter = FakeAdapter({"ssh.config": (DRIFT, "edited")},
                              apply_results={"ssh.config": Result(DRIFT, "symlink refused")})
        result = engine.apply([item], adapter, ask=lambda *_: True)[0]
        self.assertEqual((result.status, result.detail), (DRIFT, "symlink refused"))
        class NotFixed(FakeAdapter):
            def replace(self, _):
                return Result(CONVERGED, "backup: /managed/backup/saved")
        result = engine.apply([item], NotFixed({"ssh.config": (DRIFT, "still edited")}),
                              ask=lambda *_: True)[0]
        self.assertEqual(result.status, DRIFT)
        self.assertIn("/managed/backup/saved", result.detail)

    def test_replace_prompt_defaults_no_and_only_accepts_yes_on_stderr(self):
        with patch.object(cli.sys, "stdin", Terminal("\n")):
            err = Terminal()
            self.assertFalse(cli.replace_prompt(err)(node("agents.configs"), Result(DRIFT, relocation=True)))
            self.assertIn("switch the registration after verification", err.getvalue())
            self.assertNotIn("Replace", err.getvalue())
        with patch.object(cli.sys, "stdin", Terminal("\n")):
            err = Terminal()
            self.assertFalse(cli.replace_prompt(err)(node("ssh.config"), Result(DRIFT, ownership_repair=True)))
            self.assertIn("Transfer ownership", err.getvalue())
            self.assertNotIn("Replace", err.getvalue())
        for answer, expected in (("y\n", True), ("YES\n", True), ("n\n", False),
                                 ("\n", False), ("", False), ("maybe\n", False)):
            with self.subTest(answer=answer), patch.object(cli.sys, "stdin", Terminal(answer)):
                err = Terminal()
                self.assertEqual(cli.replace_prompt(err)(node("ssh.config"), Result(DRIFT)), expected)
                self.assertIn("[y/N]", err.getvalue())
        with patch.object(cli.sys, "stdin", io.StringIO("y\n")):
            self.assertIsNone(cli.replace_prompt(Terminal()))
        with patch.object(cli.sys, "stdin", Terminal("y\n")):
            self.assertIsNone(cli.replace_prompt(io.StringIO()))

    def test_cli_apply_json_keeps_prompt_off_stdout(self):
        for answer, flags, expected in (("y\n", [], CONVERGED), ("n\n", [], DRIFT),
                                         ("\n", [], DRIFT), ("", [], DRIFT),
                                         ("y\n", ["--non-interactive"], DRIFT)):
            with self.subTest(answer=answer, flags=flags), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                item = node("ssh.config", replace_on_drift=True)
                (root / "execution-plan.json").write_text(json.dumps({
                    "schema_version": 3, "profile": "test", "platform": "macos", "nodes": [item]}))
                out, err = io.StringIO(), Terminal()
                adapter = FakeAdapter({"ssh.config": (DRIFT, "edited")})
                with patch.object(cli.sys, "stdin", Terminal(answer)):
                    code = cli.main(["--root", str(root), "--platform", "macos", "--profile", "test",
                                     "--apply", "--json", *flags], adapter=adapter, out=out, err=err)
                document = json.loads(out.getvalue())
                self.assertEqual(document["nodes"][0]["status"], expected)
                self.assertEqual(code, 0 if expected == CONVERGED else 4)
                self.assertEqual("[y/N]" in err.getvalue(), not flags)


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.nodes = [
            node("package.op"), node("package.git"),
            node("onepassword.session", ["package.op"]),
            node("ssh.keys", ["package.op", "onepassword.session"]),
            node("shell.zsh-loader", members=[{"id": "zsh.example"}]),
            node("zsh.example", ["shell.zsh-loader"]),
        ]

    def test_only_selects_closure_in_plan_order(self):
        selected = [n["id"] for n in plan_module.closure(self.nodes, ["ssh.keys"])]
        self.assertEqual(selected, ["package.op", "onepassword.session", "ssh.keys"])

    def test_only_accepts_exact_ids_and_snippets_are_own_nodes(self):
        self.assertEqual(plan_module.resolve_selector("package.git", self.nodes), "package.git")
        self.assertEqual(plan_module.resolve_selector("zsh.example", self.nodes),
                         "zsh.example")
        for identifier in ("git", "app:git", "nope"):
            with self.assertRaises(plan_module.PlanError):
                plan_module.resolve_selector(identifier, self.nodes)

    def test_load_plan_rejects_out_of_order_nodes(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "execution-plan.json"
            path.write_text(json.dumps({"schema_version": 3, "nodes": [
                node("ssh.b", ["package.a"]), node("package.a"),
            ]}), encoding="utf-8")
            with self.assertRaisesRegex(plan_module.PlanError, "not dependency-ordered"):
                plan_module.load_plan(path)

    def test_schema_two_rejects_old_types_versions_and_malformed_dependencies(self):
        cases = [
            {"schema_version": 1, "nodes": []},
            {"schema_version": 3, "nodes": [node("package.git", type="application")]},
            {"schema_version": 3, "nodes": [{"id": "package.git", "kind": None}]},
            {"schema_version": 3, "nodes": [node("package.git", depends_on="bad")]},
            {"schema_version": 3, "nodes": [node("app:git")]},
            {"schema_version": 3, "nodes": [node("ssh.config", replace_on_drift="yes")]},
            {"schema_version": 3, "nodes": [node("package.git", target="winget@Git.Git")]},
            {"schema_version": 3, "nodes": [node("ssh.config", args="not an argv list")]},
            {"schema_version": 3, "nodes": [node("ssh.config", selected_via=42)]},
            {"schema_version": 3, "nodes": [node("agents.configs", probe_requires="windows.clear-apps")]},
            {"schema_version": 3, "nodes": [node("agents.configs", probe_requires=["windows.clear-apps"])]},
            {"schema_version": 3, "nodes": [node("ssh.config", section=None)]},
            {"schema_version": 3, "nodes": [{"id": "ssh.config", "kind": "ssh-config"}]},
        ]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "plan.json"
            for document in cases:
                with self.subTest(document=document):
                    path.write_text(json.dumps(document))
                    with self.assertRaises(plan_module.PlanError):
                        plan_module.load_plan(path)


class CliTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "execution-plan.json").write_text(json.dumps({
            "schema_version": 3, "profile": "mack", "platform": "macos",
            "nodes": [node("package.git", kind="package", section="Applications"),
                      node("ssh.config", ["package.git"])],
        }), encoding="utf-8")
        (self.root / "BUILD-MANIFEST.json").write_text(json.dumps({
            "version": "9.9.9", "source_revision": "abc", "source_tree_state": "clean",
            "built_at_utc": "now",
        }), encoding="utf-8")

    def tearDown(self):
        self.temp.cleanup()

    def run_cli(self, *args, adapter=None):
        out, err = io.StringIO(), io.StringIO()
        code = cli.main(["--root", str(self.root), "--platform", "macos", "--profile", "mack", *args],
                        adapter=adapter, out=out, err=err)
        return code, out.getvalue(), err.getvalue()

    def test_removed_flags_point_to_replacements(self):
        for flag, replacement in (("--apply-configurations", "--apply"),
                                  ("--install-applications", "--apply"),
                                  ("--verify", "--audit"),
                                  ("--verify-applications", "--audit")):
            with self.subTest(flag=flag):
                code, _, err = self.run_cli(flag)
                self.assertEqual(code, 2)
                self.assertIn(f"use {replacement}", err)

    def test_exactly_one_mode_is_required(self):
        self.assertEqual(self.run_cli()[0], 2)
        self.assertEqual(self.run_cli("--audit", "--apply")[0], 2)

    def test_profile_must_match_bundle(self):
        out, err = io.StringIO(), io.StringIO()
        code = cli.main(["--root", str(self.root), "--platform", "macos", "--profile", "other",
                         "--audit"], adapter=FakeAdapter({}), out=out, err=err)
        self.assertEqual(code, 2)
        self.assertIn("--profile mack", err.getvalue())

    def test_audit_exit_codes_and_json_document(self):
        adapter = FakeAdapter({"package.git": (MISSING, "not installed"),
                               "ssh.config": (MISSING, "no fragment")},
                              unmanaged=["formula jq"])
        code, out, _ = self.run_cli("--audit", "--json", adapter=adapter)
        self.assertEqual(code, 4)
        document = json.loads(out)
        self.assertEqual(document["mode"], "audit")
        self.assertFalse(document["converged"])
        self.assertEqual(document["root_causes"], ["package.git"])
        self.assertEqual(document["schema_version"], 5)
        self.assertEqual(document["nodes"][0]["kind"], "package")
        self.assertNotIn("type", document["nodes"][0])
        self.assertEqual(document["unmanaged"], ["formula jq"])
        self.assertEqual(document["bundle"]["version"], "9.9.9")
        self.assertEqual([n["status"] for n in document["nodes"]], [MISSING, BLOCKED])
        self.assertEqual(adapter.applied, [])

        code, out, _ = self.run_cli("--audit", adapter=FakeAdapter({}, unmanaged=[]))
        self.assertEqual(code, 0)
        self.assertIn("Result: CONVERGED", out)

    def test_text_report_sections(self):
        adapter = FakeAdapter({"package.git": (MISSING, "not installed")}, unmanaged=None)
        _, out, _ = self.run_cli("--audit", "--verbose", adapter=adapter)
        for expected in ("Applications", "Configurations", "Needs attention",
                         "Unmanaged on this machine", "inventory not available",
                         "Bundle: v9.9.9", "NOT CONVERGED"):
            self.assertIn(expected, out)

    def test_unmanaged_inventory_only_runs_for_verbose_or_json_reports(self):
        for mode in ("--audit", "--apply"):
            adapter = FakeAdapter({}, unmanaged=["winget Microsoft.Edge"])
            with self.subTest(mode=mode), patch.object(adapter, "unmanaged_inventory",
                                                       wraps=adapter.unmanaged_inventory) as inventory:
                code, out, _ = self.run_cli(mode, adapter=adapter)
                self.assertEqual(code, 0)
                self.assertNotIn("Unmanaged on this machine", out)
                self.assertNotIn("Microsoft.Edge", out)
                inventory.assert_not_called()
                for flag in ("-v", "--verbose"):
                    code, out, _ = self.run_cli(mode, flag, adapter=adapter)
                    self.assertEqual(code, 0)
                    self.assertIn("Unmanaged on this machine", out)
                    self.assertIn("winget Microsoft.Edge", out)
                code, out, _ = self.run_cli(mode, "--json", adapter=adapter)
                self.assertEqual(code, 0)
                self.assertEqual(json.loads(out)["unmanaged"], adapter.unmanaged)
                self.assertEqual(inventory.call_count, 3)

    def test_manual_items_only_converge_with_a_manual_review_section(self):
        adapter = FakeAdapter({"package.git": (MANUAL, "installed; verify manually", True)}, unmanaged=[])
        code, out, _ = self.run_cli("--audit", adapter=adapter)
        self.assertEqual(code, 0)
        self.assertIn("Manual review (outside automation; check or install by hand)", out)
        self.assertIn("  - package.git: installed; verify manually", out)
        self.assertIn("Result: CONVERGED, with 1 item for manual review above.", out)
        needs = out.split("Needs attention", 1)[1].split("\n\n", 1)[0]
        self.assertIn("(nothing)", needs)
        code, out, _ = self.run_cli("--audit", "--json", adapter=FakeAdapter(
            {"package.git": (MANUAL, "installed; verify manually", True)}, unmanaged=[]))
        document = json.loads(out)
        self.assertEqual(code, 0)
        self.assertTrue(document["converged"])
        self.assertEqual(document["schema_version"], 5)
        self.assertEqual(document["root_causes"], [])
        self.assertEqual(document["manual_review"],
                         [{"id": "package.git", "detail": "installed; verify manually", "present": True}])

    def test_warnings_section_and_converged_exit(self):
        adapter = FakeAdapter({"package.git": (WARNING, "FileVault is On.")}, unmanaged=[])
        code, out, _ = self.run_cli("--audit", adapter=adapter)
        self.assertEqual(code, 0)
        self.assertIn("Warnings (advisory; nothing is blocked)", out)
        self.assertIn("CONVERGED, with 1 warning above", out)
        code, out, _ = self.run_cli("--audit", "--json", adapter=adapter)
        self.assertEqual(json.loads(out)["warnings"], [{"id": "package.git", "detail": "FileVault is On."}])

    def run_session_audit(self, typed, *args, tty=True, test_results=None):
        (self.root / "execution-plan.json").write_text(json.dumps({
            "schema_version": 3, "profile": "mack", "platform": "macos",
            "nodes": [node("package.git"), node("package.firefox"),
                      node("onepassword.session", interactive=True, live_testable=True)],
        }), encoding="utf-8")
        adapter = FakeAdapter({"onepassword.session": (MISSING, "signed out"),
                               "package.firefox": (MANUAL, "verify manually", True)},
                              unmanaged=[], test_results=test_results)
        stream = Terminal if tty else io.StringIO
        out, err = io.StringIO(), stream()
        with patch.object(cli.sys, "stdin", stream(typed)):
            code = cli.main(["--root", str(self.root), "--platform", "macos", "--profile", "mack",
                             "--audit", *args], adapter=adapter, out=out, err=err)
        return code, out.getvalue(), err.getvalue(), adapter

    def test_audit_prompt_skip(self):
        for typed, prompts in (("s\n", 1), ("\n", 1), ("", 1), ("what\nSKIP\n", 2)):
            with self.subTest(typed=typed):
                code, out, err, adapter = self.run_session_audit(typed)
                self.assertEqual((code, adapter.tested), (0, []))
                self.assertEqual(err.count("[t] test now"), prompts)
                self.assertIn("onepassword.session: signed out", err)
                self.assertIn("Skipped (not tested in this run)\n  - onepassword.session: "
                              "not tested (skipped by operator); observed MISSING: signed out", out)
                self.assertIn("Result: CONVERGED, with 1 skipped check and 1 item for manual review above. "
                              "Every other automated node is in place and verified.", out)

    def test_audit_prompt_test(self):
        code, out, _, adapter = self.run_session_audit("t\n")
        self.assertEqual((code, adapter.tested), (0, ["onepassword.session"]))
        self.assertNotIn("Skipped (", out)
        code, out, _, _ = self.run_session_audit(
            "t\n", test_results={"onepassword.session": Result(MISSING, "sign-in failed")})
        self.assertEqual(code, 4)
        self.assertIn("onepassword.session [MISSING]: sign-in failed", out)

    def test_audit_never_prompts_without_a_terminal_or_when_non_interactive(self):
        for args, tty in ((("--non-interactive",), True), ((), False)):
            with self.subTest(args=args, tty=tty):
                code, out, err, adapter = self.run_session_audit("t\n", *args, tty=tty)
                self.assertEqual((code, err, adapter.tested), (0, "", []))
                self.assertIn("not tested (no prompt possible)", out)

    def test_audit_prompt_keeps_json_stdout_clean(self):
        code, out, err, _ = self.run_session_audit("s\n", "--json")
        document = json.loads(out)
        self.assertEqual(code, 0)
        self.assertTrue(document["converged"])
        self.assertEqual(document["skipped"], [{"id": "onepassword.session", "observed": "MISSING: signed out",
                                                "detail": "not tested (skipped by operator)"}])
        self.assertIn("[t] test now", err)

    def test_dry_run_and_list_need_no_adapter(self):
        code, out, _ = self.run_cli("--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("nothing was probed", out)
        code, out, _ = self.run_cli("--list", "--only", "ssh.config")
        self.assertEqual(out.split(), ["package.git", "ssh.config"])


class ProviderTests(unittest.TestCase):
    def test_verification_allowlist(self):
        self.assertEqual(providers.verification_argv(
            {"command": "git --version"})[0], ["git", "--version"])
        self.assertIsNone(providers.verification_argv(
            {"command": "rm -rf /"})[0])
        self.assertIsNone(providers.verification_argv(
            {"command": "brew upgrade"})[0])
        self.assertIsNone(providers.verification_argv(None)[0])

    def test_homebrew_install_never_upgrades_and_checks_availability_first(self):
        calls = []

        def capture(argv, **_):
            calls.append(argv)
            return 0, "", ""

        def interactive(argv, env=None):
            calls.append((argv, env))
            return 0

        brew = providers.HomebrewProvider(capture=capture, interactive=interactive,
                                          which=lambda _: "/opt/homebrew/bin/brew")
        with patch("builtins.print"):
            result = brew.install("homebrew-cask", "1password")
        self.assertEqual(result.status, CONVERGED)
        self.assertEqual(calls[0][:3], ["/opt/homebrew/bin/brew", "info", "--json=v2"])
        install_argv, env = calls[1]
        self.assertEqual(install_argv, ["/opt/homebrew/bin/brew", "install", "--cask", "1password"])
        self.assertEqual(env["HOMEBREW_NO_INSTALL_UPGRADE"], "1")
        self.assertEqual(env["HOMEBREW_NO_AUTO_UPDATE"], "1")
        self.assertFalse(any("upgrade" in str(call) for call in calls))

    def test_probe_application_statuses(self):
        brew = providers.HomebrewProvider(
            capture=lambda argv, **_: (0, "git 2.47.1\n", "") if "list" in argv else (0, "", ""),
            which=lambda _: "brew",
        )
        verified = {"command": "git --version"}
        with patch.object(providers, "run_verification", return_value=(True, "git version 2.47.1")):
            self.assertEqual(providers.probe_application(
                {"provider": "homebrew-formula", "package": "git", "verify": verified}, [brew], "macos").status,
                CONVERGED)
        self.assertEqual(providers.probe_application(
            {"provider": "homebrew-cask", "package": "firefox"}, [brew], "macos").status,
            MANUAL)
        unchecked = providers.probe_application(
            {"provider": "homebrew-cask", "package": "firefox"}, [brew], "macos")
        self.assertTrue(unchecked.present)
        self.assertIn("verify manually", unchecked.detail)
        self.assertFalse(providers.probe_application(
            {"provider": "manual", "url": "https://example.test"}, [brew], "macos").present)
        self.assertEqual(providers.probe_application(
            {"provider": "manual", "url": "https://example.test"}, [brew], "macos").status, MANUAL)
        self.assertEqual(providers.probe_application(
            {}, [brew], "macos").status, UNSUPPORTED)
        self.assertEqual(providers.probe_application(
            {"provider": "winget", "package": "X"}, [brew], "macos").status, UNSUPPORTED)
        missing = providers.HomebrewProvider(capture=lambda argv, **_: (1, "", ""), which=lambda _: "brew")
        self.assertEqual(providers.probe_application(
            {"provider": "homebrew-formula", "package": "uv"}, [missing], "macos").status, MISSING)

    def test_program_file_decides_between_found_lost_and_unchecked(self):
        brew = providers.HomebrewProvider(capture=lambda argv, **_: (0, "app 1.0\n", ""), which=lambda _: "brew")
        absent = providers.HomebrewProvider(capture=lambda argv, **_: (1, "", ""), which=lambda _: "brew")
        files = {"files": ["/Applications/A.app"]}
        both = {**files, "command": "a --version"}
        package = {"provider": "homebrew-cask", "package": "app"}
        manual = {"provider": "manual", "url": "https://example.test"}
        for target, record, found, command, provider, status, text in (
            (package, files, "/Applications/A.app", 0, brew, CONVERGED, "found /Applications/A.app"),
            (package, both, "/Applications/A.app", 0, brew, CONVERGED, ""),
            (package, both, "/Applications/A.app", 1, brew, FAILED, "`a --version` failed"),
            (package, files, None, 0, brew, FAILED, "no program file at: /Applications/A.app"),
            (package, both, None, 0, brew, FAILED, "no program file at"),
            (package, None, None, 0, brew, MANUAL, "verify manually"),
            (package, files, "/Applications/A.app", 0, absent, MISSING, "not installed"),
            (manual, files, "/Applications/A.app", 0, brew, CONVERGED, "installed by hand"),
            (manual, files, None, 0, brew, MANUAL, "manual installation"),
        ):
            with self.subTest(target=target, record=record, found=found, command=command), \
                    patch.object(providers, "find_program_file", return_value=found):
                result = providers.probe_application(
                    {**target, "verify": record}, [provider], "macos",
                    capture=lambda argv, **_: (command, "1.0", "broken"))
                self.assertEqual(result.status, status, result.detail)
                self.assertIn(text, result.detail)

    def test_apply_does_not_reinstall_an_app_that_lost_its_files(self):
        item = node("package.a", kind="package", reapply_on_failed=False)
        adapter = FakeAdapter({"package.a": (FAILED, "installed 1.0, but no program file at: x")})
        report = engine.apply([item], adapter)[0]
        self.assertEqual((report.status, adapter.applied), (FAILED, []))

    @unittest.skipUnless(os.name == "nt", "uses Windows paths")
    def test_find_program_file_on_disk(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder) / "odd [name]"
            (base / "sdk" / "8.0.1").mkdir(parents=True)
            (base / "sdk" / "8.0.1" / "x.dll").write_text("")
            (base / "Empty.app").mkdir()
            (base / "Full.app" / "Contents").mkdir(parents=True)
            (base / "Full.app" / "Contents" / "Info.plist").write_text("")
            (base / "b[1].exe").write_text("")

            def find(*patterns):
                found = providers.find_program_file(patterns, "windows")
                return found and Path(found).relative_to(base).as_posix()

            with patch.dict(os.environ, {"LOCALAPPDATA": str(base)}):
                os.environ.pop("ProgramFiles(x86)", None)
                root = "%LOCALAPPDATA%\\"
                self.assertEqual(find(root + r"sdk\8.*\x.dll"), "sdk/8.0.1/x.dll")
                self.assertIsNone(find(root + r"sdk\9.*\x.dll"))
                self.assertIsNone(find(root + r"*\x.dll"), "* must not cross folders")
                self.assertIsNone(find(root + "sdk"), "a folder is not a program file")
                self.assertIsNone(find(root + "Empty.app"))
                self.assertEqual(find(root + "Full.app"), "Full.app")
                self.assertEqual(find(root + "b[1].exe"), "b[1].exe")
                self.assertEqual(find(r"%ProgramFiles(x86)%\no.exe", root + "none.exe", root + "b[1].exe"), "b[1].exe")

    def test_program_file_patterns(self):
        for platform, pattern, valid in (
            ("windows", r"%ProgramFiles%\A B\a.exe", True), ("windows", r"C:\A\a.exe", True),
            ("windows", r"%ProgramFiles(x86)%\A\8.*\a.exe", True), ("macos", "/Applications/A.app", True),
            ("windows", r"A\a.exe", False), ("windows", r"%TEMP%\a.exe", False),
            ("windows", r"%ProgramFiles%\..\a.exe", False), ("windows", r"%ProgramFiles%\**\a.exe", False),
            ("windows", r"\\server\share\a.exe", False), ("windows", "C:/A/a.exe", False),
            ("windows", "", False), ("windows", None, False), ("macos", "Applications/A.app", False),
            ("macos", "/Applications/../A.app", False), ("linux", "/usr/bin/pdbedit", True),
            ("linux", "usr/bin/a", False), ("linux", "/usr/bin/../a", False),
        ):
            with self.subTest(pattern=pattern):
                self.assertEqual(providers.valid_program_file(pattern, platform), valid)

    def test_unmanaged_inventory_excludes_managed_packages(self):
        outputs = {"leaves": "git\njq\nuser/tap/tool\n", "list": "firefox\ndiscord\n"}
        brew = providers.HomebrewProvider(
            capture=lambda argv, **_: (0, outputs["leaves" if "leaves" in argv else "list"], ""),
            which=lambda _: "brew",
        )
        found = brew.unmanaged({"homebrew-formula": {"git"}, "homebrew-cask": {"firefox"}})
        self.assertEqual(found, ["formula jq", "formula user/tap/tool", "cask discord"])


class MacOSAdapterTests(unittest.TestCase):
    def setUp(self):
        sys.modules.pop("machineconfigs_macos_adapter", None)
        with patch.dict(os.environ, _local_env(), clear=True), \
                patch("shutil.which", return_value="/opt/homebrew/bin/brew"):
            self.adapter = cli.load_adapter(ROOT, "macos")

    def test_consumer_argv_for_snippet_groups_and_regular_kinds(self):
        group = {"kind": "zsh-profile-loader", "name": "shell.zsh-loader",
                 "members": [{"id": "zsh.example", "source": "config/unix/zsh/profile/example.zsh", "order": 10}]}
        argv = self.adapter._consumer_argv("verify", group)
        self.assertEqual(argv[2:], ["verify", "zsh-profile-loader", "zsh.example",
                                    "config/unix/zsh/profile/example.zsh", "10"])
        regular = {"kind": "ssh-config", "name": "ssh.config", "args": ["config/ssh/extended.conf"]}
        self.assertEqual(self.adapter._consumer_argv("apply", regular)[2:],
                         ["apply", "ssh-config", "ssh.config", "config/ssh/extended.conf"])
        self.assertIsNone(self.adapter._consumer_argv("verify", {"kind": "unknown"}))
        remote = {"kind": "remote-login", "name": "ssh.remote-login", "args": []}
        self.assertEqual(self.adapter._consumer_argv("verify", remote)[2:],
                         ["verify", "remote-login", "ssh.remote-login"])

    def test_power_settings_argv_and_read_only_verify(self):
        power = {"kind": "power-settings", "name": "power.always-on", "args": ["sleep=0", "womp=1"]}
        self.assertEqual(self.adapter._consumer_argv("verify", power)[2:],
                         ["verify", "power-settings", "power.always-on", "sleep=0", "womp=1"])
        script = (ROOT / "platforms/macos/consumers/power-settings.sh").read_text(encoding="utf-8")
        before_apply = script[:script.index('if [ "${#CHANGES[@]}" -eq 0 ]; then')]
        self.assertNotIn("sudo", before_apply.split("set -u", 1)[1])
        self.assertIn('sudo "$PMSET" -a "${PMSET_ARGS[@]}"', script)

    def test_remote_login_consumer_verify_is_read_only(self):
        script = (ROOT / "platforms/macos/consumers/remote-login.sh").read_text(encoding="utf-8")
        verify_block = script[script.index('if [ "$MODE" = verify ]'):script.index("if ! listening; then\n  echo \"Turning on")]
        self.assertNotIn("sudo", verify_block)
        self.assertNotIn("--setblockall", script)  # the firewall is never changed
        self.assertNotIn("--setglobalstate", script)

    def test_filevault_probe_warns_only_when_on(self):
        cases = (
            ((0, "FileVault is Off.\n", ""), CONVERGED),
            ((0, "FileVault is On.\n", ""), WARNING),
            ((0, "Encryption in progress: Percent completed = 40\n", ""), WARNING),
            ((1, "", "fdesetup: error"), WARNING),
        )
        for output, expected in cases:
            calls = []
            with self.subTest(output=output), \
                    patch("runner.process.capture", side_effect=lambda argv, **_: calls.append(argv) or output):
                result = self.adapter.probe_readiness({"kind": "filevault-unattended-boot"})
            self.assertEqual(result.status, expected)
            self.assertEqual(calls, [["/usr/bin/fdesetup", "status"]])
        with patch("runner.process.capture", return_value=(0, "FileVault is On.\n", "")):
            self.assertIn("fdesetup authrestart",
                          self.adapter.probe_readiness({"kind": "filevault-unattended-boot"}).detail)

    def test_onepassword_session_probe_reads_no_items(self):
        calls = []
        with patch("shutil.which", return_value="/usr/local/bin/op"), \
                patch("runner.process.capture", side_effect=lambda argv, **_: calls.append(argv) or (1, "", "")):
            result = self.adapter.probe_readiness({"kind": "onepassword-session"})
        self.assertEqual(result.status, MISSING)
        self.assertEqual(calls, [["/usr/local/bin/op", "whoami"]])

    def test_os_app_bundle_probe_and_no_apply(self):
        with tempfile.TemporaryDirectory() as folder:
            app = Path(folder) / "Terminal.app"
            item = {"kind": "os-app", "launch": f"app@{app}"}
            self.assertEqual(self.adapter.probe(item).status, FAILED)
            (app / "Contents").mkdir(parents=True)
            self.assertEqual(self.adapter.probe(item).status, FAILED, "an empty .app is not present")
            (app / "Contents/Info.plist").write_text("plist")
            self.assertEqual(self.adapter.probe(item).status, CONVERGED)
            self.assertIsNone(self.adapter.apply(item))

    def test_snippet_is_independent_of_loader(self):
        item = {"kind": "zsh-profile-snippet", "name": "zsh.example",
                "args": ["config/example.zsh", "10"]}
        self.assertTrue(self.adapter.uses_resource(item))
        self.assertIsNone(self.adapter.replace(item), "a review token is mandatory")


class LinuxAdapterTests(unittest.TestCase):
    def setUp(self):
        with patch("shutil.which", return_value="tool"):
            self.adapter = cli.load_adapter(ROOT, "linux")

    def test_apt_and_homebrew_providers_are_available(self):
        names = {name for provider in self.adapter.providers for name in provider.names}
        self.assertEqual(names, {"apt", "homebrew-formula", "homebrew-cask"})
        with patch.object(providers, "probe_application", return_value=Result(CONVERGED)) as probe:
            item = node("package.git", kind="package", provider="homebrew-formula", package="git")
            self.assertEqual(self.adapter.probe(item).status, CONVERGED)
            probe.assert_called_once_with(item, self.adapter.providers, "linux")

    def test_snippet_loader_and_replacement_contract(self):
        snippet = node("bash.example", kind="bash-profile-snippet", args=["config/example.sh", "10"])
        self.assertTrue(self.adapter.uses_resource(snippet))
        self.assertIsNone(self.adapter.replace(snippet))
        loader = node("shell.bash-loader", kind="bash-profile-loader",
                      members=[{"id": "bash.example", "source": "config/example.sh", "order": 10}])
        self.assertEqual(self.adapter._argv("verify", loader)[2:],
                         ["verify", "bash-profile-loader", "bash.example", "config/example.sh", "10"])
        loader["members"] = []
        self.assertEqual(self.adapter._argv("apply", loader)[2:], ["apply", "bash-profile-loader"])


TOKEN = "Zq8TOKENvalue_-123"
SESSION_LINE = f'export OP_SESSION_abc123="{TOKEN}"\n'


def _local_env():
    return {k: v for k, v in os.environ.items()
            if k not in ("SSH_CONNECTION", "SSH_TTY", "MCFG_OP_SIGNIN")}


class FakeOp:
    """Scripted `op`: records every call with its environment, never a real binary."""

    def __init__(self, accounts="[{\"email\": \"e@example.invalid\"}]", signin_output=SESSION_LINE,
                 signin_code=0):
        self.accounts = accounts
        self.signin_output = signin_output
        self.signin_code = signin_code
        self.calls = []

    def capture(self, argv, env=None, **_):
        self.calls.append((list(argv), dict(env or {})))
        command = argv[1:]
        if command[:2] == ["account", "list"]:
            return 0, self.accounts, ""
        if command == ["whoami"]:
            return (0, "ok", "") if (env or {}).get("OP_SESSION_abc123") == TOKEN else (1, "", "not signed in")
        if command == ["signout"]:
            return 0, "", ""
        raise AssertionError(f"unexpected op call {argv}")

    def interactive_capture_stdout(self, argv, env=None):
        self.calls.append((list(argv), dict(env or {})))
        return self.signin_code, self.signin_output

    def interactive(self, argv, env=None):
        self.calls.append((list(argv), dict(env or {})))
        if argv[1:3] == ["account", "add"]:
            self.accounts = '[{"email":"e@example.invalid"}]'
        return 0

    def commands(self):
        return [argv[1:] for argv, _ in self.calls]


class OnePasswordOverSshTests(unittest.TestCase):
    def setUp(self):
        sys.modules.pop("machineconfigs_macos_adapter", None)
        with patch.dict(os.environ, dict(_local_env(), SSH_CONNECTION="10.0.0.2 5000 10.0.0.1 22"), clear=True), \
                patch("shutil.which", return_value="/opt/homebrew/bin/brew"):
            self.adapter = cli.load_adapter(ROOT, "macos")
        self.module = __import__("types").SimpleNamespace(**type(self.adapter).__init__.__globals__)
        self.op = FakeOp()

    def patched(self):
        return (patch("shutil.which", return_value="/opt/homebrew/bin/op"),
                patch("runner.process.capture", side_effect=self.op.capture),
                patch("runner.process.interactive_capture_stdout", side_effect=self.op.interactive_capture_stdout),
                patch("runner.process.interactive", side_effect=self.op.interactive))

    def run_patched(self, function, *args):
        which, capture, signin, interactive = self.patched()
        with which, capture, signin, interactive, patch("sys.stderr", new_callable=io.StringIO):
            return function(*args)

    def test_mode_detection_and_override(self):
        detect = self.module.detect_op_mode
        self.assertEqual(self.adapter.op_mode, "manual")
        self.assertEqual(detect({}), "app")
        self.assertEqual(detect({"SSH_TTY": "/dev/ttys001"}), "manual")
        self.assertEqual(detect({"SSH_CONNECTION": "x", "MCFG_OP_SIGNIN": "app"}), "app")
        self.assertEqual(detect({"MCFG_OP_SIGNIN": "Manual"}), "manual")
        self.adapter.op_mode = detect({"MCFG_OP_SIGNIN": "password"})
        result = self.run_patched(self.adapter.probe_readiness, {"kind": "onepassword-session"})
        self.assertEqual(result.status, FAILED)
        self.assertIn("MCFG_OP_SIGNIN", result.detail)

    def test_app_mode_is_unchanged(self):
        self.adapter.op_mode = "app"
        calls = []
        with patch("shutil.which", return_value="/usr/local/bin/op"), \
                patch("runner.process.capture", side_effect=lambda argv, **kw: calls.append((argv, kw)) or (1, "", "")), \
                patch("runner.process.interactive", side_effect=AssertionError("stdout left on the TTY")), \
                patch("runner.process.interactive_capture_stdout", return_value=(0, "")) as signin:
            probe = self.adapter.probe_readiness({"kind": "onepassword-session"})
            applied = self.adapter.apply_readiness({"kind": "onepassword-session"})
        self.assertEqual(probe.status, MISSING)
        self.assertIn("Integrate with 1Password CLI", probe.detail)
        self.assertEqual(calls, [(["/usr/local/bin/op", "whoami"], {"env": {}, "timeout": 30})])
        signin.assert_called_once_with(["/usr/local/bin/op", "signin"], env={})
        self.assertEqual(applied.status, CONVERGED)
        self.assertIsNone(self.adapter._consumer_env({"kind": "ssh-authorized-keys"}))
        # A password session printed in app mode (no desktop integration) is kept too.
        with patch("shutil.which", return_value="/usr/local/bin/op"), \
                patch("runner.process.interactive_capture_stdout", return_value=(0, SESSION_LINE)):
            self.assertEqual(self.adapter.apply_readiness({"kind": "onepassword-session"}).status, CONVERGED)
        self.assertEqual(self.adapter._op_env, {"OP_SESSION_abc123": TOKEN})
        with patch("shutil.which", return_value="/usr/local/bin/op"), \
                patch("runner.process.interactive_capture_stdout", return_value=(1, "")):
            self.assertEqual(self.adapter.apply_readiness({"kind": "onepassword-session"}).detail,
                             "1Password sign-in was not completed")

    def test_manual_probe_without_account_points_to_account_add(self):
        self.op.accounts = "[]"
        result = self.run_patched(self.adapter.probe_readiness, {"kind": "onepassword-session"})
        self.assertEqual(result.status, MISSING)
        self.assertIn("--apply can set one up interactively", result.detail)
        self.assertEqual(self.op.commands(), [["account", "list", "--format", "json"]])

    def test_manual_probe_signed_out_mentions_password_and_disables_biometrics(self):
        result = self.run_patched(self.adapter.probe_readiness, {"kind": "onepassword-session"})
        self.assertEqual(result.status, MISSING)
        self.assertIn("password", result.detail)
        self.assertEqual(self.op.commands(), [["account", "list", "--format", "json"], ["whoami"]])
        for _, env in self.op.calls:
            self.assertEqual(env.get("OP_BIOMETRIC_UNLOCK_ENABLED"), "false")

    def test_manual_apply_keeps_token_in_memory_and_reprobe_uses_it(self):
        result = self.run_patched(self.adapter.apply_readiness, {"kind": "onepassword-session"})
        self.assertEqual(result.status, CONVERGED)
        self.assertNotIn(TOKEN, result.detail)
        signin_argv, signin_env = self.op.calls[-1]
        self.assertEqual(signin_argv, ["/opt/homebrew/bin/op", "signin"])
        self.assertNotIn("OP_SESSION_abc123", signin_env)
        reprobe = self.run_patched(self.adapter.probe_readiness, {"kind": "onepassword-session"})
        self.assertEqual(reprobe.status, CONVERGED)
        self.assertEqual(self.op.calls[-1][1].get("OP_SESSION_abc123"), TOKEN)

    def test_manual_apply_accepts_eval_comment_lines(self):
        self.op.signin_output = ("# This command is meant to be used with your shell's eval function.\n"
                                 + SESSION_LINE + "\n# Run 'eval $(op signin)' to sign in.\n")
        result = self.run_patched(self.adapter.apply_readiness, {"kind": "onepassword-session"})
        self.assertEqual(result.status, CONVERGED)
        self.assertEqual(self.adapter._op_env, {"OP_SESSION_abc123": TOKEN})

    def test_failed_sign_in_can_be_tried_again(self):
        retry = patch.object(type(self.adapter), "_retry_sign_in", return_value=True)
        # A mistyped password, then the right one.
        outcomes = iter([(1, ""), (0, SESSION_LINE)])
        self.op.interactive_capture_stdout = lambda argv, env=None: (self.op.calls.append((argv, env)), next(outcomes))[1]
        with retry:
            result = self.run_patched(self.adapter.apply_readiness, {"kind": "onepassword-session"})
        self.assertEqual(result.status, CONVERGED)
        self.assertEqual(self.op.commands().count(["signin"]), 2)
        self.assertEqual(self.adapter._op_env, {"OP_SESSION_abc123": TOKEN})

    def test_sign_in_stops_after_three_attempts_or_when_declined(self):
        from runner.onepassword import SIGNIN_ATTEMPTS
        for answer, attempts in ((True, SIGNIN_ATTEMPTS), (False, 1)):
            with self.subTest(answer=answer):
                self.op = FakeOp(signin_output="", signin_code=1)
                with patch.object(type(self.adapter), "_retry_sign_in", return_value=answer):
                    result = self.run_patched(self.adapter.apply_readiness, {"kind": "onepassword-session"})
                self.assertEqual(result.detail, "1Password sign-in was not completed")
                self.assertEqual(self.op.commands().count(["signin"]), attempts)

    def test_manual_apply_rejects_malformed_output_without_echoing_it(self):
        for output, code in (("", 0), ("export OP_SESSION_abc123=unquoted\n", 0),
                             (SESSION_LINE + SESSION_LINE.replace("abc123", "def456"), 0),
                             (SESSION_LINE + "echo extra\n", 0),
                             ("garbage-secret-ish\n", 0)):
            with self.subTest(output=output, code=code):
                self.op = FakeOp(signin_output=output, signin_code=code)
                result = self.run_patched(self.adapter.apply_readiness, {"kind": "onepassword-session"})
                self.assertEqual(result.status, MISSING)
                self.assertEqual(result.detail, "1Password sign-in did not return a session")
                self.assertEqual(self.adapter._op_env, {})

    def test_manual_apply_runs_account_setup_then_signs_in(self):
        self.op.accounts = "[]"
        class TTY(io.StringIO):
            def isatty(self):
                return True
        secret_key = "A3-TEST-SECRET-KEY"
        with patch("sys.stdin", TTY("my.1password.com\ne@example.invalid\n")), \
                patch("runner.onepassword.getpass.getpass", return_value=secret_key):
            result = self.run_patched(self.adapter.apply_readiness, {"kind": "onepassword-session"})
        self.assertEqual(result.status, CONVERGED)
        self.assertEqual(self.op.commands(), [
            ["account", "list", "--format", "json"],
            ["account", "add", "--address", "my.1password.com", "--email", "e@example.invalid"],
            ["account", "list", "--format", "json"],
            ["signin"],
        ])
        account_argv, account_env = self.op.calls[1]
        self.assertEqual(account_env.get("OP_SECRET_KEY"), secret_key)
        self.assertNotIn(secret_key, account_argv)
        self.assertNotIn("OP_SECRET_KEY", self.op.calls[2][1])
        self.assertNotIn("OP_SECRET_KEY", self.op.calls[3][1])
        self.assertNotIn(secret_key, self.adapter._op_env.values())
        self.assertNotIn(TOKEN, result.detail)

    def test_manual_apply_canceled_secret_key_prompt_does_not_add_account(self):
        self.op.accounts = "[]"
        class TTY(io.StringIO):
            def isatty(self):
                return True
        with patch("sys.stdin", TTY("my.1password.com\ne@example.invalid\n")), \
                patch("runner.onepassword.getpass.getpass", return_value=""):
            result = self.run_patched(self.adapter.apply_readiness, {"kind": "onepassword-session"})
        self.assertEqual(result.status, MISSING)
        self.assertNotIn(["account", "add", "--address", "my.1password.com",
                          "--email", "e@example.invalid"], self.op.commands())
        self.assertNotIn(["signin"], self.op.commands())

    def test_manual_apply_without_tty_does_not_try_to_add_an_account(self):
        self.op.accounts = "[]"
        with patch("sys.stdin", io.StringIO("")):
            result = self.run_patched(self.adapter.apply_readiness, {"kind": "onepassword-session"})
        self.assertEqual(result.status, MISSING)
        self.assertIn("Rerun --apply with an interactive terminal", result.detail)
        self.assertNotIn(["signin"], self.op.commands())
        self.assertFalse(any(command[:2] == ["account", "add"] for command in self.op.commands()))

    def test_audit_live_test_never_adds_an_account(self):
        self.op.accounts = "[]"
        result = self.run_patched(self.adapter.live_test, {"kind": "onepassword-session"})
        self.assertEqual(result.status, MISSING)
        self.assertFalse(any(command[:2] == ["account", "add"] for command in self.op.commands()))

    def test_full_apply_scopes_token_and_keeps_it_out_of_argv_and_reports(self):
        nodes = [
            node("onepassword.session", kind="onepassword-session", interactive=True, live_testable=True),
            node("ssh.authorized-keys", ["onepassword.session"], kind="ssh-authorized-keys",
                 args=["MachineConfigs", "ssh_keys", "public_keys"]),
            node("power.always-on", kind="power-settings", args=["sleep=0"]),
        ]
        consumer_calls = []
        applied = set()

        def consumer(mode):
            def run(argv, env=None):
                consumer_calls.append((mode, list(argv), env))
                if mode == "apply":
                    applied.add(argv[4])
                return Result(CONVERGED if (mode == "apply" or argv[4] in applied) else MISSING, f"{argv[4]} ok")
            return run

        which, capture, signin, interactive = self.patched()
        with which, capture, signin, interactive, patch("sys.stderr", new_callable=io.StringIO), \
                patch("runner.process.consumer_probe", side_effect=consumer("verify")), \
                patch("runner.process.consumer_apply", side_effect=consumer("apply")):
            reports = engine.apply(nodes, self.adapter)
            self.adapter.finish()
        self.assertEqual([r.status for r in reports], [CONVERGED] * 3)
        by_name = {}
        for mode, argv, env in consumer_calls:
            by_name.setdefault(argv[4], []).append(env)
        self.assertTrue(all(env and env.get("OP_SESSION_abc123") == TOKEN for env in by_name["ssh.authorized-keys"]))
        self.assertTrue(all(env is None for env in by_name["power.always-on"]))
        everything_argv = [argv for argv, _ in self.op.calls] + [argv for _, argv, _ in consumer_calls]
        self.assertFalse(any(TOKEN in part for argv in everything_argv for part in argv))
        document = report.build_document("apply", {"profile": "mack", "platform": "macos"}, reports,
                                         {}, {}, None, "now")
        self.assertNotIn(TOKEN, report.render_json(document))
        self.assertNotIn(TOKEN, report.render_text(document, reports, color=False))
        # finish() signed out with the session and forgot it.
        signout_argv, signout_env = self.op.calls[-1]
        self.assertEqual(signout_argv[1:], ["signout"])
        self.assertEqual(signout_env.get("OP_SESSION_abc123"), TOKEN)
        self.assertEqual(self.adapter._op_env, {})
        self.assertIsNone(self.adapter._consumer_env({"kind": "ssh-authorized-keys"}))
        self.assertEqual(self.adapter._consumer_env({"kind": "unknown", "depends_on": ["onepassword.session"]}),
                         {"OP_BIOMETRIC_UNLOCK_ENABLED": "false"})

    def test_audit_test_signs_in_then_out_without_leaking_the_token(self):
        session = node("onepassword.session", kind="onepassword-session", interactive=True, live_testable=True)
        which, capture, signin, interactive = self.patched()
        with which, capture, signin, interactive, patch("sys.stderr", new_callable=io.StringIO):
            reports = engine.audit([session], self.adapter, ask=lambda *_: True)
            self.adapter.finish()
        self.assertEqual(reports[0].status, CONVERGED)
        self.assertEqual(self.op.commands(), [
            ["account", "list", "--format", "json"], ["whoami"],  # probe
            ["account", "list", "--format", "json"], ["signin"],  # test
            ["account", "list", "--format", "json"], ["whoami"],  # re-probe
            ["signout"],
        ])
        self.assertEqual(self.op.calls[-1][1].get("OP_SESSION_abc123"), TOKEN)
        self.assertEqual(self.adapter._op_env, {})
        self.assertFalse(any(TOKEN in part for argv, _ in self.op.calls for part in argv))
        document = report.build_document("audit", {}, reports, {}, {}, None, "now")
        self.assertNotIn(TOKEN, report.render_json(document) + report.render_text(document, reports, color=False))

    def test_audit_test_without_an_account_says_how_to_add_one(self):
        self.op.accounts = "[]"
        session = node("onepassword.session", kind="onepassword-session", interactive=True, live_testable=True)
        reports = self.run_patched(lambda: engine.audit([session], self.adapter, ask=lambda *_: True))
        self.assertEqual(reports[0].status, MISSING)
        self.assertIn("op account add", reports[0].detail)
        self.assertNotIn(["signin"], self.op.commands())

    def test_finish_without_session_runs_nothing(self):
        self.run_patched(self.adapter.finish)
        self.assertEqual(self.op.calls, [])

    def test_session_scope_is_a_direct_edge_not_a_kind_allowlist(self):
        self.adapter._op_env = {"OP_SESSION_abc123": TOKEN}
        self.assertIsNone(self.adapter._consumer_env({"kind": "ssh-authorized-keys"}))
        self.assertIsNone(self.adapter._consumer_env({"kind": "other", "depends_on": ["ssh.authorized-keys"]}))
        self.assertEqual(self.adapter._consumer_env({"kind": "other", "depends_on": ["onepassword.session"]})
                         ["OP_SESSION_abc123"], TOKEN)


class FinishHookTests(unittest.TestCase):
    def test_cli_calls_finish_after_audit_apply_and_on_error(self):
        class Finishing(FakeAdapter):
            finished = 0

            def finish(self):
                Finishing.finished += 1

        cli_tests = CliTests()
        cli_tests.setUp()
        try:
            states = {"package.git": (CONVERGED, ""), "ssh.config": (CONVERGED, "")}
            cli_tests.run_cli("--audit", adapter=Finishing(states))
            cli_tests.run_cli("--apply", "--non-interactive", adapter=Finishing(states))
            self.assertEqual(Finishing.finished, 2)

            class Exploding(Finishing):
                def host_facts(self):
                    raise KeyboardInterrupt

            with self.assertRaises(KeyboardInterrupt):
                cli_tests.run_cli("--apply", adapter=Exploding(states))
            self.assertEqual(Finishing.finished, 3)
        finally:
            cli_tests.tearDown()


class InteractiveCaptureTests(unittest.TestCase):
    def test_captures_stdout_only_and_returns_code(self):
        script = "import sys; sys.stderr.write('prompt: '); print('export X=\"1\"'); sys.exit(3)"
        code, stdout = process.interactive_capture_stdout([sys.executable, "-c", script])
        self.assertEqual(code, 3)
        self.assertEqual(stdout.strip(), 'export X="1"')
        self.assertEqual(process.interactive_capture_stdout(["definitely-not-a-real-binary-mcfg"]), (127, ""))


def _bash():
    if os.name == "nt":
        # usr/bin/bash.exe, not the bin/ wrapper, which rewrites PATH.
        candidate = Path(r"C:\Program Files\Git\usr\bin\bash.exe")
        return str(candidate) if candidate.is_file() else None
    return shutil.which("bash")


@unittest.skipUnless(_bash(), "bash is not available")
class ProfileSnippetConsumerTests(unittest.TestCase):
    """Run the real shared snippet consumer with a temporary HOME.

    A fake `uname` reporting Linux lets it run under Git Bash on Windows.
    """

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        base = Path(self.temp.name)
        self.home = base / "home"
        self.home.mkdir()
        fakebin = base / "bin"
        fakebin.mkdir()
        (fakebin / "uname").write_text("#!/bin/bash\necho Linux\n", encoding="utf-8", newline="\n")
        os.chmod(fakebin / "uname", 0o755)
        self.source = base / "example.sh"
        self.source.write_text("mcfg_example() { :; }\n", encoding="utf-8", newline="\n")
        if os.name == "nt":
            # Git Bash translates a Windows-style PATH at startup.
            git = Path(_bash()).parents[2]
            path = os.pathsep.join([str(fakebin), str(git / "usr" / "bin"), str(git / "bin")])
            self.env = dict(os.environ, HOME=str(self.home), PATH=path)
        else:
            self.env = dict(os.environ, HOME=str(self.home),
                            PATH=f"{fakebin}{os.pathsep}{os.environ.get('PATH', '')}")

    def tearDown(self):
        self.temp.cleanup()

    @staticmethod
    def _posix(path):
        text = str(path)
        if os.name == "nt" and len(text) > 1 and text[1] == ":":
            return "/" + text[0].lower() + text[2:].replace("\\", "/")
        return text

    def consumer(self, mode, loader=False):
        if not loader:
            from extfd_fixture import invoke
            done = invoke(self.home, mode, "bash-profile-snippet", "bash.example", self.source, platform="linux")
            return done.returncode, done.stdout
        script = self._posix(ROOT / "platforms" / "shared" / "consumers" / "profile-snippets.sh")
        completed = subprocess.run(
            [_bash(), script, mode, "bash-profile-loader" if loader else "bash-profile-snippet",
             "bash.example", self._posix(self.source), "10"],
            env=self.env, capture_output=True, text=True, check=False,
        )
        return completed.returncode, completed.stdout + completed.stderr

    def test_missing_apply_verify_then_drift(self):
        code, output = self.consumer("verify")
        self.assertEqual(code, 4, output)
        code, output = self.consumer("apply")
        self.assertEqual(code, 0, output)
        code, output = self.consumer("verify")
        self.assertEqual(code, 0, output)
        code, output = self.consumer("apply")  # idempotent
        self.assertEqual(code, 0, output)
        installed = self.home / ".config/machineconfigs/bash/snippets/bash.example.snippet"
        installed.write_text("edited by hand\n", encoding="utf-8")
        code, output = self.consumer("verify")
        self.assertEqual(code, 5, output)
        self.assertIn("Drift", output)
        code, output = self.consumer("apply")
        self.assertEqual(code, 5, output)
        self.assertEqual(installed.read_text(encoding="utf-8"), "edited by hand\n")

    def test_modified_profile_hook_is_drift(self):
        self.assertEqual(self.consumer("apply", loader=True)[0], 0)
        bashrc = self.home / ".bashrc"
        bashrc.write_text(bashrc.read_text(encoding="utf-8").replace("loader.sh", "other.sh"),
                          encoding="utf-8", newline="\n")
        self.assertEqual(self.consumer("verify", loader=True)[0], 5)
        self.assertEqual(self.consumer("replace", loader=True)[0], 5)

    def test_unrecorded_equal_file_is_adopted_but_unknown_edits_are_drift(self):
        installed = self.home / ".config/machineconfigs/bash/snippets/bash.example.snippet"
        installed.parent.mkdir(parents=True)
        installed.write_bytes(self.source.read_bytes())
        self.assertEqual(self.consumer("verify")[0], 4)
        self.assertFalse((self.home / "State").exists(), "verify must be read-only")
        self.assertEqual(self.consumer("apply")[0], 0)
        from extfd_fixture import isolated, r
        with isolated(self.home):
            r.api.retire("machineconfigs", set(), writing=True)
        installed.write_text("unknown origin\n")
        self.assertEqual(self.consumer("verify")[0], 5)
        self.assertEqual(self.consumer("apply")[0], 5)

    def test_synced_snippet_reconciles_only_its_stale_record(self):
        self.assertEqual(self.consumer("apply")[0], 0)
        installed = self.home / ".config/machineconfigs/bash/snippets/bash.example.snippet"
        record, = (self.home / "State").glob("*.state.json")
        old_hash = record.read_bytes()
        self.source.write_bytes(b"# synced edit\n")
        installed.write_bytes(self.source.read_bytes())
        os.utime(installed, (1000000000, 1000000000))
        previous = installed.stat().st_mtime_ns
        self.assertEqual(self.consumer("verify")[0], 4)
        self.assertEqual(record.read_bytes(), old_hash)
        self.assertEqual(self.consumer("apply")[0], 0)
        self.assertEqual(json.loads(record.read_bytes())["data"]["files"]["."],
                         hashlib.sha256(installed.read_bytes()).hexdigest())
        recorded = record.stat().st_mtime_ns
        self.assertEqual(self.consumer("apply")[0], 0)
        self.assertEqual(record.stat().st_mtime_ns, recorded)
        self.assertEqual(installed.stat().st_mtime_ns, previous)
        self.assertFalse((installed.parent / "backup").exists())

    def test_outdated_source_updates_but_edited_file_requires_replace(self):
        self.assertEqual(self.consumer("apply")[0], 0)
        installed = self.home / ".config/machineconfigs/bash/snippets/bash.example.snippet"
        original = installed.read_text()
        self.source.write_text("updated() { :; }\n", encoding="utf-8", newline="\n")
        self.assertEqual(self.consumer("verify")[0], 4)
        self.assertEqual(self.consumer("apply")[0], 0)
        self.assertEqual(installed.read_text(), self.source.read_text())
        from extfd_fixture import backups
        self.assertIn(original, [data.decode().replace("\r\n", "\n") for data in backups(self.home)])
        installed.write_text("local edits\n")
        self.assertEqual(self.consumer("verify")[0], 5)
        code, output = self.consumer("replace")
        self.assertEqual(code, 0, output)
        self.assertEqual(installed.read_text(), self.source.read_text())
        self.assertIn("backup", output.lower())


@unittest.skipUnless(os.name == "nt" and shutil.which("powershell.exe"), "Windows PowerShell only")
class PowerShellSnippetConsumerTests(unittest.TestCase):
    """Run the real Windows consumer with redirected LOCALAPPDATA and $PROFILE."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        base = Path(self.temp.name)
        self.local = base / "local"
        self.local.mkdir()
        self.profile = base / "docs" / "profile.ps1"
        self.source = base / "snippet.ps1"
        self.source.write_text("function Get-McfgExample { }\n", encoding="utf-8")

    def tearDown(self):
        self.temp.cleanup()

    def consumer(self, mode):
        from extfd_fixture import invoke
        done = invoke(self.local.parent, mode, "powershell-profile-snippet", "powershell.example",
                      self.source, local=self.local)
        return done.returncode, done.stdout

    def test_missing_apply_verify_then_drift(self):
        self.assertEqual(self.consumer("verify")[0], 4)
        code, output = self.consumer("apply")
        self.assertEqual(code, 0, output)
        code, output = self.consumer("verify")
        self.assertEqual(code, 0, output)
        installed = self.local / "MachineConfigs/PowerShell/Snippets/powershell.example.snippet.ps1"
        installed.write_text("# edited\n", encoding="utf-8")
        code, output = self.consumer("verify")
        self.assertEqual(code, 5, output)
        self.assertEqual(self.consumer("apply")[0], 5)


if __name__ == "__main__":
    unittest.main()
