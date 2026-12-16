#requires -Version 5.1
# Uninstall OneDrive, move redirected user folders under OneDriveOld, and block
# file sync by policy. Never deletes user files. verify changes nothing.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][ValidateSet('apply', 'verify')][string]$Mode,
    [Parameter(Mandatory = $true)][string]$ConfigId
)
. (Join-Path $PSScriptRoot 'lib.ps1')
. (Join-Path $PSScriptRoot 'onedrive-lib.ps1')
trap { Stop-Consumer 1 "Could not process ${ConfigId}: $($_.Exception.Message)" }

# Desktop, Documents, Pictures and so on that point into a OneDrive folder.
function Get-RedirectedFolder {
    $roots = @(Join-Path $env:USERPROFILE 'OneDrive')
    $roots += @(Get-ItemProperty -Path 'HKCU:\Software\Microsoft\OneDrive\Accounts\*' -ErrorAction SilentlyContinue |
            ForEach-Object { $_.UserFolder } | Where-Object { $_ })
    $business = (Join-Path $env:USERPROFILE 'OneDrive - ')
    $folders = Get-ItemProperty -LiteralPath 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders' -ErrorAction SilentlyContinue
    if (-not $folders) { return }
    $found = foreach ($property in $folders.PSObject.Properties | Where-Object Name -NotLike 'PS*') {
        $path = [Environment]::ExpandEnvironmentVariables([string]$property.Value).TrimEnd('\')
        $inside = $path.StartsWith($business, 'OrdinalIgnoreCase')
        foreach ($root in $roots) {
            $root = $root.TrimEnd('\')
            if ($path -eq $root -or $path.StartsWith("$root\", 'OrdinalIgnoreCase')) { $inside = $true }
        }
        if ($inside) { [pscustomobject]@{ Name = $property.Name; Path = $path } }
    }
    foreach ($group in ($found | Group-Object { $_.Path.ToLowerInvariant() })) {
        [pscustomobject]@{
            Path = $group.Group[0].Path
            Names = @($group.Group | ForEach-Object Name)
        }
    }
}

function Move-RedirectedFolders($Folders) {
    $oldRoot = Join-Path $env:USERPROFILE 'OneDriveOld'
    $plans = @(
        foreach ($folder in $Folders) {
            [pscustomobject]@{
                Source = $folder.Path
                Destination = Join-Path $oldRoot (Split-Path -Leaf $folder.Path)
                Names = @($folder.Names)
            }
        }
    )

    # Check every destination before moving anything; never merge or overwrite.
    $destinations = [Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
    foreach ($plan in $plans) {
        if (-not $destinations.Add($plan.Destination)) {
            Stop-Consumer 5 "Multiple redirected folders map to $($plan.Destination). Nothing was moved."
        }
        if (Test-Path -LiteralPath $plan.Destination) {
            Stop-Consumer 5 "Destination already exists: $($plan.Destination). Nothing was moved; resolve this conflict and run apply again."
        }
        if (Test-Path -LiteralPath $plan.Source) {
            $item = Get-Item -LiteralPath $plan.Source -Force
            if (-not $item.PSIsContainer -or $item.LinkType) {
                Stop-Consumer 5 "Redirected path is not a regular directory: $($plan.Source). Nothing was moved."
            }
        }
    }

    foreach ($plan in ($plans | Sort-Object { $_.Source.Length } -Descending)) {
        $moved = $false
        try {
            if (Test-Path -LiteralPath $plan.Source) {
                [IO.Directory]::CreateDirectory($oldRoot) | Out-Null
                Move-Item -LiteralPath $plan.Source -Destination $plan.Destination -ErrorAction Stop
                $moved = $true
            }
            foreach ($name in $plan.Names) {
                Set-ItemProperty -LiteralPath 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders' `
                    -Name $name -Value $plan.Destination -ErrorAction Stop
            }
        }
        catch {
            if ($moved) {
                try { Move-Item -LiteralPath $plan.Destination -Destination $plan.Source -ErrorAction Stop }
                catch { Stop-Consumer 1 "Could not update redirected folder $($plan.Source), and rollback failed: $($_.Exception.Message)" }
            }
            Stop-Consumer 1 "Could not move redirected folder $($plan.Source) to $($plan.Destination): $($_.Exception.Message)"
        }
        if ($moved) { Write-Host "Moved redirected folder $($plan.Source) to $($plan.Destination)." }
    }
}

function Get-LeftoverFolder {
    Get-ChildItem -LiteralPath $env:USERPROFILE -Directory -Force -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -eq 'OneDrive' -or $_.Name -like 'OneDrive - *' } | ForEach-Object FullName
}

# desktop.ini only holds the folder's icon. A folder that can't be read, or a
# link to somewhere else, counts as not empty.
function Test-EmptyFolder([string]$Path) {
    if ((Get-Item -LiteralPath $Path -Force).LinkType) { return $false }
    try { -not @(Get-ChildItem -LiteralPath $Path -Force -ErrorAction Stop | Where-Object Name -NE 'desktop.ini') }
    catch { $false }
}

function Get-PendingState {
    if (Get-OneDriveInstall user) { 'OneDrive is installed for this user' }
    if (Get-OneDriveInstall machine) { 'OneDrive is installed for all users' }
    if (-not (Get-OneDriveInstall user) -and -not (Get-OneDriveInstall machine)) {
        foreach ($folder in "$env:LOCALAPPDATA\Microsoft\OneDrive", "$env:ProgramFiles\Microsoft OneDrive", "${env:ProgramFiles(x86)}\Microsoft OneDrive") {
            if (Test-Path -LiteralPath "$folder\OneDrive.exe") { "OneDrive.exe is in $folder without an uninstall entry; remove it by hand" }
        }
    }
    if (-not (Test-OneDrivePolicy)) { 'the policy that blocks OneDrive file sync is not set' }
    foreach ($folder in Get-LeftoverFolder) { if (Test-EmptyFolder $folder) { "the empty folder $folder remains" } }
}

function Get-LeftoverNote {
    $kept = @(Get-LeftoverFolder | Where-Object { -not (Test-EmptyFolder $_) })
    if ($kept) { " Not empty, so kept: $($kept -join ', '). Move what you need, then delete it by hand." }
}

$redirected = @(Get-RedirectedFolder)
if ($redirected -and $Mode -eq 'verify') {
    Stop-Consumer 4 ("Missing: these user folders need moving under OneDriveOld: $(($redirected | ForEach-Object Path) -join ', ').")
}
$pending = @(Get-PendingState)
if (-not $pending -and -not $redirected) { Stop-Consumer 0 "Verified: OneDrive is not installed and its file sync is blocked.$(Get-LeftoverNote)" }
if ($Mode -eq 'verify') { Stop-Consumer 4 "Missing: $($pending -join '; ').$(Get-LeftoverNote)" }

if ($redirected) { Move-RedirectedFolders $redirected }

foreach ($install in @(Get-OneDriveInstall user)) {
    $problem = Uninstall-OneDrive $install
    if ($problem) { Stop-Consumer 4 "Unresolved: OneDrive for this user: $problem" }
}
if ((Get-OneDriveInstall machine) -or -not (Test-OneDrivePolicy)) {
    $result = Invoke-Elevated 'strip-onedrive' @{} 'Uninstalling OneDrive for all users and blocking its file sync.'
    if ($result.Code -ne 0) { Stop-WithResult $result }
}
foreach ($folder in @(Get-LeftoverFolder)) {
    if (-not (Test-EmptyFolder $folder)) { continue }
    try {
        $icon = Join-Path $folder 'desktop.ini'
        if (Test-Path -LiteralPath $icon) { Remove-Item -LiteralPath $icon -Force }
        # Not recursive: this fails if anything appeared in the meantime.
        [IO.Directory]::Delete($folder, $false)
    }
    catch { Write-Host "Could not remove $folder ($($_.Exception.Message))" }
}
$pending = @(Get-PendingState)
if ($pending) { Stop-Consumer 4 "Unresolved: $($pending -join '; ').$(Get-LeftoverNote)" }
Stop-Consumer 0 "Removed OneDrive and blocked its file sync.$(Get-LeftoverNote)"
