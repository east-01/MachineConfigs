# The request arrives as an object read from JSON (Read-JsonFile), never a hashtable.
param([Parameter(Mandatory = $true)]$Request)
$ErrorActionPreference = 'Stop'
$service = Get-Service -Name ssh-agent -ErrorAction SilentlyContinue
if (-not $service) { return @{ Code = 4; Message = 'Windows OpenSSH Authentication Agent service is unavailable.' } }
try {
    if ($service.StartType -eq 'Disabled') { Set-Service -Name ssh-agent -StartupType Manual }
    if ((Get-Service -Name ssh-agent).Status -ne 'Running') { Start-Service -Name ssh-agent }
    @{ Code = 0; Message = 'Enabled and started the OpenSSH Authentication Agent service.' }
}
catch { @{ Code = 1; Message = "Could not enable/start ssh-agent ($($_.Exception.Message))." } }
