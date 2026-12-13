#requires -Version 5.1
# Merge public keys from 1Password into the file Windows OpenSSH reads for this
# user. For administrators that is %ProgramData%\ssh\administrators_authorized_keys,
# which applies to every administrator and is not readable without elevation.
#
# verify never reads 1Password. apply reads it every run (keys may have been
# added there) but asks for elevation only when something changed: a marker
# records the source's hash and the file's size and time.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][ValidateSet('apply', 'verify')][string]$Mode,
    [Parameter(Mandatory = $true)][string]$ConfigId,
    [Parameter(Mandatory = $true)][ValidateSet('onepassword-field', 'onepassword-attachment')][string]$SourceType,
    [Parameter(Mandatory = $true)][string]$Vault,
    [Parameter(Mandatory = $true)][string]$Item,
    [AllowEmptyString()][string]$Section = '',
    [Parameter(Mandatory = $true)][string]$Field
)
. (Join-Path $PSScriptRoot 'lib.ps1')
. (Join-Path $PSScriptRoot 'ssh-keys-lib.ps1')
trap { Stop-Consumer 1 "Could not process ${ConfigId}: $($_.Exception.Message)" }

$serverRoot = Join-Path $env:ProgramData 'ssh'
$userFile = Join-Path $env:USERPROFILE '.ssh\authorized_keys'
$adminFile = Join-Path $serverRoot 'administrators_authorized_keys'
$marker = Join-Path $ManagedRoot 'ssh\authorized-keys.json'

# The stock sshd_config sends administrators to the machine-wide file. A
# machine that removed that block reads the per-user file for everyone.
function Test-UsesAdminFile {
    if (-not (Test-AdministratorAccount)) { return $false }
    $serverConfig = Join-Path $serverRoot 'sshd_config'
    if (-not (Test-Path -LiteralPath $serverConfig)) { return $true }
    [bool]((Get-Content -LiteralPath $serverConfig) -match '^\s*AuthorizedKeysFile\s+.*administrators_authorized_keys')
}
$useAdminFile = Test-UsesAdminFile
$destination = if ($useAdminFile) { $adminFile } else { $userFile }
if ((Test-ReparsePoint (Split-Path -Parent $destination)) -or (Test-ReparsePoint $destination)) {
    Stop-Consumer 5 "Drift: $destination or its folder is a link; review it manually."
}

function Get-AdminFileState {
    $info = New-Object IO.FileInfo $adminFile
    if (-not $info.Exists) { return 'the key file does not exist.' }
    $recorded = Read-JsonFile $marker
    if (-not $recorded) { return 'the key file was not written by MachineConfigs yet; apply merges the 1Password keys into it.' }
    if ($recorded.length -ne $info.Length -or $recorded.written_ticks -ne $info.LastWriteTimeUtc.Ticks.ToString()) {
        return 'the key file changed since the last apply; apply merges the 1Password keys again and keeps the others.'
    }
    $null
}

if ($Mode -eq 'verify') {
    if (-not $useAdminFile) {
        if (-not (Test-Path -LiteralPath $userFile -PathType Leaf)) { Stop-Consumer 4 "Missing: $userFile does not exist." }
        Stop-Consumer 0 "Verified $ConfigId at $userFile (vault contents not compared)."
    }
    $state = Get-AdminFileState
    if ($state) { Stop-Consumer 4 "Missing: $adminFile - $state" }
    Stop-Consumer 0 "Verified $ConfigId at $adminFile, unchanged since the last apply (vault contents not compared)."
}

$reference = "op://$Vault/$Item/" + $(if ($Section) { "$Section/" }) + $Field
$keys = Read-OpValue $reference 'the authorized keys'
$problem = Test-AuthorizedKeysText $keys
if ($problem) { Stop-Consumer 4 "Unresolved: $problem" }

if (-not $useAdminFile) {
    [IO.Directory]::CreateDirectory((Split-Path -Parent $userFile)) | Out-Null
    $existing = if (Test-Path -LiteralPath $userFile) { [IO.File]::ReadAllText($userFile) } else { '' }
    $merged = Merge-AuthorizedKeys $existing $keys
    if ($merged -cne $existing) { Write-TextFile $userFile $merged }
    Stop-Consumer 0 "Installed $ConfigId at $userFile (contents not displayed)."
}
if (-not (Test-Path -LiteralPath $serverRoot -PathType Container)) {
    Stop-Consumer 4 'Unresolved: OpenSSH Server has not been set up yet (ssh.remote-login does that); run --apply again afterwards.'
}
$hash = Get-TextHash $keys
$recorded = Read-JsonFile $marker
if (-not (Get-AdminFileState) -and $recorded.source_sha256 -eq $hash) {
    Stop-Consumer 0 "Verified $ConfigId at $adminFile; the 1Password keys are unchanged."
}
Stop-WithResult (Invoke-Elevated 'authorized-keys' @{
        Destination = $adminFile; Marker = $marker; Keys = $keys; SourceHash = $hash
    } 'Updating the OpenSSH key file for administrators.')
