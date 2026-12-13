#requires -Version 5.1
# Install/verify WireGuard endpoint switching on Windows (the vendored
# scheduled-task implementation in platforms/windows/wireguard).
#   verify: unelevated and read-only.
#   apply:  one elevated operation (UAC) that runs the vendored installer.
# Exit-code contract: 0 converged, 2 usage, 4 missing (apply would fix),
# 5 drift (apply refuses; review manually).
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][ValidateSet('apply', 'verify')][string]$Mode,
    [Parameter(Mandatory = $true)][ValidatePattern('^[A-Za-z0-9_.-]+$')][string]$TunnelName,
    [Parameter(Mandatory = $true)][ValidatePattern('^[A-Za-z0-9.-]+$')][string]$EndpointHostname,
    [Parameter(Mandatory = $true)][ValidateRange(1, 65535)][int]$Port,
    [Parameter(Mandatory = $true)][ValidatePattern('^\d{1,3}(\.\d{1,3}){3}$')][string]$LocalEndpoint,
    [Parameter(Mandatory = $true)][ValidatePattern('^\d{1,3}(\.\d{1,3}){3}$')][string]$RemoteEndpoint,
    [Parameter(Mandatory = $true)][ValidatePattern('^\d{1,3}(\.\d{1,3}){3}$')][string]$ProbeAddress,
    [Parameter(Mandatory = $true)][ValidateRange(0, 3600)][int]$CooldownSeconds,
    [Parameter(Mandatory = $true)][ValidateRange(1, 120)][int]$VerificationSeconds,
    # Tests only: inspect another install root instead of %ProgramData%.
    [string]$InstallRoot = (Join-Path $env:ProgramData 'WireGuardEndpointSwitch')
)

$ErrorActionPreference = 'Stop'
$taskName = 'WireGuard Endpoint Auto-Switch'
$loginTaskName = $taskName + ' Login Status'
$bundleRoot = Join-Path (Split-Path -Parent $PSScriptRoot) 'wireguard'
$managedFiles = @('Set-WireGuardEndpoint.ps1', 'Show-WireGuardEndpointStatus.ps1', 'Start-WireGuardEndpointNotifier.js')

function Stop-Consumer([int]$Code, [string]$Message) {
    if ($Code -eq 0) { [Console]::Out.WriteLine($Message) } else { [Console]::Error.WriteLine($Message) }
    exit $Code
}

function Get-ExpectedArguments {
    $installedScript = Join-Path $InstallRoot 'Set-WireGuardEndpoint.ps1'
    # Must match the argument string built by Install-WireGuardEndpointTask.ps1.
    ('-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "{0}" -TunnelName "{1}" -EndpointHostname "{2}" ' +
        '-Port {3} -LocalEndpoint "{4}" -RemoteEndpoint "{5}" -ProbeAddress "{6}" -SwitchCooldownSeconds {7} -VerificationSeconds {8}') -f
        $installedScript, $TunnelName, $EndpointHostname, $Port, $LocalEndpoint, $RemoteEndpoint, $ProbeAddress,
        $CooldownSeconds, $VerificationSeconds
}

function Get-LastStatus {
    $statusPath = Join-Path $InstallRoot 'last-status.json'
    try {
        $status = Get-Content -LiteralPath $statusPath -Raw -ErrorAction Stop | ConvertFrom-Json
        return "last run $($status.Timestamp): $($status.Message)"
    }
    catch { return 'no run recorded yet' }
}

