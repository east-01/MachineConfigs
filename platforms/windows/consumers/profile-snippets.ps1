[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('apply', 'verify', 'replace', 'dry-run')]
    [string]$Mode,

    [AllowEmptyCollection()]
    [object[]]$Snippets = @(),
    [ValidateSet('powershell-profile-snippet', 'powershell-profile-loader')]
    [string]$Kind = 'powershell-profile-loader',
    [string]$ConfigId,
    [string]$Source,
    [int]$Order = 0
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
. (Join-Path $PSScriptRoot 'managed-files.ps1')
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
    Assert-SafeFile $Path
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return '' }
    $item = Get-Item -LiteralPath $Path -Force
    if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
        Stop-Consumer 5 "Refusing symlinked/reparse-point PowerShell profile: $Path"
    }
    [IO.File]::ReadAllText($Path, (Get-ProfileEncoding -Path $Path))
}

function Write-AtomicText {
    param([string]$Path, [string]$Text, [Text.Encoding]$Encoding)
    Assert-SafeFile $Path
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
    param([switch]$Preflight)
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
    if ($Preflight) { return }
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

Assert-SafeDirectory $managedRoot
if ($Kind -eq 'powershell-profile-snippet') {
    if ($ConfigId -notmatch '^[A-Za-z0-9_.-]+$' -or $ConfigId -in '.', '..') { Stop-Consumer 2 'Invalid snippet ID.' }
    if (-not (Test-Path -LiteralPath $Source -PathType Leaf)) { Stop-Consumer 4 'Missing: bundled snippet source.' }
    if ($Mode -eq 'dry-run') { exit 0 }
    Set-ManagedFile $Mode (Join-Path $snippetRoot "$ConfigId.snippet.ps1") ([IO.File]::ReadAllBytes($Source))
    exit 0
}

Assert-SafeFile $loader
Assert-SafeFile $profilePath

if ($Mode -eq 'dry-run') {
    Write-Output ("Selected PowerShell profile snippets: " + (($Snippets | ForEach-Object Id) -join ', '))
    exit 0
}

if ($Mode -eq 'verify') {
    if (Test-Path -LiteralPath $loader -PathType Leaf) {
        $firstLine = Get-FirstLine -Path $loader
        if ($firstLine -ne $managedLoaderHeader) {
            Stop-Consumer 5 'Drift: an unmanaged file occupies the MachineConfigs PowerShell loader path.'
        }
    }
    $profileText = Get-ProfileText -Path $profilePath
    $normalizedProfile = $profileText -replace "`r`n", "`n"
    $beginCount = ([regex]::Matches($normalizedProfile, [regex]::Escape($beginMarker))).Count
    $endCount = ([regex]::Matches($normalizedProfile, [regex]::Escape($endMarker))).Count
    if (($beginCount -ne 0 -or $endCount -ne 0) -and
        ($beginCount -ne 1 -or $endCount -ne 1 -or -not $normalizedProfile.Contains($hook))) {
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
    Write-Output 'Verified selected PowerShell snippets and profile loader (contents not displayed).'
    exit 0
}

Add-ManagedProfileHook -Preflight
[IO.Directory]::CreateDirectory($managedRoot) | Out-Null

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
