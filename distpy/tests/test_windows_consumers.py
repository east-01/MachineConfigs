"""The real Windows consumers, run in Windows PowerShell against temporary folders.

Commands that would change the machine are replaced by functions defined in
the calling scope (functions win over cmdlets). Nothing here is ever elevated.
"""
import base64
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ElementTree
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from windows_guard import GUARD, FakeHelper  # noqa: E402
from extfd_fixture import backups, invoke

ROOT = Path(__file__).resolve().parents[2]
windows_only = unittest.skipUnless(os.name == "nt" and shutil.which("powershell.exe"), "Windows PowerShell only")


def winvm_plan():
    # Keep consumer coverage independent from adapter test module migrations.
    sys.path.insert(0, str(ROOT / "distpy"))
    import build
    profile = json.loads((ROOT / "profiles/winvm.json").read_text(encoding="utf-8"))
    config_ids, configs, sources = build.resolve_machine_selections_with_sources(profile)
    return build.build_execution_plan("winvm", "windows", config_ids, configs, sources)

CONSUMERS = ROOT / "platforms" / "windows" / "consumers"
WG = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "WireGuard" / "wg.exe"
needs_wg = unittest.skipUnless(WG.is_file(), "WireGuard for Windows is not installed")

# A stand-in for WireGuard: the "manager" encrypts dropped files whenever the
# script looks for them, and a state file stands for the tunnel service.
WIREGUARD = r"""
$global:store = Join-Path $env:ProgramFiles 'WireGuard\Data\Configurations'
$global:running = Join-Path $env:ProgramData 'service-running'
function Start-Sleep { [Threading.Thread]::Sleep(100) }
function Read-Host([string]$Prompt) { if ($Prompt -match 'address') { '10.8.0.23/32' } else { $env:FAKE_ANSWER } }
function Get-Service([string]$Name) {
    if ($Name -eq 'WireGuardManager') { return [pscustomobject]@{ Status = 'Running' } }
    if ([IO.File]::Exists($global:running)) { [pscustomobject]@{ Status = 'Running'; StartType = 'Automatic' } }
}
function Set-Service { }
function Start-Service { }
function Start-Process([string]$FilePath, $ArgumentList, [switch]$NoNewWindow, [switch]$Wait, [switch]$PassThru) {
    if (-not $NoNewWindow) { throw 'elevated steps must not use ShellExecute' }
    if ($ArgumentList -match '^/installtunnelservice') { [IO.File]::WriteAllText($global:running, 'x') }
    else { [IO.File]::Delete($global:running) }
    [pscustomobject]@{ ExitCode = 0 }
}
function Test-Path {
    param([Parameter(Position = 0)][string]$LiteralPath, [string]$PathType = 'Any')
    $plain = Join-Path $global:store 'T.conf'
    if ($env:FAKE_ENCRYPT -ne 'no' -and [IO.File]::Exists($plain)) {
        [IO.File]::Copy($plain, "$env:ProgramData\seen.conf", $true)
        [IO.File]::Move($plain, "$plain.dpapi")
    }
    Microsoft.PowerShell.Management\Test-Path -LiteralPath $LiteralPath -PathType $PathType
}
"""


# A stand-in for OneDrive: registry entries are files in ProgramData, and the
# uninstaller deletes its entry. The real registry is never read.
ONEDRIVE = r"""
${env:ProgramFiles(x86)} = Join-Path $env:ProgramFiles 'x86'
function global:State([string]$Name) { Join-Path $env:ProgramData $Name }
# User Shell Folders ("shell") and Shell Folders ("legacy") are JSON maps.
function global:Folder-State([string]$LiteralPath) {
    if ($LiteralPath -like '*User Shell Folders') { 'shell' } elseif ($LiteralPath -like '*\Shell Folders') { 'legacy' }
}
function Get-ItemProperty {
    param([string]$LiteralPath, [string]$Path, [string]$Name)
    if ($Path) { return }
    $state = switch -Wildcard ($LiteralPath) {
        'HKCU:*OneDriveSetup.exe' { 'user' }
        'HKLM:\SOFTWARE\Microsoft*OneDriveSetup.exe' { 'machine' }
        'HKLM:*Policies*' { 'policy' }
        default { Folder-State $LiteralPath }
    }
    if (-not $state -or -not [IO.File]::Exists((State $state))) { return }
    $text = [IO.File]::ReadAllText((State $state))
    switch ($state) {
        'policy' { [pscustomobject]@{ DisableFileSyncNGSC = 1 } }
        { $_ -in 'shell', 'legacy' } {
            $map = $text | ConvertFrom-Json
            if (-not $Name -or $map.PSObject.Properties[$Name]) { $map }
        }
        default { [pscustomobject]@{ UninstallString = $text } }
    }
}
function Start-Sleep { }
function New-Item { }
function New-ItemProperty { [IO.File]::WriteAllText((State 'policy'), '1') }
function Set-ItemProperty {
    param([string]$LiteralPath, [string]$Name, [string]$Value, [string]$Type, $ErrorAction)
    $state = Folder-State $LiteralPath
    $map = @{}
    if ([IO.File]::Exists((State $state))) {
        ([IO.File]::ReadAllText((State $state)) | ConvertFrom-Json).PSObject.Properties | ForEach-Object { $map[$_.Name] = $_.Value }
    }
    $map[$Name] = $Value
    [IO.File]::WriteAllText((State $state), ($map | ConvertTo-Json))
}
# Conflict answers, one per line in the state file "answers"; none left means
# nobody can answer, as with -NonInteractive. "resolve" deletes the home copy
# first, like an operator settling the conflict by hand, then presses Enter.
function Read-Host {
    param([string]$Prompt)
    [IO.File]::AppendAllText((State 'prompts'), "$Prompt`n")
    $lines = @(if ([IO.File]::Exists((State 'answers'))) { [IO.File]::ReadAllLines((State 'answers')) })
    if (-not $lines) { throw 'PowerShell is in NonInteractive mode.' }
    [IO.File]::WriteAllLines((State 'answers'), [string[]]@($lines | Select-Object -Skip 1))
    if ($lines[0] -eq 'resolve') {
        [IO.File]::Delete((Join-Path $env:USERPROFILE 'Desktop\same.txt'))
        return ''
    }
    $lines[0]
}
function Start-Process {
    param([string]$FilePath, $ArgumentList, $Verb, [switch]$NoNewWindow, [switch]$Wait, [switch]$PassThru)
    [IO.File]::AppendAllText((State 'ran'), "$FilePath|$ArgumentList`n")
    if ($Verb) { throw "TEST GUARD: refused -Verb $Verb." }
    if (-not $env:FAKE_STUCK) { [IO.File]::Delete((State $(if ($ArgumentList -match 'allusers') { 'machine' } else { 'user' }))) }
    $process = [pscustomobject]@{ ExitCode = 0 }
    $process | Add-Member ScriptMethod WaitForExit { param($ms) $true } -PassThru
}
"""


# A stand-in for Windows' WSL state: files in ProgramData. `wsl --install` runs
# only inside the faked elevated step.
WSL = r"""
function global:State([string]$Name) { Join-Path $env:ProgramData $Name }
function Get-CimInstance([string]$ClassName, [string]$Filter) {
    # FAKE_VIRTUAL: unset = firmware reports it; 'hypervisor' = only a running
    # hypervisor shows it (the processor flag reads false); 'no' = neither.
    if ($ClassName -eq 'Win32_Processor') { return [pscustomobject]@{ VirtualizationFirmwareEnabled = (-not $env:FAKE_VIRTUAL) } }
    if ($ClassName -eq 'Win32_ComputerSystem') { return [pscustomobject]@{ HypervisorPresent = ($env:FAKE_VIRTUAL -eq 'hypervisor') } }
    [pscustomobject]@{ InstallState = $(if ([IO.File]::Exists((State 'feature'))) { 1 } else { 2 }) }
}
function Get-Service([string]$Name) { if ([IO.File]::Exists((State 'restarted'))) { [pscustomobject]@{ Name = $Name } } }
function Start-Process {
    param([string]$FilePath, $ArgumentList, $Verb, [switch]$NoNewWindow, [switch]$Wait, [switch]$PassThru)
    if ($Verb) { throw "TEST GUARD: refused -Verb $Verb." }
    [IO.File]::AppendAllText((State 'ran'), "$FilePath $ArgumentList`n")
    $process = [pscustomobject]@{ ExitCode = [int]$env:FAKE_EXIT; Handle = 1 }
    $process | Add-Member ScriptMethod WaitForExit { param($ms) $true } -PassThru
}
"""


# A stand-in for the local account database, LSA, the sshd service and the
# Winlogon registry: state files in ProgramData. sshd.cmd on PATH plays
# `sshd -t`.
SHUTDOWN = r"""
Import-Module Microsoft.PowerShell.LocalAccounts
function global:State([string]$Name) { Join-Path $env:ProgramData $Name }
function global:Note([string]$Text) { [IO.File]::AppendAllText((State 'ran'), "$Text`n") }
function Get-Service { if ($env:FAKE_SSHD -ne 'none') { [pscustomobject]@{ Name = 'sshd'; Status = 'Running' } } }
function Get-LocalUser([string]$Name) {
    if (-not [IO.File]::Exists((State 'user'))) { return }
    # A SecurityIdentifier, as the real cmdlet returns.
    [pscustomobject]@{ Name = $Name; SID = [Security.Principal.SecurityIdentifier]'S-1-5-21-1-2-3-1001'
        Enabled = ([IO.File]::ReadAllText((State 'user')) -ne 'disabled') }
}
function Get-LocalGroupMember { if ($env:FAKE_ADMIN) { [pscustomobject]@{ SID = 'S-1-5-21-1-2-3-1001' } } }
function New-LocalUser { [IO.File]::WriteAllText((State 'user'), 'enabled'); Note 'created' }
# Typed like the real cmdlet; a repeat is a MemberExists error.
function Add-LocalGroupMember {
    [CmdletBinding()]
    param([string]$SID, [Microsoft.PowerShell.Commands.LocalPrincipal[]]$Member)
    $entry = "$SID $($Member[0].Name)"
    $members = State 'members'
    if ([IO.File]::Exists($members) -and @([IO.File]::ReadAllLines($members)) -contains $entry) {
        Write-Error "$($Member[0].Name) is already a member of $SID" -ErrorId MemberExists
        return
    }
    [IO.File]::AppendAllText($members, "$entry`n")
    Note "group -SID $SID -Member $($Member[0].Name)"
}
function New-Item { }
function New-ItemProperty { Note "hidden $args" }
function Get-CimInstance { [pscustomobject]@{ PathName = '"' + (Get-Command sshd.cmd).Source + '"' } }
function Restart-Service { Note 'restart'; if ($env:FAKE_RESTART -eq 'fail') { throw 'sshd did not start' } }
function Start-Service { Note 'start' }
function Start-Process {
    param([string]$FilePath, $ArgumentList, $Verb, [switch]$NoNewWindow, [switch]$Wait, [switch]$PassThru)
    if ($Verb) { throw "TEST GUARD: refused -Verb $Verb." }
    [pscustomobject]@{ ExitCode = 0 }
}
if (-not ('MachineConfigs.AccountRights' -as [type])) {
    Add-Type -TypeDefinition 'namespace MachineConfigs { public static class AccountRights {
        public static void Add(string sid, string[] rights) {
            System.IO.File.AppendAllText(System.Environment.GetEnvironmentVariable("ProgramData") + "\\rights",
                sid + " " + string.Join(",", rights) + "\n"); } } }'
}
"""