# Get-ScheduledTask silently omits tasks this user may not read.
function Test-HiddenTask {
    try {
        $scheduler = New-Object -ComObject Schedule.Service
        $scheduler.Connect()
        $null = $scheduler.GetFolder('\').GetTask($taskName)
        return $false
    }
    catch { return $_.Exception.HResult -eq [int]0x80070005 }
}

# Returns the first reason switching is not converged, or $null. Throws
# 'DRIFT:<message>' for state apply must not overwrite.
function Get-PendingState {
    $service = Get-Service -Name ('WireGuardTunnel$' + $TunnelName) -ErrorAction SilentlyContinue
    if (-not $service) {
        return "no WireGuard tunnel service for $TunnelName; wireguard.talos-tunnel sets it up."
    }
    $task = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    if (-not $task) {
        if (Test-HiddenTask) { return "scheduled task '$taskName' exists but only administrators can see it (an older installer); apply reinstalls it readable." }
        return "scheduled task '$taskName' is not installed."
    }
    if ([string]$task.Principal.UserId -notin @('SYSTEM', 'NT AUTHORITY\SYSTEM', 'S-1-5-18')) {
        throw "DRIFT:scheduled task '$taskName' runs as '$($task.Principal.UserId)', not SYSTEM; review it manually."
    }
    $action = @($task.Actions)[0]
    if ($action.Arguments -ne (Get-ExpectedArguments)) { return "scheduled task '$taskName' has different switcher settings; apply reinstalls it." }
    foreach ($name in $managedFiles) {
        $installed = Join-Path $InstallRoot $name
        if (-not (Test-Path -LiteralPath $installed -PathType Leaf)) { return "$installed is missing." }
        $want = (Get-FileHash -LiteralPath (Join-Path $bundleRoot $name) -Algorithm SHA256).Hash
        $have = (Get-FileHash -LiteralPath $installed -Algorithm SHA256).Hash
        if ($want -ne $have) { return "$installed differs from this bundle; apply reinstalls it." }
    }
    if (-not (Get-ScheduledTask -TaskName $loginTaskName -ErrorAction SilentlyContinue)) {
        return "scheduled task '$loginTaskName' is not installed."
    }
    return $null
}

try { $pending = Get-PendingState }
catch {
    if ($_.Exception.Message -like 'DRIFT:*') { Stop-Consumer 5 ('Drift: ' + $_.Exception.Message.Substring(6)) }
    Stop-Consumer 1 "Could not inspect endpoint switching: $($_.Exception.Message)"
}

if ($Mode -eq 'verify') {
    if ($pending) { Stop-Consumer 4 "Missing: $pending" }
    Stop-Consumer 0 "Verified endpoint switching for $TunnelName ($(Get-LastStatus))."
}
if (-not $pending) { Stop-Consumer 0 "Verified endpoint switching for $TunnelName; nothing to change." }
if ($pending -like 'no WireGuard tunnel service*') { Stop-Consumer 4 "Unresolved: $pending" }

# One elevated operation: the vendored installer, with the catalog's values.
$installer = Join-Path $bundleRoot 'Install-WireGuardEndpointTask.ps1'
# A UAC child does not inherit this process's execution policy; pass it on.
$arguments = ('-NoProfile -ExecutionPolicy ' + (Get-ExecutionPolicy) + ' -File "{0}" -TunnelName "{1}" -EndpointHostname "{2}" -Port {3} -LocalEndpoint "{4}" ' +
    '-RemoteEndpoint "{5}" -ProbeAddress "{6}" -SwitchCooldownSeconds {7} -VerificationSeconds {8}') -f
    $installer, $TunnelName, $EndpointHostname, $Port, $LocalEndpoint, $RemoteEndpoint, $ProbeAddress,
    $CooldownSeconds, $VerificationSeconds
$powershell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
Write-Host 'Installing WireGuard endpoint switching; approve the administrator (UAC) prompt if one appears.'
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$elevated = ([Security.Principal.WindowsPrincipal]$identity).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
try {
    # An administrator's SSH session is already elevated and cannot show UAC.
    $start = if ($elevated) { @{ NoNewWindow = $true } } else { @{ Verb = 'RunAs' } }
    $process = Start-Process -FilePath $powershell -ArgumentList $arguments @start -Wait -PassThru
}
catch { Stop-Consumer 4 "Unresolved: elevation was declined or failed ($($_.Exception.Message))." }
if ($process.ExitCode -ne 0) { Stop-Consumer 1 "The endpoint-switch installer exited $($process.ExitCode)." }
Stop-Consumer 0 "Installed endpoint switching for $TunnelName. Sign out and back in to start the status notifier."
