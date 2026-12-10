[CmdletBinding(SupportsShouldProcess = $true, ConfirmImpact = 'Medium')]
param(
    [ValidatePattern('^[A-Za-z0-9_.-]+$')]
    [string]$TunnelName = 'TalosVPN',
    [ValidatePattern('^[A-Za-z0-9.-]+$')]
    [string]$EndpointHostname = 'vpn.wg.emullen.net',
    [ValidateRange(1, 65535)]
    [int]$Port = 51821,
    [string]$PeerPublicKey,
    [string]$LocalEndpoint = '192.168.8.10',
    [string]$RemoteEndpoint = '149.28.74.138',
    [string]$ProbeAddress = '10.8.0.10',
    [int]$StabilizationSeconds = 3,
    [int]$VerificationSeconds = 12,
    [ValidateRange(0, 3600)]
    [int]$SwitchCooldownSeconds = 20,
    [switch]$Diagnostic
)

$ErrorActionPreference = 'Stop'
$script:WgPath = Join-Path $env:ProgramFiles 'WireGuard\wg.exe'
$script:StateDirectory = Join-Path $env:ProgramData 'WireGuardEndpointSwitch'
$script:LogPath = Join-Path $script:StateDirectory 'endpoint-switch.log'
$script:StatusPath = Join-Path $script:StateDirectory 'last-status.json'
$script:SwitchPath = Join-Path $script:StateDirectory 'last-verified-switch.json'

function Write-StateRecord {
    param([string]$Path, [System.Collections.IDictionary]$Record)
    $temporaryPath = $Path + '.' + [guid]::NewGuid().ToString('N') + '.tmp'
    try {
        $json = ConvertTo-Json -InputObject $Record -Compress
        [System.IO.File]::WriteAllText($temporaryPath, $json, (New-Object System.Text.UTF8Encoding($false)))
        if ([System.IO.File]::Exists($Path)) {
            [System.IO.File]::Replace($temporaryPath, $Path, [NullString]::Value)
        }
        else {
            [System.IO.File]::Move($temporaryPath, $Path)
        }
    }
    finally {
        if ([System.IO.File]::Exists($temporaryPath)) { [System.IO.File]::Delete($temporaryPath) }
    }
}

function Write-Result {
    param([string]$Message, [string]$Level = 'INFO')
    $line = '{0:yyyy-MM-dd HH:mm:ss} [{1}] {2}' -f (Get-Date), $Level, $Message
    Write-Output $line
    if (-not $Diagnostic) {
        try {
            $directory = Split-Path -Parent $script:LogPath
            if (-not (Test-Path -LiteralPath $directory)) {
                New-Item -ItemType Directory -Path $directory -Force | Out-Null
            }
            if ((Test-Path -LiteralPath $script:LogPath) -and (Get-Item -LiteralPath $script:LogPath).Length -gt 1MB) {
                $previousLog = $script:LogPath + '.1'
                Remove-Item -LiteralPath $previousLog -Force -ErrorAction SilentlyContinue
                Move-Item -LiteralPath $script:LogPath -Destination $previousLog -Force
            }
            Add-Content -LiteralPath $script:LogPath -Value $line -Encoding UTF8
        }
        catch { Write-Warning "Could not write log: $($_.Exception.Message)" }

        try {
            if (-not (Test-Path -LiteralPath $script:StateDirectory)) {
                New-Item -ItemType Directory -Path $script:StateDirectory -Force | Out-Null
            }
            $status = [ordered]@{
                Timestamp = (Get-Date).ToUniversalTime().ToString('o')
                Level = $Level
                Message = ($Message -replace '(?<![A-Za-z0-9+/])[A-Za-z0-9+/]{43}=(?![A-Za-z0-9+/])', '[public key omitted]')
            }
            Write-StateRecord -Path $script:StatusPath -Record $status
        }
        catch { Write-Warning "Could not update login status: $($_.Exception.Message)" }
    }
}

