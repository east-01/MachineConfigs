#requires -Version 5.1
# Set the current user's desktop wallpaper from the bundled image. The image is
# kept in %LOCALAPPDATA%\MachineConfigs\Wallpaper, which a new delivery doesn't
# replace. Like the other personalization settings, apply needs activated
# Windows and never works around that. verify changes nothing.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][ValidateSet('apply', 'verify')][string]$Mode,
    [Parameter(Mandatory = $true)][string]$ConfigId,
    [Parameter(Mandatory = $true)][string]$Source,
    [Parameter(Mandatory = $true)][ValidateSet('fill', 'fit', 'stretch', 'center', 'tile', 'span')][string]$Fit
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'lib.ps1')
trap { Stop-Consumer 1 "Could not process ${ConfigId}: $($_.Exception.Message)" }

$DesktopKey = 'HKCU:\Control Panel\Desktop'
# WallpaperStyle and TileWallpaper for each fit, as the Settings app writes them.
$Styles = @{
    fill = @('10', '0'); fit = @('6', '0'); stretch = @('2', '0')
    center = @('0', '0'); tile = @('0', '1'); span = @('22', '0')
}

if (-not (Test-Path -LiteralPath $Source -PathType Leaf)) { Stop-Consumer 2 "The bundled wallpaper is missing: $Source" }
$folder = Join-Path $env:LOCALAPPDATA 'MachineConfigs\Wallpaper'
$image = Join-Path $folder (Split-Path -Leaf $Source)
$wantedHash = (Get-FileHash -LiteralPath $Source -Algorithm SHA256).Hash
$style, $tile = $Styles[$Fit]

$drift = @()
if (-not (Test-Path -LiteralPath $image -PathType Leaf) -or (Get-FileHash -LiteralPath $image -Algorithm SHA256).Hash -ne $wantedHash) {
    $drift += "the image at $image is missing or out of date"
}
$current = Get-ItemProperty -LiteralPath $DesktopKey -ErrorAction SilentlyContinue
if (-not $current -or [string]$current.Wallpaper -ne $image) { $drift += "the wallpaper is '$(if ($current) { $current.Wallpaper })', not $image" }
if (-not $current -or [string]$current.WallpaperStyle -ne $style -or [string]$current.TileWallpaper -ne $tile) { $drift += "the fit is not $Fit" }
if (-not $drift) { Stop-Consumer 0 "Verified the desktop wallpaper: $image ($Fit)." }
if ($Mode -eq 'verify') { Stop-Consumer 4 "Missing: $($drift -join '; ')." }

# Do not bypass Windows' activation gate for personalization.
$activated = $false
try {
    $licensed = @(Get-CimInstance -ClassName SoftwareLicensingProduct `
            -Filter "ApplicationID='55c92734-d682-4d71-983e-d6ec3f16059f' AND PartialProductKey IS NOT NULL" `
            -ErrorAction Stop | Where-Object { $_.LicenseStatus -eq 1 -and $_.Name -like 'Windows*' })
    $activated = $licensed.Count -gt 0
}
catch { }
if (-not $activated) {
    Stop-Consumer 4 'Unresolved: Windows activation is required before MachineConfigs changes personalization; the wallpaper was not changed.'
}

[IO.Directory]::CreateDirectory($folder) | Out-Null
$temporary = Join-Path $folder ('.mcfg-' + [guid]::NewGuid().ToString('N'))
try {
    Copy-Item -LiteralPath $Source -Destination $temporary
    Move-Item -LiteralPath $temporary -Destination $image -Force
}
finally { if (Test-Path -LiteralPath $temporary) { Remove-Item -LiteralPath $temporary -Force } }

Set-ItemProperty -LiteralPath $DesktopKey -Name WallpaperStyle -Value $style
Set-ItemProperty -LiteralPath $DesktopKey -Name TileWallpaper -Value $tile
# SPI_SETDESKWALLPAPER with SPIF_UPDATEINIFILE | SPIF_SENDCHANGE: stores the
# path and shows it now. Without a desktop session it applies at sign-in.
Add-Type -TypeDefinition @'
using System.Runtime.InteropServices;
public static class MachineConfigsWallpaper {
    [DllImport("user32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern bool SystemParametersInfo(uint action, uint param, string value, uint flags);
    public static bool Set(string path) { return SystemParametersInfo(0x0014, 0, path, 0x01 | 0x02); }
}
'@
if (-not [MachineConfigsWallpaper]::Set($image)) {
    Stop-Consumer 4 "Unresolved: Windows refused to set the wallpaper to $image."
}
Set-ItemProperty -LiteralPath $DesktopKey -Name Wallpaper -Value $image
Stop-Consumer 0 "Set the desktop wallpaper: $image ($Fit). Sign out and back in if the desktop doesn't change right away."
