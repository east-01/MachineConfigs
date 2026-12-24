# Import an external OpenSSH keypair or explicitly generate a new one.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][ValidateSet('apply', 'verify')][string]$Mode,
    [Parameter(Mandatory = $true)][string]$ConfigId,
    [Parameter(Mandatory = $true)][ValidateSet('existing', 'generate')][string]$IdentityMode,
    [AllowEmptyString()][string]$Source = '',
    [Parameter(Mandatory = $true)][ValidatePattern('^[A-Za-z0-9_-]+$')][string]$Identity,
    [Parameter(Mandatory = $true)][ValidateLength(1, 256)][string]$Comment
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'lib.ps1')
trap { Stop-Consumer 1 "Could not process ${ConfigId}: $($_.Exception.Message)" }

$sshDirectory = Join-Path $env:USERPROFILE '.ssh'
$private = Join-Path $sshDirectory $Identity
$public = "$private.pub"
$privateExists = Test-Path -LiteralPath $private -PathType Leaf
$publicExists = Test-Path -LiteralPath $public -PathType Leaf
foreach ($path in @($private, $public)) {
    if (Test-ReparsePoint $path -or (Test-Path -LiteralPath $path -PathType Container)) {
        Stop-Consumer 5 "Drift: $path is not a regular file; review manually."
    }
}
if (Test-ReparsePoint $sshDirectory) { Stop-Consumer 5 'Drift: the user .ssh directory is a link; review manually.' }

if ($IdentityMode -eq 'generate') {
    if ($privateExists -and $publicExists) {
        if ($Mode -eq 'verify') { Stop-Consumer 0 "Verified $ConfigId generated identity (contents not displayed)." }
        $publicLine = [IO.File]::ReadAllText($public).Trim()
        Stop-Consumer 0 "Identity already exists; no new key generated. Public key: $publicLine"
    }
    if ($privateExists -or $publicExists) {
        Stop-Consumer 5 "Drift: $private or $public already exists as a partial pair; no overwrite performed."
    }
    if ($Mode -eq 'verify') { Stop-Consumer 4 "Missing: $ConfigId keypair has not been generated." }
    if (-not (Get-Command ssh-keygen.exe -ErrorAction SilentlyContinue)) {
        Stop-Consumer 4 'Unresolved: Windows OpenSSH Client (ssh-keygen) is not available.'
    }
    [IO.Directory]::CreateDirectory($sshDirectory) | Out-Null
    & ssh-keygen.exe -t ed25519 -f $private -C $Comment
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $private) -or -not (Test-Path -LiteralPath $public)) {
        Stop-Consumer 4 'Unresolved: ssh-keygen did not create a complete keypair. Review any partial files; they were not removed.'
    }
    $userSid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $null = & "$env:SystemRoot\System32\icacls.exe" $private /inheritance:r /grant:r "*${userSid}:(R,W)" '*S-1-5-18:F'
    if ($LASTEXITCODE -ne 0) { Stop-Consumer 1 'Could not restrict private-key permissions.' }
    $publicLine = [IO.File]::ReadAllText($public).Trim()
    Stop-Consumer 0 "Generated $ConfigId identity. Register this public key on the target devices: $publicLine"
}

$sourcePrivate = Join-Path $Source $Identity
$sourcePublic = "$sourcePrivate.pub"
if (-not (Test-Path -LiteralPath $sourcePrivate) -and -not (Test-Path -LiteralPath $sourcePublic)) {
    # A bundle built with -BeforeExport, to save the pair from this machine.
    if ($privateExists -and $publicExists) {
        Stop-Consumer 0 "Present: $ConfigId keypair; this bundle holds no saved copy (run -Export before a reset)."
    }
    Stop-Consumer 4 "Unresolved: this bundle holds no saved copy of the keypair; export it, or put it in machine-secrets, and build again."
}
foreach ($path in @($sourcePrivate, $sourcePublic)) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf) -or (Test-ReparsePoint $path)) {
        Stop-Consumer 4 'Unresolved: staged SSH keypair is missing or linked; check the external machine-secrets source.'
    }
}
$privateMatches = $privateExists -and
    ([Convert]::ToBase64String([IO.File]::ReadAllBytes($sourcePrivate)) -ceq
     [Convert]::ToBase64String([IO.File]::ReadAllBytes($private)))
$publicMatches = $publicExists -and
    ([IO.File]::ReadAllText($sourcePublic).Trim() -ceq [IO.File]::ReadAllText($public).Trim())
if (($privateExists -and -not $privateMatches) -or ($publicExists -and -not $publicMatches)) {
    Stop-Consumer 5 "Drift: $private or its public key already exists with different contents; no overwrite performed."
}
if ($privateMatches -and $publicMatches) { Stop-Consumer 0 "Verified $ConfigId keypair (contents not displayed)." }
if ($Mode -eq 'verify') { Stop-Consumer 4 "Missing: $ConfigId keypair is incomplete or not installed." }

[IO.Directory]::CreateDirectory($sshDirectory) | Out-Null
if (-not $privateExists) { [IO.File]::Copy($sourcePrivate, $private, $false) }
if (-not $publicExists) { [IO.File]::Copy($sourcePublic, $public, $false) }
$userSid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$null = & "$env:SystemRoot\System32\icacls.exe" $private /inheritance:r /grant:r "*${userSid}:(R,W)" '*S-1-5-18:F'
if ($LASTEXITCODE -ne 0) { Stop-Consumer 1 'Could not restrict private-key permissions.' }
Stop-Consumer 0 "Installed $ConfigId keypair; private-key contents were not displayed."
