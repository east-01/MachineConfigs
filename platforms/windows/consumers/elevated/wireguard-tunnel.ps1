param([Parameter(Mandatory = $true)]$Request, [hashtable]$State = @{})
# The only place that handles the private key during setup. It exists here in
# memory and in a .conf that WireGuard's manager service encrypts right away.
# It never asks: the unelevated consumer does, between these actions.
#   restore   the exported key and address, then bring the tunnel up
#   prepare   generate a key (held in State only) and return the public key
#   enroll    save the prepared key with the address the operator gave
#   update    new peer settings with the same key and address
#   activate  bring an enrolled tunnel up, now and at boot
. (Join-Path (Split-Path -Parent $PSScriptRoot) 'wireguard-lib.ps1')

$action = [string]$Request.Action
$tunnel = [string]$Request.Tunnel
# Values also reach file names and a configuration file, so check them again.
if ($action -cnotin @('restore', 'prepare', 'enroll', 'update', 'activate') -or
    $tunnel -notmatch '^[A-Za-z0-9_=+.-]{1,15}$' -or $Request.EndpointHost -notmatch '^[A-Za-z0-9.-]+$' -or
    [string]$Request.EndpointPort -notmatch '^\d{1,5}$' -or [string]$Request.Keepalive -notmatch '^\d{1,5}$' -or
    @($Request.AllowedIPs -split ',' | Where-Object { $_ -notmatch $WireGuardCidr })) {
    return @{ Code = 2; Message = 'invalid tunnel settings.' }
}
# \z, not $: a value with a trailing line break would add a configuration line.
if ($action -in 'restore', 'enroll', 'update' -and
    ([string]$Request.ServerKey -notmatch $WireGuardKey -or [string]$Request.ServerKey -match '\s')) {
    return @{ Code = 2; Message = 'invalid server key.' }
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
    # -NoNewWindow: CreateProcess. ShellExecute would ask the user's registry what to run.
    $process = Start-Process -FilePath $wireguard -ArgumentList $arguments -NoNewWindow -Wait -PassThru
    if ($process.ExitCode -ne 0) { throw "wireguard.exe $Action failed (exit $($process.ExitCode))." }
}
function Test-Address([string]$Value) {
    if ($Value -notmatch $WireGuardCidr -or $Value -match '\s') { return $false }
    -not @(($Value -split '/')[0] -split '\.' | Where-Object { [int]$_ -gt 255 })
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
function Save-Enrollment([string]$PrivateKey, [string]$PublicKey, [string]$Address) {
    Save-Configuration $PrivateKey $Address
    Write-TextFile $clientPath ([ordered]@{ public_key = $PublicKey; address = $Address } | ConvertTo-Json)
    Write-TextFile $settingsPath "$desired`n"
}
function Start-Tunnel {
    if (-not (Get-TunnelService $tunnel)) { Invoke-WireGuard '/installtunnelservice' $encrypted }
    if (-not (Wait-Until { Get-TunnelService $tunnel })) { throw "the $tunnel service was not created." }
    Set-Service -Name ('WireGuardTunnel$' + $tunnel) -StartupType Automatic
    Start-Service -Name ('WireGuardTunnel$' + $tunnel)
    if (-not (Wait-Until { [string](Get-TunnelService $tunnel).Status -eq 'Running' })) { throw "the $tunnel service did not start." }
}

# Only administrators may have written what is trusted below.
Protect-ManagedDirectory $WireGuardState
Assert-AdminOnly $clientPath, $settingsPath
$client = Read-JsonFile $clientPath
if ($action -in 'restore', 'prepare', 'enroll') {
    if ($client) { return @{ Code = 5; Message = "$tunnel is already enrolled with key $($client.public_key); it is not replaced." } }
    if ((Get-TunnelService $tunnel) -or (Test-Path -LiteralPath $encrypted) -or (Test-Path -LiteralPath $plain)) {
        return @{ Code = 5; Message = "a $tunnel tunnel already exists in the WireGuard app and is not managed here; review it manually." }
    }
    switch ($action) {
        'restore' {
            try { $record = ConvertFrom-Json ([string]$Request.Restore.Record).TrimStart([char]0xFEFF) } catch { $record = $null }
            $private = ([string]$Request.Restore.Key).Trim()
            if (-not $record -or [string]$record.public_key -notmatch $WireGuardKey -or -not (Test-Address ([string]$record.address)) -or
                $private -notmatch $WireGuardKey -or (Invoke-Wg 'pubkey' "$private`n") -cne [string]$record.public_key) {
                return @{ Code = 1; Message = "the exported $tunnel key does not match its record; nothing was changed." }
            }
            Save-Enrollment $private ([string]$record.public_key) ([string]$record.address)
            Remove-Variable private
            Start-Tunnel
            return @{ Code = 0; Message = "$tunnel was restored with its exported key and address; the server needs no change." }
        }
        'prepare' {
            $private = Invoke-Wg 'genkey'
            $public = if ($private) { Invoke-Wg 'pubkey' "$private`n" }
            if ($public -notmatch $WireGuardKey) { return @{ Code = 1; Message = 'could not generate a client key.' } }
            $State["prepared:$tunnel"] = @{ Private = $private; Public = $public }
            Remove-Variable private
            return @{ Code = 0; Message = 'client key generated.'; Data = @{ PublicKey = $public } }
        }
        'enroll' {
            $prepared = $State["prepared:$tunnel"]
            if (-not $prepared) { return @{ Code = 4; Message = 'no key was prepared in this run; run apply again.' } }
            $address = [string]$Request.Address
            if (-not (Test-Address $address)) { return @{ Code = 4; Message = 'the client address must be IPv4 CIDR notation; nothing was saved.' } }
            Save-Enrollment $prepared.Private $prepared.Public $address
            $State.Remove("prepared:$tunnel")
            return @{ Code = 0; Message = "$tunnel is saved but not activated." }
        }
    }
}

if (-not $client) { return @{ Code = 4; Message = "$tunnel is not enrolled." } }
if (-not (Test-Path -LiteralPath $encrypted)) {
    return @{ Code = 5; Message = "the stored $tunnel configuration is gone, but key $($client.public_key) is recorded. Restore it, or delete $clientPath to enroll a new key." }
}
$current = (Test-Path -LiteralPath $settingsPath) -and [IO.File]::ReadAllText($settingsPath).Trim() -eq $desired

if ($action -eq 'activate') {
    if (-not $current) { return @{ Code = 4; Message = "the $tunnel settings changed; run apply again to update them." } }
    Start-Tunnel
    return @{ Code = 0; Message = "$tunnel is up and starts at boot." }
}

if (-not (Test-Address ([string]$client.address))) {
    return @{ Code = 5; Message = "the recorded $tunnel address is invalid; review $clientPath manually." }
}
# update. Only the running tunnel can give the key back; its file is for SYSTEM.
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
