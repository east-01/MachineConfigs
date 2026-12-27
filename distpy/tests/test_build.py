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
    build_execution_plan,
    build_readiness_table,
    load_configuration_catalogs,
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

# Archived machine profiles kept as test fixtures (see fixtures/README.md).
FIXTURE_PROFILES = Path(__file__).resolve().parent / "fixtures" / "profiles"


def mack_plan():
    profile = json.loads((FIXTURE_PROFILES / "mack.json").read_text(encoding="utf-8"))
    config_ids, configs, config_sources = (
        resolve_machine_selections_with_sources(profile)
    )
    return build_execution_plan(
        "mack", "macos", config_ids, configs, config_sources,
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
        profile = json.loads((FIXTURE_PROFILES / "mack.json").read_text(encoding="utf-8"))
        config_ids, _ = resolve_machine_selections(profile)
        self.assertNotIn("package.wireguard", config_ids)
        self.assertIn("package.wireguard-tools", config_ids)
        self.assertIn("wireguard.talos-tunnel", config_ids)

    def test_independent_nodes_order_by_id_only(self):
        self.assertEqual(topological_order({
            "z.package": {"depends_on": []}, "a.config": {"depends_on": []},
        }), ["a.config", "z.package"])

    def test_configurations_precede_applications_unless_dependency_requires_otherwise(self):
        self.assertEqual(topological_order({
            "a.application": {"depends_on": [], "section": "Applications"},
            "z.configuration": {"depends_on": [], "section": "Configurations"},
            "needed.application": {"depends_on": [], "section": "Applications"},
            "dependent.configuration": {"depends_on": ["needed.application"], "section": "Configurations"},
        }), ["z.configuration", "a.application", "needed.application", "dependent.configuration"])

    def test_windows_profiles_select_the_windows_base_configurations(self):
        for name in ("winvm", "desktop"):
            profile = json.loads((ROOT / "profiles" / f"{name}.json").read_text(encoding="utf-8"))
            config_ids, _ = resolve_machine_selections(profile)
            with self.subTest(profile=name):
                for config_id in ("windows.powershell-execution-policy", "windows.clear-apps",
                                  "windows.disable-settings-sync", "mcfg.command", "mcfg.auto-resume"):
                    self.assertIn(config_id, config_ids)

    def test_mack_execution_plan_orders_the_mixed_pool(self):
        plan = mack_plan()
        ids = [node["id"] for node in plan["nodes"]]
        self.assertEqual(plan["platform"], "macos")
        self.assertEqual(plan["schema_version"], 3)
        self.assertTrue(all("type" not in node and "check" not in node for node in plan["nodes"]))
        self.assertIn("package.wireguard-tools", ids)
        self.assertNotIn("package.wireguard", ids)
        position = ids.index
        self.assertLess(position("package.onepassword"), position("package.onepassword-cli"))
        self.assertLess(position("package.onepassword-cli"), position("onepassword.session"))
        self.assertLess(position("onepassword.session"), position("wireguard.talos-tunnel"))
        self.assertLess(position("wireguard.talos-tunnel"), position("wireguard.smb-path"))
        self.assertLess(position("wireguard.smb-path"), position("smb.storage"))
        by_id = {node["id"]: node for node in plan["nodes"]}
        self.assertEqual(
            set(by_id["smb.storage"]["depends_on"]),
            {"package.wireguard-tools", "wireguard.talos-tunnel",
             "onepassword.session", "wireguard.smb-path"},
        )
        self.assertTrue(by_id["wireguard.talos-tunnel"]["interactive"])
        self.assertTrue(by_id["ssh.authorized_keys"]["refresh_on_apply"])
        self.assertEqual(
            [member["id"] for member in by_id["shell.zsh-loader"]["members"]],
            ["zsh.example"],
        )
        self.assertEqual(by_id["package.xcode"]["url"], "https://developer.apple.com/xcode/")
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
        remote = by_id["ssh.remote-login"]
        self.assertEqual(remote["kind"], "remote-login")
        # Only an advisory prerequisite: password SSH must stay reachable even
        # when the 1Password-backed authorized_keys node is blocked.
        self.assertEqual(remote["depends_on"], ["filevault.unattended-boot"])
        filevault = by_id["filevault.unattended-boot"]
        self.assertTrue(filevault["advisory"])
        self.assertEqual(filevault["kind"], "filevault-unattended-boot")
        self.assertFalse(by_id["wireguard.smb-path"]["advisory"])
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
                    plan = build_execution_plan("t", platform, [config_id], configurations)
                    node = plan["nodes"][0]
                    self.assertEqual(node["kind"], kind)
                    self.assertFalse(node["supported"])
                    self.assertIn(f"no {platform} consumer", node["detail"])

    def test_mack_power_settings_args_come_from_the_macos_spec(self):
        by_id = {node["id"]: node for node in mack_plan()["nodes"]}
        power = by_id["power.always-on"]
        self.assertEqual(power["kind"], "power-settings")
        self.assertEqual(power["args"], ["sleep=0", "womp=1", "autorestart=1"])
        self.assertEqual(power["depends_on"], [])
        self.assertEqual(power["elevation"], "sudo-per-operation")

    def test_power_settings_reject_unknown_names_and_bad_values(self):
        for settings in ({"hibernatemode": 3}, {"sleep": "never"}, {"sleep": True}, {}):
            with self.subTest(settings=settings):
                with self.assertRaises(ValueError):
                    build_execution_plan(
                        "t", "macos", ["power.x"],
                        {"power.x": {"macos": {"kind": "power-settings", "settings": settings}}},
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
            "test", "linux", ["ssh.config"],
            {"ssh.config": {"linux": {"kind": "ssh-config", "source": {"type": "repo-file", "path": "ssh/extended.conf"}}}},
        )
        node = plan["nodes"][0]
        self.assertFalse(node["supported"])
        self.assertIn("no linux consumer", node["detail"])

    def test_mack_bundle_contains_execution_plan_and_shared_runner(self):
        profile_path = FIXTURE_PROFILES / "mack.json"
        profile = json.loads(profile_path.read_text(encoding="utf-8"))
        config_ids, configs, config_sources = (
            resolve_machine_selections_with_sources(profile)
        )
        with tempfile.TemporaryDirectory() as temporary:
            payload = Path(temporary) / "payload"
            payload.mkdir()
            copy_bundle_sources(
                payload, "mack", profile_path, "macos", config_ids, configs,
                config_sources,
            )
            plan = json.loads((payload / "execution-plan.json").read_text(encoding="utf-8"))
            self.assertEqual(plan, dict(mack_plan(), extfd_version="0.2.1", complete_selection=True))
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
        config_table = build_selection_tables(
            ["package.rustdesk", "powershell.base64-tools"],
            {
                "package.rustdesk": {"windows": {"kind": "package", "provider": "chocolatey", "package": "rustdesk"}},
                "powershell.base64-tools": {
                    "windows": {
                        "kind": "powershell-profile-snippet",
                        "source": {"type": "repo-file", "path": "windows/powershell/profile/base64-tools.ps1"},
                    }
                }
            },
            {
                "package.rustdesk": ["direct profile include", "remote-access"],
                "powershell.base64-tools": ["windows-powershell-workstation"],
            },
            "windows",
        )
        self.assertEqual(
            list(zip(*(column._cells for column in config_table.columns))),
            [("Applications", "package.rustdesk", "direct profile include, remote-access", "package", "rustdesk"), (
                "Configurations",
                "powershell.base64-tools",
                "windows-powershell-workstation",
                "powershell-profile-snippet",
                "repo-file: windows/powershell/profile/base64-tools.ps1",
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

    def test_profile_configuration_include_and_exclude_fields_resolve(self):
        profile = {
            "identity": {"operating_system": "windows"},
            "configuration_includes": ["powershell.history-tools"],
            "configuration_groups": ["windows-powershell-workstation"],
            "configuration_excludes": ["powershell.kubectl-tools"],
        }
        config_ids, _ = resolve_machine_selections(profile)
        self.assertEqual(set(config_ids), {
            "powershell.base64-tools", "powershell.history-tools",
            "powershell.terminal-tab-identity", "powershell.terminal-tab-identity-table",
            "shell.powershell-loader",
            "windows.powershell-execution-policy", "windows.clear-apps",
        })

    def test_windows_profile_catalog_and_groups_resolve(self):
        configurations, groups = load_configuration_catalogs()
        selected = resolve_selection(
            [],
            ["windows-powershell-workstation"],
            [],
            groups,
            set(configurations),
        )
        self.assertTrue({"powershell.base64-tools", "powershell.kubectl-tools",
                         "powershell.terminal-tab-identity", "powershell.terminal-tab-identity-table"} <= set(selected))
        self.assertEqual(
            set(groups["windows-powershell-full-profile"]),
             {config_id for config_id, definition in configurations.items()
              if (definition.get("windows") or {}).get("kind") in {
                  "powershell-profile-snippet", "powershell-profile-loader"}},
        )
        for config_id, definition in configurations.items():
            if (definition.get("windows") or {}).get("kind") == "powershell-profile-snippet":
                source = ROOT / "config" / definition["windows"]["source"]["path"]
                self.assertTrue(source.is_file(), config_id)

    def test_localsend_is_in_core_for_windows_and_macos(self):
        configurations, groups = load_configuration_catalogs()
        self.assertIn("package.localsend", groups["core"])
        self.assertEqual(configurations["package.localsend"]["windows"]["package"], "LocalSend.LocalSend")
        self.assertEqual(configurations["package.localsend"]["windows"]["provider"], "winget")
        self.assertEqual(configurations["package.localsend"]["macos"]["package"], "localsend")
        self.assertEqual(configurations["package.localsend"]["macos"]["provider"], "homebrew-cask")

    def test_audacity_is_manual_verification_on_windows(self):
        configurations, _ = load_configuration_catalogs()
        self.assertNotIn("verify", configurations["package.audacity"]["windows"])

    def test_opencode_desktop_is_manual_and_roblox_checks_the_current_store_app(self):
        configurations, _ = load_configuration_catalogs()
        self.assertNotIn("verify", configurations["package.opencode"]["windows"])
        roblox = configurations["package.roblox"]["windows"]
        self.assertEqual(roblox["provider"], "manual")
        self.assertEqual(roblox["url"], "https://apps.microsoft.com/detail/9pmf91n3lz3m")
        self.assertEqual(roblox["verify"]["appx_family"], "ROBLOXCorporation.RobloxGDK_55nm5eh3cm0pr")

    def test_opencode_cli_is_verified_on_all_workstations_and_absent_from_servers(self):
        for name in ("desktop", "laptop", "mini", "winvm", "mack", "golth", "talos"):
            with self.subTest(profile=name):
                profile = json.loads((ROOT / "profiles" / f"{name}.json").read_text(encoding="utf-8"))
                platform = profile["identity"]["operating_system"]
                plan = build_execution_plan(name, platform, *resolve_machine_selections_with_sources(profile))
                nodes = {n["id"]: n for n in plan["nodes"]}
                if name in ("golth", "talos"):
                    self.assertNotIn("package.opencode-cli", nodes)
                    continue
                cli = nodes["package.opencode-cli"]
                self.assertIn("dev", cli["selected_via"])
                self.assertEqual(runner_providers.verification_argv(cli["verify"])[0], ["opencode", "--version"])
                if platform == "windows":
                    self.assertEqual((cli["provider"], cli["package"]), ("winget", "Anomaly.OpenCode"))
                    self.assertFalse(cli.get("elevated_install"))
                    self.assertEqual(nodes["package.opencode"]["package"], "Anomaly.OpenCode.Desktop")
                else:
                    self.assertEqual((cli["provider"], cli["package"]), ("homebrew-formula", "opencode"))

    def test_windows_workstations_select_paintdotnet(self):
        for name in ("laptop", "mini", "desktop", "winvm"):
            with self.subTest(profile=name):
                profile = json.loads((ROOT / "profiles" / f"{name}.json").read_text(encoding="utf-8"))
                selected, _ = resolve_machine_selections(profile)
                self.assertIn("package.paintdotnet", selected)

    def test_workstation_profiles_select_shared_ssh_setup(self):
        for name in ("laptop", "mini", "desktop", "winvm"):
            profile = json.loads((ROOT / "profiles" / f"{name}.json").read_text(encoding="utf-8"))
            with self.subTest(profile=name):
                self.assertIn("ssh", profile["configuration_groups"])
                selected, _ = resolve_machine_selections(profile)
                self.assertTrue({"ssh.remote-login", "ssh.authorized_keys", "ssh.config"} <= set(selected))
        mack = json.loads((ROOT / "profiles" / "mack.json").read_text(encoding="utf-8"))
        selected, _ = resolve_machine_selections(mack)
        self.assertTrue({"ssh.remote-login", "ssh.authorized_keys", "ssh.config"} <= set(selected))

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
                profile = json.loads(profile_path.read_text(encoding="utf-8"))
                profile["configuration_includes"] = [config_id]
                config_ids, effective, sources = resolve_machine_selections_with_sources(profile)
                copy_bundle_sources(
                    payload,
                    "test-profile",
                    profile_path,
                    platform,
                    config_ids,
                    effective,
                    sources,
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


class UnifiedCatalogTests(unittest.TestCase):
    def resolve(self, definitions, includes=None, groups=None, excludes=None, platform="windows"):
        profile = {
            "identity": {"operating_system": platform},
            "configuration_includes": includes or [],
            "configuration_groups": ["g"] if groups else [],
            "configuration_excludes": excludes or [],
        }
        with patch("build.load_configuration_catalogs", return_value=(definitions, {"g": groups or []})):
            return resolve_machine_selections_with_sources(profile)

    def test_requires_closure_and_sources(self):
        definitions = {
            "ssh.keys": {"windows": {"kind": "future", "requires": ["onepassword.session"],
                                    "source": {"type": "onepassword-field", "vault": "v", "item": "i", "field": "f"}}},
            "onepassword.session": {"windows": {"kind": "onepassword-session", "requires": ["package.cli"]}},
            "package.cli": {"windows": {"kind": "package", "provider": "winget", "package": "Vendor.Cli",
                                       "requires": ["package.desktop"]}},
            "package.desktop": {"windows": {"kind": "package", "provider": "winget", "package": "Vendor.Desktop"}},
        }
        ids, effective, sources = self.resolve(definitions, ["ssh.keys"])
        self.assertEqual(set(ids), set(definitions))
        self.assertEqual(sources["onepassword.session"], ["configuration ssh.keys"])
        plan = build_execution_plan("t", "windows", ids, effective, sources)
        self.assertEqual([node["id"] for node in plan["nodes"]],
                         ["package.desktop", "package.cli", "onepassword.session", "ssh.keys"])
        check = plan["nodes"][2]
        self.assertTrue(check["live_testable"] and check["interactive"])
        self.assertFalse(plan["nodes"][0]["reapply_on_failed"])
        for node in plan["nodes"]:
            for trait in ("live_testable", "reapply_on_failed", "replace_on_drift", "section",
                          "interactive", "elevation", "refresh_on_apply", "advisory"):
                self.assertIn(trait, node)

    def test_unison_windows_requires_external_identity_and_agent(self):
        definitions = {
            "package.unison": {"windows": {"kind": "package", "provider": "winget", "package": "Vendor.Unison"}},
            "ssh.identity": {"windows": {
                "kind": "ssh-identity", "mode": "existing", "identity": "id_ed25519",
                "comment": "mulle@winvm",
                "source": {"type": "external-file", "root": "machine-secrets", "path": "sshkeys/winvm"},
                "source_path": "sshkeys/winvm",
            }},
            "ssh.agent": {"windows": {"kind": "ssh-agent", "identity": "id_ed25519",
                                      "requires": ["ssh.identity"]}},
            "ssh.config": {"windows": {"kind": "ssh-config",
                                       "source": {"type": "repo-file", "path": "ssh/extended.conf"}}},
            "unison.unattended": {"windows": {"kind": "unison-hub-login", "hub": "golth",
                                              "requires": ["package.unison", "ssh.config", "ssh.agent"]}},
        }
        ids, effective, sources = self.resolve(definitions, ["unison.unattended"])
        plan = build_execution_plan("test", "windows", ids, effective, sources)
        by_id = {node["id"]: node for node in plan["nodes"]}
        self.assertEqual(by_id["ssh.identity"]["args"],
                         ["existing", "external/machine-secrets/sshkeys/winvm", "id_ed25519", "mulle@winvm"])
        self.assertIn("ssh.identity", by_id["ssh.agent"]["depends_on"])
        self.assertIn("ssh.agent", by_id["unison.unattended"]["depends_on"])
        self.assertTrue(by_id["ssh.agent"]["interactive"])

    def test_generate_identity_does_not_require_packaging_external_keys(self):
        definitions = {
            "ssh.identity": {"windows": {
                "kind": "ssh-identity", "mode": "generate", "identity": "id_ed25519",
                "comment": "mulle@winvm",
                "source": {"type": "external-file", "root": "machine-secrets", "path": "sshkeys/winvm"},
            }},
        }
        ids, effective, sources = self.resolve(definitions, ["ssh.identity"])
        plan = build_execution_plan("test", "windows", ids, effective, sources)
        self.assertEqual(plan["nodes"][0]["args"], ["generate", "", "id_ed25519", "mulle@winvm"])

    def test_cycles_unknown_and_exclusion_conflicts(self):
        for dependencies, excludes, message in (
            (["a.config"], [], "cycle"), (["unknown.config"], [], "Unknown"),
            (["b.config"], ["b.config"], "explicitly excluded"),
        ):
            definitions = {
                "a.config": {"windows": {"kind": "future", "requires": dependencies}},
                "b.config": {"windows": {"kind": "future"}},
            }
            with self.subTest(dependencies=dependencies), self.assertRaisesRegex(ValueError, message):
                self.resolve(definitions, ["a.config"], excludes=excludes)

    def test_missing_os_for_direct_and_group_package_and_configuration(self):
        for identifier, kind in (("package.x", "package"), ("other.x", "future")):
            definitions = {identifier: {"macos": {"kind": kind}}}
            for via_group in (False, True):
                with self.subTest(identifier=identifier, group=via_group):
                    kwargs = {"groups": [identifier]} if via_group else {"includes": [identifier]}
                    with self.assertRaisesRegex(ValueError, rf"{identifier}.*windows.*configuration_excludes"):
                        self.resolve(definitions, **kwargs)
                    ids, _, _ = self.resolve(definitions, excludes=[identifier], **kwargs)
                    self.assertEqual(ids, [])

    def test_all_package_providers_and_traits(self):
        import build
        for platform, providers in build.PACKAGE_PROVIDERS.items():
            for provider in providers:
                spec = {"kind": "package", "provider": provider}
                spec.update({"url": "https://example.com/install"} if provider == "manual"
                            else {"package": "vendor-package"})
                definitions = {"package.x": {platform: spec}}
                ids = ["package.x"]
                if provider == "chocolatey":
                    spec["requires"] = ["package.chocolatey"]
                    definitions["package.chocolatey"] = {platform: {
                        "kind": "package", "provider": "winget", "package": "Chocolatey.Chocolatey"}}
                    ids.append("package.chocolatey")
                with self.subTest(platform=platform, provider=provider):
                    nodes = {node["id"]: node for node in build_execution_plan("t", platform, ids, definitions)["nodes"]}
                    node = nodes["package.x"]
                    self.assertEqual(node["provider"], provider)
                    self.assertEqual(node["interactive"], provider == "chocolatey")
                    self.assertEqual(node["elevation"], "uac-per-operation" if provider == "chocolatey" else "none")
                    self.assertNotIn("target", node)

    def test_package_and_explicit_requirement_validation(self):
        import build
        for spec in (
            {"kind": "package", "provider": "apt", "package": "x"},
            {"kind": "package", "provider": "winget"},
            {"kind": "package", "provider": "winget", "package": "x", "url": "https://example.com"},
            {"kind": "package", "provider": "manual", "url": "http://example.com"},
            {"kind": "package", "provider": "chocolatey", "package": "x"},
            {"kind": "future", "requires": {}},
            {"kind": "future", "source": {"type": "onepassword-field"}},
        ):
            with self.subTest(spec=spec), self.assertRaises(ValueError):
                build.validate_configuration_spec("windows", "package.x", spec)

    def test_verify_uses_runner_allowlist_and_filters_metadata(self):
        import build
        base = {"kind": "package", "provider": "winget", "package": "Vendor.X"}
        record = {"command": "x --version", "files": [r"%LOCALAPPDATA%\X\x.exe"],
                  "evidence": "https://example.com", "note": "Observed"}
        node = build_execution_plan("t", "windows", ["package.x"],
                                    {"package.x": {"windows": {**base, "verify": record}}})["nodes"][0]
        self.assertEqual(node["verify"], {key: record[key] for key in ("command", "files")})
        for record in (
            {}, {"command": "x --version"}, {"note": "No probe"},
            {"command": "x --version | evil", "note": "Unsafe"},
            {"files": ["relative.exe"], "note": "Unsafe"},
            {"command": "x --version", "note": "Old", "status": "verified"},
        ):
            with self.subTest(record=record), self.assertRaises(ValueError):
                build.validate_configuration_spec("windows", "package.x", {**base, "verify": record})

    def test_malformed_provider_package_urls_and_verify_control_characters(self):
        import build
        for provider in ([], {}, True, None):
            with self.subTest(provider=provider), self.assertRaises(ValueError):
                build.validate_configuration_spec("windows", "package.x", {
                    "kind": "package", "provider": provider, "package": "X"})
        for url in ("https://", "https:///install", "https://host:bad/install",
                    "https://host:65536/install", "https://host:/install",
                    "https://user:secret@example.com/install", "https://host/has space",
                    "https://host/\x1b[31m", "https://host/\n", "https://host\\bad/path"):
            for field in ("url", "evidence"):
                with self.subTest(url=url, field=field), self.assertRaises(ValueError):
                    spec = {"kind": "package", "provider": "manual", "url": "https://example.com"}
                    if field == "url":
                        spec["url"] = url
                    else:
                        spec["verify"] = {"command": "x --version", "evidence": url}
                    build.validate_configuration_spec("windows", "package.x", spec)
        for package in ("-help", " X", "X ", "X\n", "X\x00", "X\x7f"):
            with self.subTest(package=package), self.assertRaises(ValueError):
                build.validate_configuration_spec("windows", "package.x", {
                    "kind": "package", "provider": "winget", "package": package})
        for record in (
            {"command": "x\n--version", "note": "Observed"},
            {"command": "x --version", "note": "\x1b[31m"},
            {"files": ["/Applications/X\x7f.app"], "note": "Observed"},
        ):
            with self.subTest(record=record), self.assertRaises(ValueError):
                build.validate_configuration_spec("macos", "package.x", {
                    "kind": "package", "provider": "manual", "url": "https://example.com",
                    "verify": record,
                })

    def test_only_target_os_requirements_join_closure_and_self_edges_fail(self):
        definitions = {
            "a.config": {
                "windows": {"kind": "future", "requires": ["b.config"]},
                "macos": {"kind": "future", "requires": ["c.config"]},
            },
            "b.config": {"windows": {"kind": "future"}},
            "c.config": {"macos": {"kind": "future"}},
        }
        self.assertEqual(self.resolve(definitions, ["a.config"])[0], ["a.config", "b.config"])
        self.assertEqual(self.resolve(definitions, ["a.config"], platform="macos")[0], ["a.config", "c.config"])
        definitions["a.config"]["windows"]["requires"] = ["a.config"]
        with self.assertRaisesRegex(ValueError, "cycle"):
            build_execution_plan("t", "windows", ["a.config"], definitions)
        definitions["a.config"]["windows"]["requires"] = ["c.config"]
        with self.assertRaisesRegex(ValueError, r"c.config.*windows.*configuration a.config.*configuration_excludes"):
            self.resolve(definitions, ["a.config"])

    def test_test_profile_selection_is_exact_requires_closure(self):
        import build
        definitions = {
            "a.config": {"windows": {"kind": "future", "requires": ["package.x"]}},
            "package.x": {"windows": {"kind": "package", "provider": "winget", "package": "X"}},
            "extra.config": {"windows": {"kind": "future"}},
        }
        profile = {
            "identity": {"operating_system": "windows"},
            "test_profile_for": "a.config", "configuration_includes": ["a.config"],
        }
        with patch("build.load_configuration_catalogs", return_value=(definitions, {})):
            self.assertEqual(resolve_machine_selections(profile)[0], ["a.config", "package.x"])
            for changes in (
                {"configuration_includes": ["a.config", "extra.config"]},
                {"configuration_excludes": ["a.config"]},
                {"test_profile_for": []},
                {"test_profile_for": ["a.config", "a.config"]},
            ):
                with self.subTest(changes=changes), self.assertRaises(ValueError):
                    resolve_machine_selections({**profile, **changes})
        with self.assertRaisesRegex(ValueError, "plus requirements"):
            build.validate_test_profile_selection(profile, ["a.config", "package.x", "extra.config"], definitions)

    def test_common_verify_is_shallowly_replaced(self):
        from build import apply_configuration_layers
        record = {"command": "x --version", "note": "common"}
        replacement = {"files": [r"C:\X\x.exe"], "note": "OS"}
        merged = apply_configuration_layers({"package.x": {"common": {"verify": record},
            "windows": {"kind": "package", "verify": replacement},
            "macos": {"kind": "package"}}}, {})
        self.assertEqual(merged["package.x"]["windows"]["verify"], replacement)
        self.assertEqual(merged["package.x"]["macos"]["verify"], record)

    def test_snippets_are_individual_and_loaders_derive_sorted_members(self):
        definitions = {
            "shell.zsh-loader": {"macos": {"kind": "zsh-profile-loader"}},
            **{identifier: {"macos": {"kind": "zsh-profile-snippet", "source": {"type": "repo-file", "path": source}, "order": order,
                                      "requires": ["shell.zsh-loader"]}}
               for identifier, source, order in (("zsh.z", "z.zsh", 1), ("zsh.b", "b.zsh", 0),
                                                  ("zsh.a", "a.zsh", 0))},
        }
        ids, effective, sources = self.resolve(definitions, ["zsh.z", "zsh.a", "zsh.b"], platform="macos")
        nodes = {node["id"]: node for node in build_execution_plan("t", "macos", ids, effective, sources)["nodes"]}
        self.assertEqual(set(nodes), set(definitions))
        self.assertEqual(nodes["shell.zsh-loader"]["members"], [
            {"id": "zsh.a", "source": "config/a.zsh", "order": 0},
            {"id": "zsh.b", "source": "config/b.zsh", "order": 0},
            {"id": "zsh.z", "source": "config/z.zsh", "order": 1},
        ])
        self.assertEqual(nodes["zsh.a"]["args"], ["config/a.zsh", "0"])
        self.assertTrue(nodes["zsh.a"]["replace_on_drift"])
        self.assertTrue(nodes["zsh.a"]["refresh_on_apply"])
        self.assertFalse(nodes["shell.zsh-loader"]["replace_on_drift"])
        plan = build_execution_plan("t", "macos", ["shell.zsh-loader"], definitions)
        self.assertEqual(plan["nodes"][0]["members"], [])
        self.assertNotIn("aliases", plan)

    def test_ssh_config_refreshes_to_adopt_unrecorded_matching_files(self):
        for platform in ("macos", "windows"):
            node = build_execution_plan("t", platform, ["ssh.config"], {
                "ssh.config": {platform: {"kind": "ssh-config", "source": {"type": "repo-file", "path": "ssh/extended.conf"}}},
            })["nodes"][0]
            self.assertTrue(node["refresh_on_apply"])
            self.assertTrue(node["replace_on_drift"])

    def test_catalog_globs_duplicate_groups_and_ids(self):
        import build
        import yaml
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            configs, groups = root / "catalog/configs", root / "catalog/groups"
            nested = configs / "profiles"
            nested.mkdir(parents=True)
            groups.mkdir()
            (configs / "one.yaml").write_text(yaml.safe_dump({"configurations": {"a.config": {"windows": {"kind": "future"}}}}))
            nested_catalog = nested / "two.yaml"
            nested_catalog.write_text("configurations:\n  b.config:\n    windows:\n      kind: future\n")
            (groups / "one.yaml").write_text("g: [a.config]\n")
            (groups / "two.yaml").write_text("h: [b.config]\n")
            with patch.object(build, "ROOT", root):
                definitions, loaded_groups = load_configuration_catalogs()
                self.assertEqual(set(definitions), {"a.config", "b.config"})
                self.assertEqual(loaded_groups, {"g": ["a.config"], "h": ["b.config"]})
                (groups / "two.yaml").write_text("g: [a.config]\n")
                with self.assertRaisesRegex(ValueError, "Group names"):
                    load_configuration_catalogs()
                (groups / "two.yaml").unlink()
                nested_catalog.write_text((configs / "one.yaml").read_text())
                with self.assertRaisesRegex(ValueError, "defined more than once"):
                    load_configuration_catalogs()
                nested_catalog.write_text("configurations:\n  invalid: {}\n")
                with self.assertRaisesRegex(ValueError, "dot"):
                    load_configuration_catalogs()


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
