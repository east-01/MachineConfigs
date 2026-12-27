"""Windows target: plan, providers, adapter and SCP delivery.

The consumer scripts themselves are covered by test_windows_consumers.py.
"""
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "platforms" / "shared"))

import build  # noqa: E402
from build import ROOT  # noqa: E402
from runner import engine, process, state  # noqa: E402
from runner.model import BLOCKED, CONVERGED, DRIFT, FAILED, MANUAL, MISSING, SKIPPED, Result  # noqa: E402
from runner.onepassword import WINDOWS_SESSION_LINE  # noqa: E402
from runner.providers import (  # noqa: E402
    ChocolateyProvider, WingetProvider, apply_application, probe_application, program_files,
    run_verification, verification_argv,
)

windows_only = unittest.skipUnless(os.name == "nt" and shutil.which("powershell.exe"), "Windows PowerShell only")


def winvm_plan():
    return profile_plan("winvm")


# Archived machine profiles kept as test fixtures (see fixtures/README.md).
FIXTURE_PROFILES = Path(__file__).resolve().parent / "fixtures" / "profiles"


def profile_plan(name, *, fixture=False, **changes):
    path = ROOT / "profiles" / f"{name}.json"
    if fixture or not path.is_file():
        path = FIXTURE_PROFILES / f"{name}.json"
    profile = json.loads(path.read_text(encoding="utf-8"))
    profile.update(changes)
    config_ids, configs, config_sources = (
        build.resolve_machine_selections_with_sources(profile))
    return build.build_execution_plan(
        name, "windows", config_ids, configs, config_sources)


