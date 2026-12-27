"""Recovery, command and secret transport tests. No real hooks, sessions or installs."""
from __future__ import annotations

import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "platforms/shared"))
sys.path.insert(0, str(ROOT / "distpy"))
import build
from runner import cli, process, state
from runner.model import CONVERGED, FAILED, MANUAL, MISSING, Result
from windows_guard import GUARD


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


command = module("mcfg_command", "config/shared/mcfg.py")
pipe = module("secret_pipe", "platforms/windows/secret_pipe.py")


class Machine:
    def __init__(self):
        self.probes = []
        self.results = {}
        self.fail = self.crash = self.restart = None

    def begin(self, mode, nodes, interactive):
        self.approval_scope = [n["id"] for n in nodes]

    def probe(self, node):
        key = node["id"]
        self.probes.append(key)
        if self.crash == key:
            raise SystemExit(99)
        if self.restart == key or self.fail == key:
            return Result(MISSING, "pending")
        if key in self.results:
            return self.results[key]
        return Result(CONVERGED, "not for state")

    def apply(self, node):
        if node["id"] == self.restart:
            return Result(MISSING, "Restart Windows, then run apply again.")
        return Result(FAILED, "not for state")

    def host_facts(self):
        return {}

    def unmanaged_inventory(self, nodes):
        return []


def node(key, deps=(), kind="package", **kwargs):
    return dict(id=key, name=key, kind=kind, depends_on=list(deps), **kwargs)


class RuntimeFixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "mcfg"
        self.root.mkdir()
        self.folder = self.root.parent / "state"
        self.path = self.folder / "apply.json"
        self.manifest = dict(profile="test", platform="windows", version="1.0.0", files=[])
        self.nodes = [node("a"), node("b", ["a"]), node("c"), node("mcfg.auto-resume", kind="login-resume")]
        self.plan = dict(schema_version=3, profile="test", platform="windows", nodes=self.nodes)
        self.write()
        self.machine = Machine()

    def write(self):
        (self.root / "execution-plan.json").write_text(json.dumps(self.plan))
        (self.root / "BUILD-MANIFEST.json").write_text(json.dumps(self.manifest))

    def run_cli(self, *args, expected=0):
        out, err = io.StringIO(), io.StringIO()
        self.machine.probes.clear()
        result = cli.main(["--root", str(self.root), "--profile", "test", "--platform", "windows",
                           "--json", *args], self.machine, out, err, state_dir=self.folder)
        self.assertEqual(result, expected, err.getvalue())
        if result == 2:
            return err.getvalue()
        return json.loads(out.getvalue())


