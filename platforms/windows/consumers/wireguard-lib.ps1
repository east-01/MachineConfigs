# WireGuard for Windows helpers shared by the tunnel consumer, its elevated
# step and the SMB path check. None of them prints or stores a private key.
$WireGuardKey = '^[A-Za-z0-9+/]{43}=$'
$WireGuardCidr = '^(\d{1,3}\.){3}\d{1,3}/([0-9]|[12][0-9]|3[0-2])$'
$WireGuardRoot = Join-Path $env:ProgramFiles 'WireGuard'
$WireGuardState = Join-Path $ManagedRoot 'wireguard'

function Get-TunnelService([string]$Tunnel) {
    Get-Service -Name ('WireGuardTunnel$' + $Tunnel) -ErrorAction SilentlyContinue
}

# Non-secret managed settings, in the same text form as on macOS.
function Get-TunnelSettingsText([string]$Tunnel, [string]$EndpointHost, [int]$Port, [string]$AllowedIPs, [int]$Keepalive) {
    '{{"managed_by":"machineconfigs","tunnel":"{0}","endpoint":"{1}:{2}","allowed_ips":"{3}","keepalive":{4}}}' -f `
        $Tunnel, $EndpointHost, $Port, $AllowedIPs, $Keepalive
}

# Run wg.exe with exact bytes on stdin: the 5.1 pipeline appends CR LF, which
# `wg pubkey` rejects. Returns trimmed stdout, or nothing on failure.
function Invoke-Wg([string]$Arguments, [string]$InputText = '') {
    $start = New-Object Diagnostics.ProcessStartInfo (Join-Path $WireGuardRoot 'wg.exe'), $Arguments
    $start.UseShellExecute = $false
    $start.RedirectStandardInput = $start.RedirectStandardOutput = $start.RedirectStandardError = $true
    $process = [Diagnostics.Process]::Start($start)
    $bytes = [Text.Encoding]::ASCII.GetBytes($InputText)
    $process.StandardInput.BaseStream.Write($bytes, 0, $bytes.Length)
    $process.StandardInput.BaseStream.Close()
    $output = $process.StandardOutput.ReadToEnd()
    $null = $process.StandardError.ReadToEnd()
    $process.WaitForExit()
    if ($process.ExitCode -eq 0) { $output.Trim() }
}

# Why the server is not reachable through the tunnel, or nothing. Unelevated.
function Test-TunnelPath([string]$Tunnel, [string]$Server, [int]$Port) {
    $service = Get-TunnelService $Tunnel
    if (-not $service) { return "there is no $Tunnel tunnel service." }
    if ([string]$service.Status -ne 'Running') { return "the $Tunnel tunnel service is $($service.Status)." }
    $interface = @(Find-NetRoute -RemoteIPAddress $Server -ErrorAction SilentlyContinue)[0].InterfaceAlias
    if ($interface -ne $Tunnel) { return "the route to $Server uses '$interface', not the $Tunnel tunnel." }
    $client = New-Object Net.Sockets.TcpClient
    try {
        if (-not ($client.ConnectAsync($Server, $Port).Wait(5000) -and $client.Connected)) { return "$Server did not answer on TCP $Port through $Tunnel." }
    }
    catch { return "$Server refused or dropped TCP $Port through $Tunnel." }
    finally { $client.Dispose() }
}
