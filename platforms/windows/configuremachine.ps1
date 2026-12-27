[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$Profile,

    [switch]$Bootstrap,
    [switch]$DryRun,
    [switch]$Audit,
    [switch]$Apply,
    [switch]$VerifyManual,
    [switch]$Full,
    [switch]$Status,
    [switch]$Resume,
    [switch]$Cancel,
    [switch]$Automatic,
    [switch]$Export,
    [switch]$List,
    [string[]]$Only = @(),
    [switch]$Json,
    # Reserve -v explicitly: otherwise it also matches -Verify and -VerifyManual.
    [Alias('v')][switch]$ShowUnmanaged,
    [switch]$NonInteractive,

    # Removed modes; kept only so they fail with a pointer to the replacement.
    [switch]$Verify,
    [switch]$ApplyConfigurations
)

$ErrorActionPreference = 'Stop'
if ([Environment]::OSVersion.Platform.ToString() -ne 'Win32NT') {
    throw 'This configurator requires Windows.'
}
if ($Profile -notmatch '^[A-Za-z0-9_-]+$') {
    throw 'Profile ID contains unsupported characters.'
}

$profilePath = Join-Path $PSScriptRoot "profiles\$Profile.json"
if (-not (Test-Path -LiteralPath $profilePath -PathType Leaf)) {
    throw "Profile is not included in this bundle: $Profile"
}
$machineProfile = Get-Content -LiteralPath $profilePath -Raw | ConvertFrom-Json
if ($machineProfile.id -ne $Profile -or $machineProfile.identity.operating_system -ne 'windows') {
    throw 'Bundled profile identity does not match this Windows target.'
}

$reportedArch = if ($env:PROCESSOR_ARCHITEW6432) {
    $env:PROCESSOR_ARCHITEW6432
} else {
    $env:PROCESSOR_ARCHITECTURE
}
$actualArch = switch ($reportedArch.ToUpperInvariant()) {
    'AMD64' { 'x64' }
    'ARM64' { 'arm64' }
    'X86' { 'x86' }
    default { $reportedArch.ToLowerInvariant() }
}
$expectedArch = switch ($machineProfile.identity.architecture.ToLowerInvariant()) {
    { $_ -in @('amd64', 'x86_64', 'x64') } { 'x64' }
    { $_ -in @('aarch64', 'arm64') } { 'arm64' }
    { $_ -in @('i386', 'i686', 'x86') } { 'x86' }
    default { $machineProfile.identity.architecture.ToLowerInvariant() }
}
if ($expectedArch -ne $actualArch) {
    throw "Profile requires architecture '$($machineProfile.identity.architecture)'; detected '$actualArch'."
}
$expectedHostname = [string]$machineProfile.identity.hostname
if (-not $Export -and $expectedHostname -and $env:COMPUTERNAME -ne $expectedHostname) {
    throw "Profile expects hostname '$expectedHostname'; detected '$env:COMPUTERNAME'."
}
if (-not $Json) {
    if ($Export) {
        Write-Output "Detected Windows ($actualArch); architecture validated. Hostname check skipped for export."
    } else {
        Write-Output "Detected Windows ($actualArch); profile identity validated."
    }
}
if ($Verify) { throw '-Verify was removed; use -Audit instead.' }
if ($ApplyConfigurations) { throw '-ApplyConfigurations was removed; use -Apply instead.' }
$modeCount = @($DryRun, $Audit, $Apply, $VerifyManual, $Export, $List, $Status, $Resume, $Cancel, $Bootstrap | Where-Object { $_ }).Count
if ($modeCount -ne 1) { throw 'Select exactly one of -DryRun, -Audit, -Apply, -VerifyManual, -Export, -List, -Status, -Resume, -Cancel, or -Bootstrap.' }
if ($Full -and -not $Apply) { throw '-Full requires -Apply.' }
if ($Automatic -and -not $Resume) { throw '-Automatic requires -Resume.' }

