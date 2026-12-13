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
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "platforms" / "shared"))

import build  # noqa: E402
from build import ROOT  # noqa: E402
from runner import process  # noqa: E402
from runner.model import CONVERGED, FAILED, MISSING, WARNING, Result  # noqa: E402
from runner.onepassword import OP_KINDS, WINDOWS_SESSION_LINE  # noqa: E402
from runner.providers import (  # noqa: E402
    ChocolateyProvider, WingetProvider, program_files, run_verification, verification_argv,
)

windows_only = unittest.skipUnless(os.name == "nt" and shutil.which("powershell.exe"), "Windows PowerShell only")


def winvm_plan():
    return profile_plan("winvm")


def profile_plan(name, **changes):
    profile = json.loads((ROOT / "profiles" / f"{name}.json").read_text(encoding="utf-8"))
    profile.update(changes)
    app_ids, config_ids, configs, app_sources, config_sources = (
        build.resolve_machine_selections_with_sources(profile))
    return build.build_execution_plan(
        name, "windows", app_ids, config_ids, configs, build.load_application_catalog()[0],
        build.load_verification_catalog(), app_sources, config_sources)


class PlanTests(unittest.TestCase):
    def test_mini_installs_its_tested_features_and_only_what_they_need(self):
        nodes = profile_plan("mini")["nodes"]
        self.assertEqual([n["id"] for n in nodes], [
            "app:onepassword", "app:onepassword-cli", "check:onepassword.session",
            "check:powershell.execution-policy", "config:powershell-profile-snippets",
            "config:ssh.remote-login", "config:power.remote-shutdown"])
        snippets = next(n for n in nodes if n["id"] == "config:powershell-profile-snippets")
        self.assertEqual([m["id"] for m in snippets["members"]], [
            "powershell.terminal-tab-identity-table", "powershell.terminal-tab-identity"])
        node = nodes[-1]
        self.assertTrue(node["supported"] and node["interactive"] and node["refresh_on_apply"])
        # Talos's LAN address (seen by Ethan-Mini as the source) and its VPN address.
        self.assertEqual(node["args"], ["device-shutdown", "10.13.0.0/24,192.168.8.10,10.8.0.10", "MachineConfigs",
                                        "remote_shutdown", "public_key"])

    def test_desktop_installs_only_the_terminal_tab_identity_snippets(self):
        nodes = profile_plan("desktop")["nodes"]
        self.assertEqual([n["id"] for n in nodes], [
            "check:powershell.execution-policy", "config:powershell-profile-snippets"])
        self.assertEqual([m["id"] for m in nodes[-1]["members"]], [
            "powershell.terminal-tab-identity-table", "powershell.terminal-tab-identity"])

    def test_remote_shutdown_settings_are_validated(self):
        def args(**settings):
            plan = profile_plan("mini", configuration_settings={"power.remote-shutdown": settings})
            return plan["nodes"][-1]["args"]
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
        mack = json.loads((ROOT / "profiles/mack.json").read_text(encoding="utf-8"))
        _, mack_configs, *_ = build.resolve_machine_selections_with_sources(mack)
        # Bash and Zsh snippets are the only Mack items without a Windows form.
        missing = set(mack_configs) - {n["name"] for n in nodes} - {"bash.example", "zsh.example"}
        self.assertEqual(missing, set())

    def test_every_winvm_app_has_a_check_the_runner_accepts(self):
        # A cataloged command outside the allowlist silently means "verify manually".
        unchecked = [node["name"] for node in winvm_plan()["nodes"] if node["type"] == "application"
                     and not program_files(node["verification"]) and not verification_argv(node["verification"])[0]]
        self.assertLessEqual(set(unchecked), {"wsl-ubuntu"})

    def test_apps_bring_the_configurations_they_need(self):
        profile = {"identity": {"operating_system": "windows"}, "application_includes": ["docker-desktop"]}
        apps, configs, definitions, app_sources, sources = build.resolve_machine_selections_with_sources(profile)
        self.assertEqual((apps, configs), (["docker-desktop"], ["windows.wsl"]))
        self.assertEqual(sources["windows.wsl"], ["application docker-desktop"])
        plan = build.build_execution_plan("t", "windows", apps, configs, definitions,
                                          build.load_application_catalog()[0], {}, app_sources, sources)
        self.assertEqual([node["id"] for node in plan["nodes"]], ["config:windows.wsl", "app:docker-desktop"])
        self.assertEqual(plan["nodes"][1]["depends_on"], ["config:windows.wsl"])
        with self.assertRaisesRegex(ValueError, "explicitly excluded"):
            build.resolve_machine_selections_with_sources({**profile, "configuration_excludes": ["windows.wsl"]})
        _, macos, *_ = build.resolve_machine_selections_with_sources(
            {"identity": {"operating_system": "macos"}, "application_includes": ["docker-desktop"]})
        self.assertEqual(macos, [])

    def test_a_configuration_pulled_in_by_an_app_brings_its_own_apps(self):
        applications = {
            "a": {"windows": "winget@A", "requires_configurations": {"windows": ["c"]}},
            "b": {"windows": "winget@B"},
        }
        configs = {"c": {"windows": {"kind": "wsl", "requires": {"applications": ["b"]}}}}
        with patch.object(build, "load_application_catalog", return_value=(applications, {})), \
                patch.object(build, "load_configuration_catalogs", return_value=(configs, {})):
            apps, config_ids, *_ = build.resolve_machine_selections_with_sources(
                {"identity": {"operating_system": "windows"}, "application_includes": ["a"]})
        self.assertEqual((apps, config_ids), (["a", "b"], ["c"]))

    def test_onedrive_removal_has_no_prerequisites(self):
        node = next(n for n in winvm_plan()["nodes"] if n.get("kind") == "strip-onedrive")
        self.assertEqual((node["depends_on"], node["args"]), ([], []))
        self.assertEqual((node["interactive"], node["elevation"]), (True, "uac-per-operation"))

    def test_chocolatey_packages_bring_their_manager(self):
        profile = {"identity": {"operating_system": "windows"}, "application_includes": ["rustdesk"]}
        apps, *_ = build.resolve_machine_selections_with_sources(profile)
        self.assertEqual(apps, ["chocolatey", "rustdesk"])
        rustdesk = next(n for n in winvm_plan()["nodes"] if n["id"] == "app:rustdesk")
        self.assertEqual(rustdesk["depends_on"], ["app:chocolatey"])
        with self.assertRaisesRegex(ValueError, "explicitly excluded"):
            build.resolve_machine_selections_with_sources({**profile, "application_excludes": ["chocolatey"]})
        macos, *_ = build.resolve_machine_selections_with_sources(
            {"identity": {"operating_system": "macos"}, "application_includes": ["rustdesk"]})
        self.assertEqual(macos, ["rustdesk"])

    def test_authorized_keys_never_turn_on_the_ssh_server(self):
        profile = {"identity": {"operating_system": "windows"}, "configuration_includes": ["ssh.authorized_keys"]}
        _, configs, *_ = build.resolve_machine_selections_with_sources(profile)
        self.assertEqual(configs, ["ssh.authorized_keys"])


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

    def test_winget_installs_without_upgrading(self):
        provider = self.winget()
        with redirect_stdout(io.StringIO()):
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
            with self.subTest(code=code), redirect_stdout(io.StringIO()):
                result = self.winget(code=code).install("winget", "Git.Git")
                self.assertEqual(result.status, status)
                self.assertIn(text, result.detail)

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
                argv, _ = verification_argv({"status": "verified", "command": command})
                self.assertEqual(argv is not None, allowed)

    @windows_only
    def test_batch_file_commands_are_found(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "mcfgtool.cmd").write_text("@echo 1.2.3\n")
            with patch.dict(os.environ, {"PATH": folder + os.pathsep + os.environ["PATH"]}):
                self.assertEqual(run_verification({"status": "verified", "command": "mcfgtool --version"}),
                                 (True, "1.2.3"))