class PlanTests(unittest.TestCase):
    def test_laptop_pins_use_observed_desktop_and_packaged_start_ids(self):
        pins = next(n["args"] for n in profile_plan("laptop")["nodes"] if n["id"] == "desktop.pinned-apps")
        self.assertIn(r"taskbar:package.steam=aumid@{7C5A40EF-A0FB-4BFC-874A-C0F2E0B9FA8E}\Steam\Steam.exe", pins)
        self.assertIn("start_menu:package.unity-hub=aumid@UnityTechnologies.UnityHub_2vrhnee42bhxm!UnityHub", pins)
        self.assertIn(r"start_menu:package.creality-print=aumid@{6D809377-6AF0-444B-8957-A3773F02200E}"
                      r"\Creality\Creality Print 7.3\CrealityPrint.exe", pins)

    def test_terminal_baseline(self):
        for name in ("laptop", "desktop", "mini", "winvm"):
            with self.subTest(name=name):
                terminal, = (n for n in profile_plan(name)["nodes"] if n["id"] == "package.windows-terminal")
                self.assertIn("windows-base", terminal["selected_via"])
                self.assertEqual(terminal["minimum_version"], "1.22.11141.0")
                self.assertEqual(terminal["elevation"], "none")

    def test_windows_minimum_requires_unelevated_winget_and_four_numbers(self):
        spec = dict(kind="package", provider="winget", package="Example", minimum_version="1.2.3.4")
        for changes in (dict(minimum_version="1.2"), dict(minimum_version="1.2.3.x"),
                        dict(provider="winget-msstore"), dict(elevated_install=True)):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, "minimum_version"):
                build.validate_configuration_spec("windows", "package.example", {**spec, **changes})

    def test_mini_installs_its_tested_features_and_only_what_they_need(self):
        nodes = profile_plan("mini", fixture=True)["nodes"]
        self.assertEqual({n["id"] for n in nodes}, {
            "package.onepassword", "package.onepassword-cli", "onepassword.session",
            "windows.powershell-execution-policy", "windows.clear-apps", "shell.powershell-loader",
            "powershell.terminal-tab-identity-table", "powershell.terminal-tab-identity",
            "ssh.remote-login", "power.remote-shutdown"})
        snippets = next(n for n in nodes if n["kind"] == "powershell-profile-loader")
        self.assertEqual([m["id"] for m in snippets["members"]], [
            "powershell.terminal-tab-identity-table", "powershell.terminal-tab-identity"])
        node = next(n for n in nodes if n["id"] == "power.remote-shutdown")
        self.assertTrue(node["supported"] and node["interactive"] and node["refresh_on_apply"])
        # Talos's LAN address (seen by Ethan-Mini as the source) and its VPN address.
        self.assertEqual(node["args"], ["device-shutdown", "10.13.0.0/24,192.168.8.10,10.8.0.10", "MachineConfigs",
                                        "remote_shutdown", "public_key"])

    def test_desktop_installs_only_the_terminal_tab_identity_snippets(self):
        nodes = profile_plan("desktop-tabs")["nodes"]
        self.assertEqual({n["id"] for n in nodes}, {
            "windows.powershell-execution-policy", "windows.clear-apps", "shell.powershell-loader",
            "powershell.terminal-tab-identity-table", "powershell.terminal-tab-identity"})
        loader = next(n for n in nodes if n["kind"] == "powershell-profile-loader")
        self.assertEqual([m["id"] for m in loader["members"]], [
            "powershell.terminal-tab-identity-table", "powershell.terminal-tab-identity"])

    def test_remote_shutdown_settings_are_validated(self):
        def args(**settings):
            plan = profile_plan("mini", fixture=True, configuration_settings={"power.remote-shutdown": settings})
            return next(n["args"] for n in plan["nodes"] if n["id"] == "power.remote-shutdown")
        self.assertEqual(args(allowed_from=["10.13.0.10", "10.13.0.12", "fd00::/8"])[1], "10.13.0.10,10.13.0.12,fd00::/8")
        for settings in ({"allowed_from": []}, {"allowed_from": ["10.13.0.1/24"]}, {"allowed_from": ["10"]},
                         {"allowed_from": "10.13.0.0/24"}, {"account": "attacker"}):
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                args(**settings)
        spec = {"kind": "remote-shutdown", "allowed_from": ["10.13.0.0/24"],
                "source": {"type": "onepassword-field", "vault": "v", "item": "i", "field": "f"}}
        for account in ("Device-Shutdown", "administrator!", "a" * 21, None):
            with self.subTest(account=account), self.assertRaises(ValueError):
                build.consumer_args("windows", "c", {**spec, "account": account}, {})

    def test_every_winvm_item_is_supported_and_covers_mack(self):
        nodes = winvm_plan()["nodes"]
        self.assertEqual([n["id"] for n in nodes if n.get("supported") is False], [])
        mack = json.loads((FIXTURE_PROFILES / "mack.json").read_text(encoding="utf-8"))
        mack_configs, *_ = build.resolve_machine_selections_with_sources(mack)
        # Bash and Zsh snippets are the only Mack items without a Windows form.
        missing = set(mack_configs) - {n["name"] for n in nodes} - {
            "bash.example", "zsh.example", "shell.bash-loader", "shell.zsh-loader",
            "filevault.unattended-boot", "package.wireguard-tools", "package.xcode",
            # Not pinned on winvm since 2026-12-16, so winvm excludes it.
            "os.system-settings"}
        self.assertEqual(missing, set())

    def test_every_winvm_app_has_a_check_the_runner_accepts(self):
        # A cataloged command outside the allowlist silently means "verify manually".
        unchecked = [node["name"] for node in winvm_plan()["nodes"] if node["kind"] == "package"
                     and not program_files(node.get("verify")) and not verification_argv(node.get("verify"))[0]
                     and not node.get("verify", {}).get("appx_family")]
        # Checked by hand, each for a reason: Unity Hub (winget reported it installed with no
        # files on winvm, 2026-12-16); Store/MSIX apps, whose files users can't list
        # (Spotify, ChatGPT Classic, Claude, Minecraft Launcher); a manual download (Wizard101).
        # The catalog also leaves these runtime locations for manual review.
        self.assertEqual(set(unchecked), {
            "package.opencode", "package.paintdotnet", "package.audacity",
            "package.unity-hub", "package.spotify", "package.chatgpt-classic",
            "package.minecraft-launcher", "package.wizard101"})

    def test_native_distribution_and_store_family_validation(self):
        for spec in (dict(kind="wsl-distribution", distribution="Ubuntu"),
                     dict(kind="wsl-distribution", distribution="--help", requires=["windows.wsl"]),
                     dict(kind="wsl-distribution", distribution=123, requires=["windows.wsl"]),
                     dict(kind="wsl-distribution", distribution="Ubuntu", make_default="false", requires=["windows.wsl"]),
                     dict(kind="package", provider="manual", url="https://example.org/",
                          verify={"appx_family": "Bad_*", "note": "fixture"})):
            with self.subTest(spec=spec), self.assertRaises(ValueError):
                build.validate_configuration_spec("windows", "example", spec)

    def test_only_one_default_wsl_distribution(self):
        definitions = {"windows.wsl": {"windows": {"kind": "wsl"}}}
        for name in ("First", "Second"):
            definitions[name] = {"windows": dict(kind="wsl-distribution", distribution=name,
                                                  requires=["windows.wsl"], make_default=True)}
        with self.assertRaisesRegex(ValueError, "Only one WSL"):
            build.build_execution_plan("test", "windows", list(definitions), definitions)

    def test_apps_bring_the_configurations_they_need(self):
        profile = {"identity": {"operating_system": "windows"}, "configuration_includes": ["package.docker-desktop"]}
        configs, definitions, sources = build.resolve_machine_selections_with_sources(profile)
        self.assertEqual(set(configs), {"package.docker-desktop", "windows.wsl"})
        plan = build.build_execution_plan("t", "windows", configs, definitions, sources)
        self.assertEqual([node["id"] for node in plan["nodes"]], ["windows.wsl", "package.docker-desktop"])
        self.assertEqual(plan["nodes"][1]["depends_on"], ["windows.wsl"])
        with self.assertRaisesRegex(ValueError, "explicitly excluded"):
            build.resolve_machine_selections_with_sources({**profile, "configuration_excludes": ["windows.wsl"]})
        macos, *_ = build.resolve_machine_selections_with_sources(
            {"identity": {"operating_system": "macos"}, "configuration_includes": ["package.docker-desktop"]})
        self.assertEqual(macos, ["package.docker-desktop"])

    def test_a_configuration_pulled_in_by_an_app_brings_its_own_apps(self):
        configs = {
            "package.a": {"windows": {"kind": "package", "provider": "winget", "package": "A", "requires": ["test.c"]}},
            "package.b": {"windows": {"kind": "package", "provider": "winget", "package": "B"}},
            "test.c": {"windows": {"kind": "wsl", "requires": ["package.b"]}},
        }
        with patch.object(build, "load_configuration_catalogs", return_value=(configs, {})):
            config_ids, *_ = build.resolve_machine_selections_with_sources(
                {"identity": {"operating_system": "windows"}, "configuration_includes": ["package.a"]})
        self.assertEqual(set(config_ids), {"package.a", "package.b", "test.c"})

    def test_clear_apps_has_no_prerequisites(self):
        # Exercise catalog defaults independently of the live desktop removal list.
        profile = {"identity": {"operating_system": "windows"},
                   "configuration_includes": ["windows.clear-apps", "package.git"]}
        ids, defs = build.resolve_machine_selections(profile)
        plan = build.build_execution_plan("test", "windows", ids, defs)
        node = next(n for n in plan["nodes"] if n.get("kind") == "clear-apps")
        self.assertEqual(node["depends_on"], [])
        self.assertEqual((node["interactive"], node["elevation"]), (True, "uac-per-operation"))
        settings = json.loads(node["args"][0])
        self.assertEqual((settings["remove"], settings["remove_dropped_packages"]), ([], False))
        self.assertIn("winget:Git.Git", settings["keep"])

    def test_chocolatey_packages_bring_their_manager(self):
        profile = {"identity": {"operating_system": "windows"}, "configuration_includes": ["package.rustdesk"]}
        apps, *_ = build.resolve_machine_selections_with_sources(profile)
        self.assertEqual(set(apps), {"package.chocolatey", "package.rustdesk"})
        rustdesk = next(n for n in winvm_plan()["nodes"] if n["id"] == "package.rustdesk")
        self.assertEqual(rustdesk["depends_on"], ["package.chocolatey"])
        self.assertTrue(rustdesk["interactive"])
        self.assertEqual(rustdesk["elevation"], "uac-per-operation")
        with self.assertRaisesRegex(ValueError, "explicitly excluded"):
            build.resolve_machine_selections_with_sources({**profile, "configuration_excludes": ["package.chocolatey"]})
        macos, *_ = build.resolve_machine_selections_with_sources(
            {"identity": {"operating_system": "macos"}, "configuration_includes": ["package.rustdesk"]})
        self.assertEqual(macos, ["package.rustdesk"])

    def test_authorized_keys_never_turn_on_the_ssh_server(self):
        profile = {"identity": {"operating_system": "windows"}, "configuration_includes": ["ssh.authorized_keys"]}
        configs, *_ = build.resolve_machine_selections_with_sources(profile)
        self.assertIn("ssh.authorized_keys", configs)
        self.assertNotIn("ssh.remote-login", configs)
        self.assertIn("onepassword.session", configs)