class Runtime(RuntimeFixture):
    def test_status_and_audit_are_read_only(self):
        self.assertEqual(self.run_cli("--status")["phase"], "never run")
        self.run_cli("--dry-run")
        self.run_cli("--audit")
        self.assertFalse(self.folder.exists())
        self.run_cli("--apply")
        before = self.path.read_bytes()
        self.assertNotIn(b"not for state", before)
        self.assertEqual(self.run_cli("--status")["phase"], "finished")
        self.assertEqual(self.machine.probes, [])
        self.run_cli("--audit")
        self.assertEqual(len(self.machine.probes), 4)
        self.assertEqual(before, self.path.read_bytes())

    def test_fast_full_changed_dependency_and_version(self):
        self.run_cli("--apply")
        result = self.run_cli("--apply")
        self.assertEqual(self.machine.probes, ["mcfg.auto-resume"])
        self.assertEqual(self.machine.approval_scope, self.machine.probes)
        self.assertEqual(result["nodes"][0]["action"], "cached")
        self.nodes[0]["package"] = "changed"
        self.write()
        self.run_cli("--apply")
        self.assertEqual(self.machine.probes, ["a", "b", "mcfg.auto-resume"])
        self.run_cli("--apply", "--full")
        self.assertEqual(len(self.machine.probes), 4)
        self.manifest["version"] = "1.0.1"
        self.write()
        self.run_cli("--apply")
        self.assertEqual(len(self.machine.probes), 4)

    def test_payload_and_implementation_changes(self):
        self.nodes[0]["args"] = ["config/source"]
        self.write()
        self.run_cli("--apply")
        self.manifest["files"].append({"path": "config/source/file", "sha256": "new"})
        self.write()
        self.run_cli("--apply")
        self.assertEqual(self.machine.probes, ["a", "b", "mcfg.auto-resume"])
        self.manifest["files"].append({"path": "platforms/windows/adapter.py", "sha256": "new"})
        self.write()
        self.run_cli("--apply")
        self.assertEqual(len(self.machine.probes), 4)

    def test_crash_resume_full_scope_and_lock(self):
        self.machine.crash = "b"
        with self.assertRaises(SystemExit):
            self.run_cli("--apply", "--only", "b", "--full")
        status = self.run_cli("--status")
        self.assertEqual(status["results"], {"a": "CONVERGED", "b": "RUNNING"})
        self.assertEqual(status["phase"], "interrupted")
        with state.Journal(self.folder, self.root, self.plan, "test").exclusive():
            self.assertEqual(self.run_cli("--status")["phase"], "running")
            self.assertIn("already running", self.run_cli("--resume", expected=2))
        self.machine.crash = None
        self.run_cli("--resume", "--automatic")
        self.assertEqual(self.machine.probes, ["b"])
        self.assertEqual(self.run_cli("--status")["only"], ["b"])
        self.run_cli("--resume", expected=2)

    def test_failure_never_becomes_cached(self):
        self.run_cli("--apply")
        self.machine.fail = "a"
        self.run_cli("--apply", "--full", expected=4)
        self.assertEqual(self.run_cli("--status")["results"]["a"], FAILED)
        self.machine.fail = None
        self.run_cli("--apply")
        self.assertIn("a", self.machine.probes)

    def test_restart_retry_once_then_manual(self):
        self.machine.restart = "b"
        self.run_cli("--apply", expected=4)
        self.assertEqual(self.run_cli("--status")["phase"], "restart")
        self.run_cli("--resume", "--automatic", expected=4)
        self.assertEqual(self.machine.probes, ["b", "mcfg.auto-resume"])
        self.run_cli("--resume", "--automatic", expected=2)
        self.machine.restart = None
        self.run_cli("--resume")
        self.assertEqual(self.run_cli("--status")["phase"], "finished")

    def test_resume_uses_verbosity_of_current_invocation(self):
        self.machine.restart = "b"
        self.run_cli("--apply", expected=4)
        self.machine.restart = None
        out = io.StringIO()
        with patch.object(self.machine, "unmanaged_inventory", return_value=["winget Microsoft.Edge"]):
            result = cli.main(["--root", str(self.root), "--profile", "test", "--platform", "windows",
                               "--resume", "-v"], self.machine, out, io.StringIO(), state_dir=self.folder)
        self.assertEqual(result, 0)
        self.assertIn("winget Microsoft.Edge", out.getvalue())

    def test_bundle_mismatch_and_cancel(self):
        self.machine.restart = "b"
        self.run_cli("--apply", expected=4)
        self.manifest["built_at_utc"] = "different release"
        self.write()
        self.assertIn("changed", self.run_cli("--resume", expected=2))
        self.assertEqual(self.machine.probes, [])
        self.assertIn("changed", self.run_cli("--status")["next_action"])
        self.run_cli("--cancel")
        self.assertEqual(self.run_cli("--status")["phase"], "cancelled")

    def test_invalid_state_is_preserved(self):
        self.folder.mkdir()
        self.path.write_bytes(b"{")
        self.run_cli("--apply", expected=2)
        self.assertEqual(self.path.read_bytes(), b"{")
        self.assertFalse(self.machine.probes)

    def test_resume_requires_same_installation_and_files(self):
        self.manifest["files"] = [{"path": "payload", "sha256": "changed"}]
        (self.root / "payload").write_text("different")
        self.write()
        self.machine.restart = "b"
        self.run_cli("--apply", expected=4)
        self.assertIn("files changed", self.run_cli("--resume", expected=2))
        self.assertEqual(self.machine.probes, [])
        another = state.Journal(self.folder, self.root, self.plan, "different machine")
        self.assertIn("changed", another.status()["next_action"])

    def test_noninteractive_interruption_requires_explicit_resume(self):
        self.machine.crash = "b"
        with self.assertRaises(SystemExit):
            self.run_cli("--apply", "--non-interactive")
        self.run_cli("--resume", "--automatic", expected=2)
        self.machine.crash = None
        self.run_cli("--resume")

    @unittest.skipUnless(os.name == "nt" and shutil.which("powershell.exe"), "Windows PowerShell")
    def test_native_status_returns_clean_json(self):
        shutil.copyfile(ROOT / "platforms/windows/configuremachine.ps1", self.root / "configuremachine.ps1")
        shutil.copytree(ROOT / "platforms/shared", self.root / "platforms/shared",
                        ignore=shutil.ignore_patterns("__pycache__"))
        (self.root / "profiles").mkdir()
        arch = os.environ.get("PROCESSOR_ARCHITEW6432") or os.environ["PROCESSOR_ARCHITECTURE"]
        (self.root / "profiles/test.json").write_text(json.dumps(dict(
            id="test", identity=dict(operating_system="windows", architecture=arch,
                                     hostname=os.environ["COMPUTERNAME"]))))
        local = self.folder / "local"
        local.mkdir(parents=True)
        script = GUARD + "\n& .\\configuremachine.ps1 -Profile test -Status -Json\nexit $LASTEXITCODE"
        result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                                env=dict(os.environ, LOCALAPPDATA=str(local)), cwd=self.root, timeout=30,
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["phase"], "never run")
        args = script.replace("-Status", "-VerifyManual -NonInteractive")
        result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", args],
                                env=dict(os.environ, LOCALAPPDATA=str(local)), cwd=self.root, timeout=30,
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn("Manual verification requires", result.stderr)
        self.assertFalse((local / "MachineConfigs").exists())
        # Capture the arguments from the actual PowerShell parameter binder.
        (self.root / "platforms/shared/configure.py").write_text("import sys; print('--verbose' in sys.argv)")
        for flag in ("-v", "-Verbose", ""):
            args = script.replace("-Status", f"-Audit {flag}")
            result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", args],
                                    env=dict(os.environ, LOCALAPPDATA=str(local)), cwd=self.root, timeout=30,
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), str(bool(flag)))

    @unittest.skipUnless(os.name == "nt", "Windows registry API")
    def test_login_entry_verifies_and_refuses_drift(self):
        adapter = cli.load_adapter(ROOT, "windows")
        registry = MagicMock()
        registry.QueryValueEx.side_effect = FileNotFoundError
        hook = node("mcfg.auto-resume", kind="login-resume")
        with patch.dict(sys.modules, winreg=registry), patch.object(Path, "is_file", return_value=True):
            self.assertEqual(adapter.probe(hook).status, MISSING)
            registry.SetValueEx.assert_not_called()
            self.assertEqual(adapter.apply(hook).status, CONVERGED)
            value = registry.SetValueEx.call_args.args[-1]
            self.assertIn("--login", value)
            registry.QueryValueEx.side_effect = None
            registry.QueryValueEx.return_value = (value, registry.REG_SZ)
            self.assertEqual(adapter.probe(hook).status, CONVERGED)
            registry.QueryValueEx.return_value = ("local edit", registry.REG_SZ)
            self.assertEqual(adapter.apply(hook).status, "DRIFT")
            registry.SetValueEx.assert_called_once()

    def test_mac_login_files_are_managed_and_retain_edits(self):
        adapter = cli.load_adapter(ROOT, "macos")
        hook = node("mcfg.auto-resume", kind="login-resume")
        script = self.root / ".config/machineconfigs/scripts/mcfg/mcfg.py"
        script.parent.mkdir(parents=True)
        script.touch()
        with patch.object(Path, "home", return_value=self.root), \
                patch.object(os, "getuid", create=True, return_value=script.stat().st_uid):
            self.assertEqual(adapter.probe(hook).status, MISSING)
            self.assertEqual(adapter.apply(hook).status, CONVERGED)
            if os.name != "nt":
                self.assertEqual(adapter.probe(hook).status, CONVERGED)
            script.with_name("resume.command").write_text("local edit")
            self.assertEqual(adapter.apply(hook).status, "DRIFT")
            self.assertEqual(script.with_name("resume.command").read_text(), "local edit")

    def test_launcher_dispatch_and_login_safety(self):
        with patch.object(Path, "home", return_value=self.root.parent), \
                patch.object(command.subprocess, "call", return_value=4) as call, \
                patch.object(command, "state_file", return_value=self.path):
            self.assertEqual(command.main(["--login"]), 0)
            call.assert_not_called()
            self.assertEqual(command.main(["apply", "-Full", "-Only", "a", "--json"]), 4)
            argv = call.call_args.args[0]
            self.assertIn("test", argv)
            self.assertIn("-Full" if os.name == "nt" else "--full", argv)
            self.assertIn("a", argv)
            for flag in ("-v", "-Verbose", "--verbose"):
                self.assertEqual(command.main(["audit", flag]), 4)
                self.assertIn("-Verbose" if os.name == "nt" else "--verbose", call.call_args.args[0])
            self.assertEqual(command.main(["verify", "--only", "package.spotify"]), 4)
            argv = call.call_args.args[0]
            self.assertIn("-VerifyManual" if os.name == "nt" else "--verify-manual", argv)
            self.assertIn("package.spotify", argv)
            self.machine.restart = "b"
            self.run_cli("--apply", expected=4)
            raw = (self.root / "BUILD-MANIFEST.json").read_bytes()
            record = command.pending()
            self.assertTrue(command.unchanged(self.root, raw, record))
            self.assertFalse(command.unchanged(self.root, raw + b" ", record))


