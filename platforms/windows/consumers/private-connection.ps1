# Mark only profile-configured trusted networks as Private.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][ValidateSet('apply', 'verify')][string]$Mode,
    [Parameter(Mandatory = $true)][string]$ConfigId,
    [Parameter(Mandatory = $true)][string]$NetworksBase64
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'lib.ps1')
. (Join-Path $PSScriptRoot 'private-connection-lib.ps1')
trap { Stop-Consumer 1 "Could not process ${ConfigId}: $($_.Exception.Message)" }

try {
    $json = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($NetworksBase64))
    # foreach unrolls the array: in Windows PowerShell 5.1, ConvertFrom-Json emits it as
    # one object, and @() around it nests it, which serializes as {"value": [...]}.
    $networks = @(foreach ($network in (ConvertFrom-Json -InputObject $json)) { $network })
    if (-not $networks -or $networks.Count -eq 0) { throw 'no trusted networks were configured' }
}
catch { Stop-Consumer 2 'Invalid trusted-network configuration.' }

$matches = @(Get-PrivateConnectionMatches $networks)
$unmatched = @(Get-PrivateConnectionUnmatched $matches)
$public = @($matches | Where-Object { $_.Count -eq 1 -and $_.Profile.NetworkCategory -ne 'Private' })
if ($Mode -eq 'verify') {
    if ($unmatched) { Stop-Consumer 4 "Unresolved: no exact trusted-network match for: $($unmatched -join '; '); no network category changed." }
    if ($public) {
        $labels = @($public | ForEach-Object { "$($_.Expected.profile_name) on $($_.Expected.interface_alias)" })
        Stop-Consumer 4 "Missing: trusted networks are not Private: $($labels -join '; ')."
    }
    Stop-Consumer 0 "Verified all $($matches.Count) configured trusted networks are Private."
}

# Windows can take a few seconds to identify a network whose tunnel just came up.
for ($attempt = 0; $unmatched -and $attempt -lt 10; $attempt++) {
    Start-Sleep -Seconds 2
    $matches = @(Get-PrivateConnectionMatches $networks)
    $unmatched = @(Get-PrivateConnectionUnmatched $matches)
    $public = @($matches | Where-Object { $_.Count -eq 1 -and $_.Profile.NetworkCategory -ne 'Private' })
}
if ($public) {
    $result = Invoke-Elevated 'private-connection' @{} `
        'Setting only the matched, profile-configured trusted networks to Private.'
    if ($result.Code -ne 0) { Stop-WithResult $result }
}

$matches = @(Get-PrivateConnectionMatches $networks)
$unmatched = @(Get-PrivateConnectionUnmatched $matches)
if ($unmatched) {
    Stop-Consumer 4 "Unresolved: no exact trusted-network match for: $($unmatched -join '; '); unmatched networks were left unchanged."
}
$public = @($matches | Where-Object { $_.Profile.NetworkCategory -ne 'Private' })
if ($public) { Stop-Consumer 4 'Unresolved: one or more matched networks could not be set to Private.' }
Stop-Consumer 0 "Set all $($matches.Count) configured trusted networks to Private."
