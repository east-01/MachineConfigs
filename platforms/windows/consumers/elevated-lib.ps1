# The allowlist of elevated operations, and what each may take from a request.
#
# A request names a plan node and an operation. Every fixed argument comes from
# the plan; paths never come from a request. The few run-time values are format
# checked here or by the operation, and are accepted only while the operator is
# present (stages 1 and 2). Used by elevated-helper.ps1 and, in an already
# elevated session, by Invoke-Elevated. See docs/specs/unattended-apply.md.

$ElevatedOperations = @{
    'authorized-keys'       = @{ Kind = 'ssh-authorized-keys'; Values = @('Keys'); Attended = $true }
    'choco-install'         = @{ Kind = 'package' }
    'choco-uninstall'       = @{ Kind = 'clear-apps'; Values = @('Package'); Attended = $true }
    'disable-settings-sync' = @{ Kind = 'disable-settings-sync' }
    'endpoint-switch'       = @{ Kind = 'wireguard-endpoint-switch' }
    'pinned-apps'           = @{ Kind = 'pinned-apps' }
    'power-settings'        = @{ Kind = 'power-settings' }
    'private-connection'    = @{ Kind = 'private-connection' }
    'remote-login'          = @{ Kind = 'remote-login' }
    'remote-shutdown'       = @{ Kind = 'remote-shutdown'; Values = @('Key'); Attended = $true }
    'ssh-agent-service'     = @{ Kind = 'ssh-agent' }
    'strip-onedrive'        = @{ Kind = 'clear-apps' }
    'winget-install'        = @{ Kind = 'package' }
    'wireguard-export'      = @{ Kind = 'wireguard-client-tunnel'; Mode = 'export' }
    'wireguard-tunnel'      = @{ Kind = 'wireguard-client-tunnel'; Values = @('Action', 'Address', 'ServerKey'); Attended = $true }
    'wsl'                   = @{ Kind = 'wsl' }
}

$DefaultInstallMinutes = 45

function Get-InstallSeconds($Node) {
    $minutes = if ($Node.install_timeout_minutes) { [int]$Node.install_timeout_minutes } else { $DefaultInstallMinutes }
    60 * [Math]::Max(1, [Math]::Min(1440, $minutes))
}

function Get-RequestField($Object, [string]$Name) {
    if ($null -eq $Object) { return $null }
    if ($Object -is [Collections.IDictionary]) { return $Object[$Name] }
    $property = $Object.PSObject.Properties[$Name]
    if ($property) { $property.Value }
}

