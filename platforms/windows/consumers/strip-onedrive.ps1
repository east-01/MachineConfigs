#requires -Version 5.1
# Uninstall OneDrive and block its file sync, then put every user folder that
# points into OneDrive (or the OneDriveOld archive) back at its standard place
# under %USERPROFILE%, and archive anything else left in OneDrive folders in
# OneDriveOld. Never overwrites or deletes user files; on a name conflict it
# asks the operator. verify changes nothing. See docs/specs/windows-target.md.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][ValidateSet('apply', 'verify')][string]$Mode,
    [Parameter(Mandatory = $true)][string]$ConfigId
)
. (Join-Path $PSScriptRoot 'lib.ps1')
. (Join-Path $PSScriptRoot 'onedrive-lib.ps1')
trap { Stop-Consumer 1 "Could not process ${ConfigId}: $($_.Exception.Message)" }

$ShellFoldersKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders'
$LegacyFoldersKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\Shell Folders'
$ArchiveRoot = Join-Path $env:USERPROFILE 'OneDriveOld'
# Each user folder: its standard place under %USERPROFILE% and the registry
# value names Windows stores it under. Parents come before their subfolders.
$KnownFolders = @(
    @{ Relative = 'Desktop'; Names = @('Desktop', '{754AC886-DF64-4CBA-86B5-F7FBF4FBCEF5}') },
    @{ Relative = 'Documents'; Names = @('Personal', '{F42EE2D3-909F-4907-8871-4C22FC0BF756}') },
    @{ Relative = 'Pictures'; Names = @('My Pictures', '{0DDD015D-B06C-45D5-8C4C-F59713854639}') },
    @{ Relative = 'Music'; Names = @('My Music', '{A0C69A99-21C8-4671-8703-7934162FCF1D}') },
    @{ Relative = 'Videos'; Names = @('My Video', '{35286A68-3C57-41A1-BBB1-0EAE73D76C95}') },
    @{ Relative = 'Downloads'; Names = @('{374DE290-123F-4565-9164-39C4925E467B}', '{7D83EE9B-2244-4E70-B1F5-5393042AF1E4}') },
    @{ Relative = 'Favorites'; Names = @('Favorites') },
    @{ Relative = 'Pictures\Camera Roll'; Names = @('{AB5FB87B-7CE2-4F83-915D-550846C9537B}') },
    @{ Relative = 'Pictures\Screenshots'; Names = @('{B7BEDE81-DF94-4682-A7D8-57A52620B86F}') }
)

