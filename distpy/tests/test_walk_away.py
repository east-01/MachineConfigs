"""Nothing can hold an unattended run: marked installers and time limits.

Only harmless children are started (Python sleeping); nothing is installed or elevated.
"""
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "distpy"), str(ROOT / "platforms" / "shared"), str(Path(__file__).resolve().parent)]
import build  # noqa: E402
from runner import process  # noqa: E402
from runner.model import CONVERGED, FAILED, Result  # noqa: E402
from windows_guard import GUARD  # noqa: E402

windows_only = unittest.skipUnless(os.name == "nt" and shutil.which("powershell.exe"), "Windows PowerShell only")
# From winget's manifests and the scope installed on Ethan-Desktop, 2026-12-16.
MACHINE_WIDE = """audacity aws-cli blender chocolatey cmake creality-print docker-desktop dotnet-sdk-8
elgato-4k-capture-utility elgato-stream-deck epic-games-launcher firefox freecad git java-17 logitech-ghub
minecraft-launcher node-24 steam strawberry-perl streamlabs ubisoft-connect unity-hub vcredist-x64
visual-studio-build-tools wireguard wireshark""".split()
# Elevated, these fail or land in the wrong place.
PER_USER = "discord helm obsidian opencode prism-launcher python-3.13 uv vscode".split()


def plan_for(name):
    profile = json.loads((ROOT / "profiles" / f"{name}.json").read_text(encoding="utf-8"))
    ids, configs, selected = build.resolve_machine_selections_with_sources(profile)
    plan = build.build_execution_plan(name, "windows", ids, configs, selected, profile["identity"]["hostname"])
    return {node["id"]: node for node in plan["nodes"]}


class CatalogTests(unittest.TestCase):
    def test_machine_wide_installers_use_the_helper_and_per_user_ones_do_not(self):
        configs, _ = build.load_configuration_catalogs()
        for name in MACHINE_WIDE:
            with self.subTest(package=name):
                self.assertIs(configs[f"package.{name}"]["windows"].get("elevated_install"), True)
        for name in PER_USER:
            with self.subTest(package=name):
                self.assertNotIn("elevated_install", configs[f"package.{name}"]["windows"])

    def test_a_dependency_that_needs_admin_is_installed_first(self):
        for name in ("winvm", "desktop"):
            nodes = plan_for(name)
            self.assertIn("package.vcredist-x64", nodes["package.uv"]["depends_on"])
            self.assertTrue(nodes["package.vcredist-x64"]["elevated_install"])

    def test_every_windows_install_has_a_limit(self):
        for name in ("winvm", "desktop"):
            nodes = plan_for(name)
            for node in nodes.values():
                if node["kind"] == "package" and node.get("provider") != "manual":
                    self.assertGreaterEqual(node["install_timeout_minutes"], 1, node["id"])
            self.assertEqual(nodes["package.visual-studio-build-tools"]["install_timeout_minutes"], 180)
            self.assertEqual(nodes["package.docker-desktop"]["install_timeout_minutes"], 90)

    def test_limits_are_validated(self):
        base = {"kind": "package", "provider": "winget", "package": "Vendor.App"}
        for value in (0, 1441, "45", True):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "install_timeout_minutes"):
                build.validate_configuration_spec("windows", "package.x", {**base, "install_timeout_minutes": value})
        build.validate_configuration_spec("windows", "package.x", {**base, "install_timeout_minutes": 90})

    def test_share_check_and_hub_point_at_golth(self):
        aliases = (ROOT / "config/ssh/extended.conf").read_text(encoding="utf-8")
        golth = re.search(r"Host golth\b.*\n\s+HostName (\S+)", aliases).group(1)
        for name in ("winvm", "desktop"):
            nodes = plan_for(name)
            self.assertEqual(nodes["smb.storage"]["args"][0], golth)
            self.assertEqual(nodes["wireguard.smb-path"]["args"][1], golth)
            self.assertEqual(nodes["unison.unattended"]["args"], ["golth"])


SLEEP = "import time; time.sleep(60)"
SPAWN_AND_WAIT = ("import subprocess, sys, time; "
                  f"child = subprocess.Popen([sys.executable, '-c', {SLEEP!r}]); "
                  "print(child.pid, file=sys.stderr, flush=True); time.sleep(60)")
SPAWN_AND_EXIT = f"import subprocess, sys; subprocess.Popen([sys.executable, '-c', {SLEEP!r}])"


def running(pid):
    listed = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True).stdout
    return str(pid) in listed


