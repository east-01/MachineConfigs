# Finding and removing OneDrive. Used unelevated by strip-onedrive.ps1 and
# elevated by elevated\strip-onedrive.ps1.
$OneDrivePolicyKey = 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\OneDrive'
$OneDrivePolicyValue = 'DisableFileSyncNGSC'
$OneDriveUninstallKeys = @{
    user    = @('HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\OneDriveSetup.exe')
    machine = @('HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\OneDriveSetup.exe',
        'HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\OneDriveSetup.exe')
}

function Get-OneDriveInstall([string]$Scope) {
    foreach ($key in $OneDriveUninstallKeys[$Scope]) {
        $entry = Get-ItemProperty -LiteralPath $key -ErrorAction SilentlyContinue
        if ($entry) { [pscustomobject]@{ Key = $key; Command = [string]$entry.UninstallString } }
    }
}

function Test-OneDrivePolicy {
    (Get-ItemProperty -LiteralPath $OneDrivePolicyKey -ErrorAction SilentlyContinue).$OneDrivePolicyValue -eq 1
}

# Run the uninstall command OneDrive registered, as Settings > Apps does.
# Returns nothing on success, otherwise the reason.
function Uninstall-OneDrive($Install) {
    if ($Install.Command -notmatch '^\s*(?:"([^"]+\\OneDriveSetup\.exe)"|(\S+\\OneDriveSetup\.exe))\s+(/uninstall\b.*)$') {
        return "its registered uninstall command is not recognized: '$($Install.Command)'. Uninstall it in Settings > Apps."
    }
    $file = if ($Matches[1]) { $Matches[1] } else { $Matches[2] }
    $process = Start-Process -FilePath $file -ArgumentList $Matches[3].Trim() -NoNewWindow -PassThru
    $null = $process.Handle  # without this, ExitCode stays empty
    if (-not $process.WaitForExit(300000)) {
        return 'the uninstaller is still running after 5 minutes; finish it at the desktop, then run apply again.'
    }
    # The uninstaller may hand over to a copy of itself and return early.
    for ($i = 0; $i -lt 30; $i++) {
        if (-not (Get-ItemProperty -LiteralPath $Install.Key -ErrorAction SilentlyContinue)) { return }
        Start-Sleep -Seconds 2
    }
    "the uninstaller ended (exit $($process.ExitCode)) but OneDrive is still registered."
}