@windows_only
class ConsumerTests(unittest.TestCase):
    KEY_A = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIA one@host"
    KEY_B = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIB two@host"
    KEYS = "-ConfigId k -SourceType onepassword-field -Vault v -Item i -Field f -Mode"
    SMB = ("-ConfigId smb.test -Server 192.0.2.1 -Share s -Vault v -Item i -UsernameField u "
           "-PasswordField p -TunnelName T -DriveLetter Q -Mode")
    TUNNEL = ("-ConfigId t -TunnelName T -EndpointHost vpn.example -EndpointPort 51821 "
              "-AllowedIPs 10.8.0.0/24 -Keepalive 25 -Vault v -Item i -Field f -Mode")

    @classmethod
    def setUpClass(cls):
        import ctypes
        if ctypes.windll.shell32.IsUserAnAdmin():
            raise unittest.SkipTest("run unelevated: a faulty fake must not be able to change the machine")

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.bin = self.base / "bin"
        self.bin.mkdir()
        self.env = {key.upper(): value for key, value in os.environ.items()}
        self.env["PATH"] = str(self.bin) + os.pathsep + self.env["PATH"]
        for name in ("ProgramData", "ProgramFiles", "UserProfile", "LocalAppData", "AppData"):
            (self.base / name).mkdir()
            self.env[name.upper()] = str(self.base / name)
        for name in [key for key in self.env if key.startswith("MCFG_")]:
            del self.env[name]

    def helper(self, handler=lambda request: {"Code": 0, "Message": "ok"}, node="test.node"):
        """An elevated helper stand-in: nothing it is asked to do touches the machine."""
        fake = FakeHelper(self.base / "session.json", handler)
        self.addCleanup(fake.stop)
        self.env.update(MCFG_HELPER=str(fake.session), MCFG_NODE=node)
        return fake

    def powershell(self, script):
        path = self.base / "harness.ps1"  # a file: -Command has a length limit
        # Windows resets ProgramFiles for every new process, so redirect again here.
        redirect = "".join(f"$env:{name} = '{self.base / name}'\n" for name in ("ProgramFiles", "ProgramData"))
        path.write_text(GUARD + redirect + script, encoding="utf-8")
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(path)],
            env=self.env, cwd=self.base, capture_output=True, text=True, timeout=120)
        return result.returncode, result.stdout + result.stderr

    def consumer(self, name, arguments, fakes=""):
        return self.powershell(f"{fakes}\n& '{CONSUMERS / name}' {arguments}\nexit $LASTEXITCODE")

    def operation(self, name, request, fakes=""):
        """Run an elevated step unelevated, without changing any permissions."""
        request_path = self.base / "request.json"
        request_path.write_text(json.dumps(request), encoding="utf-8")
        return self.powershell(f"""
. '{CONSUMERS / 'lib.ps1'}'
function Protect-ManagedDirectory([string]$Path) {{ [IO.Directory]::CreateDirectory($Path) | Out-Null }}
function Protect-ServerKeyFile([string]$Path) {{ }}
# The temporary folders belong to this unelevated user; TrustTests tests the real checks.
function Protect-Directory([string]$Path) {{ [IO.Directory]::CreateDirectory($Path) | Out-Null }}
function Assert-AdminOnly([string[]]$Paths) {{ }}
{fakes}
try {{ $result = @(& '{CONSUMERS / 'elevated' / name}' -Request (Read-JsonFile '{request_path}'))[-1] }}
catch {{ $result = @{{ Code = 1; Message = $_.Exception.Message }} }}
Write-Output "RESULT $($result.Code) $($result.Message)"
exit $result.Code""")

    def test_scripts_parse(self):
        code, output = self.powershell(f"""
$bad = 0
Get-ChildItem '{ROOT / 'platforms' / 'windows'}' -Recurse -Filter *.ps1 | ForEach-Object {{
    $errors = $null
    $null = [Management.Automation.Language.Parser]::ParseFile($_.FullName, [ref]$null, [ref]$errors)
    foreach ($e in $errors) {{ $bad++; Write-Output "$($_.Name): $($e.Message)" }}
}}
exit $bad""")
        self.assertEqual(code, 0, output)

    def test_ssh_identity_install_is_idempotent_and_refuses_overwrite(self):
        source = self.base / "staged"
        source.mkdir(parents=True)
        private_source = source / "id_ed25519"
        public_source = source / "id_ed25519.pub"
        private_source.write_bytes(b"private fixture")
        public_source.write_text("ssh-ed25519 public fixture\n", encoding="utf-8")
        self.env["USERPROFILE"] = str(self.base / "UserProfile")
        args = f"-ConfigId ssh.identity -IdentityMode existing -Source '{source}' -Identity id_ed25519 -Comment mulle@winvm"
        code, output = self.consumer("ssh-identity.ps1", args + " -Mode apply")
        self.assertEqual(code, 0, output)
        code, output = self.consumer("ssh-identity.ps1", args + " -Mode verify")
        self.assertEqual(code, 0, output)
        self.assertNotIn("private fixture", output)
        (self.base / "UserProfile" / ".ssh" / "id_ed25519").write_bytes(b"user-owned key")
        code, output = self.consumer("ssh-identity.ps1", args + " -Mode apply")
        self.assertEqual(code, 5, output)
        self.assertEqual((self.base / "UserProfile" / ".ssh" / "id_ed25519").read_bytes(), b"user-owned key")

    PRIVATE_CONNECTION_FAKES = r"""
function Get-NetConnectionProfile {
    [pscustomobject]@{ Name = 'TalosVPN'; InterfaceAlias = 'TalosVPN'; InterfaceIndex = 7; NetworkCategory = '__CATEGORY__' }
    [pscustomobject]@{ Name = 'Home'; InterfaceAlias = 'Ethernet'; InterfaceIndex = 3; NetworkCategory = 'Public' }
}
function Get-NetIPAddress {
    param([int]$InterfaceIndex, [string]$AddressFamily, $ErrorAction)
    if ($InterfaceIndex -eq 7) { [pscustomobject]@{ IPAddress = '10.8.0.23' } }
    else { [pscustomobject]@{ IPAddress = '192.168.8.23' } }
}
"""

    def private_connection(self, mode, category, profile_name="TalosVPN"):
        networks = [{"profile_name": profile_name, "interface_alias": "TalosVPN", "ipv4_subnet": "10.8.0.0/24"}]
        encoded = base64.b64encode(json.dumps(networks).encode()).decode()
        return self.consumer("private-connection.ps1", f"-Mode {mode} -ConfigId network.private-connection "
                             f"-NetworksBase64 {encoded}",
                             self.PRIVATE_CONNECTION_FAKES.replace("__CATEGORY__", category))

    def test_private_connection_verify_matches_trusted_network(self):
        # Regression: @() over the match list threw "Argument types do not match" in PowerShell 5.1.
        code, output = self.private_connection("verify", "Private")
        self.assertEqual(code, 0, output)
        self.assertIn("Verified all 1 configured trusted networks are Private", output)
        code, output = self.private_connection("verify", "Public")
        self.assertEqual(code, 4, output)
        self.assertIn("not Private: TalosVPN on TalosVPN", output)

    def test_private_connection_elevated_step_sets_only_matched_profiles(self):
        # Regression: a [hashtable] $Request refused the object Read-JsonFile returns.
        networks = [{"profile_name": "TalosVPN", "interface_alias": "TalosVPN", "ipv4_subnet": "10.8.0.0/24"}]
        fakes = self.PRIVATE_CONNECTION_FAKES.replace("__CATEGORY__", "Public") + r"""
function Set-NetConnectionProfile { param([int]$InterfaceIndex, [string]$NetworkCategory, $ErrorAction)
    Write-Host "SET $InterfaceIndex $NetworkCategory" }
"""
        code, output = self.operation("private-connection.ps1", {"Networks": networks}, fakes)
        self.assertEqual(code, 0, output)
        self.assertIn("SET 7 Private", output)
        self.assertNotIn("SET 3", output)

    def test_elevated_steps_accept_a_request_read_from_json(self):
        for script in sorted((CONSUMERS / "elevated").glob("*.ps1")):
            with self.subTest(script=script.name):
                self.assertNotRegex(script.read_text(encoding="utf-8"), r"(?i)\[hashtable\]\s*\$Request")

    def test_private_connection_request_leaves_the_networks_to_the_plan(self):
        fakes = self.PRIVATE_CONNECTION_FAKES.replace("__CATEGORY__", "Public")
        helper = self.helper(node="network.private-connection")
        networks = [{"profile_name": "TalosVPN", "interface_alias": "TalosVPN", "ipv4_subnet": "10.8.0.0/24"}]
        encoded = base64.b64encode(json.dumps(networks).encode()).decode()
        self.consumer("private-connection.ps1", f"-Mode apply -ConfigId n -NetworksBase64 {encoded}", fakes)
        sent, = helper.requests
        self.assertEqual((sent["node"], sent["operation"], sent["values"]),
                         ("network.private-connection", "private-connection", {}))

    def test_private_connection_elevated_step_fails_when_nothing_matches(self):
        fakes = self.PRIVATE_CONNECTION_FAKES.replace("__CATEGORY__", "Public") + r"""
function Set-NetConnectionProfile { Write-Host 'SET' }
"""
        code, output = self.operation("private-connection.ps1", {"Networks": [{"value": [], "Count": 1}]}, fakes)
        self.assertEqual(code, 4, output)
        self.assertIn("No configured trusted network matched", output)
        self.assertNotIn("SET", output)

    def test_private_connection_requires_exact_profile_name(self):
        code, output = self.private_connection("verify", "Public", profile_name="TalosVPN 2")
        self.assertEqual(code, 4, output)
        self.assertIn("no exact trusted-network match", output)

    # An in-memory registry; UCPD-protected names throw like the real provider does.
    PERSONALIZATION_FAKES = r"""
$global:mcfgRegistry = @{}
$global:mcfgProtected = @(__PROTECTED__)
function Get-ItemProperty { param([string]$LiteralPath, [string]$Name, $ErrorAction)
    $key = "$LiteralPath|$Name"
    if ($global:mcfgRegistry.ContainsKey($key)) { [pscustomobject]@{ $Name = $global:mcfgRegistry[$key] } } }
function Test-Path { param([string]$LiteralPath) $true }
function New-Item { }
function Write-Value([string]$Path, [string]$Name, $Value) {
    if ($global:mcfgProtected -contains $Name) {
        Write-Error -Exception ([UnauthorizedAccessException]::new('Attempted to perform an unauthorized operation.')) -ErrorAction Stop
    }
    $global:mcfgRegistry["$Path|$Name"] = $Value
    Write-Host "SET $Name=$Value"
}
function New-ItemProperty { param([string]$LiteralPath, [string]$Name, $Value, $PropertyType, [switch]$Force) Write-Value $LiteralPath $Name $Value }
function Set-ItemProperty { param([string]$LiteralPath, [string]$Name, $Value) Write-Value $LiteralPath $Name $Value }
function Get-CimInstance { [pscustomobject]@{ LicenseStatus = 1; Name = 'Windows(R), Professional edition' } }
"""

    def personalization(self, protected):
        settings = base64.b64encode(json.dumps({"widgets": False, "resume": False}).encode()).decode()
        names = ", ".join(f"'{name}'" for name in protected)
        return self.consumer("personalization.ps1", "-Mode apply -ConfigId desktop.taskbar-settings "
                             f"-Kind taskbar-settings -SettingsBase64 {settings}",
                             self.PERSONALIZATION_FAKES.replace("__PROTECTED__", names))

    def test_taskbar_settings_apply_all_values(self):
        code, output = self.personalization([])
        self.assertEqual(code, 0, output)
        for name in ("SearchboxTaskbarMode=0", "TaskbarDa=0", "TaskbarResumeApp=0"):
            self.assertIn(f"SET {name}", output)

    def test_taskbar_settings_report_values_windows_protects(self):
        # Regression: UCPD refuses TaskbarDa; the step stopped with "unauthorized operation".
        code, output = self.personalization(["TaskbarDa"])
        self.assertEqual(code, 4, output)
        self.assertIn("SET SearchboxTaskbarMode=0", output)
        self.assertIn("SET TaskbarResumeApp=0", output)
        self.assertNotIn("SET TaskbarDa", output)
        self.assertIn("Widgets (Settings > Personalization > Taskbar), to off", output)
        self.assertIn("The other settings were applied", output)

    LAUNCHER_FAKES = r"""
function Get-ItemProperty { param([string]$LiteralPath, $ErrorAction)
    [pscustomobject]@{ Desktop = '%USERPROFILE%\Desktop' } }
"""

    def launcher(self, mode, profile="winvm"):
        return self.consumer("setup-launcher.ps1", f"-Mode {mode} -ConfigId desktop.setup-launcher -ProfileId {profile}",
                             self.LAUNCHER_FAKES)

    def test_setup_launcher_is_written_to_the_desktop_and_verified(self):
        desktop = self.base / "UserProfile" / "Desktop"
        code, output = self.launcher("verify")
        self.assertEqual(code, 4, output)
        self.assertIn("does not exist yet", output)
        desktop.mkdir()
        code, output = self.launcher("verify")
        self.assertEqual(code, 4, output)
        self.assertIn("is absent", output)
        self.assertEqual(list(desktop.iterdir()), [])  # verify changes nothing
        code, output = self.launcher("apply")
        self.assertEqual(code, 0, output)
        data = (desktop / "Finish MachineConfigs setup.bat").read_bytes()
        self.assertIn(b"\r\n", data)
        self.assertNotIn(b"\n", data.replace(b"\r\n", b""))
        self.assertIn(b"-File mcfg\\configuremachine.ps1 -Profile winvm -Apply\r\n", data)
        self.assertTrue(data.endswith(b"pause\r\n"))
        self.assertEqual(self.launcher("verify")[0], 0)
        # Another profile's launcher is ours but out of date: apply rewrites it.
        code, output = self.launcher("verify", profile="desktop")
        self.assertEqual(code, 4, output)
        self.assertIn("out of date", output)
        self.assertEqual(self.launcher("apply", profile="desktop")[0], 0)
        self.assertIn(b"-Profile desktop -Apply", (desktop / "Finish MachineConfigs setup.bat").read_bytes())

    def test_setup_launcher_never_replaces_a_foreign_file(self):
        desktop = self.base / "UserProfile" / "Desktop"
        desktop.mkdir()
        (desktop / "Finish MachineConfigs setup.bat").write_bytes(b"@echo my own script\r\n")
        code, output = self.launcher("apply")
        self.assertEqual(code, 5, output)
        self.assertIn("was not written by MachineConfigs", output)
        self.assertEqual((desktop / "Finish MachineConfigs setup.bat").read_bytes(), b"@echo my own script\r\n")

    # A Shell.Application stand-in: the pinned paths, one per line, in the state
    # file "pins"; Quick access also lists one unpinned, frequently used folder.
    EXPLORER_FAKES = r"""
function global:State([string]$Name) { Join-Path $env:ProgramData $Name }
function global:Pins { if ([IO.File]::Exists((State 'pins'))) { @([IO.File]::ReadAllLines((State 'pins')) | Where-Object { $_ }) } }
function global:New-FakeItem([string]$Path, [bool]$Pinned) {
    $item = [pscustomobject]@{ Path = $Path; Pinned = $Pinned }
    $item | Add-Member ScriptMethod ExtendedProperty { param($Name) $this.Pinned }
    $item | Add-Member ScriptMethod InvokeVerb {
        param($Verb)
        $list = @(Pins)
        if ($Verb -eq 'pintohome') { $list += $this.Path } else { $list = @($list | Where-Object { $_ -ne $this.Path }) }
        [IO.File]::WriteAllLines((State 'pins'), [string[]]$list)
        [IO.File]::AppendAllText((State 'verbs'), "$Verb $($this.Path)`n")
    }
    $item
}
function New-Object {
    param([string]$ComObject)
    $shell = [pscustomobject]@{}
    $shell | Add-Member ScriptMethod Namespace {
        param($Path)
        if ($Path -like 'shell:::*') {
            $namespace = [pscustomobject]@{}
            $namespace | Add-Member ScriptMethod Items { @(Pins | ForEach-Object { New-FakeItem $_ $true }) + @(New-FakeItem 'C:\Frequent' $false) }
            return $namespace
        }
        [pscustomobject]@{ Self = (New-FakeItem $Path $false) }
    }
    $shell
}
function Start-Sleep { }
"""

    def explorer(self, mode, folders):
        encoded = base64.b64encode(json.dumps(folders).encode()).decode()
        return self.consumer("explorer-pins.ps1", f"-Mode {mode} -ConfigId desktop.explorer-pins -FoldersBase64 {encoded}",
                             self.EXPLORER_FAKES)

    def explorer_setup(self, pins):
        home = self.base / "UserProfile"
        for name in ("Desktop", "Downloads", "Other"):
            (home / name).mkdir(exist_ok=True)
        (self.base / "ProgramData" / "pins").write_text("\n".join(str(home / pin) for pin in pins) + "\n")
        return home

    def pins(self):
        return [line for line in (self.base / "ProgramData" / "pins").read_text().splitlines() if line]

    def verbs(self):
        path = self.base / "ProgramData" / "verbs"
        return path.read_text().splitlines() if path.exists() else []

    def test_explorer_pins_are_set_in_the_exact_order(self):
        home = self.explorer_setup(["Downloads", "Other"])
        folders = ["%USERPROFILE%\\Desktop", "%USERPROFILE%\\Downloads", "%USERPROFILE%"]
        code, output = self.explorer("verify", folders)
        self.assertEqual(code, 4, output)
        self.assertEqual(self.verbs(), [])  # verify changes nothing
        code, output = self.explorer("apply", folders)
        self.assertEqual(code, 0, output)
        self.assertEqual(self.pins(), [str(home / "Desktop"), str(home / "Downloads"), str(home)])
        self.assertNotIn("C:\\Frequent", " ".join(self.verbs()))  # frequent folders are left alone
        self.assertEqual(self.explorer("verify", folders)[0], 0)

    def test_explorer_pins_keep_the_correct_start(self):
        home = self.explorer_setup(["Desktop", "Other"])
        code, output = self.explorer("apply", [str(home / "Desktop"), str(home / "Downloads")])
        self.assertEqual(code, 0, output)
        self.assertEqual(self.verbs(), [f"unpinfromhome {home / 'Other'}", f"pintohome {home / 'Downloads'}"])

    def test_explorer_pins_create_missing_folders(self):
        home = self.explorer_setup([])
        folders = [str(home / "Desktop"), str(home / "Sync"), str(home / "Downloads")]
        code, output = self.explorer("verify", folders)
        self.assertEqual(code, 4, output)
        self.assertIn("apply creates them", output)
        self.assertFalse((home / "Sync").exists())  # verify changes nothing
        code, output = self.explorer("apply", folders)
        self.assertEqual(code, 0, output)
        self.assertTrue((home / "Sync").is_dir())
        self.assertEqual(self.pins(), folders)

    def test_explorer_pins_report_a_folder_that_cannot_be_created(self):
        home = self.explorer_setup([])
        (home / "a-file").write_text("not a folder")
        folders = [str(home / "Desktop"), str(home / "a-file" / "sub"), str(home / "Downloads")]
        code, output = self.explorer("apply", folders)
        self.assertEqual(code, 4, output)
        self.assertIn("could not be created", output)
        self.assertEqual(self.pins(), [str(home / "Desktop"), str(home / "Downloads")])
        self.assertEqual((home / "a-file").read_text(), "not a folder")

    # -- wallpaper -----------------------------------------------------------------
    # HKCU\Control Panel\Desktop as a JSON map in the state file "desktop";
    # SystemParametersInfo is replaced by a type that records its calls.
    WALLPAPER_FAKES = r"""
function global:State([string]$Name) { Join-Path $env:ProgramData $Name }
function global:Desktop-Map {
    $map = @{}
    if ([IO.File]::Exists((State 'desktop'))) {
        ([IO.File]::ReadAllText((State 'desktop')) | ConvertFrom-Json).PSObject.Properties | ForEach-Object { $map[$_.Name] = $_.Value }
    }
    $map
}
function Get-ItemProperty { param([string]$LiteralPath, $ErrorAction) [pscustomobject](Desktop-Map) }
function Set-ItemProperty {
    param([string]$LiteralPath, [string]$Name, $Value)
    $map = Desktop-Map; $map[$Name] = [string]$Value
    [IO.File]::WriteAllText((State 'desktop'), ($map | ConvertTo-Json))
}
function Get-CimInstance {
    if ($env:FAKE_UNACTIVATED) { return }
    [pscustomobject]@{ LicenseStatus = 1; Name = 'Windows(R), Professional edition' }
}
function Add-Type {
    Microsoft.PowerShell.Utility\Add-Type -TypeDefinition @'
public static class MachineConfigsWallpaper {
    public static bool Set(string path) {
        System.IO.File.AppendAllText(System.IO.Path.Combine(System.Environment.GetEnvironmentVariable("ProgramData"), "spi"), path + "\n");
        return true;
    }
}
'@
}
"""

    def wallpaper(self, mode, fit="fit"):
        return self.consumer("desktop-wallpaper.ps1", f"-Mode {mode} -ConfigId desktop.wallpaper "
                             f"-Source '{self.base / 'bundle' / 'MountainWorld.jpg'}' -Fit {fit}", self.WALLPAPER_FAKES)

    def wallpaper_setup(self):
        (self.base / "bundle").mkdir()
        (self.base / "bundle" / "MountainWorld.jpg").write_bytes(b"jpeg bytes")
        return self.base / "LocalAppData" / "MachineConfigs" / "Wallpaper" / "MountainWorld.jpg"

    def test_wallpaper_is_installed_and_set_with_its_fit(self):
        image = self.wallpaper_setup()
        code, output = self.wallpaper("verify")
        self.assertEqual(code, 4, output)
        self.assertFalse(image.exists())  # verify changes nothing
        code, output = self.wallpaper("apply")
        self.assertEqual(code, 0, output)
        self.assertEqual(image.read_bytes(), b"jpeg bytes")
        desktop = json.loads((self.base / "ProgramData" / "desktop").read_text())
        self.assertEqual((desktop["Wallpaper"], desktop["WallpaperStyle"], desktop["TileWallpaper"]), (str(image), "6", "0"))
        self.assertEqual((self.base / "ProgramData" / "spi").read_text().splitlines(), [str(image)])
        self.assertEqual(self.wallpaper("verify")[0], 0)
        # Another fit, or a new image in the bundle, is drift that apply fixes.
        code, output = self.wallpaper("verify", fit="fill")
        self.assertEqual(code, 4, output)
        self.assertIn("the fit is not fill", output)
        (self.base / "bundle" / "MountainWorld.jpg").write_bytes(b"new jpeg")
        self.assertEqual(self.wallpaper("apply")[0], 0)
        self.assertEqual(image.read_bytes(), b"new jpeg")

    def test_wallpaper_needs_activated_windows(self):
        image = self.wallpaper_setup()
        self.env["FAKE_UNACTIVATED"] = "1"
        code, output = self.wallpaper("apply")
        self.assertEqual(code, 4, output)
        self.assertIn("activation is required", output)
        self.assertFalse(image.exists() or (self.base / "ProgramData" / "spi").exists())

    # -- Unison profiles ---------------------------------------------------------
    def unison_profiles(self, mode):
        source = self.base / "bundle"
        done = invoke(self.base, mode, "unison-profiles", "unison.profiles", source,
                      home=self.base / "UserProfile", runtime_source=str(source))
        return done.returncode, done.stdout

    def test_unison_profiles_are_installed_and_leave_unisons_files_alone(self):
        bundle = self.base / "bundle"
        bundle.mkdir()
        (bundle / "sync.prf").write_text("root = C:\\Sync\n")
        (bundle / "sshconfig").write_text("Host talos\n")
        unison = self.base / "UserProfile" / ".unison"
        unison.mkdir()
        (unison / "ar0123").write_text("unison archive")
        code, output = self.unison_profiles("verify")
        self.assertEqual(code, 4, output)
        self.assertFalse((unison / "sync.prf").exists())
        code, output = self.unison_profiles("apply")
        self.assertEqual(code, 0, output)
        self.assertEqual((unison / "sync.prf").read_text(), "root = C:\\Sync\n")
        self.assertEqual((unison / "sshconfig").read_text(), "Host talos\n")
        self.assertEqual((unison / "ar0123").read_text(), "unison archive")
        self.assertEqual(self.unison_profiles("verify")[0], 0)
        # A new bundle version refreshes an untouched copy without asking.
        (bundle / "sync.prf").write_text("root = D:\\Sync\n")
        self.assertEqual(self.unison_profiles("verify")[0], 4)
        self.assertEqual(self.unison_profiles("apply")[0], 0)
        self.assertEqual((unison / "sync.prf").read_text(), "root = D:\\Sync\n")

    def test_unison_profiles_never_overwrite_local_edits_without_consent(self):
        bundle = self.base / "bundle"
        bundle.mkdir()
        (bundle / "sync.prf").write_text("bundle\n")
        (bundle / "unison.prf").write_text("other\n")
        unison = self.base / "UserProfile" / ".unison"
        unison.mkdir()
        (unison / "sync.prf").write_text("edited here\n")
        for mode in ("verify", "apply"):
            code, output = self.unison_profiles(mode)
            self.assertEqual(code, 5, output)
            self.assertIn("sync.prf", output)
        self.assertEqual((unison / "sync.prf").read_text(), "edited here\n")
        self.assertFalse((unison / "unison.prf").exists())  # no partial update
        code, output = self.unison_profiles("replace")
        self.assertEqual(code, 0, output)
        self.assertEqual((unison / "sync.prf").read_text(), "bundle\n")
        self.assertEqual([data.decode().splitlines() for data in backups(self.base)], [["edited here"]])

    def test_unison_profiles_reconcile_synced_edits_and_missing_records_only_on_apply(self):
        bundle = self.base / "bundle"
        bundle.mkdir()
        unison = self.base / "UserProfile" / ".unison"
        unison.mkdir()
        contents = {"sync.prf": b"ignore = Path MCDevServer/data\r\nignore = Path MCDevServer/.dev\r\n",
                    "default.prf": b"include sync\n"}
        for name, data in contents.items():
            (bundle / name).write_bytes(data)
            (unison / name).write_bytes(data)
            os.utime(unison / name, (1000000000, 1000000000))
        stale = unison / "sync.prf.sha256"
        old_hash = hashlib.sha256(b"prior profile").hexdigest()
        stale.write_text(old_hash)
        original = {name: (unison / name).stat().st_mtime_ns for name in contents}
        self.assertEqual(self.unison_profiles("verify")[0], 4)
        self.assertEqual(stale.read_text(), old_hash)
        self.assertFalse((unison / "default.prf.sha256").exists())
        code, output = self.unison_profiles("apply")
        self.assertEqual(code, 0, output)
        for name, data in contents.items():
            record, = (self.base / "State").glob("*.state.json")
            self.assertEqual(json.loads(record.read_bytes())["data"]["files"][name], hashlib.sha256(data).hexdigest())
            self.assertEqual((unison / name).read_bytes(), data)
            self.assertEqual((unison / name).stat().st_mtime_ns, original[name])
        previous = stale.stat().st_mtime_ns
        self.assertEqual(self.unison_profiles("apply")[0], 0)
        self.assertEqual(stale.stat().st_mtime_ns, previous)
        self.assertFalse((unison / "backup").exists())
        # A later, genuinely newer bundle can now refresh the adopted file.
        (bundle / "sync.prf").write_bytes(b"new profile\n")
        self.assertEqual(self.unison_profiles("verify")[0], 4)
        self.assertEqual(self.unison_profiles("apply")[0], 0)
        self.assertEqual(backups(self.base), [contents["sync.prf"]])

    def test_unison_checks_whole_folder_before_repairing_records(self):
        bundle = self.base / "bundle"
        bundle.mkdir()
        unison = self.base / "UserProfile" / ".unison"
        unison.mkdir()
        for path in (bundle, unison):
            (path / "default.prf").write_bytes(b"same")
        (bundle / "sync.prf").write_bytes(b"bundle")
        (unison / "sync.prf").write_bytes(b"local")
        record = unison / "default.prf.sha256"
        record.write_text("0" * 64)
        code, output = self.unison_profiles("apply")
        self.assertEqual(code, 5, output)
        self.assertIn("sync.prf", output)
        self.assertEqual(record.read_text(), "0" * 64)
        self.assertEqual(self.unison_profiles("replace")[0], 0)
        self.assertEqual(record.read_text(), "0" * 64)
        self.assertEqual(backups(self.base), [b"local"])

    def test_unison_no_longer_interprets_adjacent_sidecars(self):
        for path in (self.base / "bundle", self.base / "UserProfile" / ".unison"):
            path.mkdir()
            (path / "sync.prf").write_bytes(b"same")
        unsafe = self.base / "UserProfile" / ".unison" / "sync.prf.sha256"
        unsafe.mkdir()
        for mode, expected in (("verify", 4), ("apply", 0), ("verify", 0)):
            code, output = self.unison_profiles(mode)
            self.assertEqual(code, expected, output)
            self.assertTrue(unsafe.is_dir())

    def test_execution_policy_verification_checks_user_and_effective_scopes(self):
        code, output = self.consumer("set-execution-policy.ps1", "-ConfigId windows.powershell-execution-policy -Mode verify", r"""
function Get-ExecutionPolicy {
    param([string]$Scope)
    if ($Scope -eq 'CurrentUser') { return 'RemoteSigned' }
    return 'RemoteSigned'
}
""")
        self.assertEqual(code, 0, output)

    def test_execution_policy_apply_sets_current_user_without_machine_scope(self):
        code, output = self.consumer("set-execution-policy.ps1", "-ConfigId windows.powershell-execution-policy -Mode apply", r"""
$script:policy = 'Restricted'
function Get-ExecutionPolicy {
    param([string]$Scope)
    if ($Scope -eq 'CurrentUser') { return $script:policy }
    return $script:policy
}
function Set-ExecutionPolicy {
    param($Scope, $ExecutionPolicy, [switch]$Force, $ErrorAction)
    if ($Scope -ne 'CurrentUser') { throw "unexpected scope $Scope" }
    $script:policy = $ExecutionPolicy
}
""")
        self.assertEqual(code, 0, output)

    # -- PowerShell profile snippets -------------------------------------------
    def snippets(self, mode, ids, fakes=""):
        """Run profile-snippets.ps1 with $PROFILE in the temporary folder."""
        sources = self.base / "snippets"
        sources.mkdir(exist_ok=True)
        entries = []
        for order, name in enumerate(ids):
            (sources / f"{name}.ps1").write_text(f"# {name}\n", encoding="utf-8")
            entries.append(f"[pscustomobject]@{{ Id = '{name}'; Source = '{sources / name}.ps1'; Order = {order} }}")
        if mode != "verify":
            from extfd_fixture import invoke
            for name in ids:
                done = invoke(self.base, mode, "powershell-profile-snippet", name, sources / f"{name}.ps1",
                              local=self.base / "LocalAppData")
                self.assertEqual(done.returncode, 0, done.stdout)
        return self.powershell(f"""
{fakes}
$PROFILE = [pscustomobject]@{{ CurrentUserAllHosts = '{self.profile}' }}
& '{CONSUMERS / 'profile-snippets.ps1'}' -Mode {mode} -Kind powershell-profile-loader -Snippets @({', '.join(entries)})
exit $LASTEXITCODE""")

    def test_snippets_apply_over_an_existing_profile_and_reapply(self):
        # Regression: File.Replace got '' for its backup path (PowerShell turns
        # $null into ''), and the loader stayed open after its first line was read.
        self.profile = self.base / "UserProfile" / "Documents" / "WindowsPowerShell" / "profile.ps1"
        self.profile.parent.mkdir(parents=True)
        self.profile.write_bytes(b'. "\\\\server\\share\\profile.ps1"\r\n')
        self.assertEqual(self.snippets("verify", ["a"])[0], 4)
        for ids in (["a"], ["a"], ["a", "b"]):
            code, output = self.snippets("apply", ids)
            self.assertEqual(code, 0, (ids, output))
            code, output = self.snippets("verify", ids)
            self.assertEqual(code, 0, (ids, output))
        text = self.profile.read_bytes().decode("utf-8")
        self.assertTrue(text.startswith('. "\\\\server\\share\\profile.ps1"\r\n'), text)
        self.assertEqual(text.count("# BEGIN MachineConfigs managed PowerShell loader"), 1)
        loader = self.base / "LocalAppData" / "MachineConfigs" / "PowerShell" / "Loader.ps1"
        self.assertIn("Snippets\\b.snippet.ps1", loader.read_text())

    def test_snippets_apply_to_a_profile_owned_by_administrators(self):
        # Regression (Ethan-Desktop): an elevated process had created the profile,
        # so Administrators owned it, and copying its whole descriptor to the
        # replacement failed: a standard user cannot give a file that owner.
        self.profile = self.base / "UserProfile" / "Documents" / "WindowsPowerShell" / "profile.ps1"
        self.profile.parent.mkdir(parents=True)
        self.profile.write_bytes(b'. "\\\\server\\share\\profile.ps1"\r\n')
        owned_by_administrators = r"""
function Get-Acl {
    param([string]$LiteralPath)
    $acl = Microsoft.PowerShell.Security\Get-Acl -LiteralPath $LiteralPath
    $acl.SetOwner([Security.Principal.SecurityIdentifier]'S-1-5-32-544')
    $acl
}"""
        code, output = self.snippets("apply", ["a"], owned_by_administrators)
        self.assertEqual(code, 0, output)
        self.assertEqual(self.snippets("verify", ["a"])[0], 0)
        self.assertIn("# BEGIN MachineConfigs managed PowerShell loader", self.profile.read_text(encoding="utf-8"))

    # -- SSH -------------------------------------------------------------------
    def test_ssh_config_preserves_the_users_file(self):
        ssh = self.base / "UserProfile" / ".ssh"
        ssh.mkdir()
        (ssh / "config").write_bytes(b"Host mine\r\n    User me\r\n")
        arguments = f"-ConfigId ssh.config -Source '{ROOT / 'config/ssh/extended.conf'}' -Mode"
        self.assertEqual(self.consumer("ssh-config.ps1", f"{arguments} verify")[0], 4)
        for _ in range(2):
            done = invoke(self.base, "apply", "ssh-config", "ssh.config", ROOT / "config/ssh/extended.conf",
                          home=self.base / "UserProfile")
            self.assertEqual(done.returncode, 0, done.stdout)
            code, output = self.consumer("ssh-config.ps1", f"{arguments} apply")
            self.assertEqual(code, 0, output)
        text = (ssh / "config").read_bytes()
        self.assertTrue(text.endswith(b"Host mine\r\n    User me\r\n"))
        self.assertEqual(text.count(b"Include ~/.ssh/config.d/*.conf"), 1)
        self.assertEqual(self.consumer("ssh-config.ps1", f"{arguments} verify")[0], 0)
        fragment = ssh / "config.d" / "machineconfigs-extended.conf"
        fragment.write_text(fragment.read_text() + "# edited\n")
        self.assertEqual(invoke(self.base, "apply", "ssh-config", "ssh.config",
                                ROOT / "config/ssh/extended.conf", home=self.base / "UserProfile").returncode, 5)

    def test_keys_merge_into_the_user_file_when_sshd_uses_it(self):
        (self.bin / "op.cmd").write_text(f"@echo {self.KEY_A}\n")
        ssh = self.base / "UserProfile" / ".ssh"
        ssh.mkdir()
        (ssh / "authorized_keys").write_text(self.KEY_B)  # no final newline
        # Without the administrators' block everybody uses the per-user file.
        server = self.base / "ProgramData" / "ssh"
        server.mkdir()
        (server / "sshd_config").write_text("AuthorizedKeysFile .ssh/authorized_keys\n")
        code, output = self.consumer("ssh-authorized-keys.ps1", f"{self.KEYS} apply")
        self.assertEqual(code, 0, output)
        self.assertEqual((ssh / "authorized_keys").read_text(), f"{self.KEY_B}\n{self.KEY_A}\n")
        self.assertNotIn("AAAA", output)
        (self.bin / "op.cmd").write_text("@echo github.com ssh-ed25519 AAAA\n")
        self.assertEqual(self.consumer("ssh-authorized-keys.ps1", f"{self.KEYS} apply")[0], 4)

    def test_administrator_keys_merge_and_the_marker_detects_edits(self):
        server = self.base / "ProgramData" / "ssh"
        server.mkdir()
        target = server / "administrators_authorized_keys"
        target.write_text(self.KEY_B + "\n")
        marker = self.base / "ProgramData" / "MachineConfigs" / "ssh" / "authorized-keys.json"
        # whoami answers for the real account, which decides which file applies.
        code, output = self.powershell(f". '{CONSUMERS / 'lib.ps1'}'\nexit [int](Test-AdministratorAccount)")
        if code != 1:
            self.skipTest("the test account is not an administrator")
        self.assertEqual(self.consumer("ssh-authorized-keys.ps1", f"{self.KEYS} verify")[0], 4)
        code, output = self.operation("authorized-keys.ps1", {
            # Ignored: the step derives its own paths.
            "Destination": str(self.base / "elsewhere"), "Keys": self.KEY_A})
        self.assertFalse((self.base / "elsewhere").exists())
        self.assertEqual(code, 0, output)
        self.assertEqual(target.read_text(), f"{self.KEY_B}\n{self.KEY_A}\n")
        code, output = self.consumer("ssh-authorized-keys.ps1", f"{self.KEYS} verify")
        self.assertEqual(code, 0, output)
        target.write_text(self.KEY_B + "\n")
        code, output = self.consumer("ssh-authorized-keys.ps1", f"{self.KEYS} verify")
        self.assertEqual(code, 4, output)
        self.assertIn("changed since the last apply", output)

    def test_remote_login_states(self):
        network = ("function Get-NetFirewallRule { [pscustomobject]@{ Enabled = 'True'; Action = 'Allow'; "
                   "Profile = 'Private' } }\nfunction Get-NetConnectionProfile { [pscustomobject]@{ "
                   "InterfaceAlias = 'Ethernet'; NetworkCategory = '%s' } }\n")
        service = "function Get-Service { [pscustomobject]@{ StartType = '%s'; Status = '%s' } }\n"
        running = service % ("Automatic", "Running")
        for fakes, expected, text in (
            ("function Get-Service { }\n", 4, "not installed"),
            (service % ("Manual", "Running"), 4, "not automatically"),
            (service % ("Automatic", "Stopped"), 4, "not running"),
            (running + network % "Private", 0, "Verified"),
            (running + network % "Public", 5, "Private networks only"),
        ):
            with self.subTest(text=text):
                code, output = self.consumer("remote-login.ps1", "-Mode verify -ConfigId r", fakes)
                self.assertEqual(code, expected, output)
                self.assertIn(text, " ".join(output.split()))

    # -- power -----------------------------------------------------------------
    def test_power_settings_read_the_plugged_in_value(self):
        fake = ("function powercfg.exe { 'Possible: 0x00000000', 'Max: 0xffffffff', "
                "'AC: 0x%08x', 'DC: 0x00000258' }\n")
        arguments = "-Mode verify -ConfigId p -Settings sleep=0"
        for seconds, expected in ((0, 0), (600, 4), (30, 4)):
            with self.subTest(seconds=seconds):
                code, output = self.consumer("power-settings.ps1", arguments, fake % seconds)
                self.assertEqual(code, expected, output)
        code, output = self.consumer("power-settings.ps1", arguments, "function powercfg.exe { }")
        self.assertEqual(code, 1, output)
        self.assertIn("does not report", output)

    # -- pins ------------------------------------------------------------------
    def test_pin_layouts_are_valid_and_ordered(self):
        pins = next(node for node in winvm_plan()["nodes"] if node.get("kind") == "pinned-apps")["args"]
        listing = ", ".join(f"'{pin}'" for pin in pins)
        code, output = self.powershell(f"""
. '{CONSUMERS / 'pins-lib.ps1'}'
$pins = @(ConvertFrom-PinList @({listing}))
[IO.File]::WriteAllText('{self.base / 't.xml'}', (Get-PinLayout 'taskbar' $pins))
[IO.File]::WriteAllText('{self.base / 's.json'}', (Get-PinLayout 'start_menu' $pins))
[IO.File]::WriteAllText('{self.base / 'one.json'}', (Get-PinLayout 'start_menu' @(ConvertFrom-PinList 'start_menu:a=aumid@A')))""")
        self.assertEqual(code, 0, output)
        namespace = "{http://schemas.microsoft.com/Start/2014/TaskbarLayout}"
        layout = ElementTree.parse(self.base / "t.xml").getroot()
        entries = [entry for entry in next(layout.iter(f"{namespace}TaskbarPinList"))]
        self.assertEqual(len(entries), sum(pin.startswith("taskbar:") for pin in pins))
        start = json.loads((self.base / "s.json").read_text())
        self.assertIs(start["applyOnce"], False)
        wanted = {"taskbar": [], "start_menu": []}
        for pin in pins:
            surface, target = pin.split(":", 1)
            wanted[surface].append(target.split("@", 1)[1])
        self.assertEqual([next(iter(entry.attrib.values())) for entry in entries], wanted["taskbar"])
        self.assertEqual([next(iter(pin.values())) for pin in start["pinnedList"]], wanted["start_menu"])
        for entry in entries:
            name, value = next(iter(entry.attrib.items()))
            self.assertEqual(name, "AppUserModelID" if "!" in value else
                             "DesktopApplicationLinkPath" if value.endswith(".lnk") else "DesktopApplicationID")
        # A single pin must still be a JSON list.
        self.assertEqual(json.loads((self.base / "one.json").read_text())["pinnedList"], [{"desktopAppId": "A"}])

    def test_pins_report_the_wanted_order_and_respect_other_policies(self):
        payload = base64.b64encode(json.dumps(["taskbar:a=aumid@A", "taskbar:b=aumid@B"]).encode()).decode()
        arguments = f"-ConfigId p -PinsBase64 {payload} -Mode"
        code, output = self.consumer("pinned-apps.ps1", f"{arguments} verify", "function Get-ItemProperty { }")
        self.assertEqual(code, 4, output)
        self.assertIn("taskbar order is not set to: a, b", output)
        corporate = "function Get-ItemProperty { [pscustomobject]@{ StartLayoutFile = 'C:\\corp.xml' } }"
        code, output = self.consumer("pinned-apps.ps1", f"{arguments} apply", corporate)
        self.assertEqual(code, 5, output)
        self.assertIn("C:\\corp.xml", output)

    def test_pins_apply_does_not_require_exporting_the_start_layout(self):
        payload = base64.b64encode(json.dumps(["taskbar:a=aumid@A"]).encode()).decode()
        arguments = f"-ConfigId p -PinsBase64 {payload} -Mode apply"
        fakes = r"""
function Get-ItemProperty { return $null }
function Get-StartApps { [pscustomobject]@{ AppID = 'A' } }
function Export-StartLayout { throw 'must not be called' }
"""
        # Not a fake Invoke-Elevated: lib.ps1 would replace it.
        helper = self.helper(node="desktop.pinned-apps")
        code, output = self.consumer("pinned-apps.ps1", arguments, fakes)
        self.assertEqual(code, 0, output)
        self.assertEqual([(item["operation"], item["values"]) for item in helper.requests], [("pinned-apps", {})])
        self.assertIn('Start layout was not backed up', output)
        self.assertNotIn('must not be called', output)

    # -- OneDrive --------------------------------------------------------------
    def onedrive(self, mode):
        if "MCFG_HELPER" not in self.env:
            def remove(request):
                state = self.base / "ProgramData"
                (state / "machine").unlink(missing_ok=True)
                (state / "policy").write_text("1")
                with (state / "ran").open("a") as stream:
                    stream.write(f"helper|-Operation {request['operation']}\n")
                return {"Code": 0, "Message": "ok"}
            self.helper(remove, "windows.clear-apps")
        return self.consumer("strip-onedrive.ps1", f"-ConfigId o -Mode {mode}", ONEDRIVE)

    def onedrive_state(self, name, text="1"):
        path = self.base / "ProgramData" / name
        path.write_text(text)
        return path

    def test_onedrive_is_removed_blocked_and_stays_converged(self):
        self.onedrive_state("user", r'"C:\x y\OneDriveSetup.exe"  /uninstall ')
        self.onedrive_state("machine", r'"C:\p\OneDriveSetup.exe"  /uninstall  /allusers ')
        folder = self.base / "UserProfile" / "OneDrive"
        folder.mkdir()
        (folder / "desktop.ini").write_text("icon")
        ran = self.base / "ProgramData" / "ran"
        code, output = self.onedrive("verify")
        self.assertEqual(code, 4, output)
        for text in ("for this user", "for all users", "policy", "empty folder"):
            self.assertIn(text, output)
        self.assertFalse(ran.exists())
        self.assertTrue((folder / "desktop.ini").exists())
        code, output = self.onedrive("apply")
        self.assertEqual(code, 0, output)
        self.assertFalse(folder.exists())
        calls = ran.read_text().splitlines()
        self.assertEqual(calls[0], r"C:\x y\OneDriveSetup.exe|/uninstall")
        self.assertIn("-Operation strip-onedrive", calls[1])
        for mode in ("verify", "apply"):
            self.assertEqual(self.onedrive(mode)[0], 0)
        self.assertEqual(len(ran.read_text().splitlines()), 2)

    def folders(self, shell, legacy=None):
        self.onedrive_state("shell", json.dumps(shell))
        if legacy is not None:
            self.onedrive_state("legacy", json.dumps(legacy))

    def state(self, name):
        return json.loads((self.base / "ProgramData" / name).read_text())

    def test_onedrive_leftovers_are_archived_never_deleted(self):
        self.onedrive_state("user", r"C:\x\OneDriveSetup.exe /uninstall")
        home = self.base / "UserProfile"
        business = home / "OneDrive - Work"
        for folder in (business, home / "OneDrive" / "sub"):
            folder.mkdir(parents=True)
        (business / "report.txt").write_text("keep")
        (home / "OneDrive" / "notes.txt").write_text("personal")
        code, output = self.onedrive("verify")
        self.assertEqual(code, 4, output)
        self.assertIn("still holds files to archive in OneDriveOld", output)
        code, output = self.onedrive("apply")
        self.assertEqual(code, 0, output)
        archive = home / "OneDriveOld"
        self.assertEqual((archive / "OneDrive - Work" / "report.txt").read_text(), "keep")
        self.assertEqual((archive / "notes.txt").read_text(), "personal")
        self.assertTrue((archive / "sub").is_dir())
        self.assertFalse((home / "OneDrive").exists() or business.exists())
        code, output = self.onedrive("verify")
        self.assertEqual(code, 0, output)
        self.assertIn("Archived files are in", output)

    def test_onedrive_restores_user_folders_to_their_standard_places(self):
        self.onedrive_state("user", r"C:\x\OneDriveSetup.exe /uninstall")
        home = self.base / "UserProfile"
        old, synced = home / "OneDriveOld", home / "OneDrive"
        (old / "Documents" / "WindowsPowerShell").mkdir(parents=True)
        (old / "Documents" / "WindowsPowerShell" / "profile.ps1").write_text("profile")
        (old / "Documents" / "desktop.ini").write_text("documents icon")
        (synced / "Desktop").mkdir(parents=True)
        (synced / "Desktop" / "app.lnk").write_text("shortcut")
        (old / "Pictures" / "Camera Roll").mkdir(parents=True)
        (old / "Pictures" / "Camera Roll" / "photo.jpg").write_text("photo")
        (old / "Pictures" / "desktop.ini").write_text("onedrive icon")
        (home / "Pictures" / "Camera Roll").mkdir(parents=True)
        (home / "Pictures" / "Camera Roll" / "older.jpg").write_text("older")
        (home / "Pictures" / "desktop.ini").write_text("standard icon")
        documents = "%USERPROFILE%\\OneDriveOld\\Documents"
        self.folders({
            "Desktop": "%USERPROFILE%\\OneDrive\\Desktop", "Personal": documents,
            "{F42EE2D3-909F-4907-8871-4C22FC0BF756}": documents,
            "My Pictures": "%USERPROFILE%\\OneDriveOld\\Pictures",
            "{AB5FB87B-7CE2-4F83-915D-550846C9537B}": "%USERPROFILE%\\OneDriveOld\\Pictures\\Camera Roll",
            "My Video": "%USERPROFILE%\\Videos",
        }, legacy={"Desktop": str(synced / "Desktop"), "My Video": str(home / "Videos")})
        code, output = self.onedrive("verify")
        self.assertEqual(code, 4, output)
        for text in ("Desktop points to", "Documents points to", "Pictures points to", "Camera Roll points to"):
            self.assertIn(text, output)
        self.assertNotIn("Videos points to", output)
        self.assertTrue((old / "Documents" / "WindowsPowerShell" / "profile.ps1").exists())  # verify moves nothing
        code, output = self.onedrive("apply")
        self.assertEqual(code, 0, output)
        self.assertIn("Sign out and back in", output)
        self.assertEqual((home / "Documents" / "WindowsPowerShell" / "profile.ps1").read_text(), "profile")
        self.assertEqual((home / "Documents" / "desktop.ini").read_text(), "documents icon")
        self.assertEqual((home / "Desktop" / "app.lnk").read_text(), "shortcut")
        self.assertEqual({p.name for p in (home / "Pictures" / "Camera Roll").iterdir()}, {"photo.jpg", "older.jpg"})
        self.assertEqual((home / "Pictures" / "desktop.ini").read_text(), "standard icon")
        self.assertFalse(old.exists() or synced.exists())
        shell = self.state("shell")
        self.assertEqual(shell["Desktop"], "%USERPROFILE%\\Desktop")
        self.assertEqual(shell["Personal"], "%USERPROFILE%\\Documents")
        self.assertEqual(shell["{F42EE2D3-909F-4907-8871-4C22FC0BF756}"], "%USERPROFILE%\\Documents")
        self.assertEqual(shell["{AB5FB87B-7CE2-4F83-915D-550846C9537B}"], "%USERPROFILE%\\Pictures\\Camera Roll")
        self.assertEqual(shell["My Video"], "%USERPROFILE%\\Videos")
        self.assertEqual(self.state("legacy")["Desktop"], str(home / "Desktop"))
        self.assertEqual(self.onedrive("verify")[0], 0)

    def conflict(self, answers=None):
        self.onedrive_state("user", r"C:\x\OneDriveSetup.exe /uninstall")
        home = self.base / "UserProfile"
        (home / "OneDrive" / "Desktop").mkdir(parents=True)
        (home / "OneDrive" / "Desktop" / "same.txt").write_text("from onedrive")
        (home / "OneDrive" / "Desktop" / "other.txt").write_text("other")
        (home / "Desktop").mkdir()
        (home / "Desktop" / "same.txt").write_text("already home")
        self.folders({"Desktop": "%USERPROFILE%\\OneDrive\\Desktop"})
        if answers is not None:
            self.onedrive_state("answers", "\n".join(answers) + "\n")
        return home

    def test_onedrive_conflict_can_go_to_the_archive(self):
        home = self.conflict(["", "m"])
        code, output = self.onedrive("apply")
        self.assertEqual(code, 0, output)
        prompts = (self.base / "ProgramData" / "prompts").read_text()
        self.assertEqual(prompts.count("press m to move the OneDrive copy to OneDriveOld"), 2)
        self.assertEqual((home / "Desktop" / "same.txt").read_text(), "already home")
        self.assertEqual((home / "Desktop" / "other.txt").read_text(), "other")
        self.assertEqual((home / "OneDriveOld" / "Desktop" / "same.txt").read_text(), "from onedrive")
        self.assertFalse((home / "OneDrive").exists())
        self.assertEqual(self.state("shell")["Desktop"], "%USERPROFILE%\\Desktop")

    def test_onedrive_conflict_already_in_the_archive_stays_there(self):
        # As on winvm: the first design pointed Desktop at OneDriveOld\Desktop.
        self.onedrive_state("user", r"C:\x\OneDriveSetup.exe /uninstall")
        home = self.base / "UserProfile"
        (home / "OneDriveOld" / "Desktop").mkdir(parents=True)
        (home / "OneDriveOld" / "Desktop" / "same.txt").write_text("archived")
        (home / "OneDriveOld" / "Desktop" / "app.lnk").write_text("shortcut")
        (home / "Desktop").mkdir()
        (home / "Desktop" / "same.txt").write_text("already home")
        self.folders({"Desktop": "%USERPROFILE%\\OneDriveOld\\Desktop"})
        self.onedrive_state("answers", "m\n")
        code, output = self.onedrive("apply")
        self.assertEqual(code, 0, output)
        self.assertEqual((home / "Desktop" / "app.lnk").read_text(), "shortcut")
        self.assertEqual((home / "OneDriveOld" / "Desktop" / "same.txt").read_text(), "archived")
        self.assertEqual((home / "Desktop" / "same.txt").read_text(), "already home")
        self.assertEqual(self.state("shell")["Desktop"], "%USERPROFILE%\\Desktop")
        self.assertEqual(self.onedrive("verify")[0], 0)

    def test_onedrive_conflict_resolved_by_hand_then_enter(self):
        home = self.conflict(["resolve"])
        code, output = self.onedrive("apply")
        self.assertEqual(code, 0, output)
        self.assertEqual((home / "Desktop" / "same.txt").read_text(), "from onedrive")
        self.assertFalse((home / "OneDriveOld").exists())

    def test_onedrive_conflict_without_a_terminal_changes_nothing_it_cannot_ask_about(self):
        home = self.conflict()
        code, output = self.onedrive("apply")
        self.assertEqual(code, 4, output)
        self.assertIn("conflicts need resolving at a terminal", output)
        self.assertEqual((home / "OneDrive" / "Desktop" / "same.txt").read_text(), "from onedrive")
        self.assertEqual((home / "Desktop" / "same.txt").read_text(), "already home")
        self.assertEqual((home / "Desktop" / "other.txt").read_text(), "other")
        # Still points at the old place, so the next run at a terminal asks again.
        self.assertEqual(self.state("shell")["Desktop"], "%USERPROFILE%\\OneDrive\\Desktop")
        self.assertFalse((home / "OneDriveOld").exists())

    def test_onedrive_files_move_only_after_sync_stops(self):
        self.onedrive_state("user", r"C:\x\other.exe /uninstall")  # an uninstall that is refused
        home = self.base / "UserProfile"
        (home / "OneDrive" / "Documents").mkdir(parents=True)
        (home / "OneDrive" / "Documents" / "important.txt").write_text("keep")
        self.folders({"Personal": "%USERPROFILE%\\OneDrive\\Documents"})
        code, output = self.onedrive("apply")
        self.assertEqual(code, 4, output)
        self.assertTrue((home / "OneDrive" / "Documents" / "important.txt").exists())
        self.assertFalse((home / "Documents").exists())

    def test_onedrive_uninstall_failures_are_reported(self):
        self.onedrive_state("user", r"C:\x\other.exe /uninstall")
        code, output = self.onedrive("apply")
        self.assertEqual(code, 4, output)
        self.assertIn("not recognized", output)
        self.assertFalse((self.base / "ProgramData" / "ran").exists())
        self.onedrive_state("user", r"C:\x\OneDriveSetup.exe /uninstall")
        self.env["FAKE_STUCK"] = "1"
        code, output = self.onedrive("apply")
        self.assertEqual(code, 4, output)
        self.assertIn("still registered", output)

    def test_onedrive_elevated_step_uninstalls_before_blocking(self):
        self.onedrive_state("machine", r'"C:\p\OneDriveSetup.exe" /uninstall /allusers')
        self.env["FAKE_STUCK"] = "1"
        self.assertEqual(self.operation("strip-onedrive.ps1", {}, ONEDRIVE)[0], 4)
        self.assertFalse((self.base / "ProgramData" / "policy").exists())
        del self.env["FAKE_STUCK"]
        code, output = self.operation("strip-onedrive.ps1", {}, ONEDRIVE)
        self.assertEqual(code, 0, output)
        self.assertFalse((self.base / "ProgramData" / "machine").exists())
        self.assertTrue((self.base / "ProgramData" / "policy").exists())

    # -- WSL -------------------------------------------------------------------
    def wsl(self, mode):
        if "MCFG_HELPER" not in self.env:
            def install(request):
                program = self.base / "ProgramFiles" / "WSL"
                program.mkdir(exist_ok=True)
                (program / "wsl.exe").write_text("")
                (self.base / "ProgramData" / "feature").write_text("1")
                with (self.base / "ProgramData" / "ran").open("a") as stream:
                    stream.write("installed\n")
                return {"Code": 0, "Message": "ok"}
            self.helper(install, "windows.wsl")
        return self.consumer("wsl.ps1", f"-ConfigId w -Mode {mode}", WSL)

    def test_wsl_waits_for_a_restart_before_it_converges(self):
        ran = self.base / "ProgramData" / "ran"
        code, output = self.wsl("verify")
        self.assertEqual(code, 4, output)
        self.assertIn("WSL is not installed; the Windows feature", output)
        self.assertFalse(ran.exists())
        code, output = self.wsl("apply")
        self.assertEqual(code, 4, output)
        self.assertIn("Restart Windows", output)
        # Still not restarted: says so, and doesn't install again.
        for mode in ("verify", "apply"):
            code, output = self.wsl(mode)
            self.assertEqual(code, 4, output)
            self.assertIn("not active yet", output)
        (self.base / "ProgramData" / "restarted").write_text("1")
        for mode in ("verify", "apply"):
            self.assertEqual(self.wsl(mode)[0], 0)
        self.assertEqual(len(ran.read_text().splitlines()), 1)

    def test_wsl_needs_virtualization_before_anything_is_installed(self):
        self.env["FAKE_VIRTUAL"] = "no"
        for mode in ("verify", "apply"):
            code, output = self.wsl(mode)
            self.assertEqual(code, 4, output)
            self.assertIn("nested virtualization", output)
        self.assertFalse((self.base / "ProgramData" / "ran").exists())

    def test_wsl_accepts_a_running_hypervisor_as_virtualization(self):
        # Regression: on winvm, after the restart that activated Virtual Machine
        # Platform, the processor flag read false and WSL was reported missing.
        self.env["FAKE_VIRTUAL"] = "hypervisor"
        for name in ("feature", "restarted"):
            (self.base / "ProgramData" / name).write_text("1")
        (self.base / "ProgramFiles" / "WSL").mkdir()
        (self.base / "ProgramFiles" / "WSL" / "wsl.exe").write_text("")
        code, output = self.wsl("verify")
        self.assertEqual(code, 0, output)

    def test_wsl_elevated_step_installs_no_distribution(self):
        for exit_code, expected in (("0", 0), ("3010", 0), ("1", 1)):
            self.env["FAKE_EXIT"] = exit_code
            code, output = self.operation("wsl.ps1", {}, WSL)
            self.assertEqual(code, expected, output)
        self.assertRegex((self.base / "ProgramData" / "ran").read_text(), r"System32\\wsl.exe --install --no-distribution\n")

    # -- SMB -------------------------------------------------------------------
    def test_smb_reads_no_secret_when_the_path_is_down(self):
        called = self.base / "op-called"
        (self.bin / "op.cmd").write_text(f'@echo x > "{called}"\n@echo secret\n')
        code, output = self.consumer("smb-share-mount.ps1", f"{self.SMB} apply", "function Get-Service { }")
        self.assertEqual(code, 4, output)
        self.assertIn("Credentials were not retrieved", output)
        self.assertFalse(called.exists())
        self.assertEqual(self.consumer("smb-share-mount.ps1", f"{self.SMB} verify")[0], 4)

    def test_smb_refuses_an_occupied_drive(self):
        fake = "function Get-ItemProperty { [pscustomobject]@{ RemotePath = '\\\\other\\share' } }"
        self.assertEqual(self.consumer("smb-share-mount.ps1", f"{self.SMB} apply", fake)[0], 5)

    def test_passwords_never_reach_a_command_line_or_an_elevation_request(self):
        for path in CONSUMERS.rglob("*.ps1"):
            self.assertNotRegex(path.read_text(encoding="utf-8"), r"(?i)&\s*(cmdkey|net(\.exe)? use)", path.name)
        self.assertNotIn("Invoke-Elevated", (CONSUMERS / "smb-share-mount.ps1").read_text(encoding="utf-8"))

    # -- WireGuard ---------------------------------------------------------------
    def endpoint_switch(self, mode, change=""):
        root = self.base / "ProgramData" / "WireGuardEndpointSwitch"
        if not root.exists():
            root.mkdir()
            for name in ("Set-WireGuardEndpoint.ps1", "Show-WireGuardEndpointStatus.ps1"):
                shutil.copyfile(CONSUMERS.parent / "wireguard" / name, root / name)
        fakes = r"""
function Get-Service { return @{ Status = 'Running' } }
function Get-ScheduledTask($TaskName, $TaskPath) {
    if ($TaskPath -ne '\') { throw 'unexpected task path' }
    if ($TaskName -eq 'WireGuard Endpoint Auto-Switch') {
        return @{ Principal = @{ UserId = 'SYSTEM' }; Actions = @(@{ Arguments = Get-ExpectedArguments }) }
    }
    $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $trigger = @{ UserId = $sid; Enabled = $true; CimClass = @{ CimClassName = 'MSFT_TaskLogonTrigger' } }
    $principal = @{ UserId = $sid; RunLevel = 'Limited'; LogonType = 'Interactive' }
    $action = @{
        Execute = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
        Arguments = '-NoProfile -NonInteractive -STA -WindowStyle Hidden -File "{0}\Show-WireGuardEndpointStatus.ps1" -Watch' -f $InstallRoot
        WorkingDirectory = $InstallRoot
    }
    $task = @{ Actions = @($action); Principal = $principal; Triggers = @($trigger); Settings = @{ Enabled = $true } }
    """ + change + """
    return $task
}
"""
        args = ("-TunnelName T -EndpointHostname vpn.example -Port 51821 -LocalEndpoint 192.0.2.1 "
                "-RemoteEndpoint 192.0.2.2 -ProbeAddress 10.8.0.10 -CooldownSeconds 20 -VerificationSeconds 12")
        return self.consumer("wireguard-endpoint-switch.ps1", f"-Mode {mode} {args}", fakes)

    def test_endpoint_notifier_migrates_legacy_task_even_when_launcher_quarantined(self):
        helper = self.helper(node="wireguard.endpoint-switch")
        legacy = r"""
    $action.Execute = Join-Path $env:SystemRoot 'System32\wscript.exe'
    $action.Arguments = '//B //E:JScript "{0}\Start-WireGuardEndpointNotifier.js"' -f $InstallRoot
"""
        code, output = self.endpoint_switch("verify", legacy)
        self.assertEqual(code, 4, output)
        self.assertIn("retired launcher", output)
        self.assertEqual(helper.requests, [])
        code, output = self.endpoint_switch("apply", legacy)
        self.assertEqual(code, 0, output)
        self.assertEqual([req["operation"] for req in helper.requests], ["endpoint-switch"])
        for mode in ("verify", "apply"):
            code, output = self.endpoint_switch(mode)
            self.assertEqual(code, 0, output)
        self.assertEqual(len(helper.requests), 1)

    def test_endpoint_notifier_action_is_a_direct_powershell_tray_task(self):
        # Construct the Windows CIM objects in memory. Never register or start a task.
        code, output = self.powershell(f"""
$ErrorActionPreference = 'Stop'
. '{CONSUMERS.parent / 'wireguard' / 'EndpointNotifierTask.ps1'}'
$settings = Get-NotifierAction (Join-Path $env:ProgramData 'WireGuard Test')
$action = New-ScheduledTaskAction @settings
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-ScheduledTaskPrincipal -UserId $identity.Name -LogonType Interactive -RunLevel Limited
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $identity.Name
$trigger.Delay = 'PT25S'
$task = New-ScheduledTask -Action $action -Principal $principal -Trigger $trigger -Settings (New-ScheduledTaskSettingsSet)
$problem = Get-NotifierTaskProblem $task $settings.WorkingDirectory $identity.User.Value
if ($problem) {{ throw $problem }}
$action | Select-Object Execute, Arguments, WorkingDirectory | ConvertTo-Json -Compress
""")
        self.assertEqual(code, 0, output)
        action = json.loads(output)
        folder = self.base / "ProgramData" / "WireGuard Test"
        self.assertEqual(Path(action["WorkingDirectory"]), folder)
        self.assertEqual(Path(action["Execute"]), Path(os.environ["SystemRoot"]) /
                         "System32/WindowsPowerShell/v1.0/powershell.exe")
        self.assertTrue(action["Arguments"].endswith(f'-File "{folder / "Show-WireGuardEndpointStatus.ps1"}" -Watch'))
        self.assertNotIn("ExecutionPolicy", action["Arguments"])

    def test_endpoint_notifier_missing_and_conflicting_registrations(self):
        helper = self.helper()
        code, output = self.endpoint_switch("verify", "return $null")
        self.assertEqual(code, 4, output)
        self.assertIn("Login Status", output)
        for change in ("$principal.RunLevel = 'Highest'", "$principal.UserId = 'S-1-5-18'",
                       "$action.Arguments = '-File other.ps1'", "$task.Actions += $action",
                       "$trigger.UserId = 'S-1-5-18'", "$task.Settings.Enabled = $false"):
            with self.subTest(change=change):
                code, output = self.endpoint_switch("apply", change)
                self.assertEqual(code, 5, output)
                self.assertIn("Drift:", output)
        self.assertEqual(helper.requests, [])

    def wireguard_home(self):
        folder = self.base / "ProgramFiles" / "WireGuard"
        (folder / "Data" / "Configurations").mkdir(parents=True)
        shutil.copy(WG, folder / "wg.exe")
        return {"Tunnel": "T", "EndpointHost": "vpn.example", "EndpointPort": 51821, "AllowedIPs": "10.8.0.0/24",
                "Keepalive": 25, "ServerKey": "A" * 43 + "="}

    def enroll(self, request, address="10.8.0.23/32"):
        """prepare, then enroll, in one session: the key is held only in its State."""
        path = self.base / "request.json"
        path.write_text(json.dumps(request), encoding="utf-8")
        return self.powershell(f"""
. '{CONSUMERS / 'lib.ps1'}'
function Protect-ManagedDirectory([string]$Path) {{ [IO.Directory]::CreateDirectory($Path) | Out-Null }}
function Assert-AdminOnly([string[]]$Paths) {{ }}
{WIREGUARD}
function Read-Host {{ throw 'an elevated step must never ask' }}
$state = @{{}}
$op = '{CONSUMERS / 'elevated' / 'wireguard-tunnel.ps1'}'
$request = Read-JsonFile '{path}'
$request | Add-Member -NotePropertyName Action -NotePropertyValue prepare -Force
$request | Add-Member -NotePropertyName Address -NotePropertyValue '{address}' -Force
try {{
    $first = @(& $op -Request $request -State $state)[-1]
    Write-Output "PUBLIC $($first.Data.PublicKey)"
    $request.Action = 'enroll'
    $result = @(& $op -Request $request -State $state)[-1]
}}
catch {{ $result = @{{ Code = 1; Message = $_.Exception.Message }} }}
Write-Output "RESULT $($result.Code) $($result.Message)"
exit $result.Code""")

    @needs_wg
    def test_enrollment_keeps_its_key_until_activated(self):
        request = self.wireguard_home()
        state = self.base / "ProgramData" / "MachineConfigs" / "wireguard"
        code, output = self.enroll(request)
        self.assertEqual(code, 0, output)
        self.assertIn("not activated", output)
        self.assertFalse((self.base / "ProgramData" / "service-running").exists())
        client = json.loads((state / "T.client.json").read_text())
        configuration = (self.base / "ProgramData" / "seen.conf").read_text()
        private = configuration.split("PrivateKey = ")[1].split("\n")[0]
        # The key is the pair of the one shown to the operator, and stays private.
        derived = subprocess.run([str(WG), "pubkey"], input=(private + "\n").encode(), capture_output=True)
        self.assertEqual(derived.stdout.decode().strip(), client["public_key"])
        self.assertIn(client["public_key"], output)
        self.assertNotIn(private, output + "".join(path.read_text() for path in state.iterdir()))
        self.assertIn("Address = 10.8.0.23/32\n", configuration)
        code, output = self.consumer("wireguard-client-tunnel.ps1", f"{self.TUNNEL} verify",
                                     "function Get-Service { }")
        self.assertEqual(code, 4, output)
        self.assertIn("saved but not active", output)
        code, output = self.operation("wireguard-tunnel.ps1", {**request, "Action": "activate"}, WIREGUARD)
        self.assertEqual(code, 0, output)
        self.assertEqual(json.loads((state / "T.client.json").read_text()), client)
        stopped = "function Get-Service { [pscustomobject]@{ Status = 'Stopped'; StartType = 'Automatic' } }"
        code, output = self.consumer("wireguard-client-tunnel.ps1", f"{self.TUNNEL} verify", stopped)
        self.assertEqual(code, 4, output)
        self.assertIn("service is Stopped", output)

    @needs_wg
    def test_changed_settings_keep_the_key_and_a_failure_restores_them(self):
        request = self.wireguard_home()
        store = self.base / "ProgramFiles" / "WireGuard" / "Data" / "Configurations"
        self.assertEqual(self.enroll(request)[0], 0)
        self.assertEqual(self.operation("wireguard-tunnel.ps1", {**request, "Action": "activate"}, WIREGUARD)[0], 0)
        seen = self.base / "ProgramData" / "seen.conf"
        private = seen.read_text().split("PrivateKey = ")[1].split("\n")[0]
        # `wg show` needs a live tunnel, so only that call is answered by a fake.
        library = (CONSUMERS / "wireguard-lib.ps1").read_text(encoding="utf-8")
        copy = self.base / "consumers"
        shutil.copytree(CONSUMERS, copy)
        (copy / "wireguard-lib.ps1").write_text(library.replace(
            "[string]$InputText = '') {\n",
            f"[string]$InputText = '') {{\n    if ($Arguments -like 'show *') {{ return '{private}' }}\n"),
            encoding="utf-8")
        changed = {**request, "Action": "update", "AllowedIPs": "10.8.0.0/24,10.13.0.0/24"}

        def update(**env):
            self.env.update(env)
            original = globals()["CONSUMERS"]
            globals()["CONSUMERS"] = copy
            try:
                return self.operation("wireguard-tunnel.ps1", changed, WIREGUARD)
            finally:
                globals()["CONSUMERS"] = original
        before = (store / "T.conf.dpapi").read_text()
        code, output = update(FAKE_ENCRYPT="no")
        self.assertEqual(code, 1, output)
        self.assertIn("were restored", output)
        self.assertEqual((store / "T.conf.dpapi").read_text(), before)
        code, output = update(FAKE_ENCRYPT="yes")
        self.assertEqual(code, 0, output)
        self.assertNotIn(private, output)
        after = (store / "T.conf.dpapi").read_text()
        self.assertIn("AllowedIPs = 10.8.0.0/24,10.13.0.0/24", after)
        self.assertIn(f"PrivateKey = {private}\n", after)
        self.assertEqual([path.name for path in store.iterdir()], ["T.conf.dpapi"])

    @needs_wg
    def test_unencrypted_configuration_is_deleted(self):
        request = self.wireguard_home()
        self.env["FAKE_ENCRYPT"] = "no"
        code, output = self.enroll(request)
        self.assertEqual(code, 1, output)
        self.assertIn("did not encrypt", output)
        self.assertEqual(list((self.base / "ProgramFiles/WireGuard/Data/Configurations").iterdir()), [])
        self.assertFalse(list((self.base / "ProgramData/MachineConfigs").rglob("*.json")))

    def test_a_hand_made_tunnel_is_left_alone(self):
        fake = "function Get-Service { [pscustomobject]@{ Status = 'Running'; StartType = 'Automatic' } }"
        for mode in ("verify", "apply"):
            code, output = self.consumer("wireguard-client-tunnel.ps1", f"{self.TUNNEL} {mode}", fake)
            self.assertEqual(code, 5, output)
            self.assertIn("did not create", output)


    # -- remote shutdown ---------------------------------------------------------
    SHUTDOWN_ARGS = ("-ConfigId power.remote-shutdown -Account device-shutdown -AllowedFrom 10.13.0.0/24 "
                     "-Vault v -Item i -Field f -Mode")
    STOCK_SSHD = (b"# This is the sshd server system-wide configuration file.\r\n"
                  b"AuthorizedKeysFile\t.ssh/authorized_keys\r\n"
                  b"Subsystem\tsftp\tsftp-server.exe\r\n\r\n"
                  b"Match Group administrators\r\n"
                  b"       AuthorizedKeysFile __PROGRAMDATA__/ssh/administrators_authorized_keys\r\n")

    def shutdown_home(self):
        server = self.base / "ProgramData" / "ssh"
        server.mkdir()
        (server / "sshd_config").write_bytes(self.STOCK_SSHD)
        (self.bin / "sshd.cmd").write_text(
            '@copy /y "%3" "%ProgramData%\\tested" >nul\n'
            '@if "%FAKE_SSHD_TEST%"=="fail" (echo Bad configuration option: PermitTTY& exit /b 255)\n'
            "@exit /b 0\n")
        return server

    def shutdown_request(self, key=None):
        return {"Account": "device-shutdown", "AllowedFrom": "10.13.0.0/24", "Key": key or self.KEY_A}

    def shutdown_line(self):
        return f'from="10.13.0.0/24",no-port-forwarding,no-agent-forwarding,no-X11-forwarding,no-pty {self.KEY_A}'

    def ran(self):
        path = self.base / "ProgramData" / "ran"
        return path.read_text() if path.exists() else ""

    def test_remote_shutdown_verify_states(self):
        server = self.shutdown_home()
        user = self.base / "ProgramData" / "user"
        for setup, expected, text in (
            (lambda: self.env.update(FAKE_SSHD="none"), 4, "ssh.remote-login does that"),
            (lambda: self.env.pop("FAKE_SSHD"), 4, "'device-shutdown' does not exist"),
            (lambda: user.write_text("enabled"), 4, "no remote-shutdown block"),
            (lambda: self.env.update(FAKE_ADMIN="1"), 5, "is an administrator"),
            (lambda: (self.env.pop("FAKE_ADMIN"), user.write_text("disabled")), 5, "is disabled"),
        ):
            setup()
            with self.subTest(text=text):
                code, output = self.consumer("remote-shutdown.ps1", f"{self.SHUTDOWN_ARGS} verify", SHUTDOWN)
                self.assertEqual(code, expected, output)
                self.assertIn(text, " ".join(output.split()))
        self.assertEqual(self.consumer("remote-shutdown.ps1", self.SHUTDOWN_ARGS.replace(
            "10.13.0.0/24", "10") + " verify", SHUTDOWN)[0], 2)
        self.assertFalse((server / "device-shutdown_authorized_keys").exists())

    def test_remote_shutdown_replaces_an_earlier_block(self):
        # Seen on Ethan-Mini: the first block left keyboard-interactive on. A
        # machine with that block must be upgraded by apply, not called drift.
        server = self.shutdown_home()
        request = self.shutdown_request()
        self.assertEqual(self.operation("remote-shutdown.ps1", request, SHUTDOWN)[0], 0)
        config = (server / "sshd_config").read_bytes()
        old = config.replace(b"    AuthenticationMethods publickey\r\n", b"")
        self.assertNotEqual(old, config)
        (server / "sshd_config").write_bytes(old)
        code, output = self.powershell(f"""
. '{CONSUMERS / 'lib.ps1'}'
. '{CONSUMERS / 'remote-shutdown-lib.ps1'}'
$old = (Get-ShutdownBlock 'device-shutdown') -replace "`n    AuthenticationMethods publickey", ''
$marker = Read-JsonFile '{self.base / "ProgramData/MachineConfigs/ssh/remote-shutdown.json"}'
$marker.block_sha256 = Get-TextHash $old
$info = Get-Item -LiteralPath '{server / "sshd_config"}'
$marker.length = $info.Length
$marker.written_ticks = $info.LastWriteTimeUtc.Ticks.ToString()
[IO.File]::WriteAllText('{self.base / "ProgramData/MachineConfigs/ssh/remote-shutdown.json"}', ($marker | ConvertTo-Json))""")
        self.assertEqual(code, 0, output)
        code, output = self.consumer("remote-shutdown.ps1", f"{self.SHUTDOWN_ARGS} verify", SHUTDOWN)
        self.assertEqual(code, 4, output)
        self.assertIn("earlier remote-shutdown block", " ".join(output.split()))
        self.assertEqual(self.operation("remote-shutdown.ps1", request, SHUTDOWN)[0], 0)
        self.assertEqual((server / "sshd_config").read_bytes(), config)
        self.assertEqual(self.ran().count("restart"), 2)
        code, output = self.consumer("remote-shutdown.ps1", f"{self.SHUTDOWN_ARGS} verify", SHUTDOWN)
        self.assertEqual(code, 0, output)

    def test_remote_shutdown_finishes_an_account_an_earlier_run_created(self):
        # Seen on Ethan-Mini: a run created the account, then failed adding it
        # to Users (a SecurityIdentifier passed to -Member). The next run must
        # add the membership without creating the account again.
        self.shutdown_home()
        (self.base / "ProgramData" / "user").write_text("enabled")
        request = self.shutdown_request()
        code, output = self.operation("remote-shutdown.ps1", request, SHUTDOWN)
        self.assertEqual(code, 0, output)
        self.assertNotIn("created", self.ran())
        self.assertIn("group -SID S-1-5-32-545 -Member S-1-5-21-1-2-3-1001", self.ran())
        self.assertEqual(self.operation("remote-shutdown.ps1", request, SHUTDOWN)[0], 0)
        self.assertEqual(self.ran().count("group -SID"), 1)

    def test_remote_shutdown_installs_once_and_verify_follows_it(self):
        server = self.shutdown_home()
        request = self.shutdown_request()
        code, output = self.operation("remote-shutdown.ps1", request, SHUTDOWN)
        self.assertEqual(code, 0, output)
        self.assertEqual(self.ran().count("created"), 1)
        self.assertIn("group -SID S-1-5-32-545 -Member S-1-5-21-1-2-3-1001", self.ran())
        self.assertIn("-Name device-shutdown -PropertyType DWord -Value 0", self.ran())
        rights = (self.base / "ProgramData" / "rights").read_text()
        self.assertEqual(rights.split(), ["S-1-5-21-1-2-3-1001", "SeShutdownPrivilege,SeRemoteShutdownPrivilege,"
                                          "SeDenyInteractiveLogonRight,SeDenyRemoteInteractiveLogonRight"])
        self.assertEqual((server / "device-shutdown_authorized_keys").read_text(), self.shutdown_line() + "\n")
        config = (server / "sshd_config").read_bytes()
        self.assertTrue(config.startswith(self.STOCK_SSHD))
        self.assertTrue(config.endswith(b"    X11Forwarding no\r\n# END MachineConfigs remote-shutdown\r\n"))
        self.assertIn(b"Match User device-shutdown\r\n", config)
        self.assertIn(b"    PasswordAuthentication no\r\n    AuthenticationMethods publickey\r\n", config)
        self.assertIn(b"    ForceCommand " + os.environ["SystemRoot"].encode() + b"\\System32\\shutdown.exe /s /t 0\r\n", config)
        self.assertEqual((self.base / "ProgramData" / "tested").read_bytes(), config)
        self.assertEqual(self.ran().count("restart"), 1)

        code, output = self.consumer("remote-shutdown.ps1", f"{self.SHUTDOWN_ARGS} verify", SHUTDOWN)
        self.assertEqual(code, 0, output)
        # Again: nothing to change, so sshd keeps running.
        self.assertEqual(self.operation("remote-shutdown.ps1", request, SHUTDOWN)[0], 0)
        self.assertEqual((server / "sshd_config").read_bytes(), config)
        self.assertEqual(self.ran().count("restart"), 1)
        self.assertEqual(self.ran().count("created"), 1)
        # apply with the same key elevates nothing.
        (self.bin / "op.cmd").write_text(f"@echo {self.KEY_A}\n")
        code, output = self.consumer("remote-shutdown.ps1", f"{self.SHUTDOWN_ARGS} apply", SHUTDOWN)
        self.assertEqual(code, 0, output)
        self.assertIn("unchanged", output)
        self.assertNotIn("MCFG_HELPER", self.env)  # with no helper, code 0 means nothing was elevated
        # A different allowed range or key file needs apply.
        code, output = self.consumer("remote-shutdown.ps1", self.SHUTDOWN_ARGS.replace(
            "10.13.0.0/24", "'10.13.0.10,10.13.0.12'") + " verify", SHUTDOWN)
        self.assertEqual(code, 4, output)
        (server / "device-shutdown_authorized_keys").write_text(self.shutdown_line() + "\n# edited\n")
        code, output = self.consumer("remote-shutdown.ps1", f"{self.SHUTDOWN_ARGS} verify", SHUTDOWN)
        self.assertEqual(code, 4, output)
        self.assertIn("changed since the last apply", output)

    def test_remote_shutdown_hand_edits_are_drift(self):
        server = self.shutdown_home()
        self.assertEqual(self.operation("remote-shutdown.ps1", self.shutdown_request(), SHUTDOWN)[0], 0)
        installed = (server / "sshd_config").read_bytes()
        called = self.base / "op-called"
        (self.bin / "op.cmd").write_text(f'@echo x > "{called}"\n@echo {self.KEY_A}\n')
        for config, text in (
            (installed.replace(b"PermitTTY no", b"PermitTTY yes"), "was edited"),
            (installed + b"PasswordAuthentication no\r\n", "move them above the block"),
            (installed + b"# END MachineConfigs remote-shutdown\r\n", "markers"),
        ):
            (server / "sshd_config").write_bytes(config)
            with self.subTest(text=text):
                for mode in ("verify", "apply"):
                    code, output = self.consumer("remote-shutdown.ps1", f"{self.SHUTDOWN_ARGS} {mode}", SHUTDOWN)
                    self.assertEqual(code, 5, output)
                    self.assertIn(text, " ".join(output.split()))
                code, output = self.operation("remote-shutdown.ps1", self.shutdown_request(), SHUTDOWN)
                self.assertEqual(code, 5, output)
                self.assertEqual((server / "sshd_config").read_bytes(), config)
        self.assertFalse(called.exists())

    def test_remote_shutdown_rejected_configuration_is_never_live(self):
        server = self.shutdown_home()
        self.env["FAKE_SSHD_TEST"] = "fail"
        code, output = self.operation("remote-shutdown.ps1", self.shutdown_request(), SHUTDOWN)
        self.assertEqual(code, 1, output)
        self.assertIn("Bad configuration option", output)
        self.assertEqual((server / "sshd_config").read_bytes(), self.STOCK_SSHD)
        self.assertNotIn("created", self.ran())
        self.assertFalse((server / "device-shutdown_authorized_keys").exists())
        self.assertEqual([path.name for path in server.iterdir()], ["sshd_config"])
        # sshd that will not start again gets its old configuration back.
        self.env.pop("FAKE_SSHD_TEST")
        self.env["FAKE_RESTART"] = "fail"
        code, output = self.operation("remote-shutdown.ps1", self.shutdown_request(), SHUTDOWN)
        self.assertEqual(code, 1, output)
        self.assertIn("was restored", output)
        self.assertEqual((server / "sshd_config").read_bytes(), self.STOCK_SSHD)
        self.assertIn("start", self.ran().split())

    def test_remote_shutdown_accepts_one_plain_key_only(self):
        self.shutdown_home()
        (self.base / "ProgramData" / "user").write_text("enabled")
        for value, text in (
            (f"@echo {self.KEY_A}\n@echo {self.KEY_B}\n", "exactly one public key"),
            (f'@echo command="cmd" {self.KEY_A}\n', "public-key lines"),
        ):
            (self.bin / "op.cmd").write_text(value)
            with self.subTest(text=text):
                code, output = self.consumer("remote-shutdown.ps1", f"{self.SHUTDOWN_ARGS} apply", SHUTDOWN)
                self.assertEqual(code, 4, output)
                self.assertIn(text, output)
        (self.bin / "op.cmd").write_text(f"@echo {self.KEY_A}\n")
        helper = self.helper(node="power.remote-shutdown")
        code, output = self.consumer("remote-shutdown.ps1", f"{self.SHUTDOWN_ARGS} apply", SHUTDOWN)
        self.assertEqual(code, 0, output)
        self.assertNotIn("AAAA", output)
        sent, = helper.requests
        # Only the bare key: no line, options or paths.
        self.assertEqual((sent["operation"], sent["values"]), ("remote-shutdown", {"Key": self.KEY_A}))
        for key in (f'command="x" {self.KEY_A}', f"{self.KEY_A}\n{self.KEY_B}", f"{self.KEY_A}\rsecond"):
            code, output = self.operation("remote-shutdown.ps1", self.shutdown_request(key), SHUTDOWN)
            self.assertEqual(code, 2, output)


if __name__ == "__main__":
    unittest.main()