function Save-VerifiedSwitch {
    param([string]$PreviousEndpoint, [string]$Endpoint)
    if ($PreviousEndpoint -eq $Endpoint) { return }

    try {
        $record = [ordered]@{
            Id = [guid]::NewGuid().ToString('N')
            Timestamp = (Get-Date).ToUniversalTime().ToString('o')
            Tunnel = $TunnelName
            Endpoint = $Endpoint
            PathLabel = if ($Endpoint -eq ('{0}:{1}' -f $LocalEndpoint, $Port)) { 'direct LAN' } else { 'relay' }
        }
        Write-StateRecord -Path $script:SwitchPath -Record $record
    }
    catch { Write-Warning "Could not save verified switch notification: $($_.Exception.Message)" }
}

function Invoke-Wg {
    param([string[]]$Arguments)
    $output = @(& $script:WgPath @Arguments 2>&1)
    if ($LASTEXITCODE -ne 0) { throw "wg.exe $($Arguments[0]) failed: $($output -join ' ')" }
    return $output
}

function Get-PeerState {
    param([string]$Interface, [string]$PeerPublicKey)
    $configuredPeers = @((Invoke-Wg -Arguments @('show', $Interface, 'peers')) | Where-Object { $_ })
    if (-not $PeerPublicKey) {
        if ($configuredPeers.Count -ne 1) {
            throw "Tunnel '$Interface' has $($configuredPeers.Count) peers; specify -PeerPublicKey to identify the target peer."
        }
        $PeerPublicKey = [string]$configuredPeers[0]
    }
    if ($PeerPublicKey -notin $configuredPeers) { throw "The selected peer is not configured on interface '$Interface'." }
    $endpointLine = @(Invoke-Wg -Arguments @('show', $Interface, 'endpoints')) | Where-Object { $_ -like "$PeerPublicKey`t*" }
    $handshakeLine = @(Invoke-Wg -Arguments @('show', $Interface, 'latest-handshakes')) | Where-Object { $_ -like "$PeerPublicKey`t*" }
    $transferLine = @(Invoke-Wg -Arguments @('show', $Interface, 'transfer')) | Where-Object { $_ -like "$PeerPublicKey`t*" }
    $transferValues = if ($transferLine) { @(($transferLine -split "`t", 2)[1].Trim() -split '\s+') } else { @('0', '0') }
    [pscustomobject]@{
        Peer = $PeerPublicKey
        Endpoint = if ($endpointLine) { ($endpointLine -split "`t", 2)[1] } else { '' }
        Handshake = if ($handshakeLine) { [long](($handshakeLine -split "`t", 2)[1]) } else { 0L }
        ReceivedBytes = [long]$transferValues[0]
        SentBytes = [long]$transferValues[1]
        Transfer = if ($transferLine) { ($transferLine -split "`t", 2)[1].Trim() } else { '0 0' }
    }
}

function Resolve-EndpointAddress {
    # Query DNS servers assigned to the active physical uplink directly. This bypasses
    # resolver cache and avoids depending on DNS reachable only through the tunnel.
    $physicalIndexes = @(Get-NetAdapter -Physical -ErrorAction Stop |
        Where-Object { $_.Status -eq 'Up' } | ForEach-Object { [int]$_.ifIndex })
    $uplinks = foreach ($configuration in @(Get-NetIPConfiguration -ErrorAction Stop |
        Where-Object { $_.InterfaceIndex -in $physicalIndexes -and $_.IPv4Address -and $_.IPv4DefaultGateway })) {
        $route = Get-NetRoute -DestinationPrefix '0.0.0.0/0' -InterfaceIndex $configuration.InterfaceIndex -ErrorAction SilentlyContinue |
            Sort-Object RouteMetric | Select-Object -First 1
        if ($route) {
            $interface = Get-NetIPInterface -InterfaceIndex $configuration.InterfaceIndex -AddressFamily IPv4 -ErrorAction SilentlyContinue
            $metric = [int]$route.RouteMetric + [int]$interface.InterfaceMetric
            foreach ($server in @($configuration.DNSServer.ServerAddresses | Where-Object { $_ })) {
                [pscustomobject]@{ Metric = $metric; Server = [string]$server }
            }
        }
    }
    $servers = @($uplinks | Sort-Object Metric | Select-Object -ExpandProperty Server -Unique)
    if (-not $servers) { throw 'No DNS server is configured on an active physical IPv4 uplink; refusing to use a potentially tunnel-dependent resolver.' }

    for ($attempt = 1; $attempt -le 3; $attempt++) {
        foreach ($server in $servers) {
            try {
                $addresses = @(Resolve-DnsName -Name $EndpointHostname -Type A -Server $server -DnsOnly -NoHostsFile -ErrorAction Stop |
                    Where-Object { $_.IPAddress } | ForEach-Object { $_.IPAddress } | Sort-Object -Unique)
                if ($addresses) {
                    return [pscustomobject]@{ Addresses = $addresses; Servers = @($servers) }
                }
            }
            catch { continue }
        }
        if ($attempt -lt 3) { Start-Sleep -Seconds 2 }
    }
    throw "No physical-uplink DNS server returned an IPv4 answer for '$EndpointHostname'."
}

