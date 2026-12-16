#requires -Version 5.1
# Copy the bundled Unison profiles into %USERPROFILE%\.unison as managed files
# (docs/specs/managed-file-updates.md): an edited copy is DRIFT and is only
# replaced with consent, after a backup. Unison's own files in .unison
# (archives, logs, other profiles) are never touched. verify changes nothing.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][ValidateSet('apply', 'verify', 'replace')][string]$Mode,
    [Parameter(Mandatory = $true)][string]$ConfigId,
    [Parameter(Mandatory = $true)][string]$Source
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'lib.ps1')
. (Join-Path $PSScriptRoot 'managed-files.ps1')
trap { Stop-Consumer 1 "Could not process ${ConfigId}: $($_.Exception.Message)" }

$destination = Join-Path $env:USERPROFILE '.unison'
Assert-SafeDirectory $destination
$item = Get-Item -LiteralPath $Source -Force
if (-not $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
    Stop-Consumer 2 "The bundled Unison profiles are not a regular folder: $Source"
}

$base = $item.FullName.TrimEnd('\') + '\'
$files = @(foreach ($file in Get-ChildItem -LiteralPath $Source -Recurse -Force -File) {
        if ($file.Attributes -band [IO.FileAttributes]::ReparsePoint) { Stop-Consumer 5 'Linked bundled source refused.' }
        $bytes = [IO.File]::ReadAllBytes($file.FullName)
        $sha = [Security.Cryptography.SHA256]::Create()
        try { $hash = [BitConverter]::ToString($sha.ComputeHash($bytes)).Replace('-', '') } finally { $sha.Dispose() }
        $relative = $file.FullName.Substring($base.Length)
        [pscustomobject]@{ Relative = $relative; Path = (Join-Path $destination $relative); Bytes = $bytes; Hash = $hash }
    })
if (-not $files) { Stop-Consumer 2 "The bundled Unison profiles folder is empty: $Source" }

# Check every file before changing any, so drift never leaves a partial update.
$missing, $edited = @(), @()
foreach ($file in $files) {
    switch (Get-ManagedFileState $file.Path $file.Hash) {
        4 { $missing += $file.Relative }
        5 { $edited += $file.Relative }
    }
}
$names = ($files | ForEach-Object Relative) -join ', '
if (-not $missing -and -not $edited) { Stop-Consumer 0 "Verified the Unison profiles in ${destination}: $names." }
if ($Mode -eq 'verify') {
    if ($edited) { Stop-Consumer 5 "Drift: these Unison profile files were edited on this machine or have unknown origin: $($edited -join ', ') (in $destination)." }
    Stop-Consumer 4 "Missing: these Unison profile files are absent or out of date with the bundle: $($missing -join ', ') (in $destination)."
}
if ($edited -and $Mode -ne 'replace') {
    Stop-Consumer 5 "Drift: these Unison profile files were edited on this machine: $($edited -join ', '); nothing was changed."
}
foreach ($file in $files) { Set-ManagedFile $Mode $file.Path ([byte[]]$file.Bytes) }
Stop-Consumer 0 "Installed the Unison profiles in ${destination}: $names."
