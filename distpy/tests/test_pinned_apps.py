"""Pinned apps (Dock / taskbar / Start menu): build rules and the macOS consumer.

The real consumer runs here with fake `defaults` and `killall`. Real Dock
behaviour is validated on Mack, as recorded in docs/specs/pinned-apps.md.
"""
import importlib.util
import io
import json
import plistlib
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import build  # noqa: E402
from build import (  # noqa: E402
    ROOT, build_execution_plan, build_selection_tables, resolve_machine_selections_with_sources,
)

PIN = "desktop.pinned-apps"


def plan_for(platform, settings, apps=("package.firefox", "package.vscode")):
    profile = {"id": "t", "identity": {"operating_system": platform},
               "configuration_includes": [PIN, *apps],
               "configuration_settings": {PIN: settings} if settings else {}}
    config_ids, configs, config_sources = (
        resolve_machine_selections_with_sources(profile))
    return build_execution_plan("t", platform, config_ids, configs, config_sources)


def pin_node(*args, **kwargs):
    return {node["id"]: node for node in plan_for(*args, **kwargs)["nodes"]}[PIN]


class BuildRuleTests(unittest.TestCase):
    def test_pinned_os_app_conflicts_with_exclusion(self):
        profile = {
            "identity": {"operating_system": "macos"},
            "configuration_includes": [PIN],
            "configuration_excludes": ["os.terminal"],
            "configuration_settings": {PIN: {"taskbar": ["os.terminal"]}},
        }
        with self.assertRaisesRegex(ValueError, "os.terminal.*explicitly excluded"):
            resolve_machine_selections_with_sources(profile)

    def test_macos_keeps_order_and_depends_on_package_apps_only(self):
        node = pin_node("macos", {"taskbar": ["package.vscode", "os.terminal", "package.xcode", "package.firefox"]},
                         apps=("package.firefox", "package.vscode", "package.xcode"))
        self.assertTrue(node["supported"])
        self.assertFalse(node["interactive"])
        self.assertEqual(node["args"], [
            "package.vscode=/Applications/Visual Studio Code.app",
            "os.terminal=/System/Applications/Utilities/Terminal.app",
            "package.xcode=/Applications/Xcode.app", "package.firefox=/Applications/Firefox.app"])
        self.assertEqual(node["depends_on"], ["package.vscode", "os.terminal", "package.firefox"])
        nodes = {item["id"]: item for item in plan_for("macos", {"taskbar": ["os.terminal"]}, apps=())["nodes"]}
        self.assertEqual(nodes["os.terminal"]["kind"], "os-app")

    def test_invalid_lists_fail_the_build(self):
        for platform, settings, message in (
            ("macos", None, "needs an app order"),
            ("macos", {"taskbar": []}, "non-empty list"),
            ("macos", {"taskbar": "package.firefox"}, "non-empty list"),
            ("macos", {"taskbar": ["package.firefox", "package.firefox"]}, "twice"),
            ("macos", {"taskbar": ["package.firefoxx"]}, "no launch target"),
            ("macos", {"taskbar": ["package.obsidian"]}, "does not select"),
            ("macos", {"taskbar": ["package.firefox"], "start_menu": ["package.firefox"]}, "macos does not have"),
            ("macos", {"position": "left"}, "may not override"),
            ("windows", None, "needs an app order"),
            ("windows", {"start_menu": ["package.obsidian"]}, "does not select"),
        ):
            with self.subTest(platform=platform, settings=settings):
                with self.assertRaisesRegex(ValueError, message):
                    plan_for(platform, settings)

    def test_windows_passes_both_surfaces_in_order(self):
        node = pin_node("windows", {"taskbar": ["package.firefox", "os.terminal"], "start_menu": ["package.vscode"]})
        self.assertTrue(node["supported"])
        self.assertEqual([arg.split("=")[0] for arg in node["args"]],
                          ["taskbar:package.firefox", "taskbar:os.terminal", "start_menu:package.vscode"])
        self.assertEqual(node["elevation"], "uac-per-operation")
        self.assertEqual(node["depends_on"], ["package.firefox", "os.terminal", "package.vscode"])

    def test_undetermined_target_fails_the_build(self):
        for platform in ("macos", "windows"):
            with self.assertRaisesRegex(ValueError, "no launch target"):
                build.pinned_app_lists(platform, PIN, {"taskbar": ["os.terminal"]},
                                       {"os.terminal": {platform: {"kind": "os-app"}}})

    def test_launch_target_formats(self):
        def load(platform, value):
            return build.validate_configuration_spec(platform, "os.x", {"kind": "os-app", "launch": value})
        for value in ("aumid@Microsoft.Windows.Explorer", "aumid@Vendor.App_abc123!App",
                      r"aumid@{6D809377-6AF0-444B-8957-A3773F02200E}\Epic Games\Launcher\EpicGamesLauncher.exe",
                       r"link@%LOCALAPPDATA%\Microsoft\Windows\Start Menu\Programs\X.lnk"):
            load("windows", value)
        for entry in ({"windows": "firefox"}, {"windows": "aumid@ leading-space"}, {"windows": "aumid@tab\there"}, {"windows": "link@X.lnk"},
                      {"macos": "/Applications/X.app"}, {"macos": "app@Applications/X.app"},
                       {"macos": "app@/Applications/X"}, {"linux": None}):
            with self.subTest(entry=entry), self.assertRaises(ValueError):
                load(*next(iter(entry.items())))
        load("macos", "app@/Applications/X.app")
        with self.assertRaisesRegex(ValueError, "paths differ"):
            build.validate_configuration_spec("macos", "package.x", {
                "kind": "package", "provider": "homebrew-cask", "package": "x",
                "launch": "app@/Applications/X.app",
                "verify": {"files": ["/Applications/Y.app"], "note": "Observed locally"},
            })

    def test_mack_profile_builds_and_the_review_shows_its_order(self):
        from rich.console import Console
        profile = json.loads((Path(__file__).resolve().parent / "fixtures/profiles/mack.json").read_text(encoding="utf-8"))
        order = profile["configuration_settings"].get(PIN, {}).get("taskbar")
        if PIN not in profile["configuration_includes"]:
            self.skipTest("Mack does not select pinned apps")
        config_ids, configs, config_sources = (
            resolve_machine_selections_with_sources(profile))
        plan = build_execution_plan("mack", "macos", config_ids, configs, config_sources)
        node = {item["id"]: item for item in plan["nodes"]}[PIN]
        self.assertEqual([argument.split("=")[0] for argument in node["args"]], order)
        table = build_selection_tables(config_ids, configs, config_sources, "macos")
        console = Console(record=True, width=400, file=io.StringIO())
        console.print(table)
        self.assertIn("taskbar: " + ", ".join(order), console.export_text())

    def test_macos_wiring(self):
        dispatch = (ROOT / "platforms/macos/consumers/dispatch.sh").read_text(encoding="utf-8")
        self.assertIn('/usr/bin/python3 -I "$ROOT/platforms/macos/consumers/pinned-apps.py"', dispatch)
        adapter = (ROOT / "platforms/macos/adapter.py").read_text(encoding="utf-8")
        self.assertIn('"pinned-apps"', adapter)