LIST_OUTPUT = ("Name   Id      Version  Available\n-------------------------------\n"
               "Git    Git.Git 2.50.0   2.56.0\n")


class ProviderTests(unittest.TestCase):
    def winget(self, capture=None, code=0):
        self.calls = []

        def interactive(argv, env=None):
            self.calls.append(argv)
            return code
        return WingetProvider(capture or (lambda *a, **k: (0, LIST_OUTPUT, "")), interactive, lambda name: name)

    def test_winget_version_parsing(self):
        for output, expected in (
            (LIST_OUTPUT, "Git.Git 2.50.0"),
            ("Git Git.Git > 2.50.0\n", "Git.Git 2.50.0"),
            ("unreadable\n", "Git.Git (version not reported)"),
        ):
            with self.subTest(output=output):
                provider = self.winget(lambda *a, **k: (0, output, ""))
                self.assertEqual(provider.installed_version("winget", "Git.Git"), expected)
        provider = self.winget(lambda *a, **k: (0x8A150014, LIST_OUTPUT, ""))
        self.assertIsNone(provider.installed_version("winget", "Git.Git"))

    def test_winget_source_error_is_not_an_uninstall(self):
        node = dict(provider="winget-msstore", package="Test.Store")
        for code, status in [(0x8A150014, MISSING), (1, FAILED), (0x8A150046, FAILED)]:
            provider = self.winget(lambda *a, **k: (code, "", ""))
            self.assertEqual(probe_application(node, [provider], "windows").status, status)

    def test_terminal_minimum(self):
        node = next(n for n in profile_plan("laptop")["nodes"] if n["id"] == "package.windows-terminal")
        package = node["package"]
        for code, version, status, action in (
            (0x8A150014, "", MISSING, "install"),
            (0, "1.9.9999.0", MISSING, "upgrade"),
            (0, "1.22.11140.9", MISSING, "upgrade"),
            (0, "1.22.11141.0", CONVERGED, None),
            (0, "1.25.3521.0", CONVERGED, None),
            (0, "Unknown", FAILED, None),
            (0, "> 1.18.10301.0", FAILED, None),
            (1, "", FAILED, None),
        ):
            with self.subTest(version=version, code=code), redirect_stderr(io.StringIO()):
                output = f"Windows Terminal {package} {version} 1.25.3521.0"
                provider = self.winget(lambda *a, **kw: (code, output, ""))
                self.assertEqual(probe_application(node, [provider], "windows").status, status)
                self.assertEqual(self.calls, [])
                result = apply_application(node, [provider])
                if action:
                    argv, = self.calls
                    self.assertEqual(argv[:7], ["winget", action, "--id", package, "--exact", "--source", "winget"])
                    self.assertEqual("--no-upgrade" in argv, action == "install")
                    self.assertEqual(result.detail, "installed" if action == "install" else "upgraded")
                else:
                    self.assertEqual(result.status, status)
                    self.assertEqual(self.calls, [])

    def test_winget_installs_without_upgrading(self):
        provider = self.winget()
        with redirect_stderr(io.StringIO()):
            self.assertEqual(provider.install("winget-msstore", "9NX").status, CONVERGED)
        argv = self.calls[0]
        self.assertIn("--no-upgrade", argv)
        self.assertIn("--accept-package-agreements", argv)
        self.assertEqual(argv[argv.index("--source") + 1], "msstore")

    def test_winget_exit_codes_signed_or_unsigned(self):
        for code, status, text in (
            (-1978335135, CONVERGED, "already installed"), (0x8A150109, CONVERGED, "restart Windows"),
            (-1978334964, FAILED, "cancelled"), (0x8A150056, FAILED, "refuses to run elevated"),
            (1603, FAILED, "0x00000643"),
        ):
            with self.subTest(code=code), redirect_stderr(io.StringIO()):
                result = self.winget(code=code).install("winget", "Git.Git")
                self.assertEqual(result.status, status)
                self.assertIn(text, result.detail)

    def test_winget_uninstall_by_exact_id(self):
        for code, status, detail in ((0, CONVERGED, "removed"), (0x8A150014, CONVERGED, "not installed"),
                                     (0x8A150109, CONVERGED, "restart"), (5, FAILED, "uninstall failed")):
            with self.subTest(code=code), redirect_stderr(io.StringIO()):
                result = self.winget(code=code).uninstall("winget", "Microsoft.Outlook")
                self.assertEqual(result.status, status)
                self.assertIn(detail, result.detail)
                argv = self.calls[-1]
                self.assertEqual(argv[1:5], ["uninstall", "--id", "Microsoft.Outlook", "--exact"])
                self.assertNotIn("--source", argv)

    def test_chocolatey_uninstall_is_elevated_and_keeps_dependencies(self):
        seen = []
        provider = ChocolateyProvider(lambda package: Result(CONVERGED, "installed"), lambda *a, **k: (0, "", ""),
                                      lambda name: name, lambda package: seen.append(package) or Result(CONVERGED, "removed"))
        with redirect_stderr(io.StringIO()):
            self.assertEqual(provider.uninstall("chocolatey", "anycubic-slicer-next").status, CONVERGED)
        self.assertEqual(seen, ["anycubic-slicer-next"])
        script = (ROOT / "platforms/windows/consumers/elevated/choco-uninstall.ps1").read_text(encoding="utf-8")
        command = next(line for line in script.splitlines() if "Invoke-TimedProgram $choco" in line and "uninstall" in line)
        self.assertNotIn("--remove-dependencies", command)
        self.assertNotIn(" -x", command)

    def test_winget_inventory_comes_from_export(self):
        def capture(argv, **kwargs):
            Path(argv[argv.index("--output") + 1]).write_text(json.dumps(
                {"Sources": [{"Packages": [{"PackageIdentifier": "Git.Git"}, {"PackageIdentifier": "A.B"}]}]}))
            return 1, "", ""
        self.assertEqual(self.winget(capture).unmanaged({"winget": {"git.git"}}), ["winget A.B"])
        self.assertIsNone(self.winget(lambda *a, **k: (1, "", "")).unmanaged({}))

    def test_chocolatey_never_searches_online(self):
        for version, local in (("2.8.0", False), ("1.4.0", True)):
            calls = []

            def capture(argv, **kwargs):
                calls.append(argv)
                return (0, version, "") if "--version" in argv else (0, "rustdesk|1.4.0\n", "")
            provider = ChocolateyProvider(lambda package: Result(CONVERGED, package), capture, lambda name: name)
            self.assertEqual(provider.installed_version("chocolatey", "RustDesk"), "rustdesk 1.4.0")
            self.assertEqual("--local-only" in calls[-1], local)
            self.assertIsNone(provider.installed_version("chocolatey", "rust"))

    def test_windows_verification_commands_stay_allowlisted(self):
        for command, allowed in (
            ("winget list --id AgileBits.1Password --exact --source winget", True),
            ("py -3.13 --version", True),
            ("winget install --id A.B --exact --source winget", False),
            ("winget list --id 'A&B' --exact --source winget", False),
            ("winget upgrade --all", False), ("py -c print --version", False), ("py -3.13 evil.py", False),
        ):
            with self.subTest(command=command):
                argv, _ = verification_argv({"command": command})
                self.assertEqual(argv is not None, allowed)

    @windows_only
    def test_batch_file_commands_are_found(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "mcfgtool.cmd").write_text("@echo 1.2.3\n")
            with patch.dict(os.environ, {"PATH": folder + os.pathsep + os.environ["PATH"]}):
                self.assertEqual(run_verification({"command": "mcfgtool --version"}),
                                 (True, "1.2.3"))


