"""Explicit sources, external provenance and script consumers; isolated targets."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "distpy"))
sys.path.insert(0, str(ROOT / "platforms/shared"))
import build
import external
import sources
from runner.adapter import Adapter
from runner.model import CONVERGED, MISSING


class SourceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "config").mkdir()
        (self.root / "distpy").mkdir()
        self.external = self.root / "scripts"
        self.external.mkdir()
        self.mapping = {"schema_version": 1, "machines": {"Build-Host": {"roots": {"scripts": str(self.external)}}}}
        self.write_mapping()
        self.payload = self.root / "payload"
        self.hostname = patch("sources.socket.gethostname", return_value="build-HOST")
        self.hostname.start()
        self.addCleanup(self.hostname.stop)

    def write_mapping(self):
        (self.root / "distpy/source-roots.json").write_text(json.dumps(self.mapping))

    def test_file_types_and_secrets(self):
        for kind, base, prefix in (("repo-file", self.root / "config", "config"),
                                   ("external-file", self.external, "external/scripts")):
            (base / "tool.py").write_text("print('test')")
            source = {"type": kind, "path": "tool.py"}
            if kind == "external-file":
                source["root"] = "scripts"
            copied = sources.copy_source(self.root, source, self.payload)
            self.assertEqual(copied, [prefix + "/tool.py"])
            self.assertEqual((self.payload / copied[0]).read_text(), "print('test')")
        for kind, key in (("onepassword-field", "field"), ("onepassword-attachment", "attachment")):
            self.assertEqual(sources.copy_source(self.root, {"type": kind, "vault": "v", "item": "i", key: "x"}, self.payload), [])
        for bad in ("tool.py", {}, {"type": "unknown"}, {"type": []}, None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                sources.validate_source(bad)

    def test_paths_directory_caches_and_links(self):
        for path in ("../escape", "/absolute", "C:/drive", "a/../b", "a\\b", "a//b", "."):
            with self.subTest(path=path), self.assertRaises(ValueError):
                sources.validate_source({"type": "repo-file", "path": path})
        directory = self.root / "config/tree"
        (directory / "__pycache__").mkdir(parents=True)
        (directory / "__pycache__/x").write_text("ignore")
        (directory / "a.pyc").write_text("ignore")
        (directory / "a.py").write_text("keep")
        self.assertEqual(sources.copy_source(self.root, {"type": "repo-file", "path": "tree"}, self.payload), ["config/tree/a.py"])
        if os.name == "nt":
            result = subprocess.run(["cmd", "/c", "mklink", "/J", str(directory / "link"), str(self.external)], capture_output=True)
            self.assertEqual(result.returncode, 0)
        else:
            (directory / "link").symlink_to(self.external, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "Linked"):
            sources.source_files(self.root, {"type": "repo-file", "path": "tree"})

    def test_lookup_errors_only_for_external(self):
        (self.root / "config/a").write_text("ok")
        source = {"type": "external-file", "root": "scripts", "path": "a"}
        for machines in ({}, {"build-host": {"roots": {}}},
                         {"build-host": {"roots": {"scripts": str(self.root / "absent")}}}):
            self.mapping["machines"] = machines
            self.write_mapping()
            sources.copy_source(self.root, {"type": "repo-file", "path": "a"}, self.payload)
            with self.assertRaisesRegex(ValueError, "build-HOST.*scripts.*source-roots.json"):
                sources.source_files(self.root, source)

    def test_mapping_shape_not_existence(self):
        self.mapping["machines"]["Build-Host"]["roots"]["other"] = "/does/not/exist"
        self.write_mapping()
        sources.load_roots(self.root)
        for bad in ({"schema_version": 2, "machines": {}},
                    {"schema_version": 1, "machines": {}, "extra": 1},
                    {"schema_version": 1, "machines": {"a": {"roots": {"BAD": "x"}}}},
                    {"schema_version": 1, "machines": {"a": {"roots": {}}, "A": {"roots": {}}}}):
            self.mapping = bad
            self.write_mapping()
            with self.assertRaises(ValueError):
                sources.load_roots(self.root)

    def test_provenance_uses_bundled_hashes_no_local_paths(self):
        (self.external / "tool.py").write_bytes(b"script")
        definitions = {"tool.one": {"windows": {"source": {"type": "external-file", "root": "scripts", "path": "tool.py"}}}}
        progress = []
        with patch("build.ROOT", self.root):
            groups = build.external_groups({"tool.one": "scripts"}, definitions, "windows")
            reviewed = external.run(groups, progress.append)
            external.run(groups, progress.append, payload=self.payload, approved=reviewed)
            provenance = external.provenance(reviewed)
            external.verify_staged(provenance, [
                {"path": "external/scripts/tool.py", "sha256": build.file_hash(self.payload / "external/scripts/tool.py")}
            ])
        self.assertIn("Reviewing tool.one (scripts)", progress)
        self.assertIn("Copying tool.one (scripts)", progress)
        self.assertNotIn(str(self.external), str(progress))
        self.assertEqual(provenance[0]["state"], "not-a-git-checkout")
        self.assertEqual(provenance[0]["files"], [{"path": "external/scripts/tool.py", "sha256": hashlib.sha256(b"script").hexdigest()}])
        self.assertNotIn(str(self.external), json.dumps(provenance))

    def test_directory_checks_ancestors_once_and_checks_every_child(self):
        directory = self.external / "profiles"
        (directory / "more").mkdir(parents=True)
        for name in ("a", "b", "more/c", "more/d", "more/e"):
            (directory / name).write_text("fixture")
        task = {"source": {"type": "external-file", "root": "scripts", "path": "profiles"}}
        with patch.object(sources, "assert_unlinked", wraps=sources.assert_unlinked) as parents, \
                patch.object(sources, "reject_link", wraps=sources.reject_link) as checked, \
                patch.object(sources, "git_state", wraps=sources.git_state) as git:
            result = external.scan(self.external, {"sync.profiles": task}, self.assertTrue)
        parents.assert_called_once()
        git.assert_called_once()
        paths = [Path(call.args[0]) for call in checked.call_args_list]
        self.assertEqual(len(paths), len(set(paths)))
        self.assertTrue(set(directory.rglob("*")) <= set(paths))
        self.assertEqual(len(result["hashes"]), 5)

    def test_copy_rechecks_directory_membership_and_links_after_review(self):
        directory = self.external / "profiles"
        directory.mkdir()
        (directory / "a").write_text("fixture")
        task = {"source": {"type": "external-file", "root": "scripts", "path": "profiles"}}
        groups = {"scripts": {"base": str(self.external), "tasks": {"sync.profiles": task}}}
        approved = external.run(groups, self.assertTrue)
        (directory / "extra").write_text("unreviewed")
        with self.assertRaisesRegex(ValueError, "changed since review"):
            external.run(groups, self.assertTrue, payload=self.payload, approved=approved)
        self.assertFalse(self.payload.exists())
        (directory / "extra").unlink()
        outside = self.root / "outside"
        directory.rename(outside)
        if os.name == "nt":
            subprocess.run(["cmd", "/c", "mklink", "/J", str(directory), str(outside)],
                           check=True, capture_output=True)
        else:
            directory.symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "Linked"):
            external.run(groups, self.assertTrue, payload=self.payload, approved=approved)
        self.assertFalse(self.payload.exists())

    def test_export_worker_checks_only_named_files_and_refuses_incomplete_pair(self):
        spec = {"kind": "ssh-identity", "export": {"files": ["id", "id.pub"]},
                "source": {"type": "external-file", "root": "scripts", "path": "pair"}}
        definitions = {"ssh.identity": {"windows": spec}}
        with patch("build.ROOT", self.root):
            groups = build.external_groups({"ssh.identity": "scripts"}, definitions, "windows", before_export=True)
        empty = external.run(groups, self.assertTrue)
        self.assertEqual(empty["scripts"]["paths"], {"ssh.identity": []})
        pair = self.external / "pair"
        (pair / "backup").mkdir(parents=True)
        (pair / "backup/id").write_text("old fixture")
        (pair / "id").write_text("current fixture")
        with self.assertRaisesRegex(ValueError, "only partly exported"):
            external.run(groups, self.assertTrue)
        (pair / "id.pub").write_text("public fixture")
        with self.assertRaisesRegex(ValueError, "changed since review"):
            external.run(groups, self.assertTrue, payload=self.payload, approved=empty)
        reviewed = external.run(groups, self.assertTrue)
        self.assertEqual(set(reviewed["scripts"]["hashes"]), {"external/scripts/pair/id", "external/scripts/pair/id.pub"})
        self.assertNotIn("current fixture", json.dumps(reviewed))
        external.run(groups, self.assertTrue, payload=self.payload, approved=reviewed)
        self.assertFalse(list(self.payload.rglob("backup")))

    def test_bin_directory_requires_entry(self):
        directory = self.root / "config/tool"
        directory.mkdir()
        (directory / "main.py").write_text("pass")
        spec = {"windows": {"kind": "bin-script", "source": {"type": "repo-file", "path": "tool"}}}
        with patch("build.ROOT", self.root):
            with self.assertRaisesRegex(ValueError, "entry"):
                build.safe_copy_selected_config("tool.one", spec, "windows", self.payload)
            spec["windows"]["entry"] = "main.py"
            self.assertEqual(build.safe_copy_selected_config("tool.one", spec, "windows", self.payload), ["config/tool/main.py"])


class PlanTests(unittest.TestCase):
    def test_build_manifest_self_contained_external_payload(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            external = root / "script-source"
            (external / "unisonw").mkdir(parents=True)
            (external / "unisonw/unisonw.py").write_bytes(b"# portable fixture\n")
            secrets = root / "secret-source"
            (secrets / "sshkeys/desktop").mkdir(parents=True)
            (secrets / "sshkeys/desktop/id_ed25519").write_bytes(b"test-only private key fixture")
            (secrets / "sshkeys/desktop/id_ed25519.pub").write_text("ssh-ed25519 test-only-public-key fixture\n")
            mapping = {"schema_version": 1, "machines": {
                build.socket.gethostname(): {"roots": {
                    "scripts": str(external), "machine-secrets": str(secrets)}}}}
            argv = ["build.py", "--profile", "desktop-unison", "--version",
                    (ROOT / "VERSION").read_text().strip(), "--delivery", "finish",
                    "--non-interactive", "--output-root", str(root / "output")]
            fixture = Path(__file__).resolve().parent / "fixtures/profiles/desktop-unison.json"
            with patch.object(sys, "argv", argv), patch("sources.load_roots", return_value=mapping), \
                    patch("build.load_profiles", return_value={"desktop-unison": fixture}), patch("build.CONSOLE") as console:
                self.assertEqual(build.main(), 0)
            messages = [call.args[0] for call in console.print.call_args_list if call.args]
            titles = [getattr(message, "title", None) for message in messages]
            warning = titles.index("This bundle contains private keys")
            self.assertIn("Reviewing ssh.identity (machine-secrets)", messages[:warning])
            self.assertLess(warning, titles.index("External payload review"))
            self.assertIn("Copying ssh.identity (machine-secrets)", messages[warning:])
            self.assertNotIn("test-only private key fixture", str(messages))
            manifest_path = next((root / "output").glob("*/BUILD-MANIFEST.json"))
            manifest = json.loads(manifest_path.read_text())
            self.assertEqual(manifest["build_machine"], build.socket.gethostname())
            provenance = next(item for item in manifest["external_sources"] if item["root"] == "scripts")
            record = provenance["files"][0]
            self.assertEqual(record["path"], "external/scripts/unisonw/unisonw.py")
            self.assertEqual(record["sha256"], build.file_hash(manifest_path.parent / record["path"]))
            self.assertNotIn(str(external), manifest_path.read_text())
            self.assertFalse((manifest_path.parent / "distpy/source-roots.json").exists())

    def test_unison_group_all_platforms_and_path_first(self):
        for platform in build.PLATFORMS:
            profile = {"id": "test", "identity": {"operating_system": platform}, "configuration_groups": ["unison"]}
            if platform == "linux":
                profile["configuration_settings"] = {
                    "unison.wrapper": {"runtime_source": "/mnt/storage/Prog/Scripts/unisonw/unisonw.py"}}
            if platform != "windows":
                profile["configuration_includes"] = ["bash.example"]
            ids, definitions, reasons = build.resolve_machine_selections_with_sources(profile)
            nodes = {n["id"]: n for n in build.build_execution_plan("test", platform, ids, definitions, reasons)["nodes"]}
            self.assertTrue(all(n["supported"] for n in nodes.values()))
            self.assertIn("unison.unattended", nodes["unison.wrapper"]["depends_on"])
            if platform == "linux":
                self.assertNotIn("ssh.config", nodes)
            if platform != "windows":
                self.assertEqual(nodes["shell.bash-loader"]["members"][0]["id"], "path.machineconfigs-bin")
                self.assertEqual(nodes["shell.bash-loader"]["members"][1]["id"], "bash.example")
                self.assertIn('export PATH="$PATH":', nodes["path.machineconfigs-bin"]["path_members"][0]["content"])

    def test_invalid_fields_and_loader_requirement(self):
        for platform, spec in [
            ("windows", {"kind": "path-item", "directory": r"%TEMP%\bin"}),
            ("linux", {"kind": "path-item", "directory": "$HOME/bin"}),
            ("linux", {"kind": "path-item", "directory": "~/../bin"}),
            ("linux", {"kind": "path-item", "directory": "~/bin"}),
            ("windows", {"kind": "bin-script", "command": "Bad", "interpreter": "python", "source": {"type": "repo-file", "path": "a"}}),
            ("windows", {"kind": "bin-script", "command": "ok", "interpreter": "python", "source": {"type": "repo-file", "path": "a"}}),
            ("windows", {"kind": "unison-hub-login", "hub": "-bad"}),
        ]:
            with self.subTest(spec=spec), self.assertRaises(ValueError):
                build.build_execution_plan("t", platform, ["test.one"], {"test.one": {platform: spec}})

    def test_readiness_is_read_only_and_manual(self):
        adapter = Adapter(ROOT)
        node = {"kind": "unison-hub-login", "args": ["storage"]}
        for response, expected in (((0, "unison version 2.54.0", ""), CONVERGED),
                                   ((0, "2.51.5", ""), MISSING),
                                   ((255, "", "Permission denied"), MISSING),
                                   ((0, "unknown", ""), MISSING)):
            with patch("runner.adapter.process.capture", return_value=response) as capture:
                self.assertEqual(adapter.probe(node).status, expected)
                command = capture.call_args.args[0]
                self.assertIn("BatchMode=yes", command)
                self.assertIn("StrictHostKeyChecking=yes", command)
                self.assertIsNone(adapter.apply(node))

    def test_readiness_with_fake_ssh_executable(self):
        with tempfile.TemporaryDirectory() as directory:
            ssh = Path(directory) / ("ssh.cmd" if os.name == "nt" else "ssh")
            ssh.write_text(("@echo off\n" if os.name == "nt" else "#!/bin/sh\n") +
                           "echo unison version 2.54.0\n" +
                           ("exit /b 0\n" if os.name == "nt" else "exit 0\n"))
            ssh.chmod(0o700)
            with patch("runner.process.resolve", side_effect=lambda argv: [str(ssh), *argv[1:]]):
                self.assertEqual(Adapter(ROOT).probe({"kind": "unison-hub-login", "args": ["storage"]}).status, CONVERGED)


@unittest.skipUnless(os.name == "nt", "Windows consumers")
class WindowsScriptTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.source = self.home / "demo.py"
        self.source.write_text("import sys\nprint('|'.join(sys.argv[1:]))\nsys.exit(7)\n")
        self.target = self.home / "Local/MachineConfigs/Scripts/demo/demo.py"
        self.shim = self.home / "Local/MachineConfigs/bin/demo.cmd"

    def ps(self, text):
        from windows_guard import GUARD
        harness = self.home / "harness.ps1"
        harness.write_text(GUARD + f"$env:LOCALAPPDATA = '{self.home / 'Local'}'\n" + text, encoding="utf-8")
        return subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                               "-File", str(harness)], capture_output=True, text=True, timeout=30)

    def invoke(self, mode, expected=0):
        from extfd_fixture import invoke
        result = invoke(self.home, mode, "bin-script", "scripts.demo", self.source, "demo", "")
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)

    def test_install_update_drift_replace_shim(self):
        self.invoke("verify", 4)
        self.assertFalse(self.target.exists())
        self.invoke("apply")
        self.invoke("verify")
        result = subprocess.run(["cmd.exe", "/d", "/c", str(self.shim), "two words", "three"],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 7, result.stdout + result.stderr)
        self.assertIn("two words|three", result.stdout)
        self.source.write_text("# update\n")
        self.invoke("verify", 4)
        self.invoke("apply")
        self.target.write_text("# edit\n")
        self.invoke("verify", 5)
        self.invoke("apply", 5)
        self.invoke("replace")
        self.invoke("verify")
        from extfd_fixture import backups
        self.assertIn(b"# edit\r\n", backups(self.home))

    def test_user_path_redirected_hkcu(self):
        # Override HKCU only inside the child, and restore/remove the isolated key.
        text = r"""
