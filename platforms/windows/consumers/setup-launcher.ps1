#requires -Version 5.1
# Put "Finish MachineConfigs setup.bat" on the current user's desktop. It runs
# this profile's -Apply from %USERPROFILE%\mcfg. verify changes nothing; a file
# of that name MachineConfigs didn't write is never replaced.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][ValidateSet('apply', 'verify')][string]$Mode,
    [Parameter(Mandatory = $true)][string]$ConfigId,
    [Parameter(Mandatory = $true)][ValidatePattern('^[A-Za-z0-9_-]+$')][string]$ProfileId
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'lib.ps1')
trap { Stop-Consumer 1 "Could not process ${ConfigId}: $($_.Exception.Message)" }

# The desktop Explorer shows, wherever it is redirected (OneDrive, OneDriveOld).
function Get-DesktopFolder {
    $folders = Get-ItemProperty -LiteralPath 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders' -ErrorAction SilentlyContinue
    $value = if ($folders) { [string]$folders.Desktop } else { '' }
    if ($value) { return [Environment]::ExpandEnvironmentVariables($value).TrimEnd('\') }
    [Environment]::GetFolderPath('Desktop')
}

$marker = 'rem Written by MachineConfigs (desktop.setup-launcher). Safe to run again.'
$lines = @(
    '@echo off',
    $marker,
    "title Finish MachineConfigs setup ($ProfileId)",
    'cd /d "%USERPROFILE%"',
    'if not exist "mcfg\configuremachine.ps1" (',
    '    echo The MachineConfigs bundle is not in %USERPROFILE%\mcfg. Deliver it again from the build workstation.',
    '    pause',
    '    exit /b 1',
    ')',
    "powershell -NoProfile -ExecutionPolicy RemoteSigned -File mcfg\configuremachine.ps1 -Profile $ProfileId -Apply",
    'echo.',
    'pause'
)
# cmd expects CRLF line endings.
$text = ($lines -join "`r`n") + "`r`n"

$desktop = Get-DesktopFolder
if (-not $desktop -or -not (Test-Path -LiteralPath $desktop -PathType Container)) {
    Stop-Consumer 4 "Unresolved: the desktop folder '$desktop' does not exist yet. Sign in at the desktop once, then run apply again."
}
$path = Join-Path $desktop 'Finish MachineConfigs setup.bat'
$state = 'absent'
if (Test-Path -LiteralPath $path) {
    $current = [IO.File]::ReadAllText($path)
    if ($current -ceq $text) { Stop-Consumer 0 "Verified the setup launcher on the desktop: $path" }
    if (-not $current.Contains($marker)) {
        Stop-Consumer 5 "Drift: $path was not written by MachineConfigs and was left unchanged. Rename or remove it, then run apply again."
    }
    $state = 'out of date'
}
if ($Mode -eq 'verify') { Stop-Consumer 4 "Missing: the setup launcher on the desktop is $state ($path)." }

$temporary = Join-Path $desktop ('.mcfg-' + [guid]::NewGuid().ToString('N'))
try {
    [IO.File]::WriteAllText($temporary, $text, [Text.Encoding]::ASCII)
    Move-Item -LiteralPath $temporary -Destination $path -Force
}
finally { if (Test-Path -LiteralPath $temporary) { Remove-Item -LiteralPath $temporary -Force } }
Stop-Consumer 0 "Put the setup launcher on the desktop: $path. Sign in at the desktop and double-click it to run apply there."