class Terminal(io.StringIO):
    def isatty(self):
        return True


class ManualVerification(RuntimeFixture):
    def setUp(self):
        super().setUp()
        self.nodes[:] = [
            node("package.store", provider="winget", package="Test.Store", stage=3),
            node("package.hand", provider="manual", url="https://example.test/", stage=3),
            node("package.file", provider="manual", verify={"files": ["missing"]}, stage=3),
            node("settings", kind="system-theme", stage=3),
        ]
        self.machine.results = {
            "package.store": Result(MANUAL, "installed fixture version; verify manually", present=True),
            "package.hand": Result(MANUAL, "manual installation: https://example.test/"),
            "package.file": Result(MANUAL, "expected file missing"),
        }
        self.write()
        self.run_cli("--apply")
        self.history = self.folder / "manual-verifications.json"

    def terminal(self, answers, *args, expected=0, text=False):
        out, err = io.StringIO(), Terminal()
        self.machine.probes.clear()
        with patch.object(sys, "stdin", Terminal(answers)):
            code = cli.main(["--root", str(self.root), "--profile", "test", "--platform", "windows",
                             *([] if text else ["--json"]), *args], self.machine, out, err, state_dir=self.folder)
        self.assertEqual(code, expected, err.getvalue())
        return (out.getvalue() if text else json.loads(out.getvalue())), err.getvalue()

    def test_confirmations_disappear_but_audit_still_checks_live(self):
        status = self.run_cli("--status")
        self.assertEqual(status["manual_pending"], ["package.store", "package.hand"])
        self.assertIn("mcfg verify", status["next_action"])
        with patch.object(self.machine, "begin", side_effect=AssertionError("approval")), \
                patch.object(self.machine, "apply", side_effect=AssertionError("installation")):
            doc, prompt = self.terminal("y\nyes\n", "--verify-manual")
        self.assertEqual(doc, {"verified": status["manual_pending"], "pending": []})
        self.assertEqual(self.machine.probes, status["manual_pending"])
        self.assertNotIn("package.file", prompt)
        self.assertNotIn("fixture version", self.path.read_text())
        self.assertEqual(set(self.run_cli("--status")["manually_verified"]), set(doc["verified"]))
        text, prompt = self.terminal("", "--apply", text=True)
        self.assertNotIn("Review now?", prompt)
        self.assertNotIn("package.store", text)
        self.assertNotIn("package.hand", text)
        self.assertIn("package.file", text)
        self.assertEqual(self.machine.probes, ["package.store", "package.file"])
        before = self.path.read_bytes()
        saved = self.history.read_bytes()
        audit = self.run_cli("--audit")
        self.assertEqual(len(self.machine.probes), 4)
        self.assertTrue(audit["nodes"][0]["manually_verified"])
        self.assertEqual([i["id"] for i in audit["manual_review"]], ["package.file"])
        self.machine.fail = "package.store"
        self.assertEqual(self.run_cli("--audit", expected=4)["root_causes"], ["package.store"])
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.history.read_bytes(), saved)

    def test_each_answer_saved_and_skips_survive_scope_changes(self):
        doc, _ = self.terminal("y\nq\n", "--verify-manual", expected=4)
        self.assertEqual(doc, {"verified": ["package.store"], "pending": ["package.hand"]})
        self.run_cli("--apply", "--only", "settings")
        self.assertEqual(self.run_cli("--status")["manual_pending"], ["package.hand"])
        for line in ("\n", "", "n\n", "maybe\nskip\n"):
            before = self.path.read_bytes()
            self.terminal(line, "--verify-manual", expected=4)
            self.assertEqual(before, self.path.read_bytes())
        self.terminal("y\n", "--verify-manual", "--only", "package.hand")
        self.assertEqual(self.run_cli("--status")["results"], {"settings": CONVERGED})
        self.assertEqual(self.run_cli("--verify-manual")["pending"], [])
        self.assertFalse(self.machine.probes)

    def test_next_apply_offers_once_and_noninteractive_never_asks(self):
        doc, err = self.terminal("yes\ny\n", "--apply", "--non-interactive")
        self.assertNotIn("Review now?", err)
        self.assertEqual(doc["nodes"][0]["status"], MANUAL)
        doc, err = self.terminal("yes\ny\n\n", "--apply")
        self.assertEqual(err.count("Review now?"), 1)
        self.assertEqual(doc["nodes"][0]["action"], "cached")
        self.assertTrue(doc["nodes"][0]["manually_verified"])
        self.assertEqual(doc["nodes"][1]["status"], MANUAL)
        self.assertNotIn("package.store", self.machine.approval_scope)
        self.assertEqual(self.machine.probes.count("package.store"), 1)

    def test_no_override_for_failed_or_missing_packages_or_automated_checks(self):
        self.run_cli("--verify-manual", "--only", "package.file", expected=2)
        self.run_cli("--verify-manual", "--only", "settings", expected=2)
        self.run_cli("--verify-manual", "--non-interactive", expected=2)
        self.run_cli("--verify-manual", expected=2)  # non-terminal
        before = self.path.read_bytes()
        for status in (FAILED, MISSING, MANUAL):
            self.machine.results["package.store"] = Result(status, "no evidence")
            doc, prompt = self.terminal("y\n", "--verify-manual", "--only", "package.store", expected=4)
            self.assertNotIn("[y] verified", prompt)
            self.assertEqual(doc["verified"], [])
        self.assertEqual(before, self.path.read_bytes())

    def test_manual_confirmation_unblocks_dependents_only_on_next_apply(self):
        self.nodes[-1]["depends_on"] = ["package.hand"]
        self.machine.fail = "settings"
        self.write()
        self.assertEqual(self.run_cli("--apply", expected=4)["nodes"][-1]["status"], "BLOCKED")
        self.terminal("y\n", "--verify-manual", "--only", "package.hand")
        self.assertEqual(self.run_cli("--status")["results"]["settings"], "BLOCKED")
        with patch.object(self.machine, "apply", return_value=Result(FAILED, "attempted")) as apply:
            self.run_cli("--apply", expected=4)
        apply.assert_called_once_with(self.nodes[-1])

    def test_legacy_journal_and_bad_state_audit(self):
        data = json.loads(self.path.read_text())
        del data["manual_pending"]
        self.path.write_text(json.dumps(data))
        self.terminal("y\n", "--verify-manual", "--only", "package.hand")
        self.assertEqual(self.run_cli("--status")["manual_pending"], ["package.store"])
        self.path.write_bytes(b"{")
        doc = self.run_cli("--audit")
        self.assertEqual(len(doc["manual_review"]), 3)
        self.assertEqual(self.path.read_bytes(), b"{")

    def test_full_scoped_recheck_and_input_changes_invalidate_confirmations(self):
        self.terminal("y\ny\n", "--verify-manual")
        self.run_cli("--apply", "--full", "--only", "package.store")
        self.assertEqual(self.run_cli("--status")["manual_pending"], ["package.store"])
        self.terminal("y\n", "--verify-manual")
        self.nodes[0]["package"] = "Other.Store"
        self.write()
        self.run_cli("--apply")
        self.assertEqual(self.run_cli("--status")["manual_pending"], ["package.store"])
        self.manifest["version"] = "2.0.0"
        self.write()
        self.run_cli("--verify-manual", expected=2)
        self.run_cli("--apply")
        self.assertEqual(self.run_cli("--status")["manual_pending"], ["package.store"])

    def test_history_survives_release_code_and_group_changes_but_new_items_need_review(self):
        self.terminal("y\ny\n", "--verify-manual")
        verified = self.run_cli("--status")["manually_verified"]
        saved = self.history.read_bytes()
        self.assertNotIn(b"example.test", saved)
        self.assertNotIn(b"fixture version", saved)
        self.assertFalse(any(r.get("manual") for r in json.loads(self.path.read_bytes())["receipts"].values()))
        self.manifest.update(version="2.0", files=[dict(path="platforms/shared/runner/engine.py", sha256="new")])
        self.nodes[0].update(selected_via=["another.group"], install_timeout_minutes=30)
        self.nodes.append(node("package.new", provider="manual", url="https://example.test/new", stage=3))
        self.machine.results["package.new"] = Result(MANUAL, "new installer")
        self.write()
        self.assertEqual(self.run_cli("--status")["manually_verified"], verified)
        self.assertFalse(self.machine.probes)
        self.assertEqual(sum(n.get("manually_verified", False) for n in self.run_cli("--audit")["nodes"]), 2)
        doc, err = self.terminal("", "--apply")
        self.assertNotIn("Review now?", err)
        self.assertEqual(self.machine.probes, ["package.store", "package.file", "settings", "package.new"])
        self.assertEqual([n["id"] for n in doc["nodes"] if n.get("manually_verified")], list(verified))
        self.assertEqual(self.history.read_bytes(), saved)
        self.assertEqual(self.run_cli("--status")["manual_pending"], ["package.new"])
        self.assertEqual(self.terminal("y\n", "--verify-manual")[0]["verified"], ["package.new"])

    def test_history_works_without_journal_and_is_scoped_to_machine_and_profile(self):
        self.terminal("y\ny\n", "--verify-manual")
        self.path.unlink()
        self.assertTrue(self.run_cli("--audit")["nodes"][1]["manually_verified"])
        self.assertFalse(self.path.exists())
        self.assertEqual(state.Journal(self.folder, self.root, self.plan, "other").status()["manually_verified"], {})
        self.manifest["profile"] = "other"
        self.write()
        other = state.Journal(self.folder, self.root, dict(self.plan, profile="other"), "test")
        self.assertEqual(other.status()["manually_verified"], {})

    def test_installer_url_and_automatic_verification_retire_history(self):
        self.terminal("y\ny\n", "--verify-manual")
        self.nodes[0]["verify"] = {"command": "check --version"}
        self.nodes[1]["url"] += "different"
        self.write()
        self.machine.results["package.store"] = Result(FAILED, "automated failure")
        doc = self.run_cli("--apply", expected=4)
        self.assertEqual(doc["root_causes"], ["package.store"])
        self.assertEqual(self.run_cli("--status")["manual_pending"], ["package.hand"])
        del self.nodes[0]["verify"]
        self.nodes[1]["url"] = "https://example.test/"
        self.write()
        self.assertEqual(self.run_cli("--status")["manually_verified"], {})

    def test_dropped_packages_are_advisory_and_scoped_runs_do_not_consume_review(self):
        self.terminal("y\ny\n", "--verify-manual")
        dropped = self.nodes.pop(0)
        self.write()
        with patch.object(self.machine, "apply", side_effect=AssertionError("removal")):
            self.assertEqual(self.run_cli("--audit")["removal_review"], ["package.store"])
            self.run_cli("--apply", "--only", "settings")
            self.assertEqual(self.run_cli("--status")["removal_review"], ["package.store"])
            text, _ = self.terminal("", "--apply", text=True)
            self.assertIn("Removal review", text)
            self.assertIn("package.store", text)
            self.assertNotIn("package.hand", text)
            self.assertEqual(self.run_cli("--status")["removal_review"], ["package.store"])
            self.assertFalse(self.run_cli("--apply")["removal_review"])
        self.nodes.append(dropped)
        self.write()
        self.run_cli("--apply")
        self.assertEqual(self.run_cli("--status")["manual_pending"], ["package.store"])

    def test_missing_registration_revokes_before_install_and_reopens_human_check(self):
        self.terminal("y\ny\n", "--verify-manual")
        self.machine.fail = "package.store"

        def install(item):
            self.assertNotIn(item["id"], json.loads(self.history.read_bytes())["profiles"]["test"])
            self.machine.fail = None
            return Result(CONVERGED, "installed")

        with patch.object(self.machine, "apply", side_effect=install) as change:
            doc = self.run_cli("--apply")
        change.assert_called_once_with(self.nodes[0])
        self.assertEqual(doc["nodes"][0]["status"], MANUAL)
        self.assertIn("package.store", self.machine.approval_scope)
        self.assertEqual(self.run_cli("--status")["manual_pending"], ["package.store"])
        self.assertEqual(list(self.run_cli("--status")["manually_verified"]), ["package.hand"])

    def test_provider_error_does_not_trigger_reinstall_or_discard_confirmation(self):
        self.terminal("y\ny\n", "--verify-manual")
        current = self.machine.results["package.store"]
        self.machine.results["package.store"] = Result(FAILED, "provider unavailable")
        with patch.object(self.machine, "apply") as change:
            self.assertEqual(self.run_cli("--apply", expected=4)["root_causes"], ["package.store"])
            change.assert_not_called()
        self.machine.results["package.store"] = current
        self.assertTrue(self.run_cli("--apply")["nodes"][0]["manually_verified"])

    def test_migrate_only_matching_legacy_receipts_after_delivery(self):
        self.history.unlink()
        data = json.loads(self.path.read_bytes())
        fingerprints = state.fingerprints(self.plan, {})
        for key in data.pop("manual_pending"):
            data["receipts"][key] = dict(manual=True, run=data["id"], verified=data["updated"],
                                          fingerprint=fingerprints[key] if key == "package.hand" else "wrong")
            data["results"][key] = CONVERGED
        self.path.write_text(json.dumps(data))
        self.root.rename(self.root.with_name("mcfg.previous-1"))
        self.root.mkdir()
        self.manifest.update(version="2.0", files=[dict(path="platforms/changed", sha256="new")])
        self.nodes[1]["selected_via"] = ["new.group"]
        self.write()
        self.assertEqual(self.run_cli("--status")["manually_verified"], {"package.hand": data["updated"]})
        self.run_cli("--audit")
        self.assertFalse(self.history.exists())
        self.run_cli("--apply")
        self.assertEqual(self.run_cli("--status")["manual_pending"], ["package.store"])
        self.assertEqual(json.loads(self.history.read_bytes())["profiles"]["test"]["package.hand"]["version"], "1.0.0")
        self.run_cli("--apply", "--full", "--only", "package.hand")
        self.assertFalse(self.run_cli("--status")["manually_verified"])

    def test_pending_checks_survive_unrelated_limited_release_apply(self):
        self.terminal("y\n", "--verify-manual", "--only", "package.hand")
        self.nodes[0]["selected_via"] = ["another.group"]
        self.manifest["version"] = "2.0"
        self.write()
        self.run_cli("--apply", "--only", "settings", "--full")
        self.assertEqual(self.run_cli("--status")["manual_pending"], ["package.store"])
        self.assertEqual(self.terminal("y\n", "--verify-manual")[0]["verified"], ["package.store"])

    def test_invalid_history_is_preserved_and_audit_uses_no_confirmations(self):
        self.terminal("y\ny\n", "--verify-manual")
        for bad in (b"{", b'{"schema":1,"profiles":{"test":0},"machine":"test"}'):
            self.history.write_bytes(bad)
            self.assertIn("manual-verifications.json", self.run_cli("--apply", expected=2))
            self.assertEqual(len(self.run_cli("--audit")["manual_review"]), 3)
            self.assertEqual(self.history.read_bytes(), bad)

    def test_interrupted_review_preserves_yes_and_never_replaces_recovery(self):
        with patch.object(Terminal, "readline", side_effect=["yes\n", KeyboardInterrupt]):
            with self.assertRaises(KeyboardInterrupt):
                self.terminal("", "--verify-manual")
        self.assertEqual(self.run_cli("--status")["manual_pending"], ["package.hand"])
        self.machine.crash = "package.hand"
        with self.assertRaises(SystemExit):
            self.run_cli("--apply")
        before = self.path.read_bytes()
        self.run_cli("--verify-manual", expected=2)
        self.assertEqual(before, self.path.read_bytes())
        self.machine.crash = None
        _, prompt = self.terminal("yes\nyes\n", "--resume")
        self.assertNotIn("Review now?", prompt)
        self.assertEqual(self.run_cli("--status")["manual_pending"], ["package.hand"])


