"""Build real profile bundles and run their isolated, read-only JSON CLI."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import build


class MigrationIntegrationTests(unittest.TestCase):
    def test_winvm_selects_or_excludes_every_windows_configuration(self):
        # Every Windows configuration is a deliberate choice for the full VM:
        # selected, or named in configuration_excludes (hardware apps kept for
        # physical machines).
        profile_path = build.ROOT / "profiles/winvm.json"
        profile = json.loads(profile_path.read_text(encoding="utf-8"))
        configurations, _ = build.load_configuration_catalogs()
        windows_ids = {identifier for identifier, entry in configurations.items() if "windows" in entry}

        selected, _, _ = build.resolve_machine_selections_with_sources(profile)
        excluded = set(profile["configuration_excludes"])
        self.assertEqual(set(selected) | excluded, windows_ids)
        self.assertEqual(set(selected) & excluded, set())

    def test_every_profile_bundles_and_dry_runs_without_an_adapter(self):
        for profile_path in sorted((build.ROOT / "profiles").glob("*.json")):
            with self.subTest(profile=profile_path.stem), tempfile.TemporaryDirectory() as folder:
                profile = json.loads(profile_path.read_text(encoding="utf-8"))
                platform = profile["identity"]["operating_system"]
                ids, definitions, sources = build.resolve_machine_selections_with_sources(profile)
                payload = Path(folder) / "bundle"
                payload.mkdir()
                # External roots are build-host-specific; use test-owned payloads,
                # not the developer's scripts drive, for portable integration.
                external = Path(folder) / "external"
                (external / "unisonw").mkdir(parents=True)
                (external / "unisonw/unisonw.py").write_text("# test fixture\n")
                serverbackups = external / "ServerBackups"
                (serverbackups / "config").mkdir(parents=True)
                (serverbackups / "deploy").mkdir(parents=True)
                (serverbackups / "serverbackups.py").write_text("# test fixture\n")
                (serverbackups / "import_repository.py").write_text("# test fixture\n")
                for policy in ("golth-policy.json", "talos-policy.json"):
                    (serverbackups / "config" / policy).write_text('{"repositories":{}}\n')
                configuration_catalog, _ = build.load_configuration_catalogs()
                unit_names = configuration_catalog["serverbackups.units"]["linux"]["units"]
                for unit_name in unit_names:
                    (serverbackups / "deploy" / unit_name).write_text("[Unit]\n")
                secrets = Path(folder) / "machine-secrets" / "sshkeys"
                secrets.mkdir(parents=True)
                for key_folder in ("winvm", "desktop", "mini", "laptop"):
                    pair = secrets / key_folder
                    pair.mkdir()
                    (pair / "id_ed25519").write_bytes(b"not-a-real-key-test-fixture")
                    (pair / "id_ed25519.pub").write_text("ssh-ed25519 test-only fixture\n")
                documents = Path(folder) / "documents"
                (documents / "UnisonProfiles").mkdir(parents=True)
                (documents / "AgentConfigs").mkdir()
                (documents / "AgentConfigs/AGENTS.md").write_text("synthetic\n")
                (documents / "UnisonProfiles" / "sync.prf").write_text("# test fixture\n")
                wallpapers = Path(folder) / "wallpapers"
                wallpapers.mkdir()
                (wallpapers / "MountainWorld.jpg").write_bytes(b"test fixture")
                (wallpapers / "SolarSystem.png").write_bytes(b"test fixture")
                roots = {"schema_version": 1, "machines": {
                    build.socket.gethostname(): {"roots": {
                        "scripts": str(external),
                        "machine-secrets": str(Path(folder) / "machine-secrets"),
                        "documents": str(documents),
                        "wallpapers": str(wallpapers)}},
                    # An exporting target resolves its store by its own hostname.
                    profile["identity"]["hostname"] + ("-target" if profile["identity"]["hostname"].lower()
                                                       == build.socket.gethostname().lower() else ""):
                        {"roots": {"machine-secrets": str(Path(folder) / "machine-secrets")}}}}
                with patch("sources.load_roots", return_value=roots):
                    build.copy_bundle_sources(
                        payload, profile["id"], profile_path, platform, ids, definitions, sources)
                plan = json.loads((payload / "execution-plan.json").read_text(encoding="utf-8"))
                self.assertEqual(plan["schema_version"], 3)
                self.assertEqual({node["id"] for node in plan["nodes"]}, set(ids))
                self.assertTrue((payload / "platforms/shared/runner/state.py").is_file())
                self.assertEqual((payload / "config/shared/mcfg.py").is_file(), "mcfg.command" in ids)
                seen = set()
                for node in plan["nodes"]:
                    self.assertNotIn("type", node)
                    self.assertIn(".", node["id"])
                    self.assertNotIn(":", node["id"])
                    self.assertLessEqual(set(node["depends_on"]), seen)
                    self.assertLessEqual(set(node.get("verify", {})), {"command", "files", "appx_family"})
                    seen.add(node["id"])
                for removed in ("apps", "application-groups.yaml", "configuration-groups.yaml",
                                "verification.yaml", "launch-targets.yaml"):
                    self.assertFalse((payload / "catalog" / removed).exists(), removed)
                # A dry-run must not load an OS adapter, even on a different host.
                adapter = payload / "platforms" / platform / "adapter.py"
                adapter.write_text("raise RuntimeError('dry-run loaded an adapter')\n", encoding="utf-8")
                result = subprocess.run(
                    [sys.executable, "-I", str(payload / "platforms/shared/configure.py"),
                     "--root", str(payload), "--profile", profile["id"], "--platform", platform,
                     "--dry-run", "--json", "--non-interactive"],
                    capture_output=True, text=True, encoding="utf-8", timeout=30)
                self.assertEqual(result.returncode, 0, result.stderr)
                document = json.loads(result.stdout)
                self.assertEqual(document["schema_version"], 5)
                self.assertEqual(document["mode"], "dry-run")
                self.assertIsNone(document["converged"])
                self.assertEqual({node["id"] for node in document["nodes"]}, set(ids))
                self.assertTrue(all("kind" in node and "type" not in node
                                    for node in document["nodes"]))

    def test_legacy_profile_fields_fail_instead_of_silently_losing_packages(self):
        profile = json.loads((Path(__file__).resolve().parent / "fixtures/profiles/mack.json").read_text(encoding="utf-8"))
        for key in ("application_groups", "application_includes", "application_excludes"):
            with self.subTest(key=key):
                stale = {**profile, key: []}
                with self.assertRaises(ValueError):
                    build.resolve_machine_selections_with_sources(stale)


if __name__ == "__main__":
    unittest.main()
