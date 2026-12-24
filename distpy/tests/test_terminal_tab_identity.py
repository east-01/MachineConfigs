"""Windows PowerShell tab tests: captured output and a local fake SSH client."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_windows import ROOT, windows_only  # noqa: E402
from windows_guard import GUARD  # noqa: E402

PROFILE = ROOT / "config/windows/powershell/profile"
FAKE_SSH = r"""@echo off
if "%~1"=="-G" goto resolve
echo ran %*>>"%FAKE_SSH_LOG%"
exit /b %FAKE_SSH_EXIT%
:resolve
if "%~2"=="" exit /b 255
echo host %~2
echo hostname 10.13.0.10
exit /b 0
"""


@windows_only
class TabIdentityTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        (self.base / "ssh.exe.cmd").write_text(FAKE_SSH, encoding="ascii")

    def powershell(self, body, **env):
        script = f"""
$ErrorActionPreference = 'Stop'
{GUARD}
[Console]::OutputEncoding = [Text.Encoding]::UTF8
. '{PROFILE / "terminal-tab-identity.table.ps1"}'
. '{PROFILE / "terminal-tab-identity.ps1"}'
$writeColor = ${{function:Set-TabColor}}
$global:log = [Collections.Generic.List[string]]::new()
function Set-TabTitle {{ param([string]$Title) $global:log.Add("title $Title") }}
function Set-TabColor {{ param([string]$Spec) $global:log.Add("color $Spec") }}
function Test-TabIdentityTerminal {{ [bool]$env:WT_SESSION -and -not $env:SSH_CONNECTION }}
$global:fakePwd = 'C:\\Sync\\MachineConfigs'
function Get-TabIdentityLocation {{ $global:fakePwd }}
function Get-Command {{
    param([string]$Name, $CommandType, $ErrorAction)
    [pscustomobject]@{{ Source = '{self.base / "ssh.exe.cmd"}' }}
}}
$t = $global:TerminalTabIdentity
{body}
"""
        path = self.base / "harness.ps1"
        path.write_text(script, encoding="utf-8-sig")
        run_env = {key.upper(): value for key, value in os.environ.items()}
        run_env.update(WT_SESSION="test", SSH_CONNECTION="", COMPUTERNAME="ETHAN-LAPTOP",
                       FAKE_SSH_LOG=str(self.base / "ssh.log"), FAKE_SSH_EXIT="0")
        run_env.update(env)
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(path)],
            env=run_env, cwd=self.base, capture_output=True, text=True, encoding="utf-8", timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip().splitlines()

    def test_colors_and_machine_names(self):
        out = self.powershell("""
foreach ($c in @($t.Default.Color) + @($t.Machines.Values)) {
    if (-not (ConvertTo-TabColorSpec $c)) { throw "bad color $c" }
}
foreach ($name in 'ETHAN-LAPTOP','Ethan-Desktop','ethan-mini','golth','iris','mack','winvm','other','x') {
    $i = Get-TabIdentity -Table $t -Machine $name
    "$($i.Title)|$($i.Color)"
}""")
        self.assertEqual(out, ["LAP|rgb:c0/60/7a", "DES|rgb:6a/4c/93", "MIN|rgb:2a/9d/8f",
                               "GOL|rgb:2e/8b/57", "IRI|rgb:b8/86/0b", "MAC|rgb:7a/7a/7a",
                               "WIN|rgb:c2/57/1a", "OTH|rgb:60/60/60", "X|rgb:60/60/60"])

    def test_local_paths(self):
        out = self.powershell(r"""
foreach ($p in 'C:\Users\Me\', 'C:\Users\Me\Projects', 'C:\', '\\server\share\docs\', '') {
    (Get-TabIdentity -Table $t -Machine laptop -HomePath 'c:\users\me' -Path $p).Title
}""")
        self.assertEqual(out, ["LAP · ~", "LAP · Projects", "LAP · C:\\", "LAP · docs", "LAP"])

    def test_alias_then_hostname_and_invalid_color(self):
        out = self.powershell("""
$t.Machines.bad = 'red'
foreach ($name in 'Talos','box','bad') {
    $i = Get-TabIdentity -Table $t -Remote -Machine $name -HostName ETHAN-MINI -Path $HOME
    "$($i.Title)|$($i.Color)"
}""")
        self.assertEqual(out, ["↗ TAL|rgb:1f/6f/b2", "↗ MIN|rgb:2a/9d/8f", "↗ BAD|rgb:60/60/60"])

    def test_prompt_only_changes_title_when_moving(self):
        out = self.powershell(r"""
function global:prompt { 'PS>' }
Initialize-TabIdentity
Initialize-TabIdentity
$global:fakePwd = 'C:\Sync\MachineConfigs\docs'
$global:log.Add((prompt))
$global:log.Add((prompt))
$global:fakePwd = $HOME
$global:log.Add((prompt))
$global:log""")
        self.assertEqual(out, ["title LAP · MachineConfigs", "color rgb:c0/60/7a",
                               "title LAP · docs", "PS>", "PS>", "title LAP · ~", "PS>"])

    def test_talos_emits_local_color_instead_of_reset(self):
        out = self.powershell("${function:Set-TabColor} = $writeColor\nssh talos")
        self.assertEqual(out, ["\x1b]4;264;rgb:1f/6f/b2\x1b\\\x1b]4;264;rgb:c0/60/7a\x1b\\"])

    def ssh(self, arguments, **env):
        return self.powershell(f"ssh {arguments}\n$global:log\n\"exit $LASTEXITCODE\"", **env)

    def test_ssh_restores_directory_and_machine(self):
        self.assertEqual(self.ssh("talos uptime"), ["title ↗ TAL", "color rgb:1f/6f/b2",
                         "title LAP · MachineConfigs", "color rgb:c0/60/7a", "exit 0"])
        self.assertEqual((self.base / "ssh.log").read_text().splitlines(), ["ran talos uptime"])

    def test_unknown_host_and_failed_ssh(self):
        self.assertEqual(self.ssh("elsewhere", FAKE_SSH_EXIT="255"), ["title ↗ ELS", "color rgb:60/60/60",
                         "title LAP · MachineConfigs", "color rgb:c0/60/7a", "exit 255"])

    def test_unresolvable_arguments_pass_through(self):
        self.assertEqual(self.ssh(""), ["exit 0"])
        self.assertEqual((self.base / "ssh.log").read_text().splitlines(), ["ran "])

    def test_inert_inbound_and_outside_terminal(self):
        for env in ({"SSH_CONNECTION": "inbound"}, {"WT_SESSION": ""}):
            self.assertEqual(self.ssh("talos", **env), ["exit 0"])


if __name__ == "__main__":
    unittest.main()
