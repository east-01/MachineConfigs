param([Parameter(Mandatory = $true)]$Request)
. (Join-Path (Split-Path -Parent $PSScriptRoot) 'pins-lib.ps1')
# UAC may have been answered by another administrator, so HKCU here could be
# someone else's. Write to the requesting user's hive by SID.
if ($Request.Sid -notmatch '^S-1-[0-9-]+$') { return @{ Code = 2; Message = 'invalid user SID.' } }
$hive = [Microsoft.Win32.Registry]::Users.OpenSubKey($Request.Sid)
if (-not $hive) { return @{ Code = 4; Message = 'the user''s registry is not loaded; sign in as that user first.' } }
$hive.Dispose()
$pins = @(ConvertFrom-PinList @($Request.Pins))
$folder = Join-Path $ManagedRoot "pins\$($Request.Sid)"
Protect-ManagedDirectory $folder
Assert-AdminOnly @('taskbar.xml', 'start.json' | ForEach-Object { Join-Path $folder $_ })
$key = [Microsoft.Win32.Registry]::Users.CreateSubKey("$($Request.Sid)\$PolicyKey")
try {
    foreach ($surface in 'taskbar', 'start_menu') {
        if ($surface -notin $pins.Surface) { continue }
        $definition = $PinSurfaces[$surface]
        $file = Join-Path $folder $definition.File
        Write-TextFile $file (Get-PinLayout $surface $pins)
        $key.SetValue($definition.Value, $file, [Microsoft.Win32.RegistryValueKind]::ExpandString)
        foreach ($name in $definition.Enable) { $key.SetValue($name, 1, [Microsoft.Win32.RegistryValueKind]::DWord) }
    }
}
finally { $key.Dispose() }
return @{ Code = 0; Message = 'layout policy set.' }
