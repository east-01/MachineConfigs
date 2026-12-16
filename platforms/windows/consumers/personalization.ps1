# Apply the selected current-user taskbar or system-theme preferences.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][ValidateSet('apply', 'verify')][string]$Mode,
    [Parameter(Mandatory = $true)][string]$ConfigId,
    [Parameter(Mandatory = $true)][ValidateSet('taskbar-settings', 'system-theme')][string]$Kind,
    [Parameter(Mandatory = $true)][string]$SettingsBase64
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'lib.ps1')
trap { Stop-Consumer 1 "Could not process ${ConfigId}: $($_.Exception.Message)" }

try {
    $json = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($SettingsBase64))
    $settings = ConvertFrom-Json -InputObject $json
} catch { Stop-Consumer 2 'Invalid Windows personalization settings.' }

if ($Kind -eq 'taskbar-settings') {
    $desired = @(
        @{ Path = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Search'; Name = 'SearchboxTaskbarMode'; Value = 0 },
        @{ Path = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\Advanced'; Name = 'TaskbarDa'; Value = [int][bool]$settings.widgets },
        @{ Path = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\Advanced'; Name = 'TaskbarResumeApp'; Value = [int][bool]$settings.resume }
    )
} else {
    # Set the Windows/system UI theme only. Leave AppsUseLightTheme untouched.
    $desired = @(@{
        Path = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Themes\Personalize'
        Name = 'SystemUsesLightTheme'
        Value = [int]($settings.mode -ne 'dark')
    })
}

$drift = @()
foreach ($entry in $desired) {
    $current = Get-ItemProperty -LiteralPath $entry.Path -Name $entry.Name -ErrorAction SilentlyContinue
    $value = if ($null -ne $current) { $current.($entry.Name) } else { $null }
    if (($null -eq $current) -or ($null -eq $value) -or ([int]$value -ne [int]$entry.Value)) {
        $drift += "$($entry.Name)=$($entry.Value)"
    }
}
if (-not $drift) {
    Stop-Consumer 0 "Verified $ConfigId current-user settings (Explorer may reflect changes after sign-in)."
}
if ($Mode -eq 'verify') { Stop-Consumer 4 "Missing: $ConfigId settings differ: $($drift -join ', ')." }

# Do not bypass Windows' activation gate for personalization.
$activated = $false
try {
    $licensed = @(Get-CimInstance -ClassName SoftwareLicensingProduct `
        -Filter "ApplicationID='55c92734-d682-4d71-983e-d6ec3f16059f' AND PartialProductKey IS NOT NULL" `
        -ErrorAction Stop | Where-Object { $_.LicenseStatus -eq 1 -and $_.Name -like 'Windows*' })
    $activated = $licensed.Count -gt 0
} catch { }
if (-not $activated) {
    Stop-Consumer 4 'Unresolved: Windows activation is required before MachineConfigs changes personalization; no settings were changed.'
}

# Windows' User Choice Protection Driver (UCPD) refuses some Explorer values,
# such as TaskbarDa, to scripts. Apply the rest, then name what the operator
# must switch in Settings; never try to get around the protection.
$switches = @{
    TaskbarDa = 'Widgets (Settings > Personalization > Taskbar)'
    TaskbarResumeApp = 'Resume (Settings > Apps > Resume)'
    SearchboxTaskbarMode = 'Search (Settings > Personalization > Taskbar)'
}
$blocked = @()
foreach ($entry in $desired) {
    try {
        if (-not (Test-Path -LiteralPath $entry.Path)) {
            New-Item -Path $entry.Path -Force | Out-Null
        }
        $current = Get-ItemProperty -LiteralPath $entry.Path -Name $entry.Name -ErrorAction SilentlyContinue
        if ($null -eq $current -or $null -eq $current.($entry.Name)) {
            New-ItemProperty -LiteralPath $entry.Path -Name $entry.Name -Value ([int]$entry.Value) `
                -PropertyType DWord -Force | Out-Null
        } else {
            Set-ItemProperty -LiteralPath $entry.Path -Name $entry.Name -Value ([int]$entry.Value)
        }
    } catch [UnauthorizedAccessException], [Security.SecurityException] {
        $label = if ($switches.ContainsKey($entry.Name)) { $switches[$entry.Name] } else { $entry.Name }
        $blocked += "$label, to $(if ($entry.Value) { 'on' } else { 'off' })"
    }
}
if ($blocked) {
    Stop-Consumer 4 ("Unresolved: Windows blocks scripts from changing these settings; switch them by hand, then run apply again: " +
        "$($blocked -join '; '). The other settings were applied.")
}
Stop-Consumer 0 "Applied $ConfigId. Sign out and back in for Explorer to reflect taskbar/theme changes."