@windows_only
class ProcessTests(unittest.TestCase):
    def test_a_stuck_install_is_stopped_with_what_it_started(self):
        started = time.monotonic()
        with redirect_stderr(io.StringIO()), process.time_limit(3):
            code, tail = process.interactive_tee_stderr([sys.executable, "-c", SPAWN_AND_WAIT])
        self.assertEqual(code, process.EXIT_TIMED_OUT)
        self.assertLess(time.monotonic() - started, 20)
        self.assertIn("time limit", tail)
        self.assertFalse(running(int(tail.split()[0])), "the installer's own child is stopped too")

    def test_an_app_left_running_does_not_hold_the_run(self):
        # It inherits the installer's output pipes, as a self-starting app does.
        parent = []
        real = subprocess.Popen

        def remember(*args, **kwargs):
            parent.append(real(*args, **kwargs))
            return parent[-1]
        started = time.monotonic()
        code = "import subprocess, sys; subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(15)'])"
        with redirect_stderr(io.StringIO()), patch.object(process.subprocess, "Popen", side_effect=remember):
            self.assertEqual(process.interactive_tee_stderr([sys.executable, "-c", code])[0], 0)
        self.assertLess(time.monotonic() - started, 12)
        time.sleep(11)  # let that child end by itself

    def test_the_limit_ends_with_its_block(self):
        with process.time_limit(0.1):
            pass
        with redirect_stderr(io.StringIO()):
            self.assertEqual(process.interactive_tee_stderr([sys.executable, "-c", "import time; time.sleep(1.5)"])[0], 0)

    def test_a_stuck_probe_is_stopped_even_if_its_child_holds_the_pipe(self):
        started = time.monotonic()
        self.assertEqual(process.capture([sys.executable, "-c", SPAWN_AND_WAIT], timeout=3)[0], process.EXIT_TIMED_OUT)
        self.assertLess(time.monotonic() - started, 20)


@windows_only
class ElevatedProgramTests(unittest.TestCase):
    """The helper's runner, used here unelevated on Python."""

    def powershell(self, body):
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / "harness.ps1"
            consumers = ROOT / "platforms" / "windows" / "consumers"
            script.write_text(f"{GUARD}. '{consumers / 'lib.ps1'}'\n. '{consumers / 'elevated-lib.ps1'}'\n{body}",
                              encoding="utf-8")
            result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                                     "-File", str(script)], capture_output=True, text=True, timeout=90)
            return result.stdout + result.stderr

    def test_it_stops_a_stuck_program_and_returns_normal_exit_codes(self):
        started = time.monotonic()
        output = self.powershell(
            f"$code = Invoke-TimedProgram '{sys.executable}' '-c \"import time; time.sleep(60)\"' 2\n"
            'Write-Output "STUCK[$code]"\n'
            f"$code = Invoke-TimedProgram '{sys.executable}' '-c \"raise SystemExit(7)\"' 20\n"
            'Write-Output "EXIT[$code]"')
        self.assertIn("STUCK[]", output)
        self.assertIn("EXIT[7]", output)
        self.assertLess(time.monotonic() - started, 30)

    def test_the_limit_comes_from_the_plan(self):
        output = self.powershell(
            "$node = [pscustomobject]@{ id = 'package.x'; kind = 'package'; provider = 'winget'; package = 'V.X'; "
            "elevated_install = $true; install_timeout_minutes = 90; args = @() }\n"
            "$plan = [pscustomobject]@{ nodes = @($node) }\n"
            "$r = Resolve-ElevatedRequest -Plan $plan -NodeId package.x -Operation winget-install -Values @{} "
            "-Mode apply -AttendedOpen $false -UserSid S-1-5-21-1\n"
            'Write-Output "SECONDS[$($r.Seconds)]"')
        self.assertIn("SECONDS[5400]", output)


@windows_only
class AdapterTests(unittest.TestCase):
    def setUp(self):
        path = ROOT / "platforms" / "windows" / "adapter.py"
        spec = importlib.util.spec_from_file_location("walk_away_adapter", path)
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.adapter = self.module.WindowsAdapter(ROOT)
        refresh = patch.object(self.adapter, "refresh_path")
        refresh.start()
        self.addCleanup(refresh.stop)

    def test_a_stopped_install_says_so(self):
        node = {"id": "package.x", "kind": "package", "provider": "winget", "package": "V.X", "install_timeout_minutes": 1}
        clock = iter([0.0, 61.0] + [61.0] * 10)
        with (patch("runner.providers.apply_application", return_value=Result(FAILED, "winget install failed")),
              patch.object(self.module.threading, "Thread"),
              patch.object(process, "time_limit"),
              patch.object(self.module.time, "monotonic", side_effect=lambda: next(clock))):
            result = self.adapter.apply_package(node)
        self.assertEqual(result.status, FAILED)
        self.assertIn("1-minute limit", result.detail)

    def test_the_runner_waits_longer_than_the_helper(self):
        node = {"id": "package.x", "kind": "package", "provider": "winget", "package": "V.X",
                "elevated_install": True, "install_timeout_minutes": 10}
        with (patch.object(self.adapter, "_elevated_package", return_value=Result(FAILED, "stopped by helper")),
              patch.object(process, "time_limit") as limit):
            self.adapter.apply_package(node)
        limit.assert_called_once_with(10 * 60 + self.module.HELPER_MARGIN_SECONDS)


if __name__ == "__main__":
    unittest.main()
