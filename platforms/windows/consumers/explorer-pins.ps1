#requires -Version 5.1
# File Explorer's Quick access pins, in the profile's exact order. apply
# creates a listed folder that doesn't exist yet; folders are never moved or
# deleted, and frequently used folders are left alone. verify changes nothing.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][ValidateSet('apply', 'verify')][string]$Mode,
    [Parameter(Mandatory = $true)][string]$ConfigId,
    [Parameter(Mandatory = $true)][string]$FoldersBase64
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'lib.ps1')
trap { Stop-Consumer 1 "Could not process ${ConfigId}: $($_.Exception.Message)" }

$QuickAccess = 'shell:::{679f85cb-0220-4080-b29b-5540cc05aab6}'

function ConvertTo-PinKey([string]$Path) {
    $trimmed = $Path.TrimEnd('\')
    if ($trimmed -match '^[A-Za-z]:$') { $trimmed += '\' }
    $trimmed.ToLowerInvariant()
}

try {
    $json = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($FoldersBase64))
    $wanted = @(foreach ($folder in (ConvertFrom-Json -InputObject $json)) {
            [Environment]::ExpandEnvironmentVariables([string]$folder) })
    if (-not $wanted) { throw 'no folders' }
}
catch { Stop-Consumer 2 'Invalid Quick access folder list.' }

$shell = New-Object -ComObject Shell.Application

# Pinned folders come first in Quick access, in pin order, flagged as pinned.
function Get-PinnedFolder {
    $namespace = $shell.Namespace($QuickAccess)
    if (-not $namespace) { throw "File Explorer's Quick access is not available in this session." }
    @(foreach ($item in $namespace.Items()) {
            if ($item.ExtendedProperty('System.Home.IsPinned') -eq $true) {
                [pscustomobject]@{ Path = [string]$item.Path; Item = $item }
            }
        })
}

function Format-Pins($Paths) { if ($Paths) { $Paths -join ', ' } else { 'none' } }

if ($Mode -eq 'apply') {
    # Create what's missing. A path that can't be created (for example an
    # unmapped drive) stays missing and is reported below.
    foreach ($folder in $wanted) {
        if (Test-Path -LiteralPath $folder -PathType Container) { continue }
        try {
            $null = New-Item -ItemType Directory -Path $folder -Force -ErrorAction Stop
            Write-Host "Created $folder to pin it."
        }
        catch { Write-Host "Could not create $folder ($($_.Exception.Message))." }
    }
}
$missing = @($wanted | Where-Object { -not (Test-Path -LiteralPath $_ -PathType Container) })
# What can be pinned now; a folder that still can't be created takes its place once it exists.
$target = @($wanted | Where-Object { Test-Path -LiteralPath $_ -PathType Container })
$targetKeys = @($target | ForEach-Object { ConvertTo-PinKey $_ })
$current = @(Get-PinnedFolder)
$currentKeys = @($current | ForEach-Object { ConvertTo-PinKey $_.Path })
$inOrder = ($currentKeys -join '|') -ceq ($targetKeys -join '|')
$missingNote = if (-not $missing) { '' } elseif ($Mode -eq 'verify') {
    " These folders don't exist yet; apply creates them: $($missing -join ', ')."
} else { " These folders don't exist and could not be created, so they can't be pinned: $($missing -join ', ')." }

if ($inOrder -and -not $missing) { Stop-Consumer 0 "Verified the Quick access pins: $(Format-Pins $target)." }
if ($Mode -eq 'verify') {
    if ($inOrder) { Stop-Consumer 4 "Unresolved: the Quick access pins are in order so far.$missingNote" }
    Stop-Consumer 4 "Missing: Quick access pins are $(Format-Pins @($current | ForEach-Object Path)); want $(Format-Pins $wanted).$missingNote"
}

if (-not $inOrder) {
    # A new pin always goes to the end: keep the longest correct start, unpin
    # everything after it, then pin the rest in order.
    $keep = 0
    while ($keep -lt $currentKeys.Count -and $keep -lt $targetKeys.Count -and $currentKeys[$keep] -eq $targetKeys[$keep]) { $keep++ }
    for ($index = $current.Count - 1; $index -ge $keep; $index--) { $current[$index].Item.InvokeVerb('unpinfromhome') }
    for ($index = $keep; $index -lt $target.Count; $index++) {
        $folder = $shell.Namespace($target[$index])
        if (-not $folder) { Stop-Consumer 4 "Unresolved: Windows could not open $($target[$index]) to pin it." }
        $folder.Self.InvokeVerb('pintohome')
    }
    # Explorer records pins asynchronously; give it a moment.
    for ($try = 0; $try -lt 10; $try++) {
        $afterKeys = @(Get-PinnedFolder | ForEach-Object { ConvertTo-PinKey $_.Path })
        if (($afterKeys -join '|') -ceq ($targetKeys -join '|')) { break }
        Start-Sleep -Milliseconds 500
    }
    if (($afterKeys -join '|') -cne ($targetKeys -join '|')) {
        Stop-Consumer 4 ("Unresolved: Windows did not keep the Quick access pins in order (now: $(Format-Pins @(Get-PinnedFolder | ForEach-Object Path))). " +
            'Pinning may need a desktop session; run apply at the desktop.')
    }
}
if ($missing) { Stop-Consumer 4 "Unresolved: pinned $(Format-Pins $target) in order.$missingNote" }
Stop-Consumer 0 "Set the Quick access pins: $(Format-Pins $target)."
