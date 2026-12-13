param([Parameter(Mandatory = $true)]$Request)
# The only place that handles the private key. It exists here in memory and in
# a .conf that WireGuard's manager service encrypts right away.
. (Join-Path (Split-Path -Parent $PSScriptRoot) 'wireguard-lib.ps1')

$tunnel = [string]$Request.Tunnel
# Values also reach file names and a configuration file, so check them again.
if ($tunnel -notmatch '^[A-Za-z0-9_=+.-]{1,15}$' -or $Request.EndpointHost -notmatch '^[A-Za-z0-9.-]+$' -or
    $Request.ServerKey -notmatch $WireGuardKey -or @($Request.AllowedIPs -split ',' | Where-Object { $_ -notmatch $WireGuardCidr })) {
    return @{ Code = 2; Message = 'invalid tunnel settings.' }
}
$wireguard = Join-Path $WireGuardRoot 'wireguard.exe'
$store = Join-Path $WireGuardRoot 'Data\Configurations'
$plain = Join-Path $store "$tunnel.conf"
$encrypted = "$plain.dpapi"
$previous = "$encrypted.previous"
$settingsPath = Join-Path $WireGuardState "$tunnel.mcfg.json"
$clientPath = Join-Path $WireGuardState "$tunnel.client.json"
$desired = Get-TunnelSettingsText $tunnel $Request.EndpointHost $Request.EndpointPort $Request.AllowedIPs $Request.Keepalive

