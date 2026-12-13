#requires -Version 5.1
# SMB credential in Windows Credential Manager plus a persistent drive mapping.
# The password travels op -> this process -> CredWrite, never a command line.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][ValidateSet('apply', 'verify')][string]$Mode,
    [Parameter(Mandatory = $true)][string]$ConfigId,
    [Parameter(Mandatory = $true)][ValidatePattern('^[A-Za-z0-9.-]+$')][string]$Server,
    [Parameter(Mandatory = $true)][ValidatePattern('^[A-Za-z0-9._$ -]+$')][string]$Share,
    [Parameter(Mandatory = $true)][string]$Vault,
    [Parameter(Mandatory = $true)][string]$Item,
    [Parameter(Mandatory = $true)][string]$UsernameField,
    [Parameter(Mandatory = $true)][string]$PasswordField,
    [Parameter(Mandatory = $true)][string]$TunnelName,
    [Parameter(Mandatory = $true)][ValidatePattern('^[D-Z]$')][string]$DriveLetter
)
. (Join-Path $PSScriptRoot 'lib.ps1')
. (Join-Path $PSScriptRoot 'wireguard-lib.ps1')
. (Join-Path $PSScriptRoot 'credential-lib.ps1')
trap { Stop-Consumer 1 "Could not process ${ConfigId}: $($_.Exception.Message)" }

$unc = "\\$Server\$Share"
$drive = "${DriveLetter}:"
$marker = "HKCU:\Software\MachineConfigs\smb\$ConfigId"
$noStore = 'this SSH session signed in with a key, so Windows gives it no credential store'

# The persistent mapping of the drive letter, or of something occupying it.
$mapped = [string](Get-ItemProperty -LiteralPath "HKCU:\Network\$DriveLetter" -ErrorAction SilentlyContinue).RemotePath
if (-not $mapped) { $mapped = [string]([IO.DriveInfo]::GetDrives() | Where-Object { $_.Name -eq "$drive\" -and $_.DriveType -ne 'Network' }) }
if ($mapped -and $mapped -ne $unc) { Stop-Consumer 5 "Drift: $drive is already used for '$mapped', not $unc; free it or change drive_letter in the catalog." }

$credential = Get-StoredCredentialState $Server
$recorded = [string](Get-ItemProperty -LiteralPath $marker -ErrorAction SilentlyContinue).Server -eq $Server
$credentialReady = $credential -eq 'present' -or ($credential -eq 'unavailable' -and $recorded)

if ($Mode -eq 'verify') {
    if (-not $credentialReady) {
        $why = if ($credential -eq 'unavailable') { " ($noStore, and none was recorded earlier)" } else { '' }
        Stop-Consumer 4 "Missing: no stored Windows credential for $Server$why."
    }
    if (-not $mapped) { Stop-Consumer 4 "Missing: $drive is not mapped to $unc." }
    $how = if ($credential -eq 'present') { 'stored credential' } else { 'credential recorded at setup (not readable from this SSH session)' }
    Stop-Consumer 0 "Verified ${ConfigId}: $how and $drive mapped to $unc at sign-in."
}

# Live gate immediately before any secret is read.
$problem = Test-TunnelPath $TunnelName $Server 445
if ($problem) { Stop-Consumer 4 "Unresolved: $problem Credentials were not retrieved." }
if ($credential -eq 'unavailable') {
    if ($credentialReady -and $mapped) { Stop-Consumer 0 "Verified $ConfigId; nothing to change." }
    Stop-Consumer 4 "Unresolved: $noStore. Run this item from a desktop session on the PC: $ConfigId."
}
if (-not $credentialReady) {
    $username = Read-OpValue "op://$Vault/$Item/$UsernameField" 'the SMB username'
    $password = Read-OpValue "op://$Vault/$Item/$PasswordField" 'the SMB password'
    $failure = Set-StoredCredential $Server $username.Trim() $password
    Remove-Variable username, password
    if ($failure) { Stop-Consumer 1 "Could not store the SMB credential: $failure" }
}
New-Item -Path $marker -Force | Out-Null
Set-ItemProperty -LiteralPath $marker -Name Server -Value $Server
if (-not $mapped) {
    try { $null = New-SmbMapping -LocalPath $drive -RemotePath $unc -Persistent $true -ErrorAction Stop }
    catch { Stop-Consumer 4 "Unresolved: the credential is stored, but mapping $drive to $unc failed: $($_.Exception.Message.Trim())" }
}
Stop-Consumer 0 "Stored the credential for $Server and mapped $drive to $unc; Windows reconnects it at sign-in."