function Test-NewHandshake {
    param(
        [string]$Interface,
        [string]$PeerPublicKey,
        [long]$PreviousHandshake,
        [long]$PreviousReceivedBytes,
        [long]$PreviousSentBytes
    )
    $until = (Get-Date).AddSeconds($VerificationSeconds)
    while ((Get-Date) -lt $until) {
        $probeSucceeded = $false
        try { $probeSucceeded = [bool](Test-Connection -ComputerName $ProbeAddress -Count 1 -Quiet -ErrorAction SilentlyContinue) } catch { }
        Start-Sleep -Seconds 2
        $state = Get-PeerState -Interface $Interface -PeerPublicKey $PeerPublicKey
        if ($state.Handshake -gt $PreviousHandshake) {
            Write-Result "Verification observed a new WireGuard handshake (epoch $($state.Handshake))."
            return $true
        }
        if ($probeSucceeded -and $state.ReceivedBytes -gt $PreviousReceivedBytes -and $state.SentBytes -gt $PreviousSentBytes) {
            Write-Result "Verification observed a successful VPN peer probe and increases in both transfer counters (received=$($state.ReceivedBytes), sent=$($state.SentBytes))."
            return $true
        }
    }
    return $false
}

try {
    if (-not (Test-Path -LiteralPath $script:WgPath -PathType Leaf)) { throw "wg.exe was not found at $script:WgPath" }
    if ($StabilizationSeconds -gt 0) { Start-Sleep -Seconds $StabilizationSeconds }

    $serviceName = 'WireGuardTunnel$' + $TunnelName
    $service = Get-Service -Name $serviceName -ErrorAction SilentlyContinue
    if (-not $service -or $service.Status -ne 'Running') {
        Write-Result "Tunnel service '$serviceName' is not running; no action taken." 'WARN'
        exit 2
    }

    $interfaces = @(Invoke-Wg -Arguments @('show', 'interfaces')) -split '\s+' | Where-Object { $_ }
    if ($TunnelName -notin $interfaces) { throw "Tunnel interface '$TunnelName' is not active (interfaces: $($interfaces -join ', '))." }

    $peerState = Get-PeerState -Interface $TunnelName -PeerPublicKey $PeerPublicKey
    $dnsResult = Resolve-EndpointAddress
    $resolved = @($dnsResult.Addresses)
    if (-not $resolved) { throw "DNS returned no IPv4 addresses for '$EndpointHostname'; no endpoint change made." }

    # Split-horizon DNS is the network classifier: only the configured LAN answer selects direct mode.
    $lanAnswer = $LocalEndpoint -in $resolved
    $selected = if ($lanAnswer) { $LocalEndpoint } else { $RemoteEndpoint }
    $desiredEndpoint = '{0}:{1}' -f $selected, $Port
    $talosLanPing = Test-Connection -ComputerName $LocalEndpoint -Count 1 -Quiet -ErrorAction SilentlyContinue
    $vpnPing = Test-Connection -ComputerName $ProbeAddress -Count 1 -Quiet -ErrorAction SilentlyContinue
    if ($lanAnswer -and -not $talosLanPing) {
        Write-Result "DNS indicates home LAN, but the LAN reachability hint failed; selecting the Iris relay. ICMP is only a fallback hint, not WireGuard verification." 'WARN'
        $selected = $RemoteEndpoint
        $desiredEndpoint = '{0}:{1}' -f $selected, $Port
    }
    $currentEpoch = [long]([DateTime]::UtcNow - [datetime]'1970-01-01').TotalSeconds
    $handshakeAge = if ($peerState.Handshake -gt 0) { [int][Math]::Floor($currentEpoch - $peerState.Handshake) } else { $null }
    Write-Result "Interface=$TunnelName; Peer=$($peerState.Peer); CurrentEndpoint=$($peerState.Endpoint); DNS=$($resolved -join ',') via $($dnsResult.Servers -join ','); SelectedEndpoint=$desiredEndpoint; TalosLanPing=$talosLanPing; VpnPeerPing=$vpnPing; HandshakeAgeSeconds=$handshakeAge; Transfer=$($peerState.Transfer)"
    if ($peerState.Endpoint -eq $desiredEndpoint) {
        Write-Result "Endpoint already matches selected endpoint $desiredEndpoint; no update required."
        exit 0
    }
    if ($Diagnostic) {
        Write-Result "Diagnostic only: would set $($peerState.Peer) endpoint to $desiredEndpoint."
        exit 0
    }

    $statePath = Join-Path $env:ProgramData 'WireGuardEndpointSwitch\last-switch.txt'
    if ($SwitchCooldownSeconds -gt 0 -and (Test-Path -LiteralPath $statePath)) {
        $lastSwitch = [DateTime]::MinValue
        if ([DateTime]::TryParse((Get-Content -LiteralPath $statePath -Raw), [ref]$lastSwitch)) {
            $elapsed = ((Get-Date).ToUniversalTime() - $lastSwitch.ToUniversalTime()).TotalSeconds
            if ($elapsed -ge 0 -and $elapsed -lt $SwitchCooldownSeconds) {
                Write-Result "Endpoint differs, but the $SwitchCooldownSeconds-second switch cooldown is active; retry on the next network event." 'WARN'
                exit 0
            }
        }
    }

    $candidateList = @($desiredEndpoint)
    if ($lanAnswer -and $selected -eq $LocalEndpoint) { $candidateList += ('{0}:{1}' -f $RemoteEndpoint, $Port) }
    $previousHandshake = $peerState.Handshake
    $previousReceivedBytes = $peerState.ReceivedBytes
    $previousSentBytes = $peerState.SentBytes
    foreach ($candidate in $candidateList) {
        if (-not $PSCmdlet.ShouldProcess("$TunnelName peer $($peerState.Peer)", "Set endpoint to $candidate")) { continue }
        Invoke-Wg -Arguments @('set', $TunnelName, 'peer', $peerState.Peer, 'endpoint', $candidate) | Out-Null
        try {
            $stateDirectory = Split-Path -Parent $statePath
            if (-not (Test-Path -LiteralPath $stateDirectory)) { New-Item -ItemType Directory -Path $stateDirectory -Force | Out-Null }
            [System.IO.File]::WriteAllText($statePath, (Get-Date).ToUniversalTime().ToString('o'))
        }
        catch { Write-Result "Could not persist switch cooldown marker: $($_.Exception.Message)" 'WARN' }
        Write-Result "Set runtime endpoint to $candidate; verifying WireGuard connectivity."
        if (Test-NewHandshake -Interface $TunnelName -PeerPublicKey $peerState.Peer -PreviousHandshake $previousHandshake -PreviousReceivedBytes $previousReceivedBytes -PreviousSentBytes $previousSentBytes) {
            Write-Result "Verified WireGuard connectivity via $candidate."
            Save-VerifiedSwitch -PreviousEndpoint $peerState.Endpoint -Endpoint $candidate
            exit 0
        }
        Write-Result "No fresh handshake or verified probe/transfer-counter change observed via $candidate." 'WARN'
        $latestPeerState = Get-PeerState -Interface $TunnelName -PeerPublicKey $peerState.Peer
        $previousHandshake = $latestPeerState.Handshake
        $previousReceivedBytes = $latestPeerState.ReceivedBytes
        $previousSentBytes = $latestPeerState.SentBytes
    }
    Write-Result "All endpoint candidates ($($candidateList -join ', ')) failed connectivity verification; the last selected runtime endpoint remains active for later retry." 'ERROR'
    exit 1
}
catch {
    Write-Result $_.Exception.Message 'ERROR'
    exit 1
}