function Wait-Until([scriptblock]$Condition, [int]$Seconds = 20) {
    $deadline = (Get-Date).AddSeconds($Seconds)
    while (-not (& $Condition)) { if ((Get-Date) -gt $deadline) { return $false }; Start-Sleep -Milliseconds 500 }
    $true
}
function Invoke-WireGuard([string]$Action, [string]$Argument) {
    $arguments = if ($Argument) { "$Action `"$Argument`"" } else { $Action }
    $process = Start-Process -FilePath $wireguard -ArgumentList $arguments -Wait -PassThru
    if ($process.ExitCode -ne 0) { throw "wireguard.exe $Action failed (exit $($process.ExitCode))." }
}
# Hand a configuration to WireGuard, which stores it encrypted for SYSTEM only.
function Save-Configuration([string]$PrivateKey, [string]$Address) {
    if (-not (Get-Service -Name WireGuardManager -ErrorAction SilentlyContinue)) { Invoke-WireGuard '/installmanagerservice' }
    Start-Service -Name WireGuardManager
    if (-not (Wait-Until { Test-Path -LiteralPath $store })) { throw "WireGuard did not create $store." }
    $text = "[Interface]`nPrivateKey = $PrivateKey`nAddress = $Address`n`n[Peer]`nPublicKey = $($Request.ServerKey)`n" +
        "Endpoint = $($Request.EndpointHost):$($Request.EndpointPort)`nAllowedIPs = $($Request.AllowedIPs)`nPersistentKeepalive = $($Request.Keepalive)`n"
    try {
        [IO.File]::WriteAllText($plain, $text, (New-Object Text.UTF8Encoding($false)))
        if (-not (Wait-Until { (Test-Path -LiteralPath $encrypted) -and -not (Test-Path -LiteralPath $plain) })) {
            throw 'WireGuard did not encrypt the new configuration; the plain file was deleted.'
        }
    }
    finally { if (Test-Path -LiteralPath $plain) { Remove-Item -LiteralPath $plain -Force } }
}
function Start-Tunnel {
    if (-not (Get-TunnelService $tunnel)) { Invoke-WireGuard '/installtunnelservice' $encrypted }
    if (-not (Wait-Until { Get-TunnelService $tunnel })) { throw "the $tunnel service was not created." }
    Set-Service -Name ('WireGuardTunnel$' + $tunnel) -StartupType Automatic
    Start-Service -Name ('WireGuardTunnel$' + $tunnel)
    if (-not (Wait-Until { [string](Get-TunnelService $tunnel).Status -eq 'Running' })) { throw "the $tunnel service did not start." }
}

$client = Read-JsonFile $clientPath
$activate = $false
if (-not $client) {
    if ((Get-TunnelService $tunnel) -or (Test-Path -LiteralPath $encrypted) -or (Test-Path -LiteralPath $plain)) {
        return @{ Code = 5; Message = "a $tunnel tunnel already exists in the WireGuard app and is not managed here; review it manually." }
    }
    $private = Invoke-Wg 'genkey'
    $public = if ($private) { Invoke-Wg 'pubkey' "$private`n" }
    if ($public -notmatch $WireGuardKey) { return @{ Code = 1; Message = 'could not generate a client key.' } }
    Write-Host "`nRegister this client public key on the WireGuard server:`n$public`n"
    $address = ([string](Read-Host "This client's assigned tunnel address (CIDR, e.g. 10.8.0.23/32)")).Trim()
    if ($address -notmatch $WireGuardCidr) { return @{ Code = 4; Message = 'the client address must be IPv4 CIDR notation; nothing was saved.' } }
    Save-Configuration $private $address
    Remove-Variable private
    Protect-ManagedDirectory $WireGuardState
    Write-TextFile $clientPath (@{ public_key = $public; address = $address } | ConvertTo-Json)
    Write-TextFile $settingsPath "$desired`n"
    $client = Read-JsonFile $clientPath
}
elseif (-not (Test-Path -LiteralPath $encrypted)) {
    return @{ Code = 5; Message = "the stored $tunnel configuration is gone, but key $($client.public_key) is recorded. Restore it, or delete $clientPath to enroll a new key." }
}
elseif ((Get-Content -LiteralPath $settingsPath -Raw -ErrorAction SilentlyContinue) -and
    [IO.File]::ReadAllText($settingsPath).Trim() -eq $desired) { $activate = $true }
else {
    # Only the running tunnel can give the key back; its file is for SYSTEM.
    Start-Tunnel
    $private = Invoke-Wg "show $tunnel private-key"
    if ($private -notmatch $WireGuardKey -or (Invoke-Wg 'pubkey' "$private`n") -ne $client.public_key) {
        return @{ Code = 5; Message = "the running $tunnel tunnel does not use the recorded key $($client.public_key); review it manually." }
    }
    Invoke-WireGuard '/uninstalltunnelservice' $tunnel
    if (-not (Wait-Until { -not (Get-TunnelService $tunnel) })) { return @{ Code = 1; Message = "the $tunnel service could not be stopped." } }
    Move-Item -LiteralPath $encrypted -Destination $previous -Force
    try {
        Save-Configuration $private $client.address
        Start-Tunnel
    }
    catch {
        $reason = $_.Exception.Message
        if (Get-TunnelService $tunnel) { Invoke-WireGuard '/uninstalltunnelservice' $tunnel; $null = Wait-Until { -not (Get-TunnelService $tunnel) } }
        if (Test-Path -LiteralPath $encrypted) { Remove-Item -LiteralPath $encrypted -Force }
        Move-Item -LiteralPath $previous -Destination $encrypted
        Start-Tunnel
        return @{ Code = 1; Message = "$reason The previous $tunnel settings were restored." }
    }
    finally { Remove-Variable private }
    Write-TextFile $settingsPath "$desired`n"
    Remove-Item -LiteralPath $previous -Force
    return @{ Code = 0; Message = "Updated the $tunnel peer settings; key and address are unchanged." }
}

# Enrolled (now or earlier) with current settings; activate it.
if (-not (Get-TunnelService $tunnel)) {
    if ($activate) { Write-Host "`nThis client's public key:`n$($client.public_key)`n" }
    $answer = Read-Host "Has the server registered this key? Bring $tunnel up now and at every boot? [y/N]"
    if ($answer -notmatch '^(y|yes)$') { return @{ Code = 4; Message = "$tunnel is saved but not activated; run --apply again after registering the key." } }
}
Start-Tunnel
return @{ Code = 0; Message = "$tunnel is up and starts at boot." }
