#requires -Version 5.1
# powercfg timeouts in minutes while plugged in (0 = never). Battery values are
# left alone. verify needs no elevation and changes nothing.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][ValidateSet('apply', 'verify')][string]$Mode,
    [Parameter(Mandatory = $true)][string]$ConfigId,
    # "sleep=0,hibernate=0"
    [Parameter(Mandatory = $true)][ValidatePattern('^[a-z]+=\d+(,[a-z]+=\d+)*$')][string]$Settings
)
. (Join-Path $PSScriptRoot 'lib.ps1')
. (Join-Path $PSScriptRoot 'power-lib.ps1')
trap { Stop-Consumer 1 "Could not process ${ConfigId}: $($_.Exception.Message)" }

$wanted = [ordered]@{}
foreach ($pair in $Settings -split ',') {
    $name, $value = $pair -split '='
    if (-not $PowerNames.Contains($name)) { Stop-Consumer 2 "Unknown power setting '$name'." }
    $wanted[$name] = [int]$value
}
$pending = [ordered]@{}; $found = @()
foreach ($name in $wanted.Keys) {
    $minutes = Get-PowerMinutes $name
    if ($null -eq $minutes) {
        Stop-Consumer 1 "Windows does not report the '$name' timeout on this PC (a VM may have no such power state)."
    }
    if ($minutes -ne $wanted[$name]) { $pending[$name] = $wanted[$name]; $found += "$name is $minutes, want $($wanted[$name])" }
}
if (-not $pending.Count) { Stop-Consumer 0 "Verified power settings while plugged in, in minutes: $($Settings -replace ',', ', ')." }
if ($Mode -eq 'verify') { Stop-Consumer 4 "Missing (minutes while plugged in, 0 = never): $($found -join '; ')." }

# Users may normally edit their own power plan; elevate only if that fails.
Set-PowerMinutes $pending
$denied = [ordered]@{}
foreach ($name in $pending.Keys) { if ((Get-PowerMinutes $name) -ne $pending[$name]) { $denied[$name] = $pending[$name] } }
if ($denied.Count) {
    $result = Invoke-Elevated 'power-settings' @{ Settings = $denied } 'Changing power settings.'
    if ($result.Code -ne 0) { Stop-WithResult $result }
}
Stop-Consumer 0 "Applied power settings: $($Settings -replace ',', ', ') minutes while plugged in."
