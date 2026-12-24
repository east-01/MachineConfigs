param([Parameter(Mandatory = $true)]$Request)
# sshd trusts what is in this folder, and any user could have created it first.
$serverRoot = Join-Path $env:ProgramData 'ssh'
if ([IO.Directory]::Exists($serverRoot)) {
    Assert-AdminOnly $serverRoot
    Assert-AdminOnly @([IO.Directory]::GetFiles($serverRoot) | Where-Object {
            (Split-Path -Leaf $_) -match '^(sshd_config|.*authorized_keys|ssh_host_.*_key)$' })
}
else { Protect-Directory $serverRoot }
if (-not (Get-Service -Name sshd -ErrorAction SilentlyContinue)) {
    $capability = @(Get-WindowsCapability -Online -Name 'OpenSSH.Server*')[0]
    if (-not $capability) { return @{ Code = 4; Message = 'this Windows offers no OpenSSH Server capability.' } }
    if ([string]$capability.State -ne 'Installed') {
        Write-Host "Installing $($capability.Name) from Windows Update; this can take a few minutes."
        try {
            $installation = Add-WindowsCapability -Online -Name $capability.Name -ErrorAction Stop
        }
        catch {
            return @{ Code = 4; Message = "Windows could not install $($capability.Name): $($_.Exception.Message)" }
        }

        # Add-WindowsCapability returns RestartNeeded but may not return State.
        # Query the capability again rather than interpreting a missing property
        # as an installation failure.
        $capability = Get-WindowsCapability -Online -Name $capability.Name -ErrorAction Stop
        if ([string]$capability.State -ne 'Installed') {
            $details = "Windows reports capability state '$($capability.State)'"
            if ($installation.RestartNeeded) { $details += ' and requires a restart' }
            if ($installation.ErrorCode) { $details += " (error $($installation.ErrorCode))" }
            return @{ Code = 4; Message = "OpenSSH Server installation did not complete: $details." }
        }
    }
}

$service = Get-Service -Name sshd -ErrorAction SilentlyContinue
if (-not $service) {
    return @{ Code = 4; Message = 'Windows reports OpenSSH Server installed, but the sshd service is still unavailable. Restart Windows and retry; if it persists, check Windows capability servicing and install-source policy.' }
}
Set-Service -Name sshd -StartupType Automatic
Start-Service -Name sshd
return @{ Code = 0; Message = 'OpenSSH Server is on.' }
