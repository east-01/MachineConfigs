"""The Windows Terminal tab identity snippets, run in Windows PowerShell.

Escape sequences and title changes are replaced by functions that log what
they would do, and `ssh.exe` by a fake in a temporary folder. See
docs/specs/terminal-tab-identity.md.
"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_windows import ROOT, windows_only  # noqa: E402

PROFILE = ROOT / "config" / "windows" / "powershell" / "profile"
RULES = PROFILE / "terminal-tab-identity.ps1"
TABLE = PROFILE / "terminal-tab-identity.table.ps1"

# A fake ssh.exe: `-G` prints a resolved config, anything else exits with
# FAKE_SSH_EXIT. The alias resolves to its own name; talos has a HostName.
FAKE_SSH = r"""@echo off
if "%~1"=="-G" goto resolve
echo ran %*>>"%FAKE_SSH_LOG%"
exit /b %FAKE_SSH_EXIT%
:resolve
if "%~2"=="" exit /b 255
echo user ethan
echo host %~2
if /i "%~2"=="talos" (echo hostname 10.13.0.10) else (echo hostname %~2)
exit /b 0
"""

# Loaded after the snippets: the later definitions win.
LOGGING = r"""
$global:log = [Collections.Generic.List[string]]::new()
$global:title = 'Windows PowerShell'
function Get-TabTitle { $global:title }
function Set-TabTitle { param([string]$Title) $global:title = $Title; $global:log.Add("title $Title") }
function Set-TabColor { param([string]$Spec) $global:log.Add("color $Spec") }
function Test-TabIdentityTerminal { [bool]$env:WT_SESSION -and -not $env:SSH_CONNECTION }
function Test-TabIdentityElevated { [bool]$env:FAKE_ELEVATED }
$global:fakePwd = 'C:\Nowhere\In\Particular'
function Get-TabIdentityLocation { $global:fakePwd }
"""


@windows_only
class TabIdentityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        (self.base / "ssh.exe.cmd").write_text(FAKE_SSH, encoding="ascii")
        self.env = {key.upper(): value for key, value in os.environ.items()}
        for name in ("WT_SESSION", "SSH_CONNECTION", "FAKE_ELEVATED"):
            self.env.pop(name, None)
        self.env.update(WT_SESSION="test", FAKE_SSH_LOG=str(self.base / "ssh.log"), FAKE_SSH_EXIT="0")

    def powershell(self, body, **env):
        # ssh.exe is resolved through Get-Command; point it at the fake.
        script = f"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
. '{TABLE}'
. '{RULES}'
{LOGGING}
function Get-Command {{
    param([string]$Name, $CommandType, $ErrorAction)
    [pscustomobject]@{{ Source = '{self.base / 'ssh.exe.cmd'}' }}
}}
{body}
"""
        path = self.base / "harness.ps1"
        path.write_text(script, encoding="utf-8-sig")
        run_env = dict(self.env)
        run_env.update(env)
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(path)],
            env=run_env, cwd=self.base, capture_output=True, text=True, encoding="utf-8", timeout=120)
        return result.returncode, result.stdout.strip().splitlines(), result.stderr

    def identity(self, arguments):
        code, out, err = self.powershell(
            f"$i = Get-TabIdentity -Table $global:TerminalTabIdentity {arguments}\n"
            "Write-Output \"$($i.Title)|$($i.Color)\"")
        self.assertEqual(code, 0, err)
        return out[-1]

    def test_snippets_parse(self):
        code, out, err = self.powershell(f"""
$bad = 0
foreach ($file in @('{RULES}', '{TABLE}')) {{
    $errors = $null
    $null = [Management.Automation.Language.Parser]::ParseFile($file, [ref]$null, [ref]$errors)
    foreach ($e in $errors) {{ $bad++; Write-Output "${{file}}: $($e.Message)" }}
}}
exit $bad""")
        self.assertEqual(code, 0, out + [err])

    def test_table_colors_are_valid(self):
        code, out, err = self.powershell("""
$t = $global:TerminalTabIdentity
foreach ($c in @($t.Admin.Color) + @($t.Machines.Values) + @($t.Directories.Values)) {
    if (-not (ConvertTo-TabColorSpec $c)) { Write-Output "bad $c" }
}""")
        self.assertEqual((code, out), (0, []), err)

    def test_local_shell_is_left_alone(self):
        self.assertEqual(self.identity("-Elevated $false"), "|")

    def test_elevated_shell_gets_prefix_and_admin_color(self):
        self.assertEqual(self.identity("-Elevated $true"), "ADMIN|rgb:8b/1a/1a")

    def test_machine_matches_alias_then_hostname_case_insensitively(self):
        self.assertEqual(self.identity("-Elevated $false -Machine Talos"), "Talos|rgb:1f/6f/b2")
        self.assertEqual(self.identity("-Elevated $false -Machine box -HostName MINI"), "box|rgb:2a/9d/8f")

    def test_unlisted_machine_keeps_its_color_unless_a_default_is_set(self):
        self.assertEqual(self.identity("-Elevated $false -Machine unknown"), "unknown|")
        code, out, err = self.powershell(
            "$global:TerminalTabIdentity.Default.Color = '#010203'\n"
            "$i = Get-TabIdentity -Table $global:TerminalTabIdentity -Elevated $false -Machine unknown\n"
            "Write-Output \"$($i.Title)|$($i.Color)\"")
        self.assertEqual(out[-1], "unknown|rgb:01/02/03", err)

    def test_elevated_ssh_keeps_prefix_and_machine_color_wins(self):
        self.assertEqual(self.identity("-Elevated $true -Machine golth"), "ADMIN · golth|rgb:2e/8b/57")

    def test_invalid_colors_are_ignored(self):
        code, out, err = self.powershell(
            "$t = @{ Machines = @{ x = 'red' } }\n"
            "$i = Get-TabIdentity -Table $t -Elevated $false -Machine x\n"
            "Write-Output \"$($i.Title)|$($i.Color)\"\n"
            "$i = Get-TabIdentity -Table $null -Elevated $true\n"
            "Write-Output \"$($i.Title)|$($i.Color)\"")
        self.assertEqual(out[-2:], ["x|", "ADMIN|"], err)

    def ssh(self, arguments, **env):
        return self.powershell(
            f"ssh {arguments}\n$code = $LASTEXITCODE\n"
            "$global:log | ForEach-Object { Write-Output $_ }\n"
            "Write-Output \"exit $code\"", **env)

    def ran(self):
        log = self.base / "ssh.log"
        return log.read_text().splitlines() if log.exists() else []

    def test_ssh_colors_the_tab_and_restores_it(self):
        code, out, err = self.ssh("talos uptime")
        self.assertEqual(code, 0, err)
        self.assertEqual(out, ["title talos", "color rgb:1f/6f/b2",
                               "title Windows PowerShell", "color ", "exit 0"])
        self.assertEqual(self.ran(), ["ran talos uptime"])

    def test_elevated_ssh_restores_the_admin_identity(self):
        code, out, err = self.ssh("golth", FAKE_ELEVATED="1")
        self.assertEqual(out, ["title ADMIN · golth", "color rgb:2e/8b/57",
                               "title ADMIN", "color rgb:8b/1a/1a", "exit 0"], err)

    def test_unlisted_host_changes_only_the_title(self):
        code, out, err = self.ssh("elsewhere")
        self.assertEqual(out, ["title elsewhere", "title Windows PowerShell", "exit 0"], err)

    def test_ssh_exit_code_is_kept_and_identity_restored_after_failure(self):
        code, out, err = self.ssh("talos", FAKE_SSH_EXIT="255")
        self.assertEqual(out[-3:], ["title Windows PowerShell", "color ", "exit 255"], err)

    def test_unresolvable_arguments_pass_through_untouched(self):
        code, out, err = self.ssh("")
        self.assertEqual(out, ["exit 0"], err)
        self.assertEqual(self.ran(), ["ran "])

    def test_inert_inside_an_inbound_ssh_session_and_outside_terminal(self):
        for env in ({"SSH_CONNECTION": "10.8.0.20 5000 10.8.0.22 22"}, {"WT_SESSION": ""}):
            code, out, err = self.ssh("talos", **env)
            self.assertEqual(out, ["exit 0"], (env, err))

    def test_elevated_shell_is_marked_when_the_profile_loads(self):
        code, out, err = self.powershell(
            "Initialize-TabIdentity\n$global:log | ForEach-Object { Write-Output $_ }", FAKE_ELEVATED="1")
        self.assertEqual(out, ["title ADMIN", "color rgb:8b/1a/1a"], err)
        code, out, err = self.powershell(
            "Initialize-TabIdentity\n$global:log | ForEach-Object { Write-Output $_ }")
        self.assertEqual(out, [], err)

    # -- directories -----------------------------------------------------------
    DIRS = r"""
$t = @{ Admin = @{ Color = '#8B1A1A' }; Machines = @{ talos = '#1F6FB2' }; Directories = @{
    'C:\Sync\PEAT' = '#7B3FA0'; 'C:\Sync\PEAT\components' = '#000001'
    'Z:\Prog\Web\' = @{ Color = '#A8434F'; Title = 'Prog/Web' }; 'C:\Sync\Bad' = 'red' } }
"""

    def dir_identity(self, arguments):
        code, out, err = self.powershell(
            self.DIRS + f"$i = Get-TabIdentity -Table $t {arguments}\nWrite-Output \"$($i.Title)|$($i.Color)\"")
        self.assertEqual(code, 0, err)
        return out[-1]

    def test_directory_sets_title_and_color_inside_it(self):
        self.assertEqual(self.dir_identity(r"-Elevated $false -Path 'C:\Sync\PEAT'"), "PEAT|rgb:7b/3f/a0")
        self.assertEqual(self.dir_identity(r"-Elevated $false -Path 'c:\sync\peat\docs\'"), "PEAT|rgb:7b/3f/a0")

    def test_longest_directory_wins_and_names_must_match_whole(self):
        self.assertEqual(self.dir_identity(r"-Elevated $false -Path 'C:\Sync\PEAT\components\x'"),
                         "components|rgb:00/00/01")
        self.assertEqual(self.dir_identity(r"-Elevated $false -Path 'C:\Sync\PEATX'"), "|")

    def test_directory_title_override_and_trailing_backslash_in_table(self):
        self.assertEqual(self.dir_identity(r"-Elevated $false -Path 'Z:\Prog\Web\site'"), "Prog/Web|rgb:a8/43/4f")

    def test_elevated_directory_keeps_prefix_and_invalid_color_falls_back_to_admin(self):
        self.assertEqual(self.dir_identity(r"-Elevated $true -Path 'C:\Sync\PEAT'"), "ADMIN \u00b7 PEAT|rgb:7b/3f/a0")
        self.assertEqual(self.dir_identity(r"-Elevated $true -Path 'C:\Sync\Bad'"), "ADMIN \u00b7 Bad|rgb:8b/1a/1a")
        self.assertEqual(self.dir_identity(r"-Elevated $false -Path 'C:\Sync\Bad'"), "Bad|")

    def test_machine_wins_over_directory(self):
        self.assertEqual(self.dir_identity(r"-Elevated $false -Machine talos -Path 'C:\Sync\PEAT'"),
                         "talos|rgb:1f/6f/b2")

    def test_prompt_follows_the_directory_and_sends_only_changes(self):
        code, out, err = self.powershell(self.DIRS + r"""
$global:TerminalTabIdentity = $t
function global:prompt { "PS>" }
Initialize-TabIdentity
$global:log.Add('-- cd PEAT')
$global:fakePwd = 'C:\Sync\PEAT'
$global:log.Add("prompt " + (prompt))
$global:log.Add("prompt " + (prompt))
$global:log.Add('-- cd out')
$global:fakePwd = 'C:\Temp'
$global:log.Add("prompt " + (prompt))
$global:log | ForEach-Object { Write-Output $_ }""")
        self.assertEqual(out, ["-- cd PEAT", "title PEAT", "color rgb:7b/3f/a0", "prompt PS>", "prompt PS>",
                               "-- cd out", "title Windows PowerShell", "color ", "prompt PS>"], err)

    def test_ssh_from_a_directory_returns_to_it(self):
        code, out, err = self.powershell(self.DIRS + r"""
$global:TerminalTabIdentity = $t
$global:fakePwd = 'C:\Sync\PEAT'
Initialize-TabIdentity
ssh talos
$global:log | ForEach-Object { Write-Output $_ }""")
        self.assertEqual(out, ["title PEAT", "color rgb:7b/3f/a0", "title talos", "color rgb:1f/6f/b2",
                               "title PEAT", "color rgb:7b/3f/a0"], err)


if __name__ == "__main__":
    unittest.main()
