#requires -Version 5.1
# Uninstall OneDrive and block its file sync by policy. Never deletes a file:
# only an empty leftover OneDrive folder is removed. verify changes nothing.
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
        if ($inside) { $path }
    }
    $found | Sort-Object -Unique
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
if ($redirected) {
    Stop-Consumer 5 ("Drift: these folders are stored in OneDrive: $($redirected -join ', '). Nothing was changed. " +
        'In OneDrive, turn off Settings > Sync and back up > Manage backup, check that your files are back in your user folder, then run apply.')
}
$pending = @(Get-PendingState)
if (-not $pending) { Stop-Consumer 0 "Verified: OneDrive is not installed and its file sync is blocked.$(Get-LeftoverNote)" }
if ($Mode -eq 'verify') { Stop-Consumer 4 "Missing: $($pending -join '; ').$(Get-LeftoverNote)" }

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
