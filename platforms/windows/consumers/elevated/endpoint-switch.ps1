param([Parameter(Mandatory = $true)]$Request)
# The vendored installer, from beside this operation (the helper's copy).
$windows = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
# The installed script runs as SYSTEM, so nobody else may control where it lands.
$installRoot = Join-Path $env:ProgramData 'WireGuardEndpointSwitch'
Protect-Directory $installRoot
Assert-AdminOnly @('Set-WireGuardEndpoint.ps1', 'Show-WireGuardEndpointStatus.ps1' |
        ForEach-Object { Join-Path $installRoot $_ })
$settings = @{
    LoginUserSid          = [string]$Request.Sid
    TunnelName            = [string]$Request.TunnelName
    EndpointHostname      = [string]$Request.EndpointHostname
    Port                  = [int]$Request.Port
    LocalEndpoint         = [string]$Request.LocalEndpoint
    RemoteEndpoint        = [string]$Request.RemoteEndpoint
    ProbeAddress          = [string]$Request.ProbeAddress
    SwitchCooldownSeconds = [int]$Request.CooldownSeconds
    VerificationSeconds   = [int]$Request.VerificationSeconds
}
& (Join-Path $windows 'wireguard\Install-WireGuardEndpointTask.ps1') @settings | Out-Null
return @{ Code = 0; Message = 'endpoint switching installed.' }
