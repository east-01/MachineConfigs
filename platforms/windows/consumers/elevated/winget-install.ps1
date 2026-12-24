param([Parameter(Mandatory = $true)]$Request)
# Install one missing winget package that is marked elevated_install.
if ($Request.Package -notmatch '\A[A-Za-z0-9][A-Za-z0-9.+_-]*\z') { return @{ Code = 2; Message = 'invalid package ID.' } }
# Under another administrator's account it would install for that account.
if ([Security.Principal.WindowsIdentity]::GetCurrent().User.Value -ne $Request.Sid) {
    return @{ Code = 4; Message = 'administrator approval came from another account, so winget would install for that account; install this package by hand.' }
}
# By full path: the winget on PATH is an alias in a folder the user can write.
$appInstaller = @(Get-AppxPackage -Name Microsoft.DesktopAppInstaller | Sort-Object { [version]$_.Version } -Descending)[0]
$location = if ($appInstaller) { [string]$appInstaller.InstallLocation } else { '' }
if (-not $location.StartsWith((Join-Path $env:ProgramFiles 'WindowsApps\'), 'OrdinalIgnoreCase')) {
    return @{ Code = 4; Message = 'App Installer (winget) was not found in Windows'' own app folder.' }
}
$exit = Invoke-TimedProgram (Join-Path $location 'winget.exe') ("install --id $($Request.Package) --exact --source winget " +
    '--no-upgrade --silent --accept-package-agreements --accept-source-agreements --disable-interactivity') $Request.Seconds
if ($null -eq $exit) {
    return @{ Code = 1; Message = "winget install was stopped at its $([int]($Request.Seconds / 60))-minute limit; its installer was probably waiting for someone." }
}
$code = '0x{0:X8}' -f $exit
switch ($code) {
    '0x00000000' { return @{ Code = 0; Message = 'installed' } }
    '0x8A150061' { return @{ Code = 0; Message = 'already installed' } }
    '0x8A150109' { return @{ Code = 0; Message = 'installed; restart Windows to finish' } }
    default { return @{ Code = 1; Message = "winget install failed ($code)." } }
}
