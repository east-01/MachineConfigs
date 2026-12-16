#requires -Version 5.1
# Disable Windows settings synchronization with machine policy.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][ValidateSet('apply', 'verify')][string]$Mode,
    [Parameter(Mandatory = $true)][string]$ConfigId
)
. (Join-Path $PSScriptRoot 'lib.ps1')
trap { Stop-Consumer 1 "Could not process ${ConfigId}: $($_.Exception.Message)" }

$key = 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\SettingSync'
$policies = [ordered]@{
    DisableSettingSync = 2
    DisableSettingSyncUserOverride = 1
    DisableApplicationSettingSync = 2
    DisableApplicationSettingSyncUserOverride = 1
    DisableAppSyncSettingSync = 2
    DisableAppSyncSettingSyncUserOverride = 1
}

function Get-MissingPolicies {
    $current = Get-ItemProperty -LiteralPath $key -ErrorAction SilentlyContinue
    foreach ($policy in $policies.GetEnumerator()) {
        $property = if ($current) { $current.PSObject.Properties[$policy.Key] }
        if (-not $property -or [int]$property.Value -ne $policy.Value) { $policy.Key }
    }
}

$missing = @(Get-MissingPolicies)
if (-not $missing) { Stop-Consumer 0 'Verified: Windows settings sync is disabled.' }
if ($Mode -eq 'verify') { Stop-Consumer 4 "Missing or incorrect settings-sync policies: $($missing -join ', ')." }
$result = Invoke-Elevated 'disable-settings-sync' @{} 'Disabling Windows settings synchronization.'
if ($result.Code -ne 0) { Stop-WithResult $result }
$missing = @(Get-MissingPolicies)
if ($missing) { Stop-Consumer 4 "Unresolved settings-sync policies: $($missing -join ', ')." }
Stop-Consumer 0 'Disabled Windows settings synchronization.'
