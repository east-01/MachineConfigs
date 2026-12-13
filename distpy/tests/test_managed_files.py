"""Exercise S3/D1 through real consumers, with isolated homes and profiles."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
WINDOWS = ROOT / "platforms/windows/consumers"
UNIX = ROOT / "platforms/shared/consumers/profile-snippets.sh"


class ManagedFilesMixin:
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.source = self.home / "source"
        self.source.write_bytes(b"# original\n")

    def check(self, mode, code=0):
        result = self.invoke(mode)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return result

    def test_hash_update_edit_replace_and_adoption(self):
        self.check("verify", 4)
        self.assertFalse(self.target.exists())
        self.check("apply")
        record = Path(str(self.target) + ".sha256")
        self.assertTrue(record.is_file())
        self.check("verify")
        self.source.write_bytes(b"# updated\n")
        self.check("verify", 4)
        self.check("apply")
        backups = list((self.target.parent / "backup").iterdir())
        self.assertEqual(len(backups), 1)
        self.assertIn(b"# original\n", backups[0].read_bytes())
        self.target.write_bytes(b"# local edit\n")
        self.check("verify", 5)
        self.check("apply", 5)
        self.check("replace")
        self.check("verify")
        backups = list((self.target.parent / "backup").iterdir())
        self.assertEqual(len(backups), 2)
        self.assertTrue(any(p.read_bytes() == b"# local edit\n" for p in backups))
        self.assert_backup_permissions(backups)
        record.unlink()
        self.check("verify")
        self.assertFalse(record.exists(), "verify must not adopt")
        self.check("apply")
        self.assertTrue(record.exists())
        record.unlink()
        self.target.write_bytes(b"# unknown\n")
        self.check("verify", 5)
        self.check("apply", 5)

    def assert_backup_permissions(self, backups):
        pass


@unittest.skipUnless(os.name == "nt", "Windows PowerShell consumer")
class WindowsSnippetTests(ManagedFilesMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.target = self.home / "Local/MachineConfigs/PowerShell/Snippets/test.one.snippet.ps1"

    def ps(self, text):
        script = self.home / "harness.ps1"
        script.write_text(
            f"$env:LOCALAPPDATA = '{self.home / 'Local'}'\n"
            f"$PROFILE = [pscustomobject]@{{ CurrentUserAllHosts = '{self.home / 'profile.ps1'}' }}\n"
            + text, encoding="utf-8")
        return subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                               "-File", str(script)], capture_output=True, text=True, timeout=30)

    def invoke(self, mode):
        return self.ps(
            f"& '{WINDOWS / 'dispatch.ps1'}' -Mode {mode} -Kind powershell-profile-snippet "
            f"-ConfigId test.one -Source '{self.source}'\nexit $LASTEXITCODE")

    def assert_backup_permissions(self, backups):
        for path in backups:
            result = self.ps(f"""