# The request an operation receives, built from the plan. Throws on anything else.
#   Mode:         apply or export
#   AttendedOpen: false once stage 2 is over
#   Restore:      { param($BundlePath, $Tunnel) } -> the exported record and key
function Resolve-ElevatedRequest {
    param($Plan, [string]$NodeId, [string]$Operation, $Values, [string]$Mode, [bool]$AttendedOpen, [string]$UserSid, $Restore)

    if (-not $ElevatedOperations.ContainsKey($Operation)) { throw "'$Operation' is not an allowed operation." }
    $rule = $ElevatedOperations[$Operation]
    $ruleMode = if ($rule.Mode) { $rule.Mode } else { 'apply' }
    if ($ruleMode -cne $Mode) { throw "$Operation is not part of $Mode." }

    $found = @(foreach ($candidate in $Plan.nodes) { if ($candidate.id -ceq $NodeId) { $candidate } })
    if ($found.Count -ne 1) { throw "'$NodeId' is not in this bundle's plan." }
    $node = $found[0]
    if ($Mode -eq 'apply' -and $node.PSObject.Properties['supported'] -and $node.supported -eq $false) {
        throw "$NodeId cannot be applied by this bundle."
    }
    if ($node.kind -cne $rule.Kind) { throw "$Operation does not belong to $NodeId." }
    if ($rule.Attended -and -not $AttendedOpen) { throw "$Operation takes run-time values, which are accepted only before stage 3." }

    $names = @()
    # psbase: with a key named Keys, $Values.Keys would be that key's value.
    if ($Values -is [Collections.IDictionary]) { $names = @($Values.psbase.Keys) }
    elseif ($null -ne $Values) { $names = @(foreach ($property in $Values.PSObject.Properties) { $property.Name }) }
    $given = @{}
    foreach ($name in $names) {
        # The index: $rule.Values would be the hashtable's own values.
        if ($name -cnotin @($rule['Values'])) { throw "$Operation takes no '$name' from a request." }
        $value = Get-RequestField $Values $name
        if ($value -isnot [string] -or $value.Length -gt 262144) { throw "$Operation received an invalid '$name'." }
        # Only Keys has lines; elsewhere a line break would slip past the checks.
        if ($name -cne 'Keys' -and $value -match '[\x00-\x1f\x7f]') { throw "$Operation received control characters in '$name'." }
        $given[$name] = $value
    }

    $arguments = @(foreach ($argument in $node.args) { $argument })
    $request = [ordered]@{}
    switch ($Operation) {
        'authorized-keys' { $request.Keys = $given.Keys }
        'choco-install' {
            if ($node.provider -cne 'chocolatey') { throw "$NodeId is not a Chocolatey package." }
            $request.Package = $node.package
            $request.Seconds = Get-InstallSeconds $node
        }
        'winget-install' {
            if ($node.provider -cne 'winget' -or $node.elevated_install -ne $true) { throw "$NodeId is not marked elevated_install." }
            $request.Package = $node.package
            $request.Seconds = Get-InstallSeconds $node
            $request.Sid = $UserSid
        }
        'choco-uninstall' {
            $package = [string]$given.Package
            if ($package -notmatch '\A[A-Za-z0-9][A-Za-z0-9._-]*\z' -or $package -eq 'all') { throw 'invalid package ID.' }
            $settings = ConvertFrom-Json $arguments[0]
            foreach ($kept in $settings.keep) {
                if ($kept -eq "chocolatey:$package") { throw "the profile keeps $package." }
            }
            foreach ($pattern in $settings.protected.chocolatey) {
                if ($package -like $pattern) { throw "$package is protected." }
            }
            $listed = @(foreach ($entry in $settings.remove) {
                    if ($entry.provider -eq 'chocolatey' -and $entry.package -eq $package) { $entry } })
            if (-not $listed -and $settings.remove_dropped_packages -ne $true) { throw "the profile does not remove $package." }
            $request.Package = $package
            $request.Seconds = 60 * $DefaultInstallMinutes
        }
        'endpoint-switch' {
            if ($arguments.Count -ne 8) { throw "$NodeId has invalid arguments." }
            # The interactive desktop belongs to the runner, even with alternate UAC credentials.
            $request.Sid = $UserSid
            $fields = 'TunnelName', 'EndpointHostname', 'Port', 'LocalEndpoint', 'RemoteEndpoint', 'ProbeAddress', 'CooldownSeconds', 'VerificationSeconds'
            for ($index = 0; $index -lt $fields.Count; $index++) { $request[$fields[$index]] = $arguments[$index] }
        }
        'pinned-apps' {
            $request.Sid = $UserSid
            $request.Pins = $arguments
        }
        'power-settings' {
            $settings = [ordered]@{}
            foreach ($pair in $arguments) {
                $name, $value = $pair -split '=', 2
                $settings[$name] = [int]$value
            }
            $request.Settings = [pscustomobject]$settings
        }
        'private-connection' {
            $request.Networks = @(foreach ($network in (ConvertFrom-Json $arguments[0])) { $network })
        }
        'remote-shutdown' {
            $request.Account = $arguments[0]
            $request.AllowedFrom = $arguments[1]
            $request.Key = $given.Key
        }
        'wireguard-export' {
            if (-not $node.export.private_key) { throw "$NodeId does not export a key." }
            $request.Tunnel = $arguments[0]
        }
        'wireguard-tunnel' {
            if ($given.Action -cnotin @('restore', 'prepare', 'enroll', 'update', 'activate')) { throw 'invalid tunnel action.' }
            if ($given.ContainsKey('Address') -and $given.Action -cne 'enroll') { throw 'only enroll takes an address.' }
            $request.Action = $given.Action
            $request.Tunnel = $arguments[0]
            $request.EndpointHost = $arguments[1]
            $request.EndpointPort = $arguments[2]
            $request.AllowedIPs = $arguments[3]
            $request.Keepalive = $arguments[4]
            $request.ServerKey = $given.ServerKey
            $request.Address = $given.Address
            if ($given.Action -ceq 'restore') {
                if ($arguments.Count -lt 9 -or -not $Restore) { throw "$NodeId has nothing to restore." }
                # From the bundle as it was approved, never from the request.
                $request.Restore = & $Restore $arguments[8] $arguments[0] $node
            }
        }
    }
    [pscustomobject]$request
}

# Run one resolved operation in this (elevated) process and return
# @{ Code; Message; Data }. Operations take the session's State for what must
# live between two requests (a new WireGuard key, held only in memory).
function Invoke-ElevatedOperation([string]$Directory, [string]$Operation, $Request, [hashtable]$State) {
    try {
        $script = Join-Path $Directory "elevated\$Operation.ps1"
        $result = if ($Operation -eq 'wireguard-tunnel') { @(& $script -Request $Request -State $State)[-1] }
        else { @(& $script -Request $Request)[-1] }
        if ($result -isnot [hashtable]) { throw 'the operation returned no result.' }
        return @{ Code = [int]$result.Code; Message = [string]$result.Message; Data = $result.Data }
    }
    catch { return @{ Code = 1; Message = $_.Exception.Message } }
}