class AdapterTests(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location(
            "machineconfigs_windows_adapter", ROOT / "platforms" / "windows" / "adapter.py")
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.adapter = self.module.WindowsAdapter(ROOT)

    def test_installed_package_with_manual_check_needs_no_approval(self):
        node = dict(kind="package", elevation="uac-per-operation")
        with patch.object(self.adapter, "probe", return_value=Result(MANUAL, present=True)) as probe:
            self.assertFalse(self.adapter._needs_approval([node]))
            probe.return_value = Result(MISSING)
            self.assertTrue(self.adapter._needs_approval([node]))

    def test_store_registration_only_and_cannot_be_checked_off_by_hand(self):
        node = next(n for n in profile_plan("laptop")["nodes"] if n["id"] == "package.roblox")
        self.assertFalse(state.manual_package(node))
        for response, expected in [((0, "", ""), MANUAL), ((0, "Ready\r\n", ""), CONVERGED),
                                   ((0, "Incomplete", ""), FAILED), ((1, "", "error"), FAILED)]:
            with patch.object(process, "capture", return_value=response) as probe, \
                    patch.object(self.adapter, "apply_package") as install:
                item, = engine.apply([node], self.adapter)
                self.assertEqual(item.status, expected, item.detail)
                if expected == MANUAL:
                    self.assertIn(node["url"], item.detail)
                self.assertIn("Get-AppxPackage", probe.call_args.args[0][-1])
                self.assertEqual(probe.call_args.kwargs["env"]["MCFG_APPX_FAMILY"], node["verify"]["appx_family"])
                install.assert_not_called()

    def test_wsl_distribution_installs_once_then_waits_for_user_creation(self):
        node = next(n for n in profile_plan("laptop")["nodes"] if n["id"] == "package.wsl-ubuntu")
        self.assertEqual((node["args"], node["depends_on"], node["stage"]), (["Ubuntu"], ["windows.wsl"], 3))
        self.assertTrue(node["make_default"])
        self.assertFalse(state.manual_package(node))
        pending = dict(Version=2, RunOOBE=1, DefaultUid=0, IsDefault=True)
        ready = dict(Version=2, RunOOBE=0, DefaultUid=1000, IsDefault=True)
        registrations = [None, None, dict(pending, IsDefault=False), pending, pending, ready]
        with patch.dict(os.environ, ProgramFiles="ProgramFiles"), patch.object(Path, "is_file", return_value=True), \
                patch.object(self.adapter, "_wsl_registration", side_effect=registrations), \
                patch.object(process, "capture", return_value=(0, "docker-desktop\r\nUbuntu\r\n", "")), \
                patch.object(process, "interactive", return_value=0) as install:
            for status in (MANUAL, MANUAL, CONVERGED):
                item, = engine.apply([node], self.adapter, interactive=False)
                self.assertEqual(item.status, status, item.detail)
                if status == MANUAL:
                    self.assertIn("wsl -d Ubuntu", item.detail)
            self.assertEqual([call.args[0][1:] for call in install.call_args_list], [
                ["--install", "Ubuntu", "--version", "2", "--no-launch"], ["--set-default", "Ubuntu"]])

    def test_wsl_existing_distribution_default_is_checked_and_repaired_without_reinstall(self):
        node = next(n for n in profile_plan("laptop")["nodes"] if n["id"] == "package.wsl-ubuntu")
        registration = dict(Version=2, DefaultUid=1000, IsDefault=False)
        with patch.dict(os.environ, ProgramFiles="ProgramFiles"), patch.object(Path, "is_file", return_value=True), \
                patch.object(self.adapter, "_wsl_registration", return_value=registration), \
                patch.object(process, "capture", return_value=(0, "Ubuntu\ndocker-desktop", "")), \
                patch.object(process, "interactive") as change:
            def set_default(argv, **kwargs):
                self.assertEqual(argv[1:], ["--set-default", "Ubuntu"])
                registration["IsDefault"] = True
                return 0
            change.side_effect = set_default
            self.assertEqual(engine.audit([node], self.adapter)[0].status, MISSING)
            self.assertEqual(engine.apply([dict(node, make_default=False)], self.adapter)[0].status, CONVERGED)
            change.assert_not_called()
            for _ in range(2):
                self.assertEqual(engine.apply([node], self.adapter)[0].status, CONVERGED)
            change.assert_called_once()

    def test_wsl_default_change_requires_verified_success(self):
        node = next(n for n in winvm_plan()["nodes"] if n["id"] == "package.wsl-ubuntu")
        with patch.dict(os.environ, ProgramFiles="ProgramFiles"), patch.object(Path, "is_file", return_value=True), \
                patch.object(self.adapter, "_wsl_registration", return_value=dict(Version=2, IsDefault=False)), \
                patch.object(process, "capture", return_value=(0, "Ubuntu", "")), \
                patch.object(process, "interactive", side_effect=[1, 0]):
            for _ in range(2):
                report, = engine.apply([node], self.adapter)
                self.assertEqual(report.status, FAILED)
                self.assertIn("default", report.detail)

    def test_wsl_distribution_never_replaces_or_launches_a_conflicting_registration(self):
        node = next(n for n in winvm_plan()["nodes"] if n["id"] == "package.wsl-ubuntu")
        with patch.dict(os.environ, ProgramFiles="ProgramFiles"), patch.object(Path, "is_file", return_value=True), \
                patch.object(self.adapter, "_wsl_registration", return_value={"Version": 1}), \
                patch.object(process, "capture") as probe, patch.object(process, "interactive") as install:
            for listing, status in [("Ubuntu-24.04\ndocker-desktop", FAILED), ("Ubuntu", DRIFT)]:
                probe.return_value = (0, listing, "")
                self.assertEqual(engine.apply([node], self.adapter)[0].status, status)
                self.assertEqual(probe.call_args.args[0][1:], ["--list", "--quiet"])
            install.assert_not_called()

    def test_wsl_distribution_blocked_until_ready_and_rechecked_after_install(self):
        nodes = [n for n in winvm_plan()["nodes"] if n["id"] in ("windows.wsl", "package.wsl-ubuntu")]
        with patch.dict(os.environ, ProgramFiles="ProgramFiles"), patch.object(Path, "is_file", return_value=True), \
                patch.object(self.adapter, "_wsl_registration", return_value=None), \
                patch.object(process, "consumer_probe", return_value=Result(MISSING, "restart Windows")), \
                patch.object(process, "interactive", return_value=0) as install:
            self.assertEqual(engine.apply(nodes, self.adapter, interactive=False)[-1].status, BLOCKED)
            install.assert_not_called()
            self.assertEqual(engine.apply(nodes[1:], self.adapter)[0].status, FAILED)
            install.return_value = 1
            self.assertEqual(engine.apply(nodes[1:], self.adapter)[0].status, FAILED)

    def test_explorer_pins_wait_for_the_share_they_pin(self):
        node = next(n for n in profile_plan("winvm")["nodes"] if n["id"] == "desktop.explorer-pins")
        self.assertEqual(node["depends_on"], ["smb.storage"])
        self.assertEqual(json.loads(node["args"][0])[-1], "Z:\\")
        argv = self.adapter._argv("verify", node)
        self.assertTrue(argv[argv.index("-File") + 1].endswith("explorer-pins.ps1"))
        self.assertIn("-FoldersBase64", argv)

    def test_unison_profiles_come_from_the_documents_root(self):
        node = next(n for n in profile_plan("winvm")["nodes"] if n["id"] == "unison.profiles")
        self.assertEqual(node["args"], ["external/documents/UnisonProfiles"])
        self.assertTrue(node["replace_on_drift"])
        self.assertTrue(self.adapter.uses_resource(node))
        self.assertEqual(node["runtime_source"], r"Z:\Documents\UnisonProfiles")

    def test_wallpaper_bundles_only_the_named_image(self):
        node = next(n for n in profile_plan("winvm")["nodes"] if n["id"] == "desktop.wallpaper")
        self.assertEqual(node["args"], ["external/wallpapers/MountainWorld.jpg", "fit"])
        argv = self.adapter._argv("apply", node)
        self.assertTrue(argv[argv.index("-File") + 1].endswith("desktop-wallpaper.ps1"))
        self.assertEqual(argv[argv.index("-Fit") + 1], "fit")
        with tempfile.TemporaryDirectory() as folder:
            wallpapers, payload = Path(folder) / "wallpapers", Path(folder) / "payload"
            wallpapers.mkdir()
            for name in ("MountainWorld.jpg", "Other.jpg", "Thumbs.db"):
                (wallpapers / name).write_bytes(b"x")
            roots = {"schema_version": 1, "machines": {build.socket.gethostname(): {"roots": {"wallpapers": str(wallpapers)}}}}
            spec = {"kind": "desktop-wallpaper", "root": "wallpapers", "image": "MountainWorld.jpg", "fit": "fit"}
            with patch("sources.load_roots", return_value=roots):
                copied = build.safe_copy_selected_config("desktop.wallpaper", {"windows": spec}, "windows", payload)
            self.assertEqual(copied, ["external/wallpapers/MountainWorld.jpg"])
            self.assertEqual([p.name for p in (payload / "external" / "wallpapers").iterdir()], ["MountainWorld.jpg"])

    def test_wallpaper_refuses_bad_settings(self):
        profile = json.loads((ROOT / "profiles" / "winvm.json").read_text(encoding="utf-8"))
        for settings, message in (({"fit": "fit"}, "needs an image"), ({"image": "notes.txt"}, "image must be one of"),
                                  ({"image": "a.jpg", "fit": "zoom"}, "fit must be one of"),
                                  ({"image": "../secret.jpg"}, "Unsafe relative source path")):
            merged = {**profile["configuration_settings"], "desktop.wallpaper": settings}
            with self.subTest(settings=settings), self.assertRaisesRegex(ValueError, message):
                profile_plan("winvm", configuration_settings=merged)

    def test_explorer_pins_refuse_bad_folders(self):
        profile = json.loads((ROOT / "profiles" / "winvm.json").read_text(encoding="utf-8"))
        for folders, message in ((["Desktop"], "absolute Windows path"), (["C:\\a", "c:\\A\\"], "twice"),
                                 ([], "needs a folders list")):
            settings = {**profile["configuration_settings"], "desktop.explorer-pins": {"folders": folders}}
            with self.subTest(folders=folders), self.assertRaisesRegex(ValueError, message):
                profile_plan("winvm", configuration_settings=settings)

    def test_command_and_login_hook_replace_desktop_launcher(self):
        for name in ("winvm", "desktop"):
            with self.subTest(profile=name):
                nodes = {n["id"]: n for n in profile_plan(name)["nodes"]}
                self.assertNotIn("desktop.setup-launcher", nodes)
                self.assertEqual(nodes["mcfg.auto-resume"]["stage"], 1)
                self.assertEqual(nodes["mcfg.command"]["args"][1], "mcfg")

    def test_clear_apps_runs_the_onedrive_consumer(self):
        node = next(n for n in winvm_plan()["nodes"] if n.get("kind") == "clear-apps")
        argv = self.adapter._onedrive_argv("verify", node)
        self.assertTrue(argv[argv.index("-File") + 1].endswith("strip-onedrive.ps1"))
        self.assertEqual(argv[-4:], ["-Mode", "verify", "-ConfigId", "windows.clear-apps"])

    def test_settings_sync_is_dispatched(self):
        node = next(n for n in winvm_plan()["nodes"] if n.get("kind") == "disable-settings-sync")
        argv = self.adapter._argv("verify", node)
        self.assertTrue(argv[argv.index("-File") + 1].endswith("disable-settings-sync.ps1"))
        self.assertEqual(argv[-4:], ["-Mode", "verify", "-ConfigId", "windows.disable-settings-sync"])

    def test_ssh_identity_generate_dispatch_preserves_profile_comment(self):
        settings = json.loads((ROOT / "profiles/winvm.json").read_text())["configuration_settings"]
        settings["ssh.identity"]["mode"] = "generate"
        plan = profile_plan("winvm", configuration_settings=settings)
        node = next(n for n in plan["nodes"] if n["id"] == "ssh.identity")
        argv = self.adapter._argv("apply", node)
        self.assertIsNotNone(argv)
        self.assertTrue(argv[argv.index("-File") + 1].endswith("ssh-identity.ps1"))
        self.assertEqual(argv[argv.index("-IdentityMode") + 1], "generate")
        self.assertEqual(argv[argv.index("-Identity") + 1], "id_ed25519")
        self.assertEqual(argv[argv.index("-Comment") + 1], "mulle@winvm")

    def test_onedrive_and_execution_policy_precede_powershell_loader(self):
        nodes = winvm_plan()["nodes"]
        positions = {node["id"]: index for index, node in enumerate(nodes)}
        self.assertLess(positions["windows.clear-apps"], positions["shell.powershell-loader"])
        self.assertLess(positions["windows.powershell-execution-policy"], positions["shell.powershell-loader"])

    def test_every_configuration_maps_to_parameters_its_script_declares(self):
        for node in winvm_plan()["nodes"] + profile_plan("mini")["nodes"] + profile_plan("desktop-tabs")["nodes"]:
            if node["kind"] not in self.module.CONSUMERS and node["kind"] != "powershell-profile-loader":
                continue
            for mode in ("verify", "apply"):
                argv = self.adapter._argv(mode, node)
                self.assertIsNotNone(argv, node["id"])
                at = argv.index("-File")
                parameters = Path(argv[at + 1]).read_text(encoding="utf-8").split("\n)", 1)[0]
                for name in argv[at + 2::2]:
                    self.assertIn(f"${name[1:]}", parameters, node["id"])
                # Only an apply that may prompt gets a terminal.
                self.assertEqual("-NonInteractive" not in argv,
                                 mode == "apply" and node["asks"], node["id"])

    def test_windows_session_stays_in_runner_even_for_direct_edges(self):
        self.adapter._op_env = {"OP_SESSION_x": "t"}
        for kind in ("unknown-kind", "ssh-authorized-keys", "package"):
            self.assertIsNone(self.adapter._consumer_env({"kind": kind}))
            direct = {"kind": kind, "depends_on": ["onepassword.session"]}
            self.assertIsNone(self.adapter._consumer_env(direct))
            self.assertNotIn("OP_SESSION_x", self.adapter._run_env(direct))
            self.assertIsNone(self.adapter._consumer_env({"kind": kind, "depends_on": ["ssh.authorized_keys"]}))

    def test_signin_line_forms(self):
        for line in ('$env:OP_SESSION_abc = "tok-1_2"', 'export OP_SESSION_abc="tok-1_2"',
                     "set OP_SESSION_abc=tok-1_2",
                     # op 2.43 on Windows (seen on Ethan-Mini): help comment on the same line.
                     '$env:OP_SESSION_abc="tok-1_2"; # This command is meant to be used with '
                     "PowerShell's Invoke-Expression cmdlet. Run 'Invoke-Expression $(.\\op signin "
                     "--account my)' (no quotes) to sign in to your 1Password account. Use the --raw "
                     "flag to only output the session token."):
            with self.subTest(line=line):
                self.assertEqual(WINDOWS_SESSION_LINE.match(line).groups(), ("OP_SESSION_abc", "tok-1_2"))
        for line in ('$env:PATH = "x"', '$env:OP_SESSION_a = "x"; calc', "OP_SESSION_a",
                     '$env:OP_SESSION_a = "x"; calc # comment', '$env:OP_SESSION_a = "x" calc'):
            with self.subTest(line=line):
                self.assertIsNone(WINDOWS_SESSION_LINE.match(line))

    def test_new_path_entries_are_appended_once(self):
        with patch.object(self.module, "registry_path_entries", return_value=["C:\\New", "C:\\Old\\", "c:\\new\\"]), \
                patch.dict(os.environ, {"PATH": os.pathsep.join(["C:\\Old", "C:\\Temp"])}), \
                patch.object(os, "pathsep", os.pathsep):
            self.adapter.refresh_path()
            self.adapter.refresh_path()
            self.assertEqual(os.environ["PATH"], os.pathsep.join(["C:\\Old", "C:\\Temp", "C:\\New"]))

    def test_path_refresh_is_scoped_to_package_handlers(self):
        package = {"id": "package.git", "name": "package.git", "kind": "package",
                   "provider": "winget", "package": "Git.Git"}
        with patch.object(self.adapter, "refresh_path") as refresh, \
                patch("runner.providers.probe_application", return_value=Result(MISSING)), \
                patch("runner.providers.apply_application", return_value=Result(CONVERGED)):
            self.adapter.probe(package)
            self.adapter.apply(package)
            self.assertEqual(refresh.call_count, 2)
            self.adapter.probe({"id": "other.item", "kind": "unknown-kind"})
            self.assertEqual(refresh.call_count, 2)

    def test_chocolatey_is_skipped_non_interactively(self):
        package = {"id": "package.rustdesk", "name": "package.rustdesk", "kind": "package",
                   "provider": "chocolatey", "package": "rustdesk", "interactive": True}
        with patch.object(self.adapter, "refresh_path"), \
                patch("runner.providers.probe_application", return_value=Result(MISSING, "absent")), \
                patch("runner.providers.apply_application") as install:
            result = engine.apply([package], self.adapter, interactive=False)[0]
        self.assertEqual(result.status, SKIPPED)
        install.assert_not_called()

    def test_os_app_probes_are_read_only_and_have_no_apply(self):
        node = {"kind": "os-app", "launch": "aumid@Example.Terminal"}
        for output, status in (("Example.Terminal\n", CONVERGED), ("Other.App\n", FAILED)):
            with self.subTest(output=output), patch.object(process, "capture", return_value=(0, output, "")) as capture:
                self.assertEqual(self.adapter.probe(node).status, status)
                self.assertIn("Get-StartApps", capture.call_args.args[0][-1])
                self.assertIsNone(self.adapter.apply(node))
        with tempfile.TemporaryDirectory() as folder:
            link = Path(folder) / "Terminal.lnk"
            link.write_text("")
            node["launch"] = f"link@{link}"
            self.assertEqual(self.adapter.probe(node).status, CONVERGED)
            link.unlink()
            self.assertEqual(self.adapter.probe(node).status, FAILED)

    def test_snippet_loader_and_replace_invocations(self):
        snippet = {"kind": "powershell-profile-snippet", "name": "powershell.example",
                   "args": ["config/example.ps1", "10"]}
        self.assertTrue(self.adapter.uses_resource(snippet))
        self.assertIsNone(self.adapter.replace(snippet))
        loader = {"kind": "powershell-profile-loader", "name": "shell.powershell-loader",
                  "members": [{"id": "powershell.example", "source": "config/example.ps1", "order": 10}]}
        argv = self.adapter._argv("verify", loader)
        self.assertIn("-SnippetsBase64", argv)
        self.assertNotIn("-Source", argv)


class FakeProvider:
    """A winget stand-in: knows what is installed and records what it removes."""
    names = ("winget", "winget-msstore")

    def __init__(self, installed):
        self.present = {name.lower() for name in installed}
        self.removed = []

    def available(self):
        return True

    def installed_version(self, provider, package):
        return f"{package} 1.0" if package.lower() in self.present else None

    def uninstall(self, provider, package):
        self.removed.append(package)
        self.present.discard(package.lower())
        return Result(CONVERGED, "removed")


class ClearAppsTests(unittest.TestCase):
    REMOVE = ["winget:Microsoft.365Copilot", "winget:Microsoft.Outlook", "winget:Microsoft.Teams"]

    def setUp(self):
        spec = importlib.util.spec_from_file_location(
            "machineconfigs_windows_adapter_clear", ROOT / "platforms" / "windows" / "adapter.py")
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.adapter = self.module.WindowsAdapter(ROOT)
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.record = self.module.InstallRecord(Path(self.folder.name) / "installed-packages.json")
        self.adapter.install_record = self.record
        onedrive = patch.object(process, "consumer_probe", return_value=Result(CONVERGED, "OneDrive is gone."))
        self.onedrive = onedrive.start()
        self.addCleanup(onedrive.stop)

    def node(self, remove=(), dropped=False, keep=("winget:Git.Git",)):
        settings = {"remove": [dict(zip(("provider", "package"), item.split(":", 1))) for item in remove],
                    "remove_dropped_packages": dropped, "keep": list(keep),
                    "protected": {key: list(value) for key, value in build.PROTECTED_REMOVALS.items()}}
        return {"id": "windows.clear-apps", "name": "windows.clear-apps", "kind": "clear-apps",
                "interactive": True, "args": [json.dumps(settings)]}

    def use(self, *installed):
        provider = FakeProvider(installed)
        self.adapter.providers = [provider]
        return provider

    # -- build ------------------------------------------------------------------
    def test_winvm_lists_the_apps_to_remove(self):
        node = next(n for n in profile_plan("winvm")["nodes"] if n["id"] == "windows.clear-apps")
        settings = json.loads(node["args"][0])
        listed = [f"{e['provider']}:{e['package']}" for e in settings["remove"]]
        self.assertEqual(listed, [*self.REMOVE, "winget:Graphviz.Graphviz"])
        self.assertTrue(settings["remove_dropped_packages"])
        self.assertIn("chocolatey:rustdesk", settings["keep"])

    def test_build_refuses_unsafe_removals(self):
        for entry, message in (
                ("winget:Microsoft.AppInstaller", "depend on it"),
                ("winget:Microsoft.VCRedist.2015+.x64", "depend on it"),
                ("winget:Git.Git", "also installs it"),
                ("chocolatey:rustdesk.install", "depends on it"),
                ("Outlook", "followed by an exact package ID"),
                ("apt:vim", "followed by an exact package ID")):
            profile = json.loads((ROOT / "profiles" / "winvm.json").read_text(encoding="utf-8"))
            settings = {**profile["configuration_settings"], "windows.clear-apps": {"remove": [entry]}}
            with self.subTest(entry=entry), self.assertRaisesRegex(ValueError, message):
                profile_plan("winvm", configuration_settings=settings)

    # -- adapter ----------------------------------------------------------------
    def test_listed_apps_are_reported_then_removed(self):
        provider = self.use("Microsoft.Outlook", "Microsoft.Teams", "Some.Other")
        node = self.node(self.REMOVE)
        before = self.adapter.probe(node)
        self.assertEqual(before.status, MISSING)
        self.assertIn("winget:Microsoft.Outlook (listed in remove)", before.detail)
        self.assertNotIn("365Copilot (listed", before.detail)  # not installed here
        result = self.adapter.apply(node)
        self.assertEqual(result.status, CONVERGED, result.detail)
        self.assertEqual(provider.removed, ["Microsoft.Outlook", "Microsoft.Teams"])
        self.assertEqual(self.adapter.probe(node).status, CONVERGED)

    def test_dropped_packages_are_removed_only_from_the_record(self):
        provider = self.use("Old.App", "Never.Recorded", "Git.Git", "Microsoft.AppInstaller")
        for package in ("Old.App", "Git.Git", "Microsoft.AppInstaller", "Already.Gone"):
            self.record.add("winget", package, "")
        result = self.adapter.apply(self.node(dropped=True))
        self.assertEqual(result.status, CONVERGED, result.detail)
        # Kept by the profile, protected, or never recorded: untouched.
        self.assertEqual(provider.removed, ["Old.App"])
        self.assertEqual({item["package"] for item in self.record.packages()}, {"Git.Git", "Microsoft.AppInstaller"})

    def test_remapping_selected_apps_does_not_uninstall_legacy_packages(self):
        provider = self.use("Canonical.Ubuntu.2404", "Roblox.Roblox")
        self.record.add("winget", "Canonical.Ubuntu.2404", "package.wsl-ubuntu")
        self.record.add("winget", "Roblox.Roblox", "package.roblox")
        node = next(n for n in winvm_plan()["nodes"] if n["id"] == "windows.clear-apps")
        self.assertEqual(self.adapter.apply(node).status, CONVERGED)
        self.assertEqual(provider.removed, [])

    def test_nothing_asks_to_adopt_what_was_already_installed(self):
        provider = self.use("Git.Git")
        node = self.node(dropped=True)
        self.assertEqual(self.adapter.probe(node).status, CONVERGED)
        with patch("sys.stdin") as stdin:
            self.assertEqual(self.adapter.apply(node).status, CONVERGED)
        stdin.readline.assert_not_called()
        # Not recorded, so dropping it never removes it.
        self.assertEqual(self.adapter.apply(self.node(dropped=True, keep=())).status, CONVERGED)
        self.assertEqual((self.record.packages(), provider.removed), ([], []))

    def test_an_older_record_with_the_adopted_flag_still_works(self):
        self.record.path.write_text(json.dumps({"schema_version": 1, "adopted": False, "packages": [
            {"provider": "winget", "package": "Old.App"}]}), encoding="utf-8")
        provider = self.use("Old.App")
        self.assertEqual(self.adapter.apply(self.node(dropped=True, keep=())).status, CONVERGED)
        self.assertEqual(provider.removed, ["Old.App"])
        self.assertNotIn("adopted", json.loads(self.record.path.read_text(encoding="utf-8")))

    def test_other_apps_wait_for_onedrive(self):
        provider = self.use("Microsoft.Outlook")
        self.onedrive.return_value = Result(MISSING, "OneDrive is installed.")
        with patch.object(process, "consumer_apply", return_value=Result(FAILED, "uninstall failed")):
            result = self.adapter.apply(self.node(self.REMOVE))
        self.assertEqual((result.status, provider.removed), (FAILED, []))

    def test_fresh_installs_join_the_record(self):
        package = {"id": "package.git", "kind": "package", "provider": "winget", "package": "Git.Git"}
        with patch.object(self.adapter, "refresh_path"):
            for detail in ("already installed", "installed"):
                with patch("runner.providers.apply_application", return_value=Result(CONVERGED, detail)):
                    self.adapter.apply(package)
                self.assertEqual(len(self.record.packages()), int(detail == "installed"))
        self.assertEqual(self.record.packages()[0]["config_id"], "package.git")

    def test_chocolatey_installs_join_the_record(self):
        # They used to report "applied", so they never did.
        node = {"id": "package.rustdesk", "kind": "package", "provider": "chocolatey", "package": "rustdesk"}
        provider = self.module.ChocolateyProvider(self.adapter._choco_install, which=lambda name: name)
        self.adapter.providers = [provider]
        with (patch.object(self.adapter, "refresh_path"), redirect_stderr(io.StringIO()),
              patch.object(process, "consumer_apply", return_value=Result(CONVERGED, "applied"))):
            self.assertEqual(self.adapter.apply(node).detail, "installed")
        self.assertEqual([item["package"] for item in self.record.packages()], ["rustdesk"])


class DeliveryTests(unittest.TestCase):
    def deliver(self, platform, architecture="x64", **options):
        with tempfile.TemporaryDirectory() as folder:
            archive = Path(folder) / f"t-{platform}-{architecture}-v0.1.0.tar.gz"
            archive.write_bytes(b"x")
            with patch("build.subprocess.run") as run, patch("build.CONSOLE.print") as printed:
                build.deliver_scp(archive, "a" * 64, "ethan@winvm", "winvm", platform, architecture, **options)
        output = "\n".join(str(call.args[0]) for call in printed.call_args_list if call.args)
        return [call.args[0] for call in run.call_args_list], output

    def test_windows_uploads_archive_and_installer_then_runs_it(self):
        calls, output = self.deliver("windows")
        self.assertEqual([call[0] for call in calls], ["scp", "ssh"])
        # Home-relative: Windows OpenSSH may not expand "~".
        self.assertEqual(calls[0][-1], "ethan@winvm:.")
        self.assertRegex(Path(calls[0][-3]).name, r"^\.mcfg-upload-[0-9a-f]{32}\.tar\.gz$")
        self.assertRegex(Path(calls[0][-2]).name, r"^\.mcfg-install-[0-9a-f]{32}\.ps1$")
        self.assertRegex(calls[1][-1], r"^powershell -NoProfile -NonInteractive -ExecutionPolicy RemoteSigned "
                                       r"-File \.mcfg-install-[0-9a-f]{32}\.ps1$")
        self.assertIn(r"ssh -t ethan@winvm 'powershell -NoProfile -ExecutionPolicy RemoteSigned "
                      r"-File mcfg\configuremachine.ps1 -Profile winvm -Apply'", output)
        self.assertIn("-Profile winvm -Audit'", output)

    def test_ssh_may_ask_for_a_password_unless_non_interactive(self):
        for platform in ("windows", "linux", "macos"):
            for options, expected in (({}, "BatchMode=no"), ({"non_interactive": True}, "BatchMode=yes")):
                with self.subTest(platform=platform, options=options):
                    calls, output = self.deliver(platform, **options)
                    self.assertEqual(len(calls), 2)
                    self.assertTrue(all(expected in call for call in calls))
                    self.assertEqual("asks for your password twice" in output, not options)

    def test_linux_uses_the_shell_path(self):
        calls, output = self.deliver("linux")
        self.assertEqual([call[0] for call in calls], ["scp", "ssh"])
        self.assertIn("configuremachine.sh", calls[1][-1])
        self.assertIn("bash ~/mcfg/configuremachine.sh --profile winvm --apply", output)

    @windows_only
    def test_windows_installer_really_installs_and_cleans_up(self):
        architecture = build.ARCHITECTURE_ALIASES[
            (os.environ.get("PROCESSOR_ARCHITEW6432") or os.environ["PROCESSOR_ARCHITECTURE"]).lower()]
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            (home / "mcfg").mkdir()
            (home / "mcfg" / "old.txt").write_text("old")

            def install(good_hash):
                archive = home / "upload.tar.gz"
                with tarfile.open(archive, "w:gz") as tar:
                    for name in ("BUILD-MANIFEST.json", "configuremachine.ps1"):
                        tar.addfile(tarfile.TarInfo(name), io.BytesIO(b""))
                digest = build.file_hash(archive) if good_hash else "0" * 64
                script = home / "install.ps1"
                script.write_text(build.render_windows_installer(
                    archive.name, digest, architecture, "winvm", remove_upload=True), encoding="ascii")
                result = subprocess.run(
                    ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "RemoteSigned",
                     "-File", script.name],
                    cwd=home, env=dict(os.environ, USERPROFILE=str(home)), capture_output=True, text=True)
                self.assertFalse(archive.exists() or script.exists(), "uploads must be deleted")
                return result
            result = install(good_hash=False)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("checksum mismatch", result.stderr)
            self.assertTrue((home / "mcfg" / "old.txt").exists())
            result = install(good_hash=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue((home / "mcfg" / "configuremachine.ps1").exists())
            self.assertEqual(len(list(home.glob("mcfg.previous-*/old.txt"))), 1)
            self.assertEqual(list(home.glob(".mcfg-stage-*")), [])


if __name__ == "__main__":
    unittest.main()
