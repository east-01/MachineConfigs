[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][ValidateSet('verify','apply')][string]$Mode,
    [Parameter(Mandatory=$true)][string]$Directory
)
$ErrorActionPreference = 'Stop'
if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT) { exit 3 }
if ($Directory -notmatch '^(%(LOCALAPPDATA|USERPROFILE|ProgramFiles|ProgramFiles\(x86\))%(\\|$)|[A-Za-z]:\\)' -or
    $Directory -match '(^|[\\/])\.\.([\\/]|$)|[;\x00-\x1f]' -or
    ($Directory -replace '^%[^%]+%', '').Contains('%')) { exit 2 }
function Normalize-PathEntry([string]$Value) {
    return [Environment]::ExpandEnvironmentVariables($Value).TrimEnd('\').ToLowerInvariant()
}
$key = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Environment', $Mode -eq 'apply')
try {
    $current = if ($key) { [string]$key.GetValue('Path', '', [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames) } else { '' }
    $wanted = Normalize-PathEntry $Directory
    foreach ($part in $current.Split(';')) {
        if ((Normalize-PathEntry $part) -eq $wanted) { exit 0 }
    }
    if ($Mode -eq 'verify') { [Console]::Error.WriteLine("Missing: $Directory is absent from user PATH."); exit 4 }
    if (-not $key) { $key = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey('Environment') }
    $separator = if ($current -and -not $current.EndsWith(';')) { ';' } else { '' }
    $key.SetValue('Path', $current + $separator + $Directory, [Microsoft.Win32.RegistryValueKind]::ExpandString)
} finally { if ($key) { $key.Dispose() } }
Add-Type @'
using System;
using System.Runtime.InteropServices;
public static class PathNotification {
    [DllImport("user32.dll", CharSet=CharSet.Unicode, SetLastError=true)]
    public static extern IntPtr SendMessageTimeout(IntPtr hWnd, uint Msg, UIntPtr wParam,
        string lParam, uint flags, uint timeout, out UIntPtr result);
}
'@
$result = [UIntPtr]::Zero
[void][PathNotification]::SendMessageTimeout([IntPtr]0xffff, 0x1a, [UIntPtr]::Zero, 'Environment', 2, 5000, [ref]$result)
exit 0