Add-Type @'
using System;
using System.Runtime.InteropServices;
public static class TestRegistry {
 [DllImport("advapi32.dll")] public static extern int RegOverridePredefKey(IntPtr key, IntPtr replacement);
}
'@
$original = [Microsoft.Win32.Registry]::CurrentUser
$name = 'Software\MachineConfigs-Tests-' + [guid]::NewGuid().ToString('N')
$sandbox = $original.CreateSubKey($name)
$handle = $sandbox.Handle
try {
 if ([TestRegistry]::RegOverridePredefKey([IntPtr](-2147483647), $handle) -ne 0) { throw 'override failed' }
 $envKey = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey('Environment')
 $envKey.SetValue('Path', '%USERPROFILE%\existing;C:\Other', [Microsoft.Win32.RegistryValueKind]::ExpandString)
 $envKey.Dispose()
 & 'CONSUMER' -Mode verify -Directory '%LOCALAPPDATA%\MachineConfigs\bin'
 if ($LASTEXITCODE -ne 4) { throw 'expected missing' }
 & 'CONSUMER' -Mode apply -Directory '%LOCALAPPDATA%\MachineConfigs\bin'
 if ($LASTEXITCODE) { throw 'apply failed' }
 & 'CONSUMER' -Mode verify -Directory "$env:LOCALAPPDATA\MachineConfigs\bin\"
 if ($LASTEXITCODE) { throw 'expanded comparison failed' }
 & 'CONSUMER' -Mode apply -Directory '%LOCALAPPDATA%\MachineConfigs\bin'
 $envKey = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Environment')
 $value = $envKey.GetValue('Path', '', [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
 if ($value -cne '%USERPROFILE%\existing;C:\Other;%LOCALAPPDATA%\MachineConfigs\bin') { throw "changed order/duplicates: $value" }
 if ($envKey.GetValueKind('Path') -ne [Microsoft.Win32.RegistryValueKind]::ExpandString) { throw 'lost REG_EXPAND_SZ' }
 $envKey.Dispose()
} finally {
 [void][TestRegistry]::RegOverridePredefKey([IntPtr](-2147483647), [IntPtr]::Zero)
 $sandbox.Dispose()
 $original.DeleteSubKeyTree($name)
}
exit 0
"""
        result = self.ps(text.replace("CONSUMER", str(ROOT / "platforms/windows/consumers/path-item.ps1")))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_script_junction_ancestor_never_replaced(self):
        outside = self.home / "outside"
        outside.mkdir()
        linked = self.home / "Local/MachineConfigs/Scripts"
        linked.parent.mkdir(parents=True)
        result = subprocess.run(["cmd", "/c", "mklink", "/J", str(linked), str(outside)], capture_output=True)
        self.assertEqual(result.returncode, 0)
        for mode in ("verify", "apply", "replace"):
            self.invoke(mode, 1)
        self.assertEqual(list(outside.iterdir()), [])


GIT_BASH = Path("C:/Program Files/Git/bin/bash.exe")
BASH = str(GIT_BASH) if os.name == "nt" and GIT_BASH.exists() else shutil.which("bash")


@unittest.skipUnless(BASH, "Bash / Git Bash required")
class UnixScriptTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.env = {**os.environ, "HOME": self.posix(self.home)}
        self.source = self.home / "demo.py"
        self.source.write_text("import sys\nprint('|'.join(sys.argv[1:]))\nsys.exit(7)\n")
        self.target = self.home / ".config/machineconfigs/scripts/demo/demo.py"
        self.shim = self.home / ".config/machineconfigs/bin/demo"
        fake = self.home / "fake-bin"
        fake.mkdir()
        (fake / "python3").write_text("#!/bin/sh\nexec '" + Path(sys.executable).as_posix() + "' \"$@\"\n")
        (fake / "python3").chmod(0o700)
        self.fake = fake

    def posix(self, path):
        value = path.as_posix()
        return "/" + value[0].lower() + value[2:] if os.name == "nt" else value

    def bash(self, *args):
        return subprocess.run([BASH, *args], env=self.env, capture_output=True, text=True, timeout=30)

    def invoke(self, mode, expected=0):
        from extfd_fixture import invoke
        result = invoke(self.home, mode, "bin-script", "scripts.demo", self.source, "demo", "", platform="linux")
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)

    def test_install_update_drift_replace_and_shim(self):
        self.invoke("verify", 4)
        self.assertFalse(self.target.exists())
        self.invoke("apply")
        self.invoke("verify")
        result = self.bash("-c", 'export PATH="$1:$PATH"; exec /bin/sh "$2" "two words" three',
                           "test", self.posix(self.fake), self.posix(self.shim))
        self.assertEqual(result.returncode, 7, result.stdout + result.stderr)
        self.assertIn("two words|three", result.stdout)
        self.source.write_text("# update\n")
        self.invoke("verify", 4)
        self.invoke("apply")
        self.target.write_text("# edited\n")
        self.invoke("verify", 5)
        self.invoke("apply", 5)
        self.invoke("replace")
        self.invoke("verify")

    def test_path_member_loader_and_deselection(self):
        # profile-snippets gates uname; emulate Linux only for Git Bash tests.
        if os.name == "nt":
            (self.fake / "uname").write_text("#!/bin/sh\necho Linux\n")
            (self.fake / "uname").chmod(0o700)
        snippet = self.home / "path-snippet"
        snippet.write_text(build.path_snippet("~/.config/machineconfigs/bin"), newline="\n")
        loader = ROOT / "platforms/shared/consumers/profile-snippets.sh"
        def invoke(script, *args):
            return self.bash("-c", 'export PATH="$1:$PATH"; shift; exec /bin/bash "$@"',
                             "test", self.posix(self.fake), self.posix(script), *args)
        for mode, expected in (("verify", 4), ("apply", 0), ("verify", 0)):
            from extfd_fixture import invoke as resource
            generated = snippet.with_suffix(".bash")
            generated.write_bytes(snippet.read_bytes())
            result = resource(self.home, mode, "path-item", "path.test", generated, platform="linux",
                              path_members=[{"source": generated.name}])
            self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        result = invoke(loader, "apply", "bash-profile-loader", "path.test", self.posix(snippet), "0")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        installed = self.home / ".config/machineconfigs/bash/snippets/path.test.snippet"
        generated = self.home / ".config/machineconfigs/bash/loader.sh"
        self.assertIn("path.test", generated.read_text())
        self.assertTrue(installed.is_file())
        self.assertEqual(invoke(loader, "apply", "bash-profile-loader").returncode, 0)
        self.assertNotIn("path.test", generated.read_text())
        self.assertTrue(installed.is_file())

    def test_directory_entry_and_nested_files(self):
        directory = self.home / "package"
        (directory / "nested").mkdir(parents=True)
        (directory / "nested/main.py").write_text("# entry\n")
        (directory / "helper.py").write_text("# helper\n")
        from extfd_fixture import invoke
        result = invoke(self.home, "apply", "bin-script", "scripts.demo", directory, "demo", "nested/main.py",
                        platform="linux")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        target = self.home / ".config/machineconfigs/scripts/demo"
        self.assertEqual((target / "nested/main.py").read_text(), "# entry\n")
        self.assertEqual((target / "helper.py").read_text(), "# helper\n")
        self.assertIn("nested/main.py", self.shim.read_text())


if __name__ == "__main__":
    unittest.main()