class Profiles(unittest.TestCase):
    def test_linux_opt_in(self):
        for name in ("golth", "talos"):
            profile = json.loads((ROOT / "profiles" / f"{name}.json").read_text())
            ids, _ = build.resolve_machine_selections(profile)
            self.assertNotIn("mcfg.command", ids)
            self.assertNotIn("mcfg.auto-resume", ids)
        profile["configuration_includes"] = ["mcfg.auto-resume"]
        ids, defs = build.resolve_machine_selections(profile)
        plan = build.build_execution_plan("talos", "linux", ids, defs)
        nodes = {n["id"]: n for n in plan["nodes"]}
        self.assertEqual(nodes["mcfg.auto-resume"]["kind"], "bash-profile-snippet")
        self.assertIn("mcfg.auto-resume", [n["id"] for n in nodes["shell.bash-loader"]["members"]])
        self.assertIn("mcfg.command", nodes)


class SecretTransport(unittest.TestCase):
    def test_all_windows_secret_consumers_share_runner(self):
        profile = json.loads((ROOT / "profiles/desktop.json").read_text())
        ids, defs = build.resolve_machine_selections(profile)
        nodes = build.build_execution_plan("desktop", "windows", ids, defs)["nodes"]
        adapter = cli.load_adapter(ROOT, "windows")
        adapter._op_env = {"OP_SESSION_example": "fixture"}
        with patch.object(process, "consumer_apply", return_value=Result(CONVERGED)) as apply:
            for n in nodes:
                if "onepassword.session" not in n["depends_on"]:
                    continue
                with self.subTest(key=n["id"]):
                    self.assertTrue(pipe.references(n["kind"], n["args"]))
                    adapter.apply(n)
                    self.assertIn("channel", apply.call_args.kwargs)
                    self.assertNotIn("fixture", repr(apply.call_args.kwargs["env"]))
            self.assertGreaterEqual(apply.call_count, 4)

    def test_unexpected_or_absent_request_never_invokes_op(self):
        for request in (b"", b"unexpected\n"):
            replies = io.BytesIO()
            pipe.serve(io.BytesIO(request), replies, ["op://v/i/f"], self.fail)
            self.assertEqual(replies.getvalue(), b"")

    @unittest.skipUnless(os.name == "nt" and shutil.which("powershell.exe"), "Windows PowerShell")
    def test_real_anonymous_pipe_two_reads_keeps_terminal_private(self):
        env = {}
        reads = []
        allowed = pipe.references("smb-share-mount", ["host", "share", "v", "i", "u", "p"])

        def read(ref):
            reads.append(ref)
            return "fixture\n秘密" if ref.endswith("u") else "fixture password"

        script = GUARD + f"""
        . '{ROOT / "platforms/windows/consumers/lib.ps1"}'
        $a = Read-OpValue 'op://v/i/u' 'test'
        $b = Read-OpValue 'op://v/i/p' 'test'
        if ($a.Length -ne 10 -or $b.Length -ne 16) {{ exit 1 }}
        """
        err = io.StringIO()
        with redirect_stderr(err):
            result = process.consumer_apply(["powershell.exe", "-NoProfile", "-NonInteractive",
                                             "-Command", script], env, channel=pipe.channel(env, allowed, read))
        self.assertEqual(result.status, CONVERGED, err.getvalue())
        self.assertEqual(reads, ["op://v/i/u", "op://v/i/p"])
        self.assertNotIn("fixture", repr(env) + repr(result) + err.getvalue())
