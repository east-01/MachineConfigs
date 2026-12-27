#requires -Version 5.1
# Taskbar and Start pins through Microsoft's layout policies, for this user only.
# Windows applies them at sign-in. verify compares the policy and its layout
# files; what the taskbar shows right now cannot be read reliably.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][ValidateSet('apply', 'verify')][string]$Mode,
    [Parameter(Mandatory = $true)][string]$ConfigId,
    # Base64 of a UTF-8 JSON array of "surface:app=type@value", in pin order.
    [Parameter(Mandatory = $true)][string]$PinsBase64
)
. (Join-Path $PSScriptRoot 'lib.ps1')
. (Join-Path $PSScriptRoot 'pins-lib.ps1')
trap { Stop-Consumer 1 "Could not process ${ConfigId}: $($_.Exception.Message)" }

$raw = @(foreach ($pin in (ConvertFrom-Json ([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($PinsBase64))))) { $pin })
$pins = @(ConvertFrom-PinList $raw)
$surfaces = @('taskbar', 'start_menu' | Where-Object { $_ -in $pins.Surface })
$sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$folder = Join-Path $ManagedRoot "pins\$sid"

$pending = @()
foreach ($surface in $surfaces) {
    $definition = $PinSurfaces[$surface]
    $file = Join-Path $folder $definition.File
    foreach ($hive in 'HKLM', 'HKCU') {
        $other = [string](Get-ItemProperty -LiteralPath "${hive}:\$PolicyKey" -ErrorAction SilentlyContinue).($definition.Value)
        if ($other -and $other -ne $file) { Stop-Consumer 5 "Drift: another $surface layout policy is set ($hive, $other); it is not replaced." }
    }
    $policy = Get-ItemProperty -LiteralPath "HKCU:\$PolicyKey" -ErrorAction SilentlyContinue
    $enabled = -not @($definition.Enable | Where-Object { $policy.$_ -ne 1 })
    $same = (Test-Path -LiteralPath $file) -and [IO.File]::ReadAllText($file) -ceq (Get-PinLayout $surface $pins)
    if (-not ($enabled -and $policy.($definition.Value) -eq $file -and $same)) {
        $pending += "$surface order is not set to: $(($pins | Where-Object Surface -EQ $surface | ForEach-Object App) -join ', ')"
    }
}
if (-not $pending) {
    Stop-Consumer 0 "Verified the layout policy for: $($surfaces -join ', '). Windows applies it at sign-in; taskbar pins added by hand stay."
}
if ($Mode -eq 'verify') { Stop-Consumer 4 "Missing: $($pending -join '; ')." }

if ('start_menu' -in $surfaces) {
    $windows = Get-ItemProperty -LiteralPath 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion'
    # The Start policy arrived with 24H2 and KB5062660 (build 26100.4770).
    if ([int]$windows.CurrentBuild -lt 26100 -or ([int]$windows.CurrentBuild -eq 26100 -and [int]$windows.UBR -lt 4770)) {
        Stop-Consumer 4 "Unresolved: Start pins need Windows 11 24H2 with KB5062660 or newer; this is build $($windows.CurrentBuild).$($windows.UBR). Install Windows updates first."
    }
}
$known = @(Get-StartApps | ForEach-Object AppID)
if (-not $known) { Stop-Consumer 4 'Unresolved: Windows lists no Start apps in this session; run this item from a desktop session.' }
$absent = @($pins | Where-Object {
        if ($_.Type -eq 'link') { -not (Test-Path -LiteralPath ([Environment]::ExpandEnvironmentVariables($_.Value))) }
        else { $_.Value -notin $known } } | ForEach-Object App | Select-Object -Unique)
if ($absent) { Stop-Consumer 4 "Unresolved: launch targets missing from this user's Start apps: $($absent -join ', '). Compare Get-StartApps with the Windows launch entries under catalog/configs/." }

# Keep a copy of the current taskbar pin files if they are available. Start
# layout export is intentionally not required; it fails in noninteractive SSH
# sessions and is not needed to apply the managed policy.
$backup = $null
$userPins = Join-Path $env:APPDATA 'Microsoft\Internet Explorer\Quick Launch\User Pinned\TaskBar'
if (Test-Path -LiteralPath $userPins) {
    $backup = Join-Path $env:LOCALAPPDATA ('MachineConfigs\pins\' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
    [IO.Directory]::CreateDirectory($backup) | Out-Null
    Copy-Item -LiteralPath $userPins -Destination (Join-Path $backup 'taskbar') -Recurse
}

$result = Invoke-Elevated 'pinned-apps' @{} 'Setting the taskbar and Start layout.'
if ($result.Code -ne 0) { Stop-WithResult $result }
if ($backup) {
    Stop-Consumer 0 "Set the layout for: $($surfaces -join ', '). Sign out and back in to see it. Previous taskbar pin files are saved in $backup; the Start layout was not backed up."
}
Stop-Consumer 0 "Set the layout for: $($surfaces -join ', '). Sign out and back in to see it. The Start layout was not backed up."