$acl = Get-Acl -LiteralPath '{path}'
$sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
if (-not $acl.AreAccessRulesProtected) {{ exit 1 }}
foreach ($rule in $acl.Access) {{
    if ($rule.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value -ne $sid) {{ exit 2 }}
}}
exit 0""")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def loader(self, mode, entries=()):
        import base64
        payload = base64.b64encode(json.dumps(list(entries)).encode()).decode()
        return self.ps(f"& '{WINDOWS / 'dispatch.ps1'}' -Mode {mode} -Kind powershell-profile-loader "
                       f"-SnippetsBase64 '{payload}'\nexit $LASTEXITCODE")

    def test_loader_and_snippet_are_independent(self):
        self.check("apply")
        self.assertFalse((self.home / "profile.ps1").exists())
        self.assertEqual(self.loader("verify").returncode, 4)
        self.assertEqual(self.loader("apply").returncode, 0)
        self.assertEqual(self.loader("verify").returncode, 0)
        self.assertTrue(self.target.exists())
        profile = self.home / "profile.ps1"
        profile.write_text(profile.read_text().replace("if (Test-Path", "if (Test-Edited"))
        before = profile.read_bytes()
        loader = self.home / "Local/MachineConfigs/PowerShell/Loader.ps1"
        loader_before = loader.read_bytes()
        # A changed member list would rewrite the generated loader without preflight.
        entries = [{"Id": "test.new", "Source": str(self.source), "Order": 1}]
        for mode in ("verify", "apply", "replace"):
            result = self.loader(mode, entries)
            self.assertEqual(result.returncode, 5, result.stdout + result.stderr)
            self.assertEqual(profile.read_bytes(), before)
            self.assertEqual(loader.read_bytes(), loader_before)
        loader.unlink()
        self.assertEqual(self.loader("apply", entries).returncode, 5)
        self.assertFalse(loader.exists())

    def test_reparse_ancestor_is_never_followed(self):
        outside = self.home / "outside"
        outside.mkdir()
        local = self.home / "Local"
        local.mkdir()
        junction = local / "MachineConfigs"
        made = subprocess.run(["cmd", "/c", "mklink", "/J", str(junction), str(outside)], capture_output=True)
        if made.returncode:
            self.skipTest("cannot create junction")
        self.addCleanup(lambda: junction.rmdir() if junction.exists() else None)
        for mode in ("verify", "apply", "replace"):
            self.check(mode, 5)
        self.assertEqual(list(outside.iterdir()), [])


@unittest.skipUnless(os.name == "nt", "Windows PowerShell consumer")
class WindowsSSHTests(WindowsSnippetTests):
    def setUp(self):
        super().setUp()
        self.target = self.home / "ssh/config.d/machineconfigs-extended.conf"

    def invoke(self, mode):
        return self.ps(f"& '{WINDOWS / 'ssh-config.ps1'}' -Mode {mode} -ConfigId ssh.config "
                       f"-Source '{self.source}' -SshDirectory '{self.home / 'ssh'}'\nexit $LASTEXITCODE")

    def test_loader_and_snippet_are_independent(self):
        self.check("apply")
        config = self.home / "ssh/config"
        config.write_text(config.read_text().replace("Include ~", "Include edited/~"))
        before = config.read_bytes()
        for mode in ("verify", "apply", "replace"):
            self.check(mode, 5)
            self.assertEqual(config.read_bytes(), before)

    def test_reparse_ancestor_is_never_followed(self):
        outside = self.home / "outside"
        outside.mkdir()
        junction = self.home / "ssh"
        made = subprocess.run(["cmd", "/c", "mklink", "/J", str(junction), str(outside)], capture_output=True)
        if made.returncode:
            self.skipTest("cannot create junction")
        self.addCleanup(lambda: junction.rmdir() if junction.exists() else None)
        for mode in ("verify", "apply", "replace"):
            self.check(mode, 5)
        self.assertEqual(list(outside.iterdir()), [])


@unittest.skipUnless(os.name != "nt" and shutil.which("bash"), "Unix bash consumer")
class UnixSnippetTests(ManagedFilesMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.target = self.home / ".config/machineconfigs/bash/snippets/test.one.snippet"
        self.env = {**os.environ, "HOME": str(self.home)}

    def invoke(self, mode):
        return subprocess.run(["bash", str(UNIX), mode, "bash-profile-snippet", "test.one", str(self.source)],
                              env=self.env, capture_output=True, text=True)

    def assert_backup_permissions(self, backups):
        for path in backups:
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def loader(self, mode):
        return subprocess.run(["bash", str(UNIX), mode, "bash-profile-loader"], env=self.env,
                              capture_output=True, text=True)

    def test_loader_only_and_edited_hook(self):
        self.check("apply")
        self.assertFalse((self.home / ".bashrc").exists())
        self.assertEqual(self.loader("verify").returncode, 4)
        self.assertEqual(self.loader("apply").returncode, 0)
        self.assertEqual(self.loader("verify").returncode, 0)
        self.assertTrue(self.target.exists())
        profile = self.home / ".bashrc"
        profile.write_text(profile.read_text().replace("if [[", "if edited [["))
        for mode in ("verify", "apply", "replace"):
            self.assertEqual(self.loader(mode).returncode, 5)

    def test_unsafe_ancestor_and_dangling_symlink(self):
        outside = self.home / "outside"
        outside.mkdir()
        (self.home / ".config").symlink_to(outside, target_is_directory=True)
        for mode in ("verify", "apply", "replace"):
            self.check(mode, 5)
        self.assertEqual(list(outside.iterdir()), [])
        (self.home / ".config").unlink()
        self.target.parent.mkdir(parents=True)
        self.target.symlink_to(self.home / "nonexistent")
        for mode in ("verify", "apply", "replace"):
            self.check(mode, 5)

    def test_failed_backup_preserves_target_and_hash(self):
        self.check("apply")
        record = Path(str(self.target) + ".sha256")
        record_before = record.read_bytes()
        bin_dir = self.home / "failure-bin"
        bin_dir.mkdir()
        fake_cat = bin_dir / "cat"
        fake_cat.write_text(
            '#!/bin/sh\nif [ "$1" = "$FAIL_BACKUP_TARGET" ]; then\n'
            '  echo "injected backup copy failure" >&2\n  exit 1\nfi\n'
            f'exec "{shutil.which("cat")}" "$@"\n')
        fake_cat.chmod(0o700)
        self.env.update(PATH=str(bin_dir) + os.pathsep + self.env["PATH"],
                        FAIL_BACKUP_TARGET=str(self.target))
        self.source.write_bytes(b"# newer bundled version\n")
        for mode in ("apply", "replace"):
            if mode == "replace":
                self.target.write_bytes(b"# local edit\n")
            before = self.target.read_bytes()
            result = self.check(mode, 1)
            self.assertIn("injected backup copy failure", result.stderr)
            self.assertEqual(self.target.read_bytes(), before)
            self.assertEqual(record.read_bytes(), record_before)

    def test_failed_hash_never_adopts_or_updates(self):
        self.check("apply")
        record = Path(str(self.target) + ".sha256")
        before = self.target.read_bytes()
        record_before = record.read_bytes()
        bin_dir = self.home / "failure-bin"
        bin_dir.mkdir()
        fake_hash = bin_dir / "sha256sum"
        # Even valid-looking stdout must not hide a hashing failure.
        fake_hash.write_text("#!/bin/sh\nprintf '%064d  ignored\\n' 0\nexit 1\n")
        fake_hash.chmod(0o700)
        self.env["PATH"] = str(bin_dir) + os.pathsep + self.env["PATH"]
        for mode in ("verify", "apply", "replace"):
            self.check(mode, 1)
            self.assertEqual(self.target.read_bytes(), before)
            self.assertEqual(record.read_bytes(), record_before)
        record.unlink()
        self.check("apply", 1)
        self.assertEqual(self.target.read_bytes(), before)
        self.assertFalse(record.exists())

    def test_dangling_loader_is_never_replaced(self):
        loader = self.home / ".config/machineconfigs/bash/loader.sh"
        loader.parent.mkdir(parents=True)
        absent = self.home / "absent"
        loader.symlink_to(absent)
        for mode in ("verify", "apply", "replace"):
            result = self.loader(mode)
            self.assertEqual(result.returncode, 5, result.stdout + result.stderr)
            self.assertTrue(loader.is_symlink())
            self.assertFalse(absent.exists())
            self.assertFalse((self.home / ".bashrc").exists())

    def test_zsh_dispatch_and_member_order(self):
        bin_dir = self.home / "bin"
        bin_dir.mkdir()
        uname = bin_dir / "uname"
        uname.write_text("#!/bin/sh\necho Darwin\n")
        uname.chmod(0o700)
        env = {**self.env, "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"]}
        dispatch = ROOT / "platforms/macos/consumers/dispatch.sh"
        result = subprocess.run(
            ["bash", str(dispatch), "apply", "zsh-profile-loader",
             "z.last", str(self.source), "20", "z.first", str(self.source), "1"],
            env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        loader = self.home / ".config/machineconfigs/zsh/loader.zsh"
        text = loader.read_text()
        self.assertLess(text.index("z.first"), text.index("z.last"))
        self.assertFalse((loader.parent / "snippets").exists())
        self.assertTrue((self.home / ".zshrc").exists())


@unittest.skipUnless(os.name != "nt" and shutil.which("bash"), "Unix SSH consumer")
class UnixSSHTests(UnixSnippetTests):
    def setUp(self):
        super().setUp()
        self.target = self.home / ".ssh/config.d/machineconfigs-extended.conf"

    def invoke(self, mode):
        return subprocess.run(["bash", str(ROOT / "platforms/macos/consumers/ssh-config.sh"),
                               mode, "ssh.config", str(self.source)], env=self.env, capture_output=True, text=True)

    def test_loader_only_and_edited_hook(self):
        self.check("apply")
        config = self.home / ".ssh/config"
        config.write_text(config.read_text().replace("Include ~", "Include edited/~"))
        before = config.read_bytes()
        for mode in ("verify", "apply", "replace"):
            self.check(mode, 5)
            self.assertEqual(config.read_bytes(), before)

    def test_unsafe_ancestor_and_dangling_symlink(self):
        outside = self.home / "outside"
        outside.mkdir()
        (self.home / ".ssh").symlink_to(outside, target_is_directory=True)
        for mode in ("verify", "apply", "replace"):
            self.check(mode, 5)
        self.assertEqual(list(outside.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
