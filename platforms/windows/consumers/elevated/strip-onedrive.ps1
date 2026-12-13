param([Parameter(Mandatory = $true)]$Request)
. (Join-Path (Split-Path -Parent $PSScriptRoot) 'onedrive-lib.ps1')
foreach ($install in @(Get-OneDriveInstall machine)) {
    $problem = Uninstall-OneDrive $install
    if ($problem) { return @{ Code = 4; Message = "OneDrive for all users: $problem" } }
}
if (-not (Test-Path -LiteralPath $OneDrivePolicyKey)) { $null = New-Item -Path $OneDrivePolicyKey -Force }
$null = New-ItemProperty -LiteralPath $OneDrivePolicyKey -Name $OneDrivePolicyValue -Value 1 -PropertyType DWord -Force
if (-not (Test-OneDrivePolicy)) { return @{ Code = 1; Message = 'Windows did not keep the OneDrive policy.' } }
return @{ Code = 0; Message = 'OneDrive removed and blocked.' }
