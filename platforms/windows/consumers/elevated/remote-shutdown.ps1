param([Parameter(Mandatory = $true)]$Request)
$consumers = Split-Path -Parent $PSScriptRoot
. (Join-Path $consumers 'ssh-keys-lib.ps1')
. (Join-Path $consumers 'remote-shutdown-lib.ps1')

$account = [string]$Request.Account
if (-not (Test-ShutdownAccountName $account) -or -not (Test-AllowedFrom $Request.AllowedFrom)) {
    return @{ Code = 2; Message = 'invalid account or allowed addresses.' }
}
# A bare public key: the options and every path are built here.
$key = Read-ShutdownKey ([string]$Request.Key)
if ($key.Problem -or [string]$Request.Key -cne $key.Key -or $key.Key -match '[\r\n]' -or $key.Key -notmatch '^(ssh-|ecdsa-|sk-)') {
    return @{ Code = 2; Message = 'the request must hold one public key without options.' }
}
$keyLine = New-ShutdownKeyLine $Request.AllowedFrom $key.Key
$serverRoot = Join-Path $env:ProgramData 'ssh'
$config = Join-Path $serverRoot 'sshd_config'
$keyFile = Join-Path $serverRoot "${account}_authorized_keys"
$marker = Join-Path $ManagedRoot 'ssh\remote-shutdown.json'
foreach ($path in (Split-Path -Parent $config), $config, $keyFile) {
    if (Test-ReparsePoint $path) { return @{ Code = 5; Message = "$path is a link; review it manually." } }
}

Assert-AdminOnly (Split-Path -Parent $config), $config, $keyFile, "$config.mcfg-candidate", "$config.machineconfigs-backup", $marker

# sshd_config first: nothing changes when the block cannot be placed.
$recorded = Read-JsonFile $marker
$original = [IO.File]::ReadAllText($config)
$block = Get-ShutdownBlockState $original $account $recorded.block_sha256
$drift = Get-ShutdownBlockDrift $block.State $config
if ($drift) { return @{ Code = 5; Message = $drift } }
$user = Get-ShutdownAccount $account
$drift = Get-ShutdownAccountDrift $user
if ($drift) { return @{ Code = 5; Message = $drift } }

$service = Get-CimInstance -ClassName Win32_Service -Filter "Name='sshd'"
if (-not $service -or [string]$service.PathName -notmatch '^\s*"?(?<path>[^"]+?\.(exe|cmd))"?(\s|$)') {
    return @{ Code = 4; Message = 'the sshd service was not found; ssh.remote-login sets it up.' }
}
$sshd = $Matches.path
$updated = New-ShutdownConfigText $original $block.Before $account
$changed = $updated -cne $original
if ($changed) {
    # Test the new configuration before it is live.
    $candidate = "$config.mcfg-candidate"
    try {
        [IO.File]::WriteAllText($candidate, $updated, (New-Object Text.UTF8Encoding($false)))
        $test = @(& $sshd -t -f $candidate 2>&1) -join ' '
        if ($LASTEXITCODE -ne 0) {
            return @{ Code = 1; Message = "sshd rejected the remote-shutdown block, so $config was not changed: $test" }
        }
    }
    finally { Remove-Item -LiteralPath $candidate -Force -ErrorAction SilentlyContinue }
}

