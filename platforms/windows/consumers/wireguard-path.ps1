#requires -Version 5.1
# Readiness: the server answers through the tunnel. Read-only and unelevated.
# Handshake age is readable only by administrators; a TCP connection that has
# to pass through the tunnel proves more than a recent handshake does.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][ValidatePattern('^[A-Za-z0-9_=+.-]+$')][string]$TunnelName,
    [Parameter(Mandatory = $true)][string]$Server,
    [Parameter(Mandatory = $true)][ValidateRange(1, 65535)][int]$Port,
    # Part of the shared check definition; unused here (see above).
    [int]$HandshakeMaxAgeSeconds = 180
)
. (Join-Path $PSScriptRoot 'lib.ps1')
. (Join-Path $PSScriptRoot 'wireguard-lib.ps1')
trap { Stop-Consumer 1 "Could not check the WireGuard path: $($_.Exception.Message)" }
$problem = Test-TunnelPath $TunnelName $Server $Port
if ($problem) { Stop-Consumer 4 $problem }
Stop-Consumer 0 "$Server answers on TCP $Port through the $TunnelName tunnel."
