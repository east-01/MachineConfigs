"""The real Windows consumers, run in Windows PowerShell against temporary folders.

Commands that would change the machine are replaced by functions defined in
the calling scope (functions win over cmdlets). Nothing here is ever elevated.
"""
import base64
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
function Start-Process([string]$FilePath, $ArgumentList, [switch]$Wait, [switch]$PassThru) {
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
function Get-ItemProperty {
    param([string]$LiteralPath, [string]$Path)
    if ($Path) { return }
    $name = switch -Wildcard ($LiteralPath) {
        'HKCU:*OneDriveSetup.exe' { 'user' }
        'HKLM:\SOFTWARE\Microsoft*OneDriveSetup.exe' { 'machine' }
        'HKLM:*Policies*' { 'policy' }
        '*User Shell Folders' { 'shell' }
        default { 'none' }
    }
    if (-not [IO.File]::Exists((State $name))) { return }
    $text = [IO.File]::ReadAllText((State $name))
    switch ($name) {
        'policy' { [pscustomobject]@{ DisableFileSyncNGSC = 1 } }
        'shell' { [pscustomobject]@{ Desktop = "$env:USERPROFILE\Desktop"; Personal = $text } }
        default { [pscustomobject]@{ UninstallString = $text } }
    }
}
function Start-Sleep { }
function New-Item { }
function New-ItemProperty { [IO.File]::WriteAllText((State 'policy'), '1') }
function Set-ItemProperty {
    param([string]$LiteralPath, [string]$Name, [string]$Value)
    if ($Name -eq 'Personal') { [IO.File]::WriteAllText((State 'shell'), $Value) }
}
function Start-Process {
    param([string]$FilePath, $ArgumentList, $Verb, [switch]$NoNewWindow, [switch]$Wait, [switch]$PassThru)
    [IO.File]::AppendAllText((State 'ran'), "$FilePath|$ArgumentList`n")
    if ($ArgumentList -match '-WorkDirectory "([^"]+)"') {
        [IO.File]::Delete((State 'machine')); [IO.File]::WriteAllText((State 'policy'), '1')
        [IO.File]::WriteAllText((Join-Path $Matches[1] 'result.json'), '{"Code": 0, "Message": "ok"}')
    }
    elseif (-not $env:FAKE_STUCK) { [IO.File]::Delete((State $(if ($ArgumentList -match 'allusers') { 'machine' } else { 'user' }))) }
    $process = [pscustomobject]@{ ExitCode = 0 }
    $process | Add-Member ScriptMethod WaitForExit { param($ms) $true } -PassThru
}
"""


# A stand-in for Windows' WSL state: files in ProgramData. `wsl --install` runs
# only inside the faked elevated step.
WSL = r"""
function global:State([string]$Name) { Join-Path $env:ProgramData $Name }
function Get-CimInstance([string]$ClassName, [string]$Filter) {
    if ($ClassName -eq 'Win32_Processor') { return [pscustomobject]@{ VirtualizationFirmwareEnabled = ($env:FAKE_VIRTUAL -ne 'no') } }
    [pscustomobject]@{ InstallState = $(if ([IO.File]::Exists((State 'feature'))) { 1 } else { 2 }) }
}
function Get-Service([string]$Name) { if ([IO.File]::Exists((State 'restarted'))) { [pscustomobject]@{ Name = $Name } } }
function Start-Process {
    param([string]$FilePath, $ArgumentList, $Verb, [switch]$NoNewWindow, [switch]$Wait, [switch]$PassThru)
    [IO.File]::AppendAllText((State 'ran'), "$FilePath $ArgumentList`n")
    if ($ArgumentList -match '-WorkDirectory "([^"]+)"') {
        $null = [IO.Directory]::CreateDirectory("$env:ProgramFiles\WSL")
        [IO.File]::WriteAllText("$env:ProgramFiles\WSL\wsl.exe", ''); [IO.File]::WriteAllText((State 'feature'), '1')
        [IO.File]::WriteAllText((Join-Path $Matches[1] 'result.json'), '{"Code": 0, "Message": "ok"}')
    }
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
    if ($ArgumentList -match '-WorkDirectory "([^"]+)"') {
        [IO.File]::Copy((Join-Path $Matches[1] 'request.json'), (State 'request.json'), $true)
        [IO.File]::WriteAllText((Join-Path $Matches[1] 'result.json'), '{"Code": 0, "Message": "ok"}')
    }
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

    def powershell(self, script):
        path = self.base / "harness.ps1"  # a file: -Command has a length limit
        # Windows resets ProgramFiles for every new process, so redirect again here.
        redirect = "".join(f"$env:{name} = '{self.base / name}'\n" for name in ("ProgramFiles", "ProgramData"))
        path.write_text(redirect + script, encoding="utf-8")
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
        install = ""
        if mode != "verify":
            install = "\n".join(
                f"& '{CONSUMERS / 'profile-snippets.ps1'}' -Mode {mode} "
                f"-Kind powershell-profile-snippet -ConfigId '{name}' -Source '{sources / name}.ps1'\n"
                "if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }"
                for name in ids)
        return self.powershell(f"""
{fakes}
$PROFILE = [pscustomobject]@{{ CurrentUserAllHosts = '{self.profile}' }}
{install}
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
            code, output = self.consumer("ssh-config.ps1", f"{arguments} apply")
            self.assertEqual(code, 0, output)
        text = (ssh / "config").read_bytes()
        self.assertTrue(text.endswith(b"Host mine\r\n    User me\r\n"))
        self.assertEqual(text.count(b"Include ~/.ssh/config.d/*.conf"), 1)
        self.assertEqual(self.consumer("ssh-config.ps1", f"{arguments} verify")[0], 0)
        fragment = ssh / "config.d" / "machineconfigs-extended.conf"
        fragment.write_text(fragment.read_text() + "# edited\n")
        self.assertEqual(self.consumer("ssh-config.ps1", f"{arguments} apply")[0], 5)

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
            "Destination": str(target), "Marker": str(marker), "Keys": self.KEY_A, "SourceHash": "h"})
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
function Invoke-Elevated { @{ Code = 0; Message = 'applied' } }
"""
        code, output = self.consumer("pinned-apps.ps1", arguments, fakes)
        self.assertEqual(code, 0, output)
        self.assertIn('Start layout was not backed up', output)
        self.assertNotIn('must not be called', output)

    # -- OneDrive --------------------------------------------------------------
    def onedrive(self, mode):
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

    def test_onedrive_never_deletes_files(self):
        self.onedrive_state("user", r"C:\x\OneDriveSetup.exe /uninstall")
        business = self.base / "UserProfile" / "OneDrive - Work"
        for folder in (business, self.base / "UserProfile" / "OneDrive" / "sub"):
            folder.mkdir(parents=True)
        (business / "report.txt").write_text("keep")
        for mode in ("apply", "verify"):
            code, output = self.onedrive(mode)
            self.assertEqual(code, 0, output)
            self.assertIn("OneDrive - Work", output)
        self.assertEqual((business / "report.txt").read_text(), "keep")
        self.assertTrue((self.base / "UserProfile" / "OneDrive" / "sub").is_dir())

    def test_onedrive_moves_redirected_user_folders_under_onedriveold(self):
        self.onedrive_state("user", r"C:\x\OneDriveSetup.exe /uninstall")
        source = self.base / "UserProfile" / "OneDrive" / "Documents"
        source.mkdir(parents=True)
        (source / "important.txt").write_text("keep")
        self.onedrive_state("shell", r"%USERPROFILE%\OneDrive\Documents")
        code, output = self.onedrive("verify")
        self.assertEqual(code, 4, output)
        self.assertIn("Documents", output)
        self.assertFalse((self.base / "ProgramData" / "ran").exists())
        code, output = self.onedrive("apply")
        self.assertEqual(code, 0, output)
        destination = self.base / "UserProfile" / "OneDriveOld" / "Documents"
        self.assertEqual((destination / "important.txt").read_text(), "keep")
        self.assertEqual((self.base / "ProgramData" / "shell").read_text(), str(destination))
        self.assertFalse(source.exists())

    def test_onedrive_destination_conflict_stops_before_any_move_or_uninstall(self):
        self.onedrive_state("user", r"C:\x\OneDriveSetup.exe /uninstall")
        source = self.base / "UserProfile" / "OneDrive" / "Documents"
        source.mkdir(parents=True)
        (source / "important.txt").write_text("source")
        destination = self.base / "UserProfile" / "OneDriveOld" / "Documents"
        destination.mkdir(parents=True)
        (destination / "existing.txt").write_text("destination")
        self.onedrive_state("shell", r"%USERPROFILE%\OneDrive\Documents")
        code, output = self.onedrive("apply")
        self.assertEqual(code, 5, output)
        self.assertIn("Destination already exists", output)
        self.assertTrue((source / "important.txt").exists())
        self.assertTrue((destination / "existing.txt").exists())
        self.assertTrue((self.base / "ProgramData" / "user").exists())
        self.assertFalse((self.base / "ProgramData" / "ran").exists())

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
    def wireguard_home(self):
        folder = self.base / "ProgramFiles" / "WireGuard"
        (folder / "Data" / "Configurations").mkdir(parents=True)
        shutil.copy(WG, folder / "wg.exe")
        return {"Tunnel": "T", "EndpointHost": "vpn.example", "EndpointPort": 51821, "AllowedIPs": "10.8.0.0/24",
                "Keepalive": 25, "ServerKey": "A" * 43 + "="}

    @needs_wg
    def test_enrollment_keeps_its_key_until_activated(self):
        request = self.wireguard_home()
        state = self.base / "ProgramData" / "MachineConfigs" / "wireguard"
        self.env["FAKE_ANSWER"] = "n"
        code, output = self.operation("wireguard-tunnel.ps1", request, WIREGUARD)
        self.assertEqual(code, 4, output)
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
        self.env["FAKE_ANSWER"] = "y"
        code, output = self.operation("wireguard-tunnel.ps1", request, WIREGUARD)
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
        self.env["FAKE_ANSWER"] = "y"
        self.assertEqual(self.operation("wireguard-tunnel.ps1", request, WIREGUARD)[0], 0)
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
        changed = {**request, "AllowedIPs": "10.8.0.0/24,10.13.0.0/24"}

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
        code, output = self.operation("wireguard-tunnel.ps1", request, WIREGUARD)
        self.assertEqual(code, 1, output)
        self.assertIn("did not encrypt", output)
        self.assertEqual(list((self.base / "ProgramFiles/WireGuard/Data/Configurations").iterdir()), [])
        self.assertFalse((self.base / "ProgramData/MachineConfigs").exists())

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
        line = f'from="10.13.0.0/24",no-port-forwarding,no-agent-forwarding,no-X11-forwarding,no-pty {key or self.KEY_A}'
        server = self.base / "ProgramData" / "ssh"
        return {"Account": "device-shutdown", "AllowedFrom": "10.13.0.0/24", "KeyLine": line,
                "ServerConfig": str(server / "sshd_config"), "KeyFile": str(server / "device-shutdown_authorized_keys"),
                "Marker": str(self.base / "ProgramData" / "MachineConfigs" / "ssh" / "remote-shutdown.json")}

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
$marker = Read-JsonFile '{request["Marker"]}'
$marker.block_sha256 = Get-TextHash $old
$info = Get-Item -LiteralPath '{server / "sshd_config"}'
$marker.length = $info.Length
$marker.written_ticks = $info.LastWriteTimeUtc.Ticks.ToString()
[IO.File]::WriteAllText('{request["Marker"]}', ($marker | ConvertTo-Json))""")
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
        self.assertEqual((server / "device-shutdown_authorized_keys").read_text(), request["KeyLine"] + "\n")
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
        self.assertFalse((self.base / "ProgramData" / "request.json").exists())
        # A different allowed range or key file needs apply.
        code, output = self.consumer("remote-shutdown.ps1", self.SHUTDOWN_ARGS.replace(
            "10.13.0.0/24", "'10.13.0.10,10.13.0.12'") + " verify", SHUTDOWN)
        self.assertEqual(code, 4, output)
        (server / "device-shutdown_authorized_keys").write_text(request["KeyLine"] + "\n# edited\n")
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
        code, output = self.consumer("remote-shutdown.ps1", f"{self.SHUTDOWN_ARGS} apply", SHUTDOWN)
        self.assertEqual(code, 0, output)
        self.assertNotIn("AAAA", output)
        request = json.loads((self.base / "ProgramData" / "request.json").read_text(encoding="utf-8-sig"))
        self.assertEqual(request, self.shutdown_request())
        # The elevated step builds the line itself and refuses any other.
        for line in (request["KeyLine"].replace("no-pty ", "no-pty,command=\"x\" "),
                     request["KeyLine"].replace("10.13.0.0/24", "0.0.0.0/0")):
            code, output = self.operation("remote-shutdown.ps1", {**request, "KeyLine": line}, SHUTDOWN)
            self.assertEqual(code, 2, output)


if __name__ == "__main__":
    unittest.main()
