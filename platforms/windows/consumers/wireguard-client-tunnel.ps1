#requires -Version 5.1
# Managed WireGuard tunnel: enrollment, peer settings and the boot service.
#   %ProgramData%\MachineConfigs\wireguard\<tunnel>.mcfg.json    managed settings
#   %ProgramData%\MachineConfigs\wireguard\<tunnel>.client.json  public key, address
# Both are non-secret. The private key stays in WireGuard's own encrypted store
# and is handled only by the elevated step.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][ValidateSet('apply', 'verify')][string]$Mode,
    [Parameter(Mandatory = $true)][string]$ConfigId,
    [Parameter(Mandatory = $true)][ValidatePattern('^[A-Za-z0-9_=+.-]{1,15}$')][string]$TunnelName,
    [Parameter(Mandatory = $true)][ValidatePattern('^[A-Za-z0-9.-]+$')][string]$EndpointHost,
    [Parameter(Mandatory = $true)][ValidateRange(1, 65535)][int]$EndpointPort,
    [Parameter(Mandatory = $true)][ValidatePattern('^[0-9./,]+$')][string]$AllowedIPs,
    [Parameter(Mandatory = $true)][ValidateRange(0, 65535)][int]$Keepalive,
    [Parameter(Mandatory = $true)][string]$Vault,
    [Parameter(Mandatory = $true)][string]$Item,
    [Parameter(Mandatory = $true)][string]$Field,
    # The bundle folder that holds an exported record and key, if there is one.
    [string]$Restore = ''
)
. (Join-Path $PSScriptRoot 'lib.ps1')
. (Join-Path $PSScriptRoot 'wireguard-lib.ps1')
trap { Stop-Consumer 1 "Could not process ${ConfigId}: $($_.Exception.Message)" }

$settingsPath = Join-Path $WireGuardState "$TunnelName.mcfg.json"
$clientPath = Join-Path $WireGuardState "$TunnelName.client.json"
$desired = Get-TunnelSettingsText $TunnelName $EndpointHost $EndpointPort $AllowedIPs $Keepalive
$service = Get-TunnelService $TunnelName
$client = Read-JsonFile $clientPath
$current = if (Test-Path -LiteralPath $settingsPath) { [IO.File]::ReadAllText($settingsPath).Trim() } else { '' }

if ($service -and -not $client) {
    Stop-Consumer 5 "Drift: a $TunnelName tunnel exists that MachineConfigs did not create; its key is kept and nothing is changed. To manage it here, remove it in the WireGuard app and run --apply, which enrolls a new key."
}
# Only an administrator's session can ask the running tunnel for its key.
if ($service -and [string]$service.Status -eq 'Running' -and (Test-Elevated)) {
    $live = Invoke-Wg "show $TunnelName public-key"
    if ($live -and $live -ne $client.public_key) {
        Stop-Consumer 5 "Drift: the $TunnelName client public key changed: $($client.public_key) was recorded at enrollment, the running tunnel has $live. Review it manually."
    }
}
$pending = if (-not $client) { "no $TunnelName tunnel; apply runs the enrollment walkthrough." }
elseif ($current -ne $desired) { "managed tunnel settings differ from the catalog (have $current; want $desired); apply updates them." }
elseif (-not $service) { 'the tunnel is saved but not active; apply activates it once the server knows its key.' }
elseif ([string]$service.StartType -ne 'Automatic') { "the tunnel service starts '$($service.StartType)', not automatically." }
elseif ([string]$service.Status -ne 'Running') { "the tunnel service is $($service.Status)." }

if ($Mode -eq 'verify' -and $pending) { Stop-Consumer 4 "Missing: $pending" }
if (-not $pending) {
    Stop-Consumer 0 "Verified $TunnelName tunnel: settings match and its automatic service is running; enrolled key $($client.public_key.Substring(0, 8))... (private key not read)."
}
if (-not (Test-Path -LiteralPath (Join-Path $WireGuardRoot 'wireguard.exe'))) { Stop-Consumer 4 'Unresolved: WireGuard for Windows is not installed.' }
function Invoke-Tunnel([hashtable]$Values, [string]$Why) {
    $outcome = Invoke-Elevated 'wireguard-tunnel' $Values $Why
    if ($outcome.Code -ne 0) { Stop-WithResult $outcome }
    $outcome
}

$exported = $false
if (-not $client -and $Restore) {
    $recordFile = Join-Path $Restore "$TunnelName.client.json"
    if (Test-Path -LiteralPath $Restore -PathType Container) {
        $saved = Read-JsonFile $recordFile
        $keys = @(Get-ChildItem -LiteralPath $Restore -File | Where-Object { $_.Name -ne "$TunnelName.client.json" })
        if (-not $saved -and -not $keys) { $saved = $null }
        elseif (-not $saved -or $keys.Count -ne 1 -or [string]$saved.public_key -notmatch $WireGuardKey -or
            (Invoke-Wg 'pubkey' ([IO.File]::ReadAllText($keys[0].FullName).Trim() + "`n")) -cne [string]$saved.public_key) {
            Stop-Consumer 1 "The exported $TunnelName record and key do not match; nothing was changed."
        }
        $exported = [bool]$saved
    }
}

# A public key, so it may pass through a request.
$serverKey = (Read-OpValue "op://$Vault/$Item/$Field" 'the WireGuard server public key').Trim()
if ($serverKey -notmatch $WireGuardKey) { Stop-Consumer 4 'Unresolved: the 1Password value is not a WireGuard public key.' }

if ($exported) {
    # The helper takes the key from the approved bundle, not from this request.
    $result = Invoke-Tunnel @{ Action = 'restore'; ServerKey = $serverKey } "Restoring the $TunnelName tunnel from its export."
    Stop-Consumer 0 "Restored: $($result.Message)"
}
# The questions are asked here, unelevated: the helper never prompts.
if (-not $client) {
    $prepared = Invoke-Tunnel @{ Action = 'prepare' } "Generating a client key for $TunnelName."
    $publicKey = [string]$prepared.Data.PublicKey
    Write-Host "`nRegister this client public key on the WireGuard server:`n$publicKey`n"
    while ($true) {
        $address = ([string](Read-Host "This client's assigned tunnel address (CIDR, e.g. 10.8.0.23/32; empty to stop)")).Trim()
        if ($address -match $WireGuardCidr) { break }
        if (-not $address) { Stop-Consumer 4 'Unresolved: no client address was given; nothing was saved, and the key shown is discarded.' }
        Write-Host 'That is not IPv4 CIDR notation, for example 10.8.0.23/32.'
    }
    $null = Invoke-Tunnel @{ Action = 'enroll'; ServerKey = $serverKey; Address = $address } "Saving the $TunnelName tunnel."
}
elseif ($current -ne $desired) {
    $result = Invoke-Tunnel @{ Action = 'update'; ServerKey = $serverKey } "Updating the $TunnelName peer settings."
    Stop-Consumer 0 $result.Message
}
else { $publicKey = [string]$client.public_key }

if (-not $service) {
    if ($client) { Write-Host "`nThis client's public key:`n$publicKey`n" }
    $answer = Read-Host "Has the server registered this key? Bring $TunnelName up now and at every boot? [y/N]"
    if ($answer -notmatch '^(y|yes)$') {
        Stop-Consumer 4 "Unresolved: $TunnelName is saved but not activated; run --apply again after registering the key."
    }
}
$result = Invoke-Tunnel @{ Action = 'activate' } "Bringing the $TunnelName tunnel up."
Stop-Consumer 0 $result.Message
