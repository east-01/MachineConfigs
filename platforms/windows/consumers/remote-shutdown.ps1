#requires -Version 5.1
# Let one SSH key shut this PC down and do nothing else: a standard local
# account whose only command is shutdown.exe (sshd ForceCommand), with the key
# limited to the allowed source addresses. docs/specs/remote-shutdown.md.
#
# verify never reads 1Password or elevates. apply reads the public key every
# run (it may have been rotated) and elevates only when something changed.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][ValidateSet('apply', 'verify')][string]$Mode,
    [Parameter(Mandatory = $true)][string]$ConfigId,
    [Parameter(Mandatory = $true)][string]$Account,
    [Parameter(Mandatory = $true)][string]$AllowedFrom,
    [Parameter(Mandatory = $true)][string]$Vault,
    [Parameter(Mandatory = $true)][string]$Item,
    [Parameter(Mandatory = $true)][string]$Field
)
. (Join-Path $PSScriptRoot 'lib.ps1')
. (Join-Path $PSScriptRoot 'ssh-keys-lib.ps1')
. (Join-Path $PSScriptRoot 'remote-shutdown-lib.ps1')
trap { Stop-Consumer 1 "Could not process ${ConfigId}: $($_.Exception.Message)" }

if (-not (Test-ShutdownAccountName $Account)) { Stop-Consumer 2 "Invalid account name '$Account'." }
if (-not (Test-AllowedFrom $AllowedFrom)) { Stop-Consumer 2 "Invalid allowed_from '$AllowedFrom'." }

$serverRoot = Join-Path $env:ProgramData 'ssh'
$serverConfig = Join-Path $serverRoot 'sshd_config'
$keyFile = Join-Path $serverRoot "${Account}_authorized_keys"
$marker = Join-Path $ManagedRoot 'ssh\remote-shutdown.json'

if (-not (Get-Service -Name sshd -ErrorAction SilentlyContinue) -or -not (Test-Path -LiteralPath $serverConfig -PathType Leaf)) {
    Stop-Consumer 4 'Missing: OpenSSH Server is not set up yet (ssh.remote-login does that); run --apply again afterwards.'
}
foreach ($path in $serverRoot, $serverConfig, $keyFile) {
    if (Test-ReparsePoint $path) { Stop-Consumer 5 "Drift: $path is a link; review it manually." }
}

$user = Get-ShutdownAccount $Account
$drift = Get-ShutdownAccountDrift $user
if ($drift) { Stop-Consumer 5 "Drift: $drift" }
$recorded = Read-JsonFile $marker
$block = Get-ShutdownBlockState ([IO.File]::ReadAllText($serverConfig)) $Account $recorded.block_sha256
$drift = Get-ShutdownBlockDrift $block.State $serverConfig
if ($drift) { Stop-Consumer 5 "Drift: $drift" }

# Why apply has work to do, or nothing. The key file is readable by
# administrators only, so it is compared with the marker, as for
# administrators_authorized_keys.
function Get-PendingState([string]$KeyHash) {
    if (-not $user) { return "the local account '$Account' does not exist." }
    if ($block.State -eq 'absent') { return "$serverConfig has no remote-shutdown block." }
    if ($block.State -eq 'stale') { return "$serverConfig has an earlier remote-shutdown block." }
    $info = New-Object IO.FileInfo $keyFile
    if (-not $info.Exists) { return "$keyFile does not exist." }
    if (-not $recorded) { return 'it was not applied by MachineConfigs yet.' }
    if ($recorded.account -ne $Account -or [string]$recorded.user_sid -ne [string]$user.SID) { return 'the account changed since the last apply.' }
    if ($recorded.allowed_from -ne $AllowedFrom) { return "the allowed addresses changed to $AllowedFrom." }
    if ($recorded.length -ne $info.Length -or $recorded.written_ticks -ne $info.LastWriteTimeUtc.Ticks.ToString()) {
        return "$keyFile changed since the last apply."
    }
    if ($KeyHash -and $recorded.key_sha256 -ne $KeyHash) { return 'the public key in 1Password changed.' }
}

$summary = "'$Account' may only shut this PC down over SSH, from $AllowedFrom"
if ($Mode -eq 'verify') {
    $pending = Get-PendingState ''
    if ($pending) { Stop-Consumer 4 "Missing: $pending" }
    Stop-Consumer 0 "Verified ${ConfigId}: $summary (vault key not compared; account rights as set at the last apply)."
}

$key = Read-ShutdownKey (Read-OpValue "op://$Vault/$Item/$Field" 'the remote-shutdown public key')
if ($key.Problem) { Stop-Consumer 4 "Unresolved: $($key.Problem)" }
$keyLine = New-ShutdownKeyLine $AllowedFrom $key.Key
$keyHash = Get-TextHash $keyLine
if (-not (Get-PendingState $keyHash)) { Stop-Consumer 0 "Verified ${ConfigId}: $summary; the 1Password key is unchanged." }

$result = Invoke-Elevated 'remote-shutdown' @{
    Account = $Account; AllowedFrom = $AllowedFrom; KeyLine = $keyLine
    ServerConfig = $serverConfig; KeyFile = $keyFile; Marker = $marker
} 'Setting up remote shutdown over SSH.'
if ($result.Code -eq 0) { Stop-Consumer 0 "Installed ${ConfigId}: $summary." }
Stop-WithResult $result
