#Requires -Version 5.1
[CmdletBinding()]
param(
    [Parameter()]
    [string]$Profile,

    [Parameter()]
    [string]$Version,

    [Parameter()]
    [ValidateSet('major', 'minor', 'patch')]
    [string]$Bump,

    [Parameter()]
    [ValidateSet('finish', 'usb', 'scp', 'local')]
    [string]$Delivery,

    [Parameter()]
    [string]$UsbDrive,

    [Parameter()]
    [string]$SshTarget,

    [Parameter()]
    [string]$OutputRoot,

    [Parameter()]
    [switch]$NonInteractive,

    [Parameter()]
    [switch]$Overwrite,

    [Parameter()]
    [switch]$AllowPartial,

    # Skip all external payloads, including checks of mapped network drives.
    [Parameter()]
    [switch]$Offline,

    # Build the bundle that will export this machine: saved keys may be absent.
    [Parameter()]
    [switch]$BeforeExport
)

$ErrorActionPreference = 'Stop'
$RepositoryRoot = $PSScriptRoot
$PythonTools = Join-Path $RepositoryRoot 'distpy'
$BuildVenv = Join-Path $PythonTools '.venv-build'
$PythonLauncher = Get-Command py.exe -ErrorAction SilentlyContinue
if (-not $PythonLauncher) {
    Write-Host 'Python 3 was not found. Install Python 3 from https://www.python.org/downloads/windows/ and enable the Python launcher.'
    if (-not $NonInteractive) { Read-Host 'Press Enter to close' }
    exit 2
}

$VenvPython = Join-Path $BuildVenv 'Scripts\python.exe'
if (-not (Test-Path -LiteralPath $VenvPython -PathType Leaf)) {
    Write-Host 'Creating the isolated MachineConfigs build environment...'
    & $PythonLauncher.Source -3 -m venv $BuildVenv
    if ($LASTEXITCODE -ne 0) {
        Write-Host 'Could not create the build environment.'
        if (-not $NonInteractive) { Read-Host 'Press Enter to close' }
        exit $LASTEXITCODE
    }
}

Write-Host 'Checking/installing pinned build dependencies...'
$PipArgs = @('install', '--disable-pip-version-check', '-q', '-r', (Join-Path $PythonTools 'requirements-build.txt'))
if ($Offline) { $PipArgs += '--no-index' }
& $VenvPython -m pip @PipArgs
if ($LASTEXITCODE -ne 0) {
    Write-Host 'Could not prepare Python build dependencies.'
    if ($Offline) { Write-Host 'Prepare the pinned build dependencies once while online before using -Offline.' }
    if (-not $NonInteractive) { Read-Host 'Press Enter to close' }
    exit $LASTEXITCODE
}

$PythonArgs = @((Join-Path $PythonTools 'build.py'))
if ($Profile) { $PythonArgs += @('--profile', $Profile) }
if ($Version) { $PythonArgs += @('--version', $Version) }
if ($Bump) { $PythonArgs += @('--bump', $Bump) }
if ($Delivery) { $PythonArgs += @('--delivery', $Delivery) }
if ($UsbDrive) { $PythonArgs += @('--usb-drive', $UsbDrive) }
if ($SshTarget) { $PythonArgs += @('--ssh-target', $SshTarget) }
if ($OutputRoot) { $PythonArgs += @('--output-root', $OutputRoot) }
if ($NonInteractive) { $PythonArgs += '--non-interactive' }
if ($Overwrite) { $PythonArgs += '--overwrite' }
if ($AllowPartial) { $PythonArgs += '--allow-partial' }
if ($Offline) { $PythonArgs += '--offline' }
if ($BeforeExport) { $PythonArgs += '--before-export' }

& $VenvPython @PythonArgs
$BuildExitCode = $LASTEXITCODE
if ($BuildExitCode -ne 0) {
    Write-Host "Build exited with status $BuildExitCode."
}
if (-not $NonInteractive) { Read-Host 'Press Enter to close' }
exit $BuildExitCode
