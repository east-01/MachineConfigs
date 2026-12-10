[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$Profile,

    [switch]$Bootstrap,
    [switch]$DryRun,
    [switch]$Audit,
    [switch]$Apply,
    [switch]$List,
    [string[]]$Only = @(),
    [switch]$Json,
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
if ($expectedHostname -and $env:COMPUTERNAME -ne $expectedHostname) {
    throw "Profile expects hostname '$expectedHostname'; detected '$env:COMPUTERNAME'."
}
Write-Output "Detected Windows ($actualArch); profile identity validated."
if ($Verify) { throw '-Verify was removed; use -Audit instead.' }
if ($ApplyConfigurations) { throw '-ApplyConfigurations was removed; use -Apply instead.' }
if ($Bootstrap) {
    if ($DryRun -or $Audit -or $Apply -or $List) {
        throw 'Use -Bootstrap by itself.'
    }
}

# The shared runner needs Python 3.9+. It is a bootstrap prerequisite: report
# it and stop rather than installing anything.
function Find-Python {
    foreach ($candidate in @(@('py', '-3'), @('python3'), @('python'))) {
        $command = Get-Command $candidate[0] -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        if (-not $command) { continue }
        $prefix = @($candidate | Select-Object -Skip 1)
        # The Microsoft Store alias stub prints nothing and fails, so it is rejected here.
        $probe = & $command.Source @prefix -c 'import sys; print(sys.version_info >= (3, 9))' 2>$null
        if ($LASTEXITCODE -eq 0 -and "$probe".Trim() -eq 'True') {
            return , (@($command.Source) + $prefix)
        }
    }
    return $null
}
$python = Find-Python
if (-not $python) {
    Write-Output 'Python 3.9 or newer is required and was not found.'
    Write-Output 'Install it from https://www.python.org/downloads/windows/ (or: winget install Python.Python.3.13), then rerun.'
    exit 3
}
Write-Output 'Bootstrap checks passed.'
if ($Bootstrap) { exit 0 }

$modeCount = @($DryRun, $Audit, $Apply, $List | Where-Object { $_ }).Count
if ($modeCount -ne 1) {
    throw 'Select exactly one of -DryRun, -Audit, -Apply, or -List.'
}
$runnerArgs = @(
    '-I', (Join-Path $PSScriptRoot 'platforms\shared\configure.py'),
    '--root', $PSScriptRoot, '--platform', 'windows', '--profile', $Profile
)
if ($DryRun) { $runnerArgs += '--dry-run' }
elseif ($Audit) { $runnerArgs += '--audit' }
elseif ($Apply) { $runnerArgs += '--apply' }
else { $runnerArgs += '--list' }
foreach ($item in $Only) { $runnerArgs += @('--only', $item) }
if ($Json) { $runnerArgs += '--json' }
if ($NonInteractive) { $runnerArgs += '--non-interactive' }
$pythonExe = $python[0]
$pythonPrefix = @($python | Select-Object -Skip 1)
& $pythonExe @pythonPrefix @runnerArgs
exit $LASTEXITCODE