# OneDrive's own folders: the personal one, business ones ("OneDrive - Work")
# and any other folder an account registered.
function Get-OneDriveRoot {
    $roots = @(Join-Path $env:USERPROFILE 'OneDrive')
    $roots += @(Get-ChildItem -LiteralPath $env:USERPROFILE -Directory -Force -ErrorAction SilentlyContinue |
            Where-Object { $_.Name -like 'OneDrive - *' } | ForEach-Object FullName)
    $roots += @(Get-ItemProperty -Path 'HKCU:\Software\Microsoft\OneDrive\Accounts\*' -ErrorAction SilentlyContinue |
            ForEach-Object { $_.UserFolder } | Where-Object { $_ })
    $roots | ForEach-Object { $_.TrimEnd('\') } | Where-Object { $_ -ne $ArchiveRoot } | Sort-Object -Unique
}

function Test-Inside([string]$Path, [string[]]$Roots) {
    foreach ($root in $Roots) {
        if ($Path -eq $root -or $Path.StartsWith("$root\", 'OrdinalIgnoreCase')) { return $true }
    }
    $false
}

# User folders that point into OneDrive or the archive, with where they belong.
function Get-RedirectedFolder {
    $values = Get-ItemProperty -LiteralPath $ShellFoldersKey -ErrorAction SilentlyContinue
    if (-not $values) { return }
    $roots = @(Get-OneDriveRoot) + $ArchiveRoot
    foreach ($folder in $KnownFolders) {
        $names = @($folder.Names | Where-Object { $values.PSObject.Properties[$_] })
        if (-not $names) { continue }
        $path = [Environment]::ExpandEnvironmentVariables([string]$values.($names[0])).TrimEnd('\')
        if (-not (Test-Inside $path $roots)) { continue }
        [pscustomobject]@{
            Source = $path
            Destination = Join-Path $env:USERPROFILE $folder.Relative
            Relative = $folder.Relative
            Names = $names
        }
    }
}

# Answer to a conflict prompt; $null when nobody can answer (-NonInteractive).
function Read-ConflictAnswer([string]$Prompt) {
    try { Read-Host $Prompt } catch { $null }
}

function Get-FreeName([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path)) { return $Path }
    $parent, $leaf = (Split-Path -Parent $Path), (Split-Path -Leaf $Path)
    $stem, $extension = [IO.Path]::GetFileNameWithoutExtension($leaf), [IO.Path]::GetExtension($leaf)
    for ($i = 2; ; $i++) {
        $candidate = Join-Path $parent "$stem ($i)$extension"
        if (-not (Test-Path -LiteralPath $candidate)) { return $candidate }
    }
}

# Move one item into the archive, keeping its path below the OneDrive folder.
# An item already inside the archive stays where it is.
function Move-ToArchive([string]$Path, [string]$Relative) {
    if (Test-Inside $Path @($ArchiveRoot)) { return $Path }
    $target = Get-FreeName (Join-Path $ArchiveRoot $Relative)
    [IO.Directory]::CreateDirectory((Split-Path -Parent $target)) | Out-Null
    Move-Item -LiteralPath $Path -Destination $target -ErrorAction Stop
    $target
}

$script:Unresolved = New-Object 'Collections.Generic.List[string]'

# Move everything in $Source into $Destination. Folders present on both sides
# are merged; anything else with the same name is a conflict for the operator.
function Move-FolderContent([string]$Source, [string]$Destination, [string]$Relative) {
    [IO.Directory]::CreateDirectory($Destination) | Out-Null
    foreach ($item in @(Get-ChildItem -LiteralPath $Source -Force -ErrorAction Stop)) {
        $target = Join-Path $Destination $item.Name
        $itemRelative = Join-Path $Relative $item.Name
        if ($item.Name -eq 'desktop.ini' -and (Test-Path -LiteralPath $target)) {
            # Only the folder's icon: the standard folder keeps its own.
            Remove-Item -LiteralPath $item.FullName -Force
            continue
        }
        while ((Test-Path -LiteralPath $item.FullName) -and (Test-Path -LiteralPath $target)) {
            $existing = Get-Item -LiteralPath $target -Force
            if ($item.PSIsContainer -and $existing.PSIsContainer -and -not $item.LinkType -and -not $existing.LinkType) {
                Move-FolderContent $item.FullName $target $itemRelative
                break
            }
            $answer = Read-ConflictAnswer ("Conflict: '$($item.FullName)' and '$target' both exist. Resolve it by hand " +
                "(rename, move or delete one), then press Enter to check again, or press m to move the OneDrive copy to OneDriveOld")
            if ($null -eq $answer) {
                $script:Unresolved.Add("'$($item.FullName)' conflicts with '$target'")
                break
            }
            if ($answer.Trim() -eq 'm') {
                $archived = Move-ToArchive $item.FullName $itemRelative
                Write-Host "Kept in OneDriveOld: $archived"
                break
            }
        }
        if ((Test-Path -LiteralPath $item.FullName) -and -not (Test-Path -LiteralPath $target)) {
            Move-Item -LiteralPath $item.FullName -Destination $target -ErrorAction Stop
        }
    }
    Remove-EmptyFolder $Source
}

# desktop.ini only holds the folder's icon. A folder that can't be read, or a
# link to somewhere else, counts as not empty.
function Test-EmptyFolder([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path)) { return $true }
    if ((Get-Item -LiteralPath $Path -Force).LinkType) { return $false }
    try { -not @(Get-ChildItem -LiteralPath $Path -Force -ErrorAction Stop | Where-Object Name -NE 'desktop.ini') }
    catch { $false }
}

function Remove-EmptyFolder([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path) -or -not (Test-EmptyFolder $Path)) { return }
    try {
        $icon = Join-Path $Path 'desktop.ini'
        if (Test-Path -LiteralPath $icon) { Remove-Item -LiteralPath $icon -Force }
        # Not recursive: this fails if anything appeared in the meantime.
        [IO.Directory]::Delete($Path, $false)
    }
    catch { Write-Host "Could not remove $Path ($($_.Exception.Message))" }
}

function Set-StandardFolder($Folder) {
    foreach ($name in $Folder.Names) {
        Set-ItemProperty -LiteralPath $ShellFoldersKey -Name $name -Value "%USERPROFILE%\$($Folder.Relative)" -Type ExpandString -ErrorAction Stop
        # The older copy some apps still read; Windows also refreshes it at sign-in.
        if (Get-ItemProperty -LiteralPath $LegacyFoldersKey -Name $name -ErrorAction SilentlyContinue) {
            Set-ItemProperty -LiteralPath $LegacyFoldersKey -Name $name -Value $Folder.Destination -ErrorAction Stop
        }
    }
}

function Restore-UserFolders {
    foreach ($folder in @(Get-RedirectedFolder)) {
        if (Test-Path -LiteralPath $folder.Source) {
            $item = Get-Item -LiteralPath $folder.Source -Force
            if (-not $item.PSIsContainer -or $item.LinkType) {
                $script:Unresolved.Add("$($folder.Relative) points to $($folder.Source), which is not a regular folder")
                continue
            }
            $before = $script:Unresolved.Count
            Move-FolderContent $folder.Source $folder.Destination $folder.Relative
            # Keep pointing at the old place until its conflicts are settled, so
            # the next run at a terminal asks about them again.
            if ($script:Unresolved.Count -gt $before) { continue }
        }
        else { [IO.Directory]::CreateDirectory($folder.Destination) | Out-Null }
        Set-StandardFolder $folder
        Write-Host "Restored $($folder.Relative) to $($folder.Destination)."
    }
}

# Whatever is still in a OneDrive folder goes to the archive, then the folder goes.
function Clear-OneDriveRoots {
    foreach ($root in @(Get-OneDriveRoot | Where-Object { Test-Path -LiteralPath $_ })) {
        $prefix = if ((Split-Path -Leaf $root) -eq 'OneDrive') { '' } else { Split-Path -Leaf $root }
        foreach ($item in @(Get-ChildItem -LiteralPath $root -Force -ErrorAction Stop | Where-Object Name -NE 'desktop.ini')) {
            $relative = if ($prefix) { Join-Path $prefix $item.Name } else { $item.Name }
            $archived = Move-ToArchive $item.FullName $relative
            Write-Host "Archived $($item.FullName) in $archived."
        }
        Remove-EmptyFolder $root
    }
    Remove-EmptyFolder $ArchiveRoot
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
    foreach ($folder in @(Get-RedirectedFolder)) { "$($folder.Relative) points to $($folder.Source), not $($folder.Destination)" }
    foreach ($root in @(Get-OneDriveRoot | Where-Object { Test-Path -LiteralPath $_ })) {
        if (Test-EmptyFolder $root) { "the empty folder $root remains" } else { "$root still holds files to archive in OneDriveOld" }
    }
}

function Get-ArchiveNote {
    if ((Test-Path -LiteralPath $ArchiveRoot) -and -not (Test-EmptyFolder $ArchiveRoot)) {
        " Archived files are in $ArchiveRoot; delete what you don't need by hand."
    }
}

$pending = @(Get-PendingState)
if (-not $pending) { Stop-Consumer 0 "Verified: OneDrive is not installed, its file sync is blocked, and the user folders are in their standard places.$(Get-ArchiveNote)" }
if ($Mode -eq 'verify') { Stop-Consumer 4 "Missing: $($pending -join '; ').$(Get-ArchiveNote)" }

# Sync stops before any file moves: moving files out of a folder OneDrive still
# syncs would delete the cloud copies.
foreach ($install in @(Get-OneDriveInstall user)) {
    $problem = Uninstall-OneDrive $install
    if ($problem) { Stop-Consumer 4 "Unresolved: OneDrive for this user: $problem" }
}
if ((Get-OneDriveInstall machine) -or -not (Test-OneDrivePolicy)) {
    $result = Invoke-Elevated 'strip-onedrive' @{} 'Uninstalling OneDrive for all users and blocking its file sync.'
    if ($result.Code -ne 0) { Stop-WithResult $result }
}
Restore-UserFolders
if (-not $script:Unresolved.Count) { Clear-OneDriveRoots }
if ($script:Unresolved.Count) {
    Stop-Consumer 4 ("Unresolved: these conflicts need resolving at a terminal (run apply again): " +
        "$($script:Unresolved -join '; '). No file was overwritten or deleted.")
}
$pending = @(Get-PendingState)
if ($pending) { Stop-Consumer 4 "Unresolved: $($pending -join '; ').$(Get-ArchiveNote)" }
Stop-Consumer 0 ("Removed OneDrive, blocked its file sync, and restored the user folders to their standard places. " +
    "Sign out and back in so Explorer uses them.$(Get-ArchiveNote)")
