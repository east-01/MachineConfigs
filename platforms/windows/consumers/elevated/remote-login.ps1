param([Parameter(Mandatory = $true)]$Request)
if (-not (Get-Service -Name sshd -ErrorAction SilentlyContinue)) {
    $capability = @(Get-WindowsCapability -Online -Name 'OpenSSH.Server*')[0]
    if (-not $capability) { return @{ Code = 4; Message = 'this Windows offers no OpenSSH Server capability.' } }
    if ([string]$capability.State -ne 'Installed') {
        Write-Host "Installing $($capability.Name) from Windows Update; this can take a few minutes."
        $null = Add-WindowsCapability -Online -Name $capability.Name
    }
}
Set-Service -Name sshd -StartupType Automatic
Start-Service -Name sshd
return @{ Code = 0; Message = 'OpenSSH Server is on.' }