class AdapterTests(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location(
            "machineconfigs_windows_adapter", ROOT / "platforms" / "windows" / "adapter.py")
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.adapter = self.module.WindowsAdapter(ROOT)

    def test_onedrive_removal_is_dispatched(self):
        node = next(n for n in winvm_plan()["nodes"] if n.get("kind") == "strip-onedrive")
        argv = self.adapter._argv("verify", node)
        self.assertTrue(argv[argv.index("-File") + 1].endswith("strip-onedrive.ps1"))
        self.assertEqual(argv[-4:], ["-Mode", "verify", "-ConfigId", "windows.strip-onedrive"])

    def test_every_configuration_maps_to_parameters_its_script_declares(self):
        for node in winvm_plan()["nodes"] + profile_plan("mini")["nodes"] + profile_plan("desktop")["nodes"]:
            if node["type"] != "configuration":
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
                                 mode == "apply" and node["interactive"], node["id"])

    def test_only_secret_backed_kinds_receive_the_session(self):
        self.adapter._op_env = {"OP_SESSION_x": "t"}
        kinds = {node["kind"] for node in winvm_plan()["nodes"] if node["type"] == "configuration"}
        kinds |= OP_KINDS  # some secret-backed kinds (remote-shutdown) are not in the winvm plan
        receiving = {kind for kind in kinds if "OP_SESSION_x" in (self.adapter._consumer_env({"kind": kind}) or {})}
        self.assertEqual(receiving, OP_KINDS)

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

    def test_execution_policy_only_warns(self):
        with patch.object(process, "consumer_probe", return_value=Result(MISSING, "Restricted")):
            self.assertEqual(self.adapter.probe_readiness({"check": "execution-policy"}).status, WARNING)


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
