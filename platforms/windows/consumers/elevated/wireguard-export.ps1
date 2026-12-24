param([Parameter(Mandatory = $true)]$Request)
# Read the running tunnel's private key for export. It is returned through the
# helper's pipe and never printed, logged or written here.
. (Join-Path (Split-Path -Parent $PSScriptRoot) 'wireguard-lib.ps1')
$tunnel = [string]$Request.Tunnel
if ($tunnel -notmatch '^[A-Za-z0-9_=+.-]{1,15}$') { return @{ Code = 2; Message = 'invalid tunnel name.' } }
$clientPath = Join-Path $WireGuardState "$tunnel.client.json"
# Export changes nothing, so permissions are checked here and never repaired.
foreach ($folder in $ManagedRoot, $WireGuardState) {
    $reason = Get-UntrustedReason $folder -OwnerOnly
    if ($reason) { throw $reason }
}
Assert-AdminOnly $clientPath
$client = Read-JsonFile $clientPath
if (-not $client) { return @{ Code = 4; Message = "there is no MachineConfigs record of the $tunnel tunnel." } }
$service = Get-TunnelService $tunnel
if (-not $service -or [string]$service.Status -ne 'Running') { return @{ Code = 4; Message = "bring the $tunnel tunnel up to export its key." } }
$private = Invoke-Wg "show $tunnel private-key"
if ($private -notmatch $WireGuardKey -or (Invoke-Wg 'pubkey' "$private`n") -cne $client.public_key) {
    return @{ Code = 5; Message = "the running $tunnel tunnel does not use the recorded key; review it manually." }
}
return @{ Code = 0; Message = 'key read.'; Data = @{ PrivateKey = $private } }
