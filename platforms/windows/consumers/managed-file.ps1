#requires -Version 5.1
# One file from the bundle at a local destination, as a managed file
# (docs/specs/managed-file-updates.md). The file is also what export saves, so
# a copy that equals the bundle's is converged even if it was edited here: the
# edit was exported and came back.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][ValidateSet('apply', 'verify', 'replace')][string]$Mode,
    [Parameter(Mandatory = $true)][string]$ConfigId,
    [Parameter(Mandatory = $true)][string]$Source,
    [Parameter(Mandatory = $true)][string]$Destination
)
. (Join-Path $PSScriptRoot 'lib.ps1')
. (Join-Path $PSScriptRoot 'managed-files.ps1')
trap { Stop-Consumer 1 "Could not process ${ConfigId}: $($_.Exception.Message)" }

if ($Destination -notmatch '^(?:%(?:USERPROFILE|APPDATA|LOCALAPPDATA|ProgramData)%|[A-Za-z]:)(?:\\[^\\/:*?"<>|%]+)+$' -or
    @($Destination -split '\\' | Where-Object { $_ -match '[. ]$' })) {
    Stop-Consumer 2 "Invalid managed-file destination: $Destination"
}
$path = [Environment]::ExpandEnvironmentVariables($Destination)
if ($path.Contains('%')) { Stop-Consumer 2 "Cannot resolve $Destination on this machine." }
Assert-SafeFile $path

if (-not (Test-Path -LiteralPath $Source -PathType Leaf)) {
    if ([IO.File]::Exists($path)) {
        Stop-Consumer 0 "Present at $path; this bundle holds no saved copy, so it was left as it is."
    }
    Stop-Consumer 4 "Missing: $path, and this bundle holds no saved copy. Write it by hand, or export it from a machine that has it and build again."
}
if (Test-ReparsePoint $Source) { Stop-Consumer 5 'Drift: linked bundled source refused.' }

$bytes = [IO.File]::ReadAllBytes($Source)
$wanted = (Get-FileHash -LiteralPath $Source -Algorithm SHA256).Hash
$same = [IO.File]::Exists($path) -and (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash -eq $wanted
if ($Mode -eq 'verify') {
    if ($same) { Stop-Consumer 0 "Verified $path." }
    Set-ManagedFile verify $path $bytes
    Stop-Consumer 0 "Verified $path."
}
$write = $Mode
if ($same -and (Get-ManagedFileState $path $wanted) -eq 5) { $write = 'replace' }  # only records the new hash
Set-ManagedFile $write $path $bytes
Stop-Consumer 0 "Installed $path."
