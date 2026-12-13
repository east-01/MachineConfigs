import unittest
import tempfile
import sys
import json
import hashlib
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from build import (
    ROOT,
    bump_version,
    build_selection_tables,
    commit_distribution,
    copy_bundle_sources,
    deliver_scp,
    remote_run_commands,
    deliver_usb,
    application_install_order,
    build_execution_plan,
    build_readiness_table,
    load_application_catalog,
    load_configuration_catalogs,
    load_verification_catalog,
    resolve_selection,
    resolve_machine_selections,
    resolve_machine_selections_with_sources,
    render_usb_installer,
    repeat_build_command,
    safe_copy_selected_config,
    topological_order,
    validate_version,
)
sys.path.insert(0, str(ROOT / "platforms" / "shared"))
from runner import providers as runner_providers


def mack_plan():
    profile = json.loads((ROOT / "profiles/mack.json").read_text(encoding="utf-8"))
    app_ids, config_ids, configs, app_sources, config_sources = (
        resolve_machine_selections_with_sources(profile)
    )
    apps, _ = load_application_catalog()
    return build_execution_plan(
        "mack", "macos", app_ids, config_ids, configs, apps,
        load_verification_catalog(), app_sources, config_sources,
    )


class VersionTests(unittest.TestCase):
    def test_patch_minor_major_bumps(self):
        self.assertEqual(bump_version("0.1.0", "patch"), "0.1.1")
        self.assertEqual(bump_version("0.1.9", "minor"), "0.2.0")
        self.assertEqual(bump_version("0.9.9", "major"), "1.0.0")

    def test_rejects_non_semver_and_leading_zeroes(self):
        for version in ("1.2", "01.2.3", "1.02.3", "v1.2.3"):
            with self.subTest(version=version), self.assertRaises(ValueError):
                validate_version(version)

    def test_usb_installer_is_target_specific_and_does_not_apply_configuration(self):
        name, script = render_usb_installer(
            "mack-macos-arm64-v0.1.4.tar.gz", "a" * 64, "macos", "mack",
            "arm64",
        )
        self.assertEqual(name, "install1-4.sh")
        self.assertIn("Archive checksum mismatch", script)
        self.assertIn("BUILD-MANIFEST.json", script)
        self.assertIn("Configuration was not run", script)
        self.assertIn("--profile mack --dry-run", script)
        self.assertIn('uname -s', script)
        self.assertIn('ACTUAL_ARCH', script)
        self.assertNotIn("brew upgrade", script)

        name, script = render_usb_installer(
            "pc-windows-x64-v0.1.0.tar.gz", "b" * 64, "windows", "pc",
            "x64",
        )
        self.assertEqual(name, "install1-0.ps1")
        self.assertIn("Get-FileHash", script)
        self.assertIn("-Profile pc -DryRun", script)

    def test_usb_delivery_copies_archive_checksum_and_installer_without_overwrite(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            archive = root / "mack-macos-arm64-v0.1.4.tar.gz"
            archive.write_bytes(b"archive")
            digest = hashlib.sha256(b"archive").hexdigest()
            usb = root / "usb"
            usb.mkdir()
            deliver_usb(archive, digest, str(usb), "macos", "mack", "arm64")
            self.assertTrue((usb / archive.name).is_file())
            self.assertIn(digest, (usb / f"{archive.name}.sha256").read_text())
            self.assertTrue((usb / "install1-4.sh").is_file())
            with self.assertRaises(FileExistsError):
                deliver_usb(archive, digest, str(usb), "macos", "mack", "arm64")

    def test_repeat_build_command_shows_selected_arguments_and_quotes_values(self):
        command = repeat_build_command(
            "mack",
            "0.1.5",
            "usb",
            Path("C:/Machine Configs/dist"),
            usb_drive="E:\\",
            overwrite=True,
        )
        self.assertIn("-Profile 'mack'", command)
        self.assertIn("-Version '0.1.5'", command)
        self.assertIn("-Delivery 'usb'", command)
        self.assertIn("-UsbDrive 'E:\\'", command)
        self.assertIn("-Overwrite", command)
        self.assertIn("-OutputRoot 'C:\\Machine Configs\\dist'", command)

    def test_repeat_build_command_echoes_bump_choice_instead_of_version(self):
        command = repeat_build_command("mack", "0.1.8", "finish", Path("dist"), bump="patch")
        self.assertIn("-Bump 'patch'", command)
        self.assertNotIn("-Version", command)
        explicit = repeat_build_command("mack", "0.1.8", "finish", Path("dist"))
        self.assertIn("-Version '0.1.8'", explicit)
        self.assertNotIn("-Bump", explicit)

    def test_interactive_version_choice_reports_bump_part(self):
        from build import choose_version
        for answer, expected in (("p", ("0.1.8", "patch")), ("n", ("0.2.0", "minor")),
                                 ("m", ("1.0.0", "major")), ("", ("0.1.7", None))):
            with self.subTest(answer=answer), patch("build.Prompt.ask", return_value=answer), \
                    patch("build.CONSOLE"):
                self.assertEqual(choose_version("0.1.7"), expected)
        with patch("build.Prompt.ask", side_effect=["v", "0.3.0"]), patch("build.CONSOLE"):
            self.assertEqual(choose_version("0.1.7"), ("0.3.0", None))

    def test_usb_installer_does_not_install_applications_or_authenticate(self):
        _, script = render_usb_installer(
            "mack-macos-arm64-v0.1.4.tar.gz", "a" * 64, "macos", "mack",
            "arm64",
        )
        self.assertNotIn("brew install", script)
        self.assertNotIn("command -v op", script)
        self.assertNotIn("op vault list", script)


class SelectionTests(unittest.TestCase):
    def test_profile_resolution_adds_configuration_app_and_config_dependencies(self):
        profile = json.loads((ROOT / "profiles/mack.json").read_text(encoding="utf-8"))
        app_ids, config_ids, _ = resolve_machine_selections(profile)
        self.assertNotIn("wireguard", app_ids)
        self.assertIn("wireguard-tools", app_ids)
        self.assertIn("wireguard.talos-tunnel", config_ids)

    def test_application_install_order_is_dependency_first(self):
        order = application_install_order(
            ["onepassword-cli", "onepassword"],
            {
                "onepassword": {"macos": "homebrew-cask@1password", "depends_on": []},
                "onepassword-cli": {"macos": "homebrew-cask@1password-cli", "depends_on": ["onepassword"]},
            },
        )
        self.assertEqual(order, ["onepassword", "onepassword-cli"])

    def test_mack_execution_plan_orders_the_mixed_pool(self):
        plan = mack_plan()
        ids = [node["id"] for node in plan["nodes"]]
        self.assertEqual(plan["platform"], "macos")
        self.assertIn("app:wireguard-tools", ids)
        self.assertNotIn("app:wireguard", ids)
        position = ids.index
        self.assertLess(position("app:onepassword"), position("app:onepassword-cli"))
        self.assertLess(position("app:onepassword-cli"), position("check:onepassword.session"))
        self.assertLess(position("check:onepassword.session"), position("config:wireguard.talos-tunnel"))
        self.assertLess(position("config:wireguard.talos-tunnel"), position("check:wireguard.smb-path"))
        self.assertLess(position("check:wireguard.smb-path"), position("config:smb.storage"))
        by_id = {node["id"]: node for node in plan["nodes"]}
        self.assertEqual(
            set(by_id["config:smb.storage"]["depends_on"]),
            {"app:onepassword-cli", "app:wireguard-tools", "config:wireguard.talos-tunnel",
             "check:onepassword.session", "check:wireguard.smb-path"},
        )
        self.assertTrue(by_id["config:wireguard.talos-tunnel"]["interactive"])
        self.assertTrue(by_id["config:ssh.authorized_keys"]["refresh_on_apply"])
        self.assertEqual(
            [member["id"] for member in by_id["config:zsh-profile-snippets"]["members"]],
            ["zsh.example"],
        )
        self.assertEqual(by_id["app:xcode"]["target"], "https://developer.apple.com/xcode/")
        # Every dependency precedes its dependent.
        for index, node in enumerate(plan["nodes"]):
            for dependency in node["depends_on"]:
                self.assertLess(ids.index(dependency), index, (node["id"], dependency))

    def test_build_review_lists_readiness_checks(self):
        from rich.console import Console
        console = Console(record=True, width=200)
        console.print(build_readiness_table(mack_plan()))
        text = console.export_text()
        self.assertIn("filevault.unattended-boot", text)
        self.assertIn("configuration ssh.remote-login", text)
        self.assertIn("advisory (warns, never blocks)", text)
        self.assertIn("onepassword.session", text)
        self.assertIn("wireguard.smb-path", text)

    def test_mack_remote_login_is_independent_interactive_and_elevated(self):
        by_id = {node["id"]: node for node in mack_plan()["nodes"]}
        remote = by_id["config:ssh.remote-login"]
        self.assertEqual(remote["kind"], "remote-login")
        # Only an advisory prerequisite: password SSH must stay reachable even
        # when the 1Password-backed authorized_keys node is blocked.
        self.assertEqual(remote["depends_on"], ["check:filevault.unattended-boot"])
        filevault = by_id["check:filevault.unattended-boot"]
        self.assertTrue(filevault["advisory"])
        self.assertEqual(filevault["check"], "filevault-unattended-boot")
        self.assertFalse(by_id["check:wireguard.smb-path"]["advisory"])
        self.assertEqual(remote["args"], [])
        self.assertTrue(remote["supported"])
        self.assertTrue(remote["interactive"])
        self.assertEqual(remote["elevation"], "sudo-per-operation")

    def test_intent_kinds_report_unsupported_where_no_os_consumer_exists(self):
        configurations, _ = load_configuration_catalogs()
        for platform in ("linux",):
            for config_id, kind in (("ssh.remote-login", "remote-login"),
                                    ("power.always-on", "power-settings")):
                with self.subTest(platform=platform, config_id=config_id):
                    plan = build_execution_plan("t", platform, [], [config_id], configurations, {}, {})
                    node = plan["nodes"][0]
                    self.assertEqual(node["kind"], kind)
                    self.assertFalse(node["supported"])
                    self.assertIn(f"no {platform} consumer", node["detail"])

    def test_mack_power_settings_args_come_from_the_macos_spec(self):
        by_id = {node["id"]: node for node in mack_plan()["nodes"]}
        power = by_id["config:power.always-on"]
        self.assertEqual(power["kind"], "power-settings")
        self.assertEqual(power["args"], ["sleep=0", "womp=1", "autorestart=1"])
        self.assertEqual(power["depends_on"], [])
        self.assertEqual(power["elevation"], "sudo-per-operation")

    def test_power_settings_reject_unknown_names_and_bad_values(self):
        for settings in ({"hibernatemode": 3}, {"sleep": "never"}, {"sleep": True}, {}):
            with self.subTest(settings=settings):
                with self.assertRaises(ValueError):
                    build_execution_plan(
                        "t", "macos", [], ["power.x"],
                        {"power.x": {"macos": {"kind": "power-settings", "settings": settings}}}, {}, {},
                    )

    def test_execution_plan_is_deterministic_and_secret_free(self):
        first, second = json.dumps(mack_plan()), json.dumps(mack_plan())
        self.assertEqual(first, second)
        self.assertNotIn("ssh-ed25519", first)
        self.assertNotIn("Host iris", first)
        self.assertIn("smb_storage", first)  # references only

    def test_topological_order_rejects_cycles_across_types(self):
        nodes = {
            "app:a": {"type": "application", "depends_on": ["config:b"]},
            "config:b": {"type": "configuration", "depends_on": ["app:a"]},
        }
        with self.assertRaisesRegex(ValueError, "cycle"):
            topological_order(nodes)
        with self.assertRaisesRegex(ValueError, "unresolved"):
            topological_order({"app:a": {"type": "application", "depends_on": ["app:missing"]}})

    def test_unsupported_kind_stays_visible_instead_of_failing_the_build(self):
        plan = build_execution_plan(
            "test", "linux", [], ["ssh.config"],
            {"ssh.config": {"linux": {"kind": "ssh-config", "source": "ssh/extended.conf"}}},
            {}, {},
        )
        node = plan["nodes"][0]
        self.assertFalse(node["supported"])
        self.assertIn("no linux consumer", node["detail"])

    def test_mack_bundle_contains_execution_plan_and_shared_runner(self):
        profile_path = ROOT / "profiles" / "mack.json"
        profile = json.loads(profile_path.read_text(encoding="utf-8"))
        app_ids, config_ids, configs, app_sources, config_sources = (
            resolve_machine_selections_with_sources(profile)
        )
        apps, _ = load_application_catalog()
        with tempfile.TemporaryDirectory() as temporary:
            payload = Path(temporary) / "payload"
            payload.mkdir()
            copy_bundle_sources(
                payload, "mack", profile_path, "macos", config_ids, configs,
                app_ids, apps, load_verification_catalog(), app_sources, config_sources,
            )
            plan = json.loads((payload / "execution-plan.json").read_text(encoding="utf-8"))
            self.assertEqual(plan, mack_plan())
            self.assertFalse((payload / "apply-configurations.sh").exists())
            self.assertFalse((payload / "application-plan.json").exists())
            self.assertTrue((payload / "platforms/shared/configure.py").is_file())
            self.assertTrue((payload / "platforms/shared/runner/engine.py").is_file())
            self.assertTrue((payload / "platforms/macos/adapter.py").is_file())
            self.assertTrue((payload / "platforms/macos/consumers/remote-login.sh").is_file())
            self.assertTrue((payload / "platforms/macos/consumers/power-settings.sh").is_file())
            self.assertFalse(list(payload.rglob("__pycache__")))
            readme = (payload / "README.md").read_text(encoding="utf-8")
            self.assertIn("--audit", readme)
            self.assertNotIn("--apply-configurations", readme)

    def test_application_verification_rejects_shell_syntax(self):
        argv, reason = runner_providers.verification_argv({
            "status": "verified",
            "command": "dotnet --list-sdks | grep '^8\\.'",
        })
        self.assertIsNone(argv)
        self.assertIn("allowlist", reason)

    def test_build_selection_tables_list_app_targets_and_config_payloads(self):
        app_table, config_table = build_selection_tables(
            ["chocolatey", "rustdesk"],
            ["powershell.base64-tools"],
            {
                "chocolatey": {"windows": "https://chocolatey.org/install"},
                "rustdesk": {"windows": "chocolatey@rustdesk", "macos": "homebrew-cask@rustdesk"},
            },
            {
                "powershell.base64-tools": {
                    "windows": {
                        "kind": "powershell-profile-snippet",
                        "source": "windows/powershell/profile/base64-tools.ps1",
                    }
                }
            },
            {
                "chocolatey": ["win-essentials"],
                "rustdesk": ["direct profile include", "remote-access"],
            },
            {"powershell.base64-tools": ["windows-powershell-workstation"]},
            "windows",
        )
        self.assertEqual(
            list(zip(*(column._cells for column in app_table.columns))),
            [
                ("chocolatey", "win-essentials", "https://chocolatey.org/install"),
                ("rustdesk", "direct profile include, remote-access", "chocolatey@rustdesk"),
            ],
        )
        self.assertEqual(
            list(zip(*(column._cells for column in config_table.columns))),
            [(
                "powershell.base64-tools",
                "windows-powershell-workstation",
                "powershell-profile-snippet",
                "windows/powershell/profile/base64-tools.ps1",
            )],
        )

    def test_group_direct_and_exclusion_resolution(self):
        result = resolve_selection(
            direct=["b", "c"],
            groups_selected=["workstation"],
            exclusions=["b"],
            groups={"workstation": ["a", "b"]},
            known={"a", "b", "c"},
        )
        self.assertEqual(result, ["a", "c"])

    def test_unknown_group_fails(self):
        with self.assertRaisesRegex(ValueError, "Unknown group"):
            resolve_selection([], ["missing"], [], {}, set())

    def test_unknown_item_fails(self):
        with self.assertRaisesRegex(ValueError, "Unknown selection IDs"):
            resolve_selection(["missing"], [], [], {}, set())

    def test_profile_application_include_and_exclude_fields_resolve(self):
        profile = {
            "application_includes": ["rustdesk"],
            "application_groups": ["win-essentials"],
            "application_excludes": ["rustdesk"],
            "configuration_includes": ["powershell.history-tools"],
            "configuration_groups": ["windows-powershell-workstation"],
            "configuration_excludes": ["powershell.kubectl-tools"],
        }
        app_ids, config_ids, _ = resolve_machine_selections(profile)
        self.assertEqual(app_ids, ["chocolatey"])
        self.assertEqual(config_ids, [
            "powershell.base64-tools", "powershell.history-tools",
            "powershell.terminal-tab-identity", "powershell.terminal-tab-identity-table",
        ])

    def test_windows_profile_catalog_and_groups_resolve(self):
        configurations, groups = load_configuration_catalogs()
        selected = resolve_selection(
            [],
            ["windows-powershell-workstation"],
            [],
            groups,
            set(configurations),
        )
        self.assertEqual(
            selected,
            ["powershell.base64-tools", "powershell.kubectl-tools",
             "powershell.terminal-tab-identity", "powershell.terminal-tab-identity-table"],
        )
        self.assertEqual(
            set(groups["windows-powershell-full-profile"]),
            {config_id for config_id, definition in configurations.items()
             if (definition.get("windows") or {}).get("kind") == "powershell-profile-snippet"},
        )
        for config_id, definition in configurations.items():
            if (definition.get("windows") or {}).get("kind") == "powershell-profile-snippet":
                source = ROOT / "config" / definition["windows"]["source"]
                self.assertTrue(source.is_file(), config_id)

    def test_onepassword_secret_definition_is_never_copied_into_bundle(self):
        configurations, _ = load_configuration_catalogs()
        with tempfile.TemporaryDirectory() as temporary:
            payload = Path(temporary)
            copied = safe_copy_selected_config(
                "ssh.authorized_keys",
                configurations["ssh.authorized_keys"],
                "macos",
                payload,
            )
            self.assertEqual(copied, [])
            self.assertEqual(list(payload.iterdir()), [])

    def test_smb_secret_reference_is_never_copied_into_bundle(self):
        configurations, _ = load_configuration_catalogs()
        with tempfile.TemporaryDirectory() as temporary:
            payload = Path(temporary)
            copied = safe_copy_selected_config(
                "smb.storage",
                configurations["smb.storage"],
                "macos",
                payload,
            )
            self.assertEqual(copied, [])
            self.assertEqual(list(payload.iterdir()), [])

    def test_windows_and_linux_bundles_include_plan_and_shared_runner(self):
        configurations, _ = load_configuration_catalogs()
        for platform, config_id, architecture in (
            ("windows", "powershell.base64-tools", "x64"),
            ("linux", "bash.example", "x64"),
        ):
            with self.subTest(platform=platform), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                profile_path = root / "test-profile.json"
                profile_path.write_text(
                    json.dumps({
                        "id": "test-profile",
                        "identity": {
                            "operating_system": platform,
                            "architecture": architecture,
                            "hostname": None,
                        },
                    }),
                    encoding="utf-8",
                )
                payload = root / "payload"
                payload.mkdir()
                copy_bundle_sources(
                    payload,
                    "test-profile",
                    profile_path,
                    platform,
                    [config_id],
                    configurations,
                )
                entrypoint = "configuremachine.ps1" if platform == "windows" else "configuremachine.sh"
                self.assertTrue((payload / entrypoint).is_file())
                self.assertFalse((payload / "apply-configurations.ps1").exists())
                self.assertFalse((payload / "apply-configurations.sh").exists())
                plan = json.loads((payload / "execution-plan.json").read_text(encoding="utf-8"))
                self.assertEqual(plan["platform"], platform)
                snippets = next(node for node in plan["nodes"] if node.get("members"))
                self.assertEqual(snippets["members"][0]["id"], config_id)
                self.assertTrue((payload / "platforms" / platform / "adapter.py").is_file())
                self.assertTrue((payload / "platforms/shared/runner/cli.py").is_file())
                if platform == "linux":
                    target_path = payload / "platform-target.sh"
                    self.assertIn("TARGET_OS=linux", target_path.read_text())
                    self.assertNotIn(b"\r", target_path.read_bytes())

    def test_selected_snippet_copy_does_not_copy_unselected_snippets(self):
        configurations, _ = load_configuration_catalogs()
        with tempfile.TemporaryDirectory() as temporary:
            payload = Path(temporary)
            copied = safe_copy_selected_config(
                "powershell.base64-tools",
                configurations["powershell.base64-tools"],
                "windows",
                payload,
            )
            self.assertEqual(
                copied,
                ["config/windows/powershell/profile/base64-tools.ps1"],
            )
            self.assertTrue((payload / copied[0]).is_file())
            self.assertFalse(
                (payload / "config/windows/powershell/profile/kubectl-tools.ps1").exists()
            )


class ReplacementTests(unittest.TestCase):
    def test_unapproved_overwrite_preserves_existing_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            existing_dir = root / "bundle"
            existing_dir.mkdir()
            (existing_dir / "old.txt").write_text("old")
            staged_payload = root / "payload"
            staged_payload.mkdir()
            (staged_payload / "new.txt").write_text("new")
            staged_archive = root / "staged.tar.gz"
            staged_archive.write_text("new archive")
            staged_checksum = root / "staged.sha256"
            staged_checksum.write_text("new checksum")
            archive = root / "bundle.tar.gz"
            archive.write_text("old archive")
            checksum = root / "bundle.tar.gz.sha256"
            checksum.write_text("old checksum")
            stage = root / "stage"
            stage.mkdir()

            with self.assertRaisesRegex(FileExistsError, "without approval"):
                commit_distribution(
                    staged_payload,
                    staged_archive,
                    staged_checksum,
                    existing_dir,
                    archive,
                    checksum,
                    stage,
                    False,
                    "1.0.0",
                    "1.0.0",
                )
            self.assertEqual((existing_dir / "old.txt").read_text(), "old")
            self.assertEqual(archive.read_text(), "old archive")
            self.assertEqual(checksum.read_text(), "old checksum")

    def test_approved_overwrite_replaces_the_full_distribution(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            existing_dir = root / "bundle"
            existing_dir.mkdir()
            (existing_dir / "old.txt").write_text("old")
            staged_payload = root / "payload"
            staged_payload.mkdir()
            (staged_payload / "new.txt").write_text("new")
            staged_archive = root / "staged.tar.gz"
            staged_archive.write_text("new archive")
            staged_checksum = root / "staged.sha256"
            staged_checksum.write_text("new checksum")
            archive = root / "bundle.tar.gz"
            archive.write_text("old archive")
            checksum = root / "bundle.tar.gz.sha256"
            checksum.write_text("old checksum")
            stage = root / "stage"
            stage.mkdir()

            commit_distribution(
                staged_payload,
                staged_archive,
                staged_checksum,
                existing_dir,
                archive,
                checksum,
                stage,
                True,
                "1.0.0",
                "1.0.0",
            )
            self.assertFalse((existing_dir / "old.txt").exists())
            self.assertEqual((existing_dir / "new.txt").read_text(), "new")
            self.assertEqual(archive.read_text(), "new archive")
            self.assertEqual(checksum.read_text(), "new checksum")


class ScpDeliveryTests(unittest.TestCase):
    def test_scp_installs_verified_bundle_and_keeps_previous_directory(self):
        with tempfile.TemporaryDirectory() as temporary:
            archive = Path(temporary) / "mack-macos-arm64-v0.1.2.tar.gz"
            archive.write_bytes(b"archive")
            with patch("build.subprocess.run") as run:
                deliver_scp(archive, "a" * 64, "mack")

            self.assertEqual(run.call_count, 2)
            upload = run.call_args_list[0].args[0]
            self.assertEqual(upload[0], "scp")
            self.assertRegex(upload[-1], r"^mack:~/.mcfg-upload-[0-9a-f]{32}\.tar\.gz$")
            command = run.call_args_list[1].args[0][-1]
            self.assertLess(command.index('test "$actual"'), command.index('tar -xzf'))
            self.assertIn('"$HOME/mcfg"', command)
            self.assertIn("mcfg.previous-", command)
            self.assertIn("configuremachine.sh", command)
            self.assertIn("BUILD-MANIFEST.json", command)

    def test_scp_prints_ssh_commands_that_run_the_configurator(self):
        with tempfile.TemporaryDirectory() as temporary:
            archive = Path(temporary) / "mack-macos-arm64-v0.1.2.tar.gz"
            archive.write_bytes(b"archive")
            with patch("build.subprocess.run"), patch("build.CONSOLE.print") as printed:
                deliver_scp(archive, "a" * 64, "ethan@192.168.8.24", "mack")
        output = "\n".join(str(call.args[0]) for call in printed.call_args_list if call.args)
        self.assertIn("ssh -t ethan@192.168.8.24 'bash ~/mcfg/configuremachine.sh --profile mack --apply'", output)
        self.assertIn("--profile mack --audit'", output)

    def test_remote_run_commands_reject_unsafe_values(self):
        self.assertEqual(remote_run_commands("mack", "mack")[0],
                         "ssh -t mack 'bash ~/mcfg/configuremachine.sh --profile mack --apply'")
        for target, profile in (("mack; rm -rf ~", "mack"), ("mack", "mack'x"), ("mack", "$(id)")):
            with self.subTest(target=target, profile=profile), self.assertRaises(ValueError):
                remote_run_commands(target, profile)


if __name__ == "__main__":
    unittest.main()
