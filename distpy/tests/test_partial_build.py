"""Build into temporary directories, without consulting the real source shares."""
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
import os
import runpy
import subprocess
import sys
import tarfile
import tempfile
import textwrap
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "distpy"), str(ROOT / "platforms/shared")]
import build
import external
import sources
from runner import engine, report
from runner.model import BLOCKED, CONVERGED, FAILED, MISSING, UNSUPPORTED, WARNING, Result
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

    def distribution(self, profile, *flags):
        argv = ["build.py", "--profile", profile, "--version", build.VERSION_PATH.read_text().strip(),
                "--output-root", str(self.output), "--delivery", "finish", "--non-interactive", *flags]
        with patch.object(sys, "argv", argv), patch.object(sources, "configured_root",
                side_effect=lambda repo, root: self.base / root):
            return build.main()

    def laptop(self, *flags):
        return self.distribution("laptop", *flags)

    def test_unix_distributions_include_runtime_and_reviewed_privileged_inputs(self):
        from extfd_fixture import r
        scripts = self.base / "scripts/ServerBackups"
        (scripts / "deploy").mkdir(parents=True)
        (scripts / "config").mkdir()
        (scripts / "serverbackups.py").write_bytes(b"# test runner")
        (scripts / "import_repository.py").write_bytes(b"# test importer")
        (self.base / "documents/AgentConfigs").mkdir(parents=True)
        (self.base / "documents/AgentConfigs/AGENTS.md").write_bytes(b"fixture")
        for name in build.load_configuration_catalogs()[0]["serverbackups.units"]["linux"]["units"]:
            (scripts / "deploy" / name).write_bytes(b"[Unit]\n")
        for profile in ("mack", "golth", "talos"):
            with self.subTest(profile=profile):
                (scripts / "config" / (profile + "-policy.json")).write_bytes(b"{}")
                self.assertEqual(self.distribution(profile), 0, self.console.print.call_args)
                path, = self.output.glob(profile + "-*/BUILD-MANIFEST.json")
                plan = load_plan(path.parent / "execution-plan.json")
                r.validate_release(path.parent, plan)
                self.assertEqual(plan["complete_selection"], profile == "mack")
                self.assertIn("machineconfigs.scripts.extfd.shim", r.desired(plan, False))
                command = next(n for n in plan["nodes"] if n["id"] == "extfd.command")
                self.assertNotIn("runtime_source", command)
                if profile == "mack":
                    self.assertEqual(command["release_source"], "/Volumes/storage/Prog/Scripts/extfd")
                    continue
                self.assertNotIn("release_source", command)
                self.assertTrue((path.parent / "platforms/linux/consumers/approved.py").is_file())
                privileged = []
                for node in plan["nodes"]:
                    if r.scope("linux", node) == "system":
                        self.assertEqual(node["elevation"], "sudo-per-operation")
                        privileged.extend(r.system_requests(path.parent, node))
                self.assertIn("machineconfigs.serverbackups.policy", {req.rid for req in privileged})
                self.assertTrue(all(req.config["delivery"] in ("snapshot", "none") for req in privileged))
                if profile == "golth":
                    self.assertIn("machineconfigs.serverbackups.router-credentials.private_key", r.desired(plan, True))
                    agents = next(n for n in plan["nodes"] if n["id"] == "agents.configs")
                    self.assertEqual(agents["runtime_source"], "/srv/storage/Documents/AgentConfigs")
                    self.assertEqual(agents["destination"], "~/Documents/AgentConfigs")
                    self.assertNotIn("windows.clear-apps", agents["depends_on"])
                    self.check_approved_release(path)

    def check_approved_release(self, manifest):
        # Fake Linux host ownership and identity only. Verify the actual
        # distributed code, plan, operation allowlist and manifest digest.
        lookup = runpy.run_path(str(manifest.parent / "platforms/linux/consumers/approved.py"))["approved_node"]
        digest = hashlib.sha256(manifest.read_bytes()).hexdigest()
        host = SimpleNamespace(machine="x86_64", nodename="golth")
        real_stat = Path.stat
        def metadata(path, *args, **kwargs):
            if path == manifest.parent:
                return SimpleNamespace(st_mode=0o40700)
            return real_stat(path, *args, **kwargs)
        with patch.dict(lookup.__globals__, ROOT=manifest.parent, trusted=Mock()), \
                patch.object(os, "uname", create=True, return_value=host), patch.object(Path, "stat", metadata):
            self.assertEqual(lookup(digest, "serverbackups.runner")["kind"], "managed-file")
            with self.assertRaisesRegex(ValueError, "operation not approved"):
                lookup(digest, "agents.configs")
            with self.assertRaisesRegex(ValueError, "release mismatch"):
                lookup("0" * 64, "serverbackups.runner")
            host.nodename = "wrong"
            with self.assertRaisesRegex(ValueError, "machine mismatch"):
                lookup(digest, "serverbackups.runner")
            host.nodename = "golth"
            (manifest.parent / "platforms/linux/consumers/system-config.py").write_bytes(b"altered")
            with self.assertRaisesRegex(ValueError, "release content changed"):
                lookup(digest, "serverbackups.runner")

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
        files = {entry["path"] for entry in manifest["files"]}
        self.assertIn("platforms/windows/wireguard/EndpointNotifierTask.ps1", files)
        self.assertFalse(any(name.lower().endswith("start-wireguardendpointnotifier.js") for name in files))
        self.assertTrue(manifest["partial"])
        self.assertEqual(len(manifest["omitted_payloads"]), 7)
        self.assertIn("desktop.wallpaper", manifest["omitted_payloads"])
        self.assertFalse((path.parent / "external").exists())
        repeat = self.console.print.call_args.args[0]
        self.assertIn("-Offline", repeat)
        self.assertNotIn("-AllowPartial", repeat)

    def laptop_sources(self, settings=True):
        for path in ("wallpapers/MountainWorld.jpg", "scripts/unisonw/unisonw.py",
                      "machine-secrets/sshkeys/laptop/id_ed25519", "machine-secrets/sshkeys/laptop/id_ed25519.pub",
                      "machine-secrets/unison/laptop/config.ini", "documents/UnisonProfiles/sync.prf",
                      "documents/AgentConfigs/AGENTS.md", "documents/AgentConfigs/skills/tool/SKILL.md",
                      "documents/AgentConfigs/.git/index", "documents/AgentConfigs/skills/temp.tmp"):
            if not settings and path.endswith("/config.ini"):
                continue
            target = self.base / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"synthetic fixture")

    @unittest.skipUnless(os.name == "nt", "Windows laptop locations")
    def test_migration_without_optional_unison_export_preserves_all_evidence(self):
        from extfd_fixture import isolated, r
        sys.path.insert(0, str(ROOT / "platforms/windows"))
        import migrate_extfd
        self.laptop_sources(settings=False)
        self.assertEqual(self.laptop(), 0, self.console.print.call_args)
        path, = self.output.glob("*/BUILD-MANIFEST.json")
        payload = path.parent.rename(self.base / "mcfg")
        plan = load_plan(payload / "execution-plan.json")
        node = next(n for n in plan["nodes"] if n["id"] == "unison.settings")
        self.assertTrue(plan["complete_selection"])
        profile = self.base / ".unison/sync.prf"
        profile.parent.mkdir()
        profile.write_bytes(b"local only")
        profile.with_suffix(".prf.sha256").write_bytes(hashlib.sha256(profile.read_bytes()).hexdigest().encode())
        settings = self.base / "AppData/unisonw/config.ini"
        sidecar = settings.with_suffix(".ini.sha256")

        def snapshot():
            return {p: (p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).digest() if p.is_file() else None)
                    for p in self.base.rglob("*")}

        def preview():
            before = snapshot()
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = migrate_extfd.main(["--installed", "--dry-run", "--traceback"])
            self.assertEqual(before, snapshot())
            self.assertFalse((self.base / "Registry").exists())
            self.assertFalse((self.base / "State").exists())
            self.assertEqual(code, 1, err.getvalue())  # Other synthetic mappings have no sidecars.
            self.assertEqual(err.getvalue(), "")
            self.assertNotIn("local only", out.getvalue())
            rows = json.loads(out.getvalue())
            self.assertTrue(any(row["status"] == "would import" for row in rows))
            return next(row for row in rows if row["id"] == "machineconfigs.unison.settings")

        with isolated(self.base), patch.object(migrate_extfd.socket, "gethostname", return_value="Ethan-Laptop"):
            # Deployment still requires reviewed bytes; only migration distinguishes absence.
            with self.assertRaisesRegex(ValueError, "saved copy unavailable"):
                r.user_requests(payload, "windows", node)
            row = preview()
            self.assertEqual(row["status"], "not deployed")
            self.assertFalse(row["destination_present"] or row["sidecar_present"] or row["registered"])
            for writing in (False, True):
                before = snapshot()
                status = r.user_operation(payload, "windows", node, writing)
                self.assertEqual(status.status, WARNING, status.detail)
                self.assertEqual(before, snapshot())
            settings.parent.mkdir(parents=True)
            sidecar.write_bytes(b"0" * 64)
            self.assertEqual(preview()["status"], "unresolved; retained")
            self.assertEqual(r.user_operation(payload, "windows", node, True).status, MISSING)
            settings.write_bytes(b"local only")
            self.assertEqual(preview()["status"], "unresolved; retained")
            self.assertEqual(r.user_operation(payload, "windows", node, True).status, MISSING)
            self.assertEqual(settings.read_bytes(), b"local only")
            unlisted = payload / node["args"][0]
            unlisted.parent.mkdir(parents=True, exist_ok=True)
            unlisted.write_bytes(b"unreviewed")
            self.assertEqual(r.user_operation(payload, "windows", node, True).status, FAILED)
            with self.assertRaisesRegex(migrate_extfd.MigrationError, "unison.settings: .*unlisted file"):
                migrate_extfd.installed(payload)

    @unittest.skipUnless(os.name == "nt", "Windows laptop locations")
    def test_complete_laptop_archive_and_installed_migration_discovery(self):
        from extfd_fixture import isolated, r
        sys.path.insert(0, str(ROOT / "platforms/windows"))
        import migrate_extfd
        self.laptop_sources()
        self.assertEqual(self.laptop(), 0, self.console.print.call_args)
        path, = self.output.glob("*/BUILD-MANIFEST.json")
        payload = path.parent
        manifest = json.loads(path.read_bytes())
        self.assertFalse(manifest["partial"])
        plan = load_plan(payload / "execution-plan.json")
        r.validate_release(payload, plan)
        agents_node = next(n for n in plan["nodes"] if n["id"] == "agents.configs")
        command = next(n for n in plan["nodes"] if n["id"] == "extfd.command")
        self.assertEqual(command["release_source"], r"Z:\Prog\Scripts\extfd")
        self.assertNotIn("runtime_source", command)
        self.assertEqual(agents_node["probe_requires"], ["windows.clear-apps"])
        self.assertTrue((payload / "platforms/shared/runner/agentconfigs.py").is_file())
        self.assertTrue((payload / "platforms/shared/runner/opencode.py").is_file())
        client = next(n for n in plan["nodes"] if n["id"] == "opencode.agentconfigs")
        self.assertEqual(client["args"], [agents_node["destination"]])
        self.assertEqual(client["probe_requires"], ["agents.configs", "package.opencode-cli"])
        archive, = self.output.glob("*.tar.gz")
        self.assertEqual(hashlib.sha256(archive.read_bytes()).hexdigest(),
                         Path(str(archive) + ".sha256").read_text().split()[0])
        with tarfile.open(archive) as tar:
            for item in manifest["files"]:
                self.assertEqual(hashlib.sha256(tar.extractfile("./" + item["path"]).read()).hexdigest(),
                                 item["sha256"])
        agents = payload / "external/documents/AgentConfigs"
        self.assertTrue((agents / "skills/tool/SKILL.md").exists())
        self.assertFalse((agents / ".git").exists())
        self.assertFalse((agents / "skills/temp.tmp").exists())
        # Exercise the delivered CLI in a fresh interpreter. Permit only the
        # command node, stub PATH readiness, and redirect every storage root.
        harness = textwrap.dedent("""
            import os, sys
            from pathlib import Path
            root, home = map(Path, sys.argv[1:])
            sys.path.insert(0, str(root / 'platforms/shared'))
            from runner import cli
            from runner.adapter import Adapter
            from runner.model import Result, CONVERGED
            class Fixture(Adapter):
                platform = 'windows'
                def probe(self, node):
                    if node['id'] == 'path.machineconfigs-bin':
                        return Result(CONVERGED)
                    assert node['id'] == 'extfd.command'
                    return super().probe(node)
                def apply(self, node):
                    assert node['id'] == 'extfd.command'
                    return super().apply(node)
            def load(*args):
                from runner import resources
                resources.storage.roots = lambda system: (home / 'Registry', home / 'State')
                return Fixture(root)
            cli.load_adapter = load
            sys.exit(cli.main(['--root', str(root), '--platform', 'windows', '--profile', 'laptop',
                               '--only', 'extfd.command', '--apply', '--non-interactive', '--json'],
                              state_dir=home / 'journal'))
        """)
        home = self.base / "isolated user"
        def run():
            return subprocess.run([sys.executable, "-I", "-S", "-B", "-c", harness, str(payload), str(home)],
                                  env=dict(os.environ, PATH="", USERPROFILE=str(home), LOCALAPPDATA=str(home / "Local")),
                                  capture_output=True, text=True, timeout=30)
        done = run()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(json.loads(done.stdout)["converged"])
        self.assertTrue((home / "Local/MachineConfigs/bin/extfd.cmd").is_file())
        with isolated(self.base), patch.object(migrate_extfd.socket, "gethostname", return_value="Ethan-Laptop"):
            requests = migrate_extfd.installed(payload)
            self.assertIn("machineconfigs.unison.settings", {req.rid for req in requests})
            self.assertTrue(all(Path(req.config["destination"]).is_relative_to(self.base) for req in requests))
            self.assertTrue(all(row["status"] == "no sidecar" for row in migrate_extfd.migrate(requests, False)))
            self.assertFalse((self.base / "State").exists())
            settings = payload / "external/machine-secrets/unison/laptop/config.ini"
            settings.rename(settings.with_suffix(".held"))
            self.assertEqual(r.user_operation(payload, "windows", next(n for n in plan["nodes"]
                             if n["id"] == "unison.settings"), True).status, FAILED)
            with self.assertRaisesRegex(migrate_extfd.MigrationError, "unison.settings: .*manifest-listed file missing"):
                migrate_extfd.installed(payload)
            settings.with_suffix(".held").rename(settings)
        (payload / "config/shared/extfd/extfd.py").write_bytes(b"raise RuntimeError('executed unchecked bytes')")
        with self.assertRaisesRegex(ValueError, "unverified"):
            r.validate_release(payload, plan)
        refused = run()
        self.assertEqual(refused.returncode, 2)
        self.assertIn("unverified distribution file", refused.stderr)
        self.assertNotIn("executed unchecked bytes", refused.stderr)

    def test_unavailable_roots_and_runner(self):
        with patch.object(sources, "resolve_root", side_effect=AssertionError("reopened offline root")):
            self.assertEqual(self.laptop(), 2)
            self.assertFalse(self.output.exists())
            self.assertEqual(self.laptop("--allow-partial"), 0)
        manifest_path, = self.output.glob("*/BUILD-MANIFEST.json")
        payload = manifest_path.parent
        manifest = json.loads(manifest_path.read_text())
        missed = {"ssh.identity", "wireguard.talos-tunnel", "unison.settings",
                  "unison.profiles", "unison.wrapper", "desktop.wallpaper", "agents.configs"}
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

    def test_changed_bytes_after_review_cannot_replace_previous_build(self):
        folder = self.base / "wallpapers"
        folder.mkdir()
        image = folder / "MountainWorld.jpg"
        image.write_bytes(b"first")
        self.assertEqual(self.laptop("--allow-partial"), 0)
        manifest, = self.output.glob("*/BUILD-MANIFEST.json")
        before = manifest.read_bytes()
        original = external.run

        def change_after_review(*args, **kwargs):
            result = original(*args, **kwargs)
            if "payload" not in kwargs:
                image.write_bytes(b"other")
            return result

        with patch.object(external, "run", side_effect=change_after_review):
            self.assertEqual(self.laptop("--allow-partial", "--overwrite"), 2)
        self.assertIn("changed since review", str(self.console.print.call_args))
        self.assertEqual(manifest.read_bytes(), before)
        self.assertEqual((manifest.parent / "external/wallpapers/MountainWorld.jpg").read_bytes(), b"first")
        self.assertFalse(list(self.output.glob("*.stage-*")))

    def test_stalled_workers_report_progress_and_are_stopped_together(self):
        groups = {key: {"base": str(self.base), "tasks": {key + ".task": {}}} for key in ("one", "two")}
        progress = []
        for payload in (None, self.output):
            workers = [Mock(), Mock()]
            for worker in workers:
                worker.poll.return_value = None
            with patch.object(external, "subprocess") as processes, patch.object(external, "threading"), \
                    patch.object(external, "time") as clock, patch.object(external.queue, "Queue") as events:
                processes.Popen.side_effect = workers
                clock.monotonic.side_effect = [0, 0, 0, 5, 60]
                events.return_value.get.side_effect = external.queue.Empty
                with self.assertRaisesRegex(TimeoutError, r"one.task .*timed out after 60s"):
                    approved = {key: {"paths": {}} for key in groups} if payload else None
                    external.run(groups, progress.append, payload=payload, approved=approved)
            for worker in workers:
                worker.kill.assert_called_once()
        self.assertIn("Reviewing external files (5s), still working on: one.task, two.task", progress)
        self.assertIn("Copying external files (5s), still working on: one.task, two.task", progress)
