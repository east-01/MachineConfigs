#requires -Version 5.1
[CmdletBinding()]
param(
    [string]$StatusPath = (Join-Path $env:ProgramData 'WireGuardEndpointSwitch\last-status.json'),
    [string]$SwitchPath = (Join-Path (Split-Path -Parent ([System.IO.Path]::GetFullPath($StatusPath))) 'last-verified-switch.json'),
    [switch]$Watch
)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

$title = 'WireGuard endpoint status'
$iconKind = [System.Windows.Forms.ToolTipIcon]::Info
$body = 'No endpoint-switch result has been recorded yet.'

function Read-StateRecord {
    param([string]$Path)

    # Allow the SYSTEM task to replace the record while the desktop reads it.
    $sharing = [System.IO.FileShare]::ReadWrite -bor [System.IO.FileShare]::Delete
    $stream = [System.IO.File]::Open($Path, [System.IO.FileMode]::Open, [System.IO.FileAccess]::Read, $sharing)
    try {
        $reader = New-Object System.IO.StreamReader($stream)
        try { $reader.ReadToEnd() | ConvertFrom-Json }
        finally { $reader.Dispose() }
    }
    finally { $stream.Dispose() }
}

function Get-VerifiedSwitch {
    try { Read-StateRecord -Path $SwitchPath }
    catch { return $null } # Missing before the first switch; retry on the next tick.
}

function Show-StatusBalloon {
    param([string]$Title, [string]$Body, [System.Windows.Forms.ToolTipIcon]$IconKind)

    if ($Body.Length -gt 240) { $Body = $Body.Substring(0, 237) + '...' }
    $notification.BalloonTipTitle = $Title
    $notification.BalloonTipText = $Body
    $notification.BalloonTipIcon = $IconKind
    $notification.ShowBalloonTip(10000)
}

function Show-NewVerifiedSwitch {
    $record = Get-VerifiedSwitch
    if (-not $record.Id -or $record.Id -eq $script:lastSwitchId) { return }
    $message = '{0} switched to {1} ({2}). Connection verified.' -f $record.Tunnel, $record.PathLabel, $record.Endpoint
    Show-StatusBalloon -Title 'WireGuard endpoint switched' -Body $message -IconKind Info
    $script:lastSwitchId = $record.Id
}

if ($Watch) {
    # Changes from before this desktop session are covered by the sign-in summary.
    $script:lastSwitchId = (Get-VerifiedSwitch).Id
}

try {
    if (Test-Path -LiteralPath $StatusPath -PathType Leaf) {
        $status = Read-StateRecord -Path $StatusPath
        if ($status.Message) { $body = [string]$status.Message }
        switch ([string]$status.Level) {
            'WARN' { $iconKind = [System.Windows.Forms.ToolTipIcon]::Warning }
            'ERROR' { $iconKind = [System.Windows.Forms.ToolTipIcon]::Error }
        }
        $timestamp = [DateTime]::MinValue
        if ([DateTime]::TryParse([string]$status.Timestamp, [ref]$timestamp)) {
            $body = '{0} (recorded {1})' -f $body, $timestamp.ToLocalTime().ToString('g')
        }
    }
}
catch {
    $body = 'Could not read the latest endpoint-switch status.'
    $iconKind = [System.Windows.Forms.ToolTipIcon]::Warning
}

$notification = New-Object System.Windows.Forms.NotifyIcon
$timer = $null
try {
    $notification.Icon = [System.Drawing.SystemIcons]::Information
    $notification.Visible = $true
    Show-StatusBalloon -Title $title -Body $body -IconKind $iconKind
    $timer = New-Object System.Windows.Forms.Timer
    if ($Watch) {
        $timer.Interval = 2000
        $timer.add_Tick({ Show-NewVerifiedSwitch })
    }
    else {
        $timer.Interval = 10000
        $timer.add_Tick({ [System.Windows.Forms.Application]::ExitThread() })
    }
    $timer.Start()
    [System.Windows.Forms.Application]::Run()
}
finally {
    if ($timer) { $timer.Dispose() }
    $notification.Visible = $false
    $notification.Dispose()
}