# The shared runner needs Python 3.9+. Keep this preflight native PowerShell so
# it can install the runner's prerequisite before Python is available.
function Find-Python {
    foreach ($candidate in @(@('py', '-3'), @('python3'), @('python'))) {
        $command = Get-Command $candidate[0] -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        if (-not $command) { continue }
        $prefix = @($candidate | Select-Object -Skip 1)
        # Store execution aliases can emit native stderr; don't let the caller's
        # Stop preference turn that failed candidate into a terminating error.
        $previousErrorActionPreference = $ErrorActionPreference
        try {
            $ErrorActionPreference = 'Continue'
            $probe = & $command.Source @prefix -c 'import sys; print(sys.version_info >= (3, 9))' 2>$null
            $probeExitCode = $LASTEXITCODE
        } catch {
            $probeExitCode = 1
        } finally {
            $ErrorActionPreference = $previousErrorActionPreference
        }
        if ($probeExitCode -eq 0 -and "$probe".Trim() -eq 'True') {
            return , (@($command.Source) + $prefix)
        }
    }
    return $null
}
function Refresh-ProcessPath {
    $machinePath = [Environment]::GetEnvironmentVariable('Path', 'Machine')
    $userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
    $env:Path = [Environment]::ExpandEnvironmentVariables(
        (@($machinePath, $userPath) | Where-Object { $_ }) -join ';')
}
$python = Find-Python
if (-not $python) {
    # Export never changes the machine either.
    if (-not ($Bootstrap -or $Apply)) {
        Write-Output 'Python 3.9 or newer is required and was not found; this mode changes nothing, so it will not install it.'
        Write-Output 'Install it with: winget install --id Python.Python.3.13 --exact --source winget'
        exit 3
    }

    $winget = Get-Command winget.exe -CommandType Application -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if (-not $winget) {
        Write-Output 'Python 3.9 or newer is required, but Python and winget were not found.'
        Write-Output 'Install Python from https://www.python.org/downloads/windows/ and rerun.'
        exit 3
    }
    Write-Output 'Python 3.9 or newer is missing; installing Python 3.13 with winget.'
    & $winget.Source install --id Python.Python.3.13 --exact --source winget `
        --accept-source-agreements --accept-package-agreements --disable-interactivity
    if ($LASTEXITCODE -ne 0) {
        Write-Output "Python installation failed (winget exit code $LASTEXITCODE)."
        exit 3
    }
    Refresh-ProcessPath
    $python = Find-Python
    if (-not $python) {
        Write-Output 'Python installation completed, but Python 3.9 or newer was not found on PATH.'
        Write-Output 'Open a new PowerShell window and rerun the configurator.'
        exit 3
    }
}
if (-not $Json) { Write-Output 'Bootstrap checks passed.' }
if ($Bootstrap) { exit 0 }

$runnerArgs = @(
    '-I', (Join-Path $PSScriptRoot 'platforms\shared\configure.py'),
    '--root', $PSScriptRoot, '--platform', 'windows', '--profile', $Profile
)
if ($DryRun) { $runnerArgs += '--dry-run' }
elseif ($Audit) { $runnerArgs += '--audit' }
elseif ($Apply) { $runnerArgs += '--apply' }
elseif ($VerifyManual) { $runnerArgs += '--verify-manual' }
elseif ($Resume) { $runnerArgs += '--resume' }
elseif ($Status) { $runnerArgs += '--status' }
elseif ($Cancel) { $runnerArgs += '--cancel' }
elseif ($Export) { $runnerArgs += '--export' }
else { $runnerArgs += '--list' }
# `powershell -File` passes a,b as one string.
foreach ($item in ($Only -split ',' | Where-Object { $_ })) { $runnerArgs += @('--only', $item) }
if ($Json) { $runnerArgs += '--json' }
if ($ShowUnmanaged -or $PSBoundParameters['Verbose']) { $runnerArgs += '--verbose' }
if ($Full) { $runnerArgs += '--full' }
if ($Automatic) { $runnerArgs += '--automatic' }
if ($NonInteractive) { $runnerArgs += '--non-interactive' }
$pythonExe = $python[0]
$pythonPrefix = @($python | Select-Object -Skip 1)
& $pythonExe @pythonPrefix @runnerArgs
exit $LASTEXITCODE
