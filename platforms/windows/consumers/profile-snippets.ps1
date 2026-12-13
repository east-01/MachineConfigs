[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('apply', 'verify', 'dry-run')]
    [string]$Mode,

    [Parameter(Mandatory = $true)]
    [AllowEmptyCollection()]
    [object[]]$Snippets
)

$ErrorActionPreference = 'Stop'
# Exit-code contract: 0 converged, 2 usage, 4 missing (apply would fix),
# 5 drift/conflict (apply refuses; review manually), 1 unexpected failure.
function Stop-Consumer {
    param([int]$Code, [string]$Message)
    [Console]::Error.WriteLine($Message)
    exit $Code
}
trap {
    [Console]::Error.WriteLine("Unresolved: $($_.Exception.Message)")
    exit 1
}
$managedLoaderHeader = '# Managed by MachineConfigs; edit the selected source snippets instead.'
$managedRoot = Join-Path $env:LOCALAPPDATA 'MachineConfigs\PowerShell'
$snippetRoot = Join-Path $managedRoot 'Snippets'
$loader = Join-Path $managedRoot 'Loader.ps1'
$profilePath = [string]$PROFILE.CurrentUserAllHosts
$beginMarker = '# BEGIN MachineConfigs managed PowerShell loader'
$endMarker = '# END MachineConfigs managed PowerShell loader'
$hook = @(
    $beginMarker
    'if (Test-Path -LiteralPath (Join-Path $env:LOCALAPPDATA ''MachineConfigs\PowerShell\Loader.ps1'')) {'
    '    . (Join-Path $env:LOCALAPPDATA ''MachineConfigs\PowerShell\Loader.ps1'')'
    '}'
    $endMarker
) -join "`n"

function Get-ProfileEncoding {
    param([string]$Path)
    if (Test-Path -LiteralPath $Path -PathType Leaf) {
        $bytes = [IO.File]::ReadAllBytes($Path)
        if ($bytes.Length -ge 3 -and $bytes[0] -eq 0xEF -and $bytes[1] -eq 0xBB -and $bytes[2] -eq 0xBF) {
            return New-Object System.Text.UTF8Encoding($true)
        }
        if ($bytes.Length -ge 2 -and $bytes[0] -eq 0xFF -and $bytes[1] -eq 0xFE) {
            return New-Object System.Text.UnicodeEncoding($false, $true)
        }
        if ($bytes.Length -ge 2 -and $bytes[0] -eq 0xFE -and $bytes[1] -eq 0xFF) {
            return New-Object System.Text.UnicodeEncoding($true, $true)
        }
    }
    if ($PSVersionTable.PSVersion.Major -lt 6) {
        return [Text.Encoding]::Default
    }
    return New-Object System.Text.UTF8Encoding($false)
}

function Get-ProfileText {
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return '' }
    $item = Get-Item -LiteralPath $Path -Force
    if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
        Stop-Consumer 5 "Refusing symlinked/reparse-point PowerShell profile: $Path"
    }
    [IO.File]::ReadAllText($Path, (Get-ProfileEncoding -Path $Path))
}

