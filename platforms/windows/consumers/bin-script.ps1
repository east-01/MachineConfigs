[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][ValidateSet('verify','apply','replace')][string]$Mode,
    [Parameter(Mandatory=$true)][string]$Source,
    [Parameter(Mandatory=$true)][ValidatePattern('^[a-z0-9][a-z0-9-]*$')][string]$Command,
    [string]$Entry
)
$ErrorActionPreference = 'Stop'
function Stop-Consumer([int]$Code, [string]$Message) { [Console]::Error.WriteLine($Message); exit $Code }
. (Join-Path $PSScriptRoot 'managed-files.ps1')
if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT) { exit 3 }
$root = Join-Path $env:LOCALAPPDATA 'MachineConfigs'
$scripts = Join-Path $root "Scripts\$Command"
Assert-SafeDirectory $scripts
Assert-SafeDirectory (Split-Path -Parent $Source)
Assert-SafeFile (Join-Path $root "bin\$Command.cmd")
$files = @()
$item = Get-Item -LiteralPath $Source -Force
if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { Stop-Consumer 5 'Linked bundled source refused.' }
if ($item.PSIsContainer) {
    if (-not $Entry -or $Entry -match '(^|[\\/])\.\.?([\\/]|$)|[:\\]' -or $Entry.StartsWith('/')) { exit 2 }
    $sourceBase = $item.FullName.TrimEnd('\') + '\'
    foreach ($file in Get-ChildItem -LiteralPath $Source -Recurse -Force) {
        if (($file.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { Stop-Consumer 5 'Linked bundled source refused.' }
        if (-not $file.PSIsContainer -and $file.Extension -ne '.pyc' -and $file.FullName -notmatch '[\\/]__pycache__[\\/]') {
            $files += @{ Path = (Join-Path $scripts $file.FullName.Substring($sourceBase.Length)); Bytes = [IO.File]::ReadAllBytes($file.FullName) }
        }
    }
    $script = Join-Path $scripts $Entry
    if (-not [IO.File]::Exists((Join-Path $Source $Entry))) { exit 2 }
} else {
    if ($Entry) { exit 2 }
    $script = Join-Path $scripts $item.Name
    $files += @{ Path = $script; Bytes = [IO.File]::ReadAllBytes($Source) }
}
# Runtime discovery matches bootstrap: first working Python 3.9+, not merely first on PATH.
# %~dp0 is stable across Python upgrades and avoids interpolating install paths.
$relative = "..\Scripts\$Command\" + $script.Substring($scripts.Length + 1)
$relative = $relative.Replace('%', '%%')
$shim = @"
@echo off
setlocal DisableDelayedExpansion
py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3,9) else 1)" >nul 2>nul
if not errorlevel 1 goto py
python3 -c "import sys; sys.exit(0 if sys.version_info >= (3,9) else 1)" >nul 2>nul
if not errorlevel 1 goto python3
python -c "import sys; sys.exit(0 if sys.version_info >= (3,9) else 1)" >nul 2>nul
if not errorlevel 1 goto python
echo Python 3.9+ is required. 1>&2
exit /b 2
:py
py -3 "%~dp0$relative" %*
exit /b %errorlevel%
:python3
python3 "%~dp0$relative" %*
exit /b %errorlevel%
:python
python "%~dp0$relative" %*
exit /b %errorlevel%
"@
$files += @{ Path = (Join-Path $root "bin\$Command.cmd"); Bytes = [Text.Encoding]::UTF8.GetBytes(($shim -replace "`r?`n", "`r`n") + "`r`n") }
# Refuse drift anywhere before making partial updates.
$state = 0
foreach ($file in $files) {
    $sha = [Security.Cryptography.SHA256]::Create()
    try { $hash = [BitConverter]::ToString($sha.ComputeHash([byte[]]$file.Bytes)).Replace('-', '') }
    finally { $sha.Dispose() }
    $current = Get-ManagedFileState $file.Path $hash
    if ($current -eq 5) { $state = 5 } elseif ($current -eq 4 -and $state -eq 0) { $state = 4 }
}
if ($Mode -eq 'verify') { if ($state) { Stop-Consumer $state 'Script or shim missing, outdated, edited, or unknown origin.' }; exit 0 }
if ($state -eq 5 -and $Mode -ne 'replace') { Stop-Consumer 5 'Script or shim was edited or has unknown origin.' }
foreach ($file in $files) { Set-ManagedFile $Mode $file.Path ([byte[]]$file.Bytes) }
exit 0
