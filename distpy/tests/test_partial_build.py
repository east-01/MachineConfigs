"""Build into temporary directories, without consulting the real source shares."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "distpy"), str(ROOT / "platforms/shared")]
import build
import sources
from runner import engine, report
from runner.model import BLOCKED, CONVERGED, MISSING, UNSUPPORTED, Result
from runner.plan import load_plan


class PartialBuildTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.output = self.base / "output"
        console = patch.object(build, "CONSOLE")
        self.console = console.start()
        self.addCleanup(console.stop)

    def laptop(self, *flags):
        argv = ["build.py", "--profile", "laptop", "--version", build.VERSION_PATH.read_text().strip(),
                "--output-root", str(self.output), "--delivery", "finish", "--non-interactive", *flags]
        with patch.object(sys, "argv", argv), patch.object(sources, "configured_root",
                side_effect=lambda repo, root: self.base / root):
            return build.main()

    def test_offline_skips_even_reachable_roots_without_probing(self):
        (self.base / "wallpapers").mkdir()
        (self.base / "wallpapers/MountainWorld.jpg").write_bytes(b"fixture")
        with patch.object(sources, "unavailable_roots", side_effect=AssertionError("probed share")), \
                patch.object(sources, "resolve_root", side_effect=AssertionError("read share")), \
                patch.object(build.Prompt, "ask", side_effect=AssertionError("prompted")):
            self.assertEqual(self.laptop("--offline"), 0)
        path, = self.output.glob("*/BUILD-MANIFEST.json")
        manifest = json.loads(path.read_text())
        self.assertTrue(manifest["offline"])
        self.assertTrue(manifest["partial"])
        self.assertEqual(len(manifest["omitted_payloads"]), 6)
        self.assertIn("desktop.wallpaper", manifest["omitted_payloads"])
        self.assertFalse((path.parent / "external").exists())
        repeat = self.console.print.call_args.args[0]
        self.assertIn("-Offline", repeat)
        self.assertNotIn("-AllowPartial", repeat)

    def test_unavailable_roots_and_runner(self):
        with patch.object(sources, "resolve_root", side_effect=AssertionError("reopened offline root")):
            self.assertEqual(self.laptop(), 2)
            self.assertFalse(self.output.exists())
            self.assertEqual(self.laptop("--allow-partial"), 0)
        manifest_path, = self.output.glob("*/BUILD-MANIFEST.json")
        payload = manifest_path.parent
        manifest = json.loads(manifest_path.read_text())
        missed = {"ssh.identity", "wireguard.talos-tunnel", "unison.settings",
                  "unison.profiles", "unison.wrapper", "desktop.wallpaper"}
        self.assertTrue(manifest["partial"])
        self.assertEqual(set(manifest["omitted_payloads"]), missed)
        self.assertFalse(manifest["external_sources"])
        self.assertFalse((payload / "external").exists())
        self.assertTrue((payload / "config/windows/powershell/profile/terminal-tab-identity.ps1").is_file())
        nodes = load_plan(payload / "execution-plan.json")["nodes"]
        self.assertEqual({n["id"] for n in nodes if "unavailable_root" in n}, missed)
        adapter = Mock()
        adapter.probe.return_value = Result(MISSING, "fixture")
        adapter.apply.return_value = Result(CONVERGED)
        for reports in (engine.plan_only(nodes), engine.audit(nodes, adapter),
                        engine.apply(nodes, adapter, interactive=False)):
            by_id = {item.id: item for item in reports}
            self.assertFalse(report.is_converged(reports))
            for key in missed:
                self.assertEqual(by_id[key].status, UNSUPPORTED)
                self.assertIn("rebuild", by_id[key].detail)
        self.assertEqual(by_id["ssh.agent"].status, BLOCKED)
        for method in (adapter.probe, adapter.apply):
            self.assertFalse({call.args[0]["id"] for call in method.call_args_list} & missed)
        self.assertIn("package.windows-terminal", {call.args[0]["id"] for call in adapter.apply.call_args_list})

    def test_reachable_root_missing_required_files_still_fails(self):
        (self.base / "machine-secrets").mkdir()
        self.assertEqual(self.laptop("--allow-partial"), 2)
        self.assertFalse(self.output.exists())
        self.assertIn("Source does not exist", str(self.console.print.call_args))

    def test_retry_cancel_and_accept(self):
        inputs = {"a": "scripts", "b": "documents", "c": "scripts"}
        with patch.object(sources, "unavailable_roots", side_effect=[{"scripts"}, set(), {"scripts"}, {"scripts"}]), \
                patch.object(build.Prompt, "ask", side_effect=["retry", "cancel", "partial"]):
            self.assertEqual(build.review_external_inputs(inputs, False, False), {})
            self.assertIsNone(build.review_external_inputs(inputs, False, False))
            self.assertEqual(build.review_external_inputs(inputs, False, False), {"a": "scripts", "c": "scripts"})
        command = build.repeat_build_command("laptop", "1.2.3", "local", self.output, allow_partial=True)
        self.assertIn("-AllowPartial", command)

    def test_timeout_once_per_distinct_folder(self):
        with patch.object(sources, "configured_root", return_value=self.base), \
                patch.object(subprocess, "Popen") as run:
            run.return_value.wait.side_effect = [subprocess.TimeoutExpired("probe", 5), 0]
            self.assertEqual(sources.unavailable_roots(ROOT, ["a", "a", "b"]), {"a", "b"})
            run.assert_called_once()
            run.return_value.kill.assert_called_once()
            self.assertEqual(run.return_value.wait.call_args_list[0].kwargs["timeout"], 5)

    def test_partial_keeps_available_payloads(self):
        profile = json.loads((ROOT / "profiles/laptop.json").read_text())
        image = profile["configuration_settings"]["desktop.wallpaper"]["image"]
        (self.base / "wallpapers").mkdir()
        (self.base / "wallpapers" / image).write_bytes(b"fixture")
        self.assertEqual(self.laptop("--allow-partial"), 0)
        path, = self.output.glob("*/BUILD-MANIFEST.json")
        manifest = json.loads(path.read_text())
        self.assertNotIn("desktop.wallpaper", manifest["omitted_payloads"])
        self.assertEqual(manifest["external_sources"][0]["root"], "wallpapers")
        self.assertEqual((path.parent / "external/wallpapers" / image).read_bytes(), b"fixture")