def tile(path):
    return {"GUID": 1, "tile-type": "file-tile",
            "tile-data": {"file-label": "x", "file-data": {"_CFURLString": path, "_CFURLStringType": 15}}}


class FakeDock:
    """`defaults` and `killall` over an in-memory Dock domain."""

    def __init__(self, *tiles):
        self.settings = {"persistent-apps": list(tiles), "persistent-others": [{"keep": True}], "tilesize": 48}
        self.calls = []
        self.fail = set()

    def run(self, argv):
        self.calls.append(argv)
        verb = argv[1]
        code, stdout = (1, b"") if verb in self.fail else (0, b"")
        if code == 0 and verb == "export":
            stdout = plistlib.dumps(self.settings)
        elif code == 0 and verb == "write":
            assert argv[2:5] == ["com.apple.dock", "persistent-apps", "-array"], argv
            self.settings["persistent-apps"] = [
                plistlib.loads(f'<plist version="1.0">{item}</plist>'.encode("utf-8")) for item in argv[5:]]
        return subprocess.CompletedProcess(argv, code, stdout, b"")

    def verbs(self):
        return [argv[1] for argv in self.calls]


class MacConsumerTests(unittest.TestCase):
    FIREFOX, CODE = "/Applications/Firefox.app", "/Applications/Visual Studio Code.app"
    ARGS = ("firefox=" + FIREFOX, "vscode=" + CODE)

    def setUp(self):
        spec = importlib.util.spec_from_file_location(
            "pinned_apps_consumer", ROOT / "platforms/macos/consumers/pinned-apps.py")
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)

    def consumer(self, dock, mode, *args, installed=True, uid=501, platform="darwin"):
        """Return (exit code, detail)."""
        module = self.module
        with patch.object(module, "run", dock.run), \
                patch.object(module.sys, "platform", platform), \
                patch.object(module.os, "geteuid", lambda: uid, create=True), \
                patch.object(module.os.path, "isdir", lambda path: installed), \
                patch.object(module.Path, "home", lambda: self.home), \
                redirect_stdout(io.StringIO()):
            try:
                return 0, module.main([mode, PIN, *(args or self.ARGS)])
            except module.Stop as stop:
                return stop.code, str(stop)

    def backups(self):
        return list(self.home.rglob("*.plist"))

    def test_converged_order_is_recognized_in_both_url_forms(self):
        dock = FakeDock(tile("file:///Applications/Firefox.app/"),
                        tile("file:///Applications/Visual%20Studio%20Code.app/"))
        self.assertEqual(self.consumer(dock, "verify"),
                         (0, f"Verified Dock apps for {PIN}: Firefox, Visual Studio Code."))
        self.assertEqual(self.consumer(FakeDock(tile(self.FIREFOX), tile(self.CODE)), "verify")[0], 0)
        self.assertEqual(self.consumer(dock, "apply")[0], 0)  # idempotent
        self.assertEqual(set(dock.verbs()), {"export"})
        self.assertEqual(self.backups(), [])

    def test_verify_is_read_only_and_names_what_would_be_unpinned(self):
        dock = FakeDock(tile("file:///System/Applications/Mail.app/"), {"tile-type": "spacer-tile", "tile-data": {}},
                        tile("file:///Applications/Firefox.app/"))
        code, detail = self.consumer(dock, "verify")
        self.assertEqual(code, 4)
        self.assertIn("want Firefox, Visual Studio Code; unpins Mail, spacer", detail)
        self.assertEqual(dock.verbs(), ["export"])
        self.assertEqual(self.backups(), [])

    def test_wrong_order_alone_is_missing(self):
        dock = FakeDock(tile(self.CODE), tile(self.FIREFOX))
        code, detail = self.consumer(dock, "verify")
        self.assertEqual(code, 4)
        self.assertNotIn("unpins", detail)

    def test_apply_sets_the_exact_list_backs_up_and_then_verifies(self):
        dock = FakeDock(tile("file:///System/Applications/Mail.app/"))
        before = json.loads(json.dumps(dock.settings))
        self.assertEqual(self.consumer(dock, "apply")[0], 0)
        self.assertEqual(dock.calls[1][:5],
                         ["/usr/bin/defaults", "write", "com.apple.dock", "persistent-apps", "-array"])
        self.assertEqual(dock.calls[-1], ["/usr/bin/killall", "Dock"])
        self.assertEqual(dock.settings["persistent-others"], before["persistent-others"])  # folders untouched
        self.assertEqual(dock.settings["tilesize"], 48)
        self.assertEqual(len(self.backups()), 1)
        self.assertEqual(plistlib.loads(self.backups()[0].read_bytes()), before)
        self.assertEqual(self.consumer(dock, "verify")[0], 0)

    def test_special_characters_round_trip(self):
        path = "/Applications/R&D <50% ü>.app"
        dock = FakeDock()
        self.assertEqual(self.consumer(dock, "apply", "x=" + path)[0], 0)
        self.assertEqual(self.consumer(dock, "verify", "x=" + path)[0], 0)

    def test_absent_app_is_never_pinned(self):
        dock = FakeDock()
        for mode in ("verify", "apply"):
            code, detail = self.consumer(dock, mode, installed=False)
            self.assertEqual(code, 4)
            self.assertIn("firefox (/Applications/Firefox.app)", detail)
        self.assertEqual(set(dock.verbs()), {"export"})

    def test_failed_backup_or_read_changes_nothing(self):
        dock = FakeDock()
        (self.home / "Library").write_text("not a folder", encoding="utf-8")
        code, detail = self.consumer(dock, "apply")
        self.assertEqual(code, 1)
        self.assertIn("nothing was changed", detail)
        self.assertEqual(dock.verbs(), ["export"])
        dock.fail = {"export"}
        self.assertEqual(self.consumer(dock, "apply")[0], 1)
        self.assertNotIn("write", dock.verbs())

    def test_write_failure_and_dock_not_running(self):
        dock = FakeDock()
        dock.fail = {"write"}
        self.assertEqual(self.consumer(dock, "apply")[0], 1)
        self.assertNotIn("Dock", dock.verbs())
        dock.fail = {"Dock"}  # killall finds no process
        code, detail = self.consumer(dock, "apply")
        self.assertEqual(code, 0)
        self.assertIn("next login", detail)

    def test_refuses_root_other_systems_and_bad_arguments(self):
        dock = FakeDock()
        self.assertEqual(self.consumer(dock, "apply", uid=0)[0], 2)
        self.assertEqual(self.consumer(dock, "verify", platform="linux")[0], 3)
        for argument in ("firefox", "firefox=Firefox.app", "=/Applications/X.app", "x=/Applications/X"):
            with self.subTest(argument=argument):
                self.assertEqual(self.consumer(dock, "apply", argument)[0], 2)
        self.assertEqual(self.consumer(dock, "remove")[0], 2)
        self.assertEqual(dock.calls, [])


if __name__ == "__main__":
    unittest.main()
