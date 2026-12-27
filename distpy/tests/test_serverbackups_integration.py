"""MachineConfigs plan and bundle integration for the standalone ServerBackups project."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "distpy"))
import build  # noqa: E402
import sources  # noqa: E402


class ServerBackupsPlanTests(unittest.TestCase):
    def get_plan(self, profile_id):
        profile_path = ROOT / "profiles" / f"{profile_id}.json"
        profile = json.loads(profile_path.read_text(encoding="utf-8"))
        ids, definitions, reasons = build.resolve_machine_selections_with_sources(profile)
        plan = build.build_execution_plan(
            profile_id, "linux", ids, definitions, reasons, profile["identity"]["hostname"])
        return profile_path, ids, definitions, reasons, plan

    def test_golth_profile_contains_backup_desired_state_and_credentials_follow_importer(self):
        _, ids, _, _, plan = self.get_plan("golth")
        nodes = {node["id"]: node for node in plan["nodes"]}
        self.assertEqual(plan["platform"], "linux")
        self.assertTrue(any(node["kind"] == "systemd-unit-state" for node in plan["nodes"]))
        self.assertTrue({"package.python3", "package.restic", "serverbackups.runner",
                         "serverbackups.importer", "serverbackups.golth-policy",
                         "serverbackups.units", "serverbackups.golth-credentials"} <= set(ids))
        self.assertTrue({"serverbackups.golth-credentials", "serverbackups.golth-policy",
                         "serverbackups.router-credentials", "serverbackups.golth-timers"} <= set(ids))
        self.assertFalse(any("verified" in config_id for config_id in ids))
        self.assertNotIn("serverbackups.credentials", ids)
        router_credentials = nodes["serverbackups.router-credentials"]
        self.assertTrue(router_credentials["supported"])
        self.assertIn("onepassword.session", router_credentials["depends_on"])
        secure_spec = json.loads(router_credentials["args"][0])
        self.assertEqual(secure_spec["files"], {
            "private_key": "id_ed25519", "known_hosts": "known_hosts",
        })
        self.assertNotIn("private_key_value", json.dumps(router_credentials))
        repository_credentials = nodes["serverbackups.golth-credentials"]
        self.assertIn("serverbackups.importer", repository_credentials["depends_on"])
        self.assertTrue(repository_credentials["supported"])
        self.assertNotIn("repository_password", json.dumps(repository_credentials))
        repo_spec = json.loads(repository_credentials["args"][0])
        self.assertEqual(repo_spec["arguments"], ["--repository-id", "golth"])
        self.assertNotIn("serverbackups.credentials", nodes)
        restic = nodes["package.restic"]
        self.assertEqual(restic["minimum_version"], "0.14")
        onepassword_cli = nodes["package.onepassword-cli"]
        self.assertEqual(onepassword_cli["provider"], "apt")
        self.assertEqual(onepassword_cli["package"], "1password-cli")
        self.assertIn("package.gnupg", onepassword_cli["depends_on"])
        self.assertIn("package.gnupg", ids)
        self.assertEqual(nodes["package.samba-common-bin"]["verify"]["command"], "pdbedit --help")
        self.assertEqual(nodes["package.samba-common-bin"]["verify"]["files"], ["/usr/bin/pdbedit"])

    def test_golth_profile_enables_personal_and_new_timers_without_history_gate(self):
        _, _, _, _, plan = self.get_plan("golth")
        nodes = {node["id"]: node for node in plan["nodes"]}
        timers = json.loads(nodes["serverbackups.timers"]["args"][0])
        expected = {
            "serverbackups-personal-core.timer",
            "serverbackups-personal-archive.timer",
            "serverbackups-personal-reproducible.timer",
            "serverbackups-check@personal-core.timer",
            "serverbackups-full-check@personal-core.timer",
            "serverbackups-retention-personal-core.timer",
            "serverbackups-retention-personal-archive.timer",
            "serverbackups-retention-personal-reproducible.timer",
        }
        self.assertEqual(set(timers["enabled"]), expected)
        self.assertEqual(set(timers["active"]), expected)
        new_timers = json.loads(nodes["serverbackups.golth-timers"]["args"][0])
        self.assertEqual(nodes["serverbackups.golth-timers"]["kind"], "systemd-unit-state")
        self.assertEqual(set(new_timers["enabled"]), {
            "serverbackups-system-backup-golth.timer", "serverbackups-router-backup.timer",
            "serverbackups-check@golth-system.timer", "serverbackups-full-check@golth-system.timer",
            "serverbackups-retention-golth-system.timer", "serverbackups-retention-router-config.timer",
        })
        self.assertEqual(set(new_timers["active"]), set(new_timers["enabled"]))
        self.assertTrue({
            "serverbackups.golth-policy", "serverbackups.metrics-dropins",
            "serverbackups.router-staging-directory", "serverbackups.units",
            "serverbackups.golth-credentials", "serverbackups.router-credentials",
            "serverbackups.runner", "serverbackups.state-directory",
            "serverbackups.cache-directory", "serverbackups.lock-directory",
            "serverbackups.system-staging-directory",
        } <= set(nodes["serverbackups.golth-timers"]["depends_on"]))
        order = [node["id"] for node in plan["nodes"]]
        self.assertLess(order.index("serverbackups.metrics-directory"), order.index("serverbackups.units"))
        self.assertLess(order.index("serverbackups.units"), order.index("serverbackups.metrics-dropins"))
        self.assertLess(order.index("serverbackups.metrics-dropins"), order.index("serverbackups.timers"))

    def test_talos_profile_enables_timers_without_history_gate(self):
        _, ids, _, _, plan = self.get_plan("talos")
        nodes = {node["id"]: node for node in plan["nodes"]}
        self.assertTrue({"serverbackups.talos-policy", "serverbackups.talos-credentials",
                         "serverbackups.talos-timers"} <= set(ids))
        self.assertFalse(any("verified" in config_id for config_id in ids))
        self.assertIn("serverbackups.talos-policy", nodes)
        self.assertIn("serverbackups.talos-credentials", nodes)
        self.assertIn("serverbackups.system-staging-directory", nodes)
        self.assertIn("serverbackups.cache-directory", nodes)
        self.assertIn("serverbackups.lock-directory", nodes)
        self.assertEqual(
            json.loads(nodes["serverbackups.talos-credentials"]["args"][0])["state_directory"],
            "/etc/serverbackups/repositories/talos",
        )
        timer_state = json.loads(nodes["serverbackups.talos-timers"]["args"][0])
        self.assertEqual(nodes["serverbackups.talos-timers"]["kind"], "systemd-unit-state")
        self.assertEqual(set(timer_state["enabled"]), {
            "serverbackups-system-backup-talos.timer", "serverbackups-check@talos-system.timer",
            "serverbackups-full-check@talos-system.timer", "serverbackups-retention-talos-system.timer",
        })
        self.assertTrue({
            "serverbackups.talos-policy", "serverbackups.metrics-dropins",
            "serverbackups.system-staging-directory", "serverbackups.units",
            "serverbackups.talos-credentials", "serverbackups.runner",
            "serverbackups.state-directory", "serverbackups.cache-directory",
            "serverbackups.lock-directory",
        } <= set(nodes["serverbackups.talos-timers"]["depends_on"]))
        self.assertFalse(any("expire" in unit or "prune" in unit for unit in timer_state["units"]))

    def test_golth_and_talos_generated_linux_distributions(self):
        profiles = ("golth", "talos")
        with tempfile.TemporaryDirectory() as temporary:
            temp = Path(temporary)
            external = temp / "external"
            (external / "AgentConfigs").mkdir(parents=True)
            (external / "AgentConfigs/AGENTS.md").write_text("fixture")
            (external / "ServerBackups/config").mkdir(parents=True)
            (external / "ServerBackups/deploy").mkdir(parents=True)
            (external / "ServerBackups/serverbackups.py").write_text("# runner fixture\n")
            (external / "ServerBackups/import_repository.py").write_text("# importer fixture\n")
            (external / "ServerBackups/config/golth-policy.json").write_text('{"repositories":{}}')
            (external / "ServerBackups/config/talos-policy.json").write_text('{"repositories":{}}')
            unit_ids = build.load_configuration_catalogs()[0]["serverbackups.units"]["linux"]["units"]
            for name in unit_ids:
                (external / "ServerBackups/deploy" / name).write_text("[Unit]\n")
            for profile_id in profiles:
                profile_path, ids, definitions, reasons, _ = self.get_plan(profile_id)
                payload = temp / profile_id
                payload.mkdir()
                with patch.object(sources, "resolve_root", return_value=external):
                    build.copy_bundle_sources(
                        payload, profile_id, profile_path, "linux", ids, definitions, reasons,
                    )
                plan = json.loads((payload / "execution-plan.json").read_text(encoding="utf-8"))
                nodes = {node["id"]: node for node in plan["nodes"]}
                self.assertEqual(plan["platform"], "linux")
                self.assertTrue(nodes["serverbackups.metrics-dropins"]["supported"])
                self.assertIn("platforms/linux/consumers/system-config.py",
                              {path.relative_to(payload).as_posix()
                               for path in payload.rglob("system-config.py")})
                self.assertEqual(
                    nodes["serverbackups.golth-policy" if profile_id == "golth"
                         else "serverbackups.talos-policy"]["args"][0].split("/")[-1],
                    "golth-policy.json" if profile_id == "golth" else "talos-policy.json",
                )
                self.assertLess(
                    [node["id"] for node in plan["nodes"]].index("serverbackups.units"),
                    [node["id"] for node in plan["nodes"]].index("serverbackups.metrics-dropins"),
                )

    def test_bundle_contains_only_bundled_external_files_and_no_secret_payload(self):
        profile_path, ids, definitions, reasons, _ = self.get_plan("golth")
        with tempfile.TemporaryDirectory() as temporary:
            temp = Path(temporary)
            external = temp / "external"
            (external / "AgentConfigs").mkdir(parents=True)
            (external / "AgentConfigs/AGENTS.md").write_text("fixture")
            (external / "ServerBackups/config").mkdir(parents=True)
            (external / "ServerBackups/deploy").mkdir(parents=True)
            (external / "ServerBackups/serverbackups.py").write_text("# runner fixture\n")
            (external / "ServerBackups/import_repository.py").write_text("# importer fixture\n")
            (external / "ServerBackups/config/golth-policy.json").write_text('{"repositories":{}}')
            unit_names = (
                "serverbackups-backup@.service", "serverbackups-check@.service",
                "serverbackups-maintenance@.service", "serverbackups-maintenance@.timer",
                "serverbackups-full-check@.service", "serverbackups-full-check@.timer",
                "serverbackups-check@.timer",
                "serverbackups-router-backup.service", "serverbackups-router-backup.timer",
                "serverbackups-system-backup@.service", "serverbackups-system-backup-golth.timer",
                "serverbackups-system-backup-talos.timer",
                "serverbackups-retention-personal-core.timer",
                "serverbackups-retention-personal-archive.timer",
                "serverbackups-retention-personal-reproducible.timer",
                "serverbackups-retention-golth-system.timer",
                "serverbackups-retention-router-config.timer",
                "serverbackups-retention-talos-system.timer",
                "serverbackups-personal-archive.timer", "serverbackups-personal-core.timer",
                "serverbackups-personal-reproducible.timer",
            )
            for name in unit_names:
                (external / "ServerBackups/deploy" / name).write_text("[Unit]\n")
            payload = temp / "payload"
            payload.mkdir()
            with patch.object(sources, "configured_root", return_value=external):
                groups = build.external_groups(build.external_inputs(ids, definitions, "linux"), definitions, "linux")
                reviewed = build.external.run(groups, self.assertTrue)
                staged = build.external.run(groups, self.assertTrue, payload=payload, approved=reviewed)
                build.copy_bundle_sources(
                    payload, "golth", profile_path, "linux", ids, definitions, reasons,
                    staged_external={key: names for group in staged.values()
                                     for key, names in group["paths"].items()},
                )
                provenance = build.external.provenance(reviewed)
            for relative in (
                "external/scripts/ServerBackups/serverbackups.py",
                "external/scripts/ServerBackups/import_repository.py",
                "external/scripts/ServerBackups/config/golth-policy.json",
                *[f"external/scripts/ServerBackups/deploy/{name}" for name in unit_names],
            ):
                self.assertTrue((payload / relative).is_file(), relative)
            plan = json.loads((payload / "execution-plan.json").read_text(encoding="utf-8"))
            dropin_node = next(node for node in plan["nodes"]
                               if node["id"] == "serverbackups.metrics-dropins")
            self.assertEqual(plan["platform"], "linux")
            self.assertEqual(dropin_node["kind"], "systemd-dropins")
            self.assertTrue(dropin_node["supported"])
            self.assertEqual(dropin_node["elevation"], "sudo-per-operation")
            self.assertIn("platforms/linux/consumers/system-config.py", {
                path.relative_to(payload).as_posix() for path in payload.rglob("system-config.py")
            })
            plan_text = (payload / "execution-plan.json").read_text(encoding="utf-8")
            self.assertNotIn("secret_access_key", plan_text)
            self.assertNotIn("repository_password", plan_text)
            self.assertNotIn("Z:\\Prog\\Scripts", plan_text)
            self.assertNotIn("credential-fixture", plan_text)
            source_records = next(entry for entry in provenance if entry["root"] == "scripts")["files"]
            self.assertEqual(
                {entry["path"] for entry in source_records},
                {
                    "external/scripts/ServerBackups/serverbackups.py",
                    "external/scripts/ServerBackups/import_repository.py",
                    "external/scripts/ServerBackups/config/golth-policy.json",
                    *[f"external/scripts/ServerBackups/deploy/{name}" for name in unit_names],
                },
            )
            for record in source_records:
                self.assertEqual(
                    record["sha256"], build.file_hash(payload / record["path"]),
                )


if __name__ == "__main__":
    unittest.main()