if (-not $user) {
    # A random password nobody knows: the account signs in with its key only.
    $bytes = New-Object byte[] 24
    $random = [Security.Cryptography.RandomNumberGenerator]::Create()
    try { $random.GetBytes($bytes) } finally { $random.Dispose() }
    $secure = New-Object Security.SecureString
    foreach ($character in ([Convert]::ToBase64String($bytes) + 'aA1!').ToCharArray()) { $secure.AppendChar($character) }
    [Array]::Clear($bytes, 0, $bytes.Length)
    $null = New-LocalUser -Name $account -Password $secure -PasswordNeverExpires -UserMayNotChangePassword `
        -AccountNeverExpires -Description 'MachineConfigs: shutdown over SSH only'
    $secure.Dispose()
    $user = Get-ShutdownAccount $account
    if (-not $user) { return @{ Code = 1; Message = "the local account '$account' could not be created." } }
    Write-Host "Created the standard local account '$account'."
}
# A member of Users, on every run: an earlier run may have created the account
# and stopped before this. -Member takes a name or SID string, not a
# SecurityIdentifier object.
try { Add-LocalGroupMember -SID 'S-1-5-32-545' -Member ([string]$user.SID) -ErrorAction Stop }
catch { if ([string]$_.FullyQualifiedErrorId -notlike 'MemberExists*') { throw } }
# Off the sign-in screen; logon is denied anyway.
$userList = 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon\SpecialAccounts\UserList'
if (-not (Test-Path -LiteralPath $userList)) { $null = New-Item -Path $userList -Force }
$null = New-ItemProperty -Path $userList -Name $account -PropertyType DWord -Value 0 -Force

if (-not ('MachineConfigs.AccountRights' -as [type])) {
    Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
using System.Security.Principal;
namespace MachineConfigs {
    public static class AccountRights {
        [StructLayout(LayoutKind.Sequential)]
        struct UnicodeString { public ushort Length; public ushort MaximumLength; public IntPtr Buffer; }
        [StructLayout(LayoutKind.Sequential)]
        struct ObjectAttributes {
            public int Length; public IntPtr RootDirectory; public IntPtr ObjectName; public uint Attributes;
            public IntPtr SecurityDescriptor; public IntPtr SecurityQualityOfService;
        }
        [DllImport("advapi32.dll")] static extern uint LsaOpenPolicy(IntPtr system, ref ObjectAttributes attributes, uint access, out IntPtr policy);
        [DllImport("advapi32.dll")] static extern uint LsaAddAccountRights(IntPtr policy, byte[] sid, UnicodeString[] rights, uint count);
        [DllImport("advapi32.dll")] static extern uint LsaClose(IntPtr policy);
        [DllImport("advapi32.dll")] static extern int LsaNtStatusToWinError(uint status);
        const uint PolicyCreateAccount = 0x10, PolicyLookupNames = 0x800;

        public static void Add(string sid, string[] rights) {
            SecurityIdentifier identifier = new SecurityIdentifier(sid);
            byte[] binary = new byte[identifier.BinaryLength];
            identifier.GetBinaryForm(binary, 0);
            ObjectAttributes attributes = new ObjectAttributes();
            attributes.Length = Marshal.SizeOf(typeof(ObjectAttributes));
            IntPtr policy;
            Check(LsaOpenPolicy(IntPtr.Zero, ref attributes, PolicyCreateAccount | PolicyLookupNames, out policy), "LsaOpenPolicy");
            try {
                foreach (string right in rights) {
                    UnicodeString[] value = new UnicodeString[1];
                    value[0].Buffer = Marshal.StringToHGlobalUni(right);
                    value[0].Length = (ushort)(right.Length * 2);
                    value[0].MaximumLength = (ushort)((right.Length + 1) * 2);
                    try { Check(LsaAddAccountRights(policy, binary, value, 1), right); }
                    finally { Marshal.FreeHGlobal(value[0].Buffer); }
                }
            }
            finally { LsaClose(policy); }
        }

        static void Check(uint status, string what) {
            if (status != 0) { throw new System.ComponentModel.Win32Exception(LsaNtStatusToWinError(status), what + " failed"); }
        }
    }
}
'@
}
[MachineConfigs.AccountRights]::Add([string]$user.SID, $ShutdownRights)

Write-TextFile $keyFile ($keyLine + "`n")
Protect-ServerKeyFile $keyFile

if ($changed) {
    $backup = "$config.machineconfigs-backup"
    [IO.File]::WriteAllText($backup, $original, (New-Object Text.UTF8Encoding($false)))
    # In place, so the file keeps its permissions.
    [IO.File]::WriteAllText($config, $updated, (New-Object Text.UTF8Encoding($false)))
    try { Restart-Service -Name sshd -ErrorAction Stop }
    catch {
        [IO.File]::WriteAllText($config, $original, (New-Object Text.UTF8Encoding($false)))
        Start-Service -Name sshd -ErrorAction SilentlyContinue
        return @{ Code = 1; Message = "sshd did not restart with the remote-shutdown block, so $config was restored: $($_.Exception.Message)" }
    }
}

Protect-ManagedDirectory (Split-Path -Parent $marker)
$info = New-Object IO.FileInfo $keyFile
Write-TextFile $marker (@{
        account = $account; user_sid = [string]$user.SID; allowed_from = [string]$Request.AllowedFrom
        key_sha256 = (Get-TextHash $keyLine); block_sha256 = (Get-TextHash (Get-ShutdownBlock $account))
        rights = $ShutdownRights; length = $info.Length
        # A string: JSON readers lose precision on a number this large.
        written_ticks = $info.LastWriteTimeUtc.Ticks.ToString()
    } | ConvertTo-Json)
return @{ Code = 0; Message = "'$account' may only shut this PC down over SSH, from $($Request.AllowedFrom)." }
