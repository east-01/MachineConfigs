# The request arrives as an object read from JSON (Read-JsonFile), never a hashtable.
param([Parameter(Mandatory = $true)]$Request)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '..\private-connection-lib.ps1')
$networks = @(foreach ($network in $Request.Networks) { $network })
$matches = @(Get-PrivateConnectionMatches $networks)
if (-not @($matches | Where-Object { $_.Count -eq 1 })) {
    return @{ Code = 4; Message = 'No configured trusted network matched in the elevated step; no changes made.' }
}
foreach ($entry in $matches) {
    if ($entry.Count -gt 1) {
        return @{ Code = 5; Message = "Multiple active network profiles match '$($entry.Expected.profile_name)' on '$($entry.Expected.interface_alias)'; no changes made." }
    }
}
foreach ($entry in $matches) {
    if ($entry.Count -eq 1 -and $entry.Profile.NetworkCategory -ne 'Private') {
        Set-NetConnectionProfile -InterfaceIndex $entry.Profile.InterfaceIndex -NetworkCategory Private -ErrorAction Stop
    }
}
@{ Code = 0; Message = 'Set the matched trusted network profiles to Private.' }