function Write-AtomicText {
    param([string]$Path, [string]$Text, [Text.Encoding]$Encoding)
    $parent = Split-Path -Parent $Path
    [IO.Directory]::CreateDirectory($parent) | Out-Null
    $temp = Join-Path $parent ('.mcfg-' + [guid]::NewGuid().ToString('N') + '.tmp')
    try {
        [IO.File]::WriteAllText($temp, $Text, $Encoding)
        if (Test-Path -LiteralPath $Path) {
            $existing = Get-Item -LiteralPath $Path -Force
            if (($existing.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
                Stop-Consumer 5 "Refusing symlinked/reparse-point managed file: $Path"
            }
            # Copy only the access list. The owner stays the writing user: a
            # standard user cannot set another owner, such as Administrators on a
            # profile that an elevated process created.
            $access = (Get-Acl -LiteralPath $Path).GetSecurityDescriptorSddlForm('Access')
            $tempAcl = New-Object Security.AccessControl.FileSecurity
            $tempAcl.SetSecurityDescriptorSddlForm($access, 'Access')
            [IO.File]::SetAccessControl($temp, $tempAcl)
            # [NullString]: Windows PowerShell passes $null to .NET as '', which
            # File.Replace rejects as "The path is not of a legal form".
            [IO.File]::Replace($temp, $Path, [NullString]::Value)
        } else {
            [IO.File]::Move($temp, $Path)
        }
    } finally {
        if (Test-Path -LiteralPath $temp) { Remove-Item -LiteralPath $temp -Force }
    }
}

# ReadLines piped to Select-Object -First leaves the file open, and a later
# File.Replace of it then fails; read the first line and close the file.
function Get-FirstLine {
    param([string]$Path)
    $reader = [IO.StreamReader]::new($Path)
    try { $reader.ReadLine() } finally { $reader.Dispose() }
}

function Add-ManagedProfileHook {
    $text = Get-ProfileText -Path $profilePath
    $beginCount = ([regex]::Matches($text, [regex]::Escape($beginMarker))).Count
    $endCount = ([regex]::Matches($text, [regex]::Escape($endMarker))).Count
    if ($beginCount -eq 1 -and $endCount -eq 1) {
        $pattern = '(?ms)^' + [regex]::Escape($beginMarker) + '\r?\n.*?^' +
            [regex]::Escape($endMarker) + '(?:\r?\n|$)'
        $match = [regex]::Match($text, $pattern)
        $existingBlock = $match.Value.TrimEnd([char[]]@([char]13, [char]10)) -replace "`r`n", "`n"
        if (-not $match.Success -or $existingBlock -ne $hook) {
            Stop-Consumer 5 "Refusing modified MachineConfigs loader block in $profilePath"
        }
        return
    }
    if ($beginCount -ne 0 -or $endCount -ne 0) {
        Stop-Consumer 5 "Refusing incomplete or duplicate MachineConfigs loader block in $profilePath"
    }
    $newline = if ($text.Contains("`r`n")) { "`r`n" } else { "`n" }
    $separator = if ($text.Length -gt 0 -and -not $text.EndsWith("`n") -and -not $text.EndsWith("`r")) {
        $newline
    } elseif ($text.Length -gt 0) { $newline } else { '' }
    $updated = $text + $separator + ($hook -replace "`n", $newline) + $newline
    Write-AtomicText -Path $profilePath -Text $updated -Encoding (Get-ProfileEncoding -Path $profilePath)
}

function Get-ExpectedLoader {
    param([object[]]$Entries)
    $lines = [Collections.Generic.List[string]]::new()
    $lines.Add($managedLoaderHeader)
    foreach ($entry in ($Entries | Sort-Object @{ Expression = { [int]$_.Order } }, Id)) {
        $lines.Add(". (Join-Path `$PSScriptRoot 'Snippets\$($entry.Id).snippet.ps1')")
    }
    ($lines -join "`n") + "`n"
}

foreach ($snippet in $Snippets) {
    if ([string]$snippet.Id -notmatch '^[A-Za-z0-9_.-]+$' -or
        [string]$snippet.Source -notmatch '^[A-Za-z]:\\|^\\\\') {
        Stop-Consumer 2 'A selected PowerShell snippet has an invalid ID or source path.'
    }
    if ($null -eq $snippet.Order -or [int]$snippet.Order -lt 0) {
        Stop-Consumer 2 "A selected PowerShell snippet has an invalid order: $($snippet.Id)"
    }
}

if ($Mode -eq 'dry-run') {
    Write-Output ("Selected PowerShell profile snippets: " + (($Snippets | ForEach-Object Id) -join ', '))
    exit 0
}

if ($Mode -eq 'verify') {
    if (-not (Test-Path -LiteralPath $managedRoot) -and $Snippets.Count -eq 0) {
        Write-Output 'Verified no PowerShell profile snippets are selected.'
        exit 0
    }
    foreach ($snippet in $Snippets) {
        $installed = Join-Path $snippetRoot "$($snippet.Id).snippet.ps1"
        if (Test-Path -LiteralPath $installed) {
            $item = Get-Item -LiteralPath $installed -Force
            if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0 -or
                (Get-FileHash -LiteralPath $installed -Algorithm SHA256).Hash -ne
                (Get-FileHash -LiteralPath $snippet.Source -Algorithm SHA256).Hash) {
                Stop-Consumer 5 "Drift: installed PowerShell snippet differs from the bundle ($($snippet.Id)); review and remove it to reinstall."
            }
        }
    }
    if (Test-Path -LiteralPath $loader -PathType Leaf) {
        $firstLine = Get-FirstLine -Path $loader
        if ($firstLine -ne $managedLoaderHeader) {
            Stop-Consumer 5 'Drift: an unmanaged file occupies the MachineConfigs PowerShell loader path.'
        }
    }
    $profileText = Get-ProfileText -Path $profilePath
    $normalizedProfile = $profileText -replace "`r`n", "`n"
    $beginCount = ([regex]::Matches($normalizedProfile, [regex]::Escape($beginMarker))).Count
    if ($beginCount -gt 0 -and -not $normalizedProfile.Contains($hook)) {
        Stop-Consumer 5 "Drift: the MachineConfigs loader block in $profilePath was modified."
    }
    if (-not (Test-Path -LiteralPath $loader -PathType Leaf)) {
        Stop-Consumer 4 'Missing: managed PowerShell loader is not installed.'
    }
    $expected = Get-ExpectedLoader -Entries $Snippets
    if ([IO.File]::ReadAllText($loader) -ne $expected) {
        Stop-Consumer 4 'Missing: managed PowerShell loader does not match the selected snippets.'
    }
    if (-not $normalizedProfile.Contains($hook)) {
        Stop-Consumer 4 'Missing: managed loader is not registered in the current user profile.'
    }
    foreach ($snippet in $Snippets) {
        $installed = Join-Path $snippetRoot "$($snippet.Id).snippet.ps1"
        if (-not (Test-Path -LiteralPath $installed -PathType Leaf)) {
            Stop-Consumer 4 "Missing: PowerShell snippet is not installed ($($snippet.Id))."
        }
    }
    Write-Output 'Verified selected PowerShell snippets and profile loader (contents not displayed).'
    exit 0
}

if ($Snippets.Count -eq 0 -and -not (Test-Path -LiteralPath $managedRoot)) {
    Write-Output 'No PowerShell snippets selected; no profile changes needed.'
    exit 0
}
[IO.Directory]::CreateDirectory($snippetRoot) | Out-Null
foreach ($snippet in $Snippets) {
    if (-not (Test-Path -LiteralPath $snippet.Source -PathType Leaf)) {
        Stop-Consumer 4 "Unresolved: selected PowerShell snippet source is missing: $($snippet.Id)"
    }
    $destination = Join-Path $snippetRoot "$($snippet.Id).snippet.ps1"
    if (Test-Path -LiteralPath $destination) {
        $item = Get-Item -LiteralPath $destination -Force
        if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0 -or
            (Get-FileHash -LiteralPath $destination -Algorithm SHA256).Hash -ne
            (Get-FileHash -LiteralPath $snippet.Source -Algorithm SHA256).Hash) {
            Stop-Consumer 5 "Refusing to overwrite a conflicting PowerShell snippet: $($snippet.Id)"
        }
    } else {
        Copy-Item -LiteralPath $snippet.Source -Destination $destination
    }
}

$expectedLoader = Get-ExpectedLoader -Entries $Snippets
if (Test-Path -LiteralPath $loader) {
    $firstLine = Get-FirstLine -Path $loader
    if ($firstLine -ne $managedLoaderHeader) {
        Stop-Consumer 5 'Refusing to overwrite an unmanaged PowerShell loader.'
    }
}
if (-not (Test-Path -LiteralPath $loader -PathType Leaf) -or [IO.File]::ReadAllText($loader) -ne $expectedLoader) {
    Write-AtomicText -Path $loader -Text $expectedLoader -Encoding (New-Object System.Text.UTF8Encoding($false))
}
Add-ManagedProfileHook
Write-Output 'Applied selected PowerShell snippets; unselected snippet files were retained.'
