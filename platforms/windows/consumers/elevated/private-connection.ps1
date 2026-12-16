param([Parameter(Mandatory = $true)][hashtable]$Request)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '..\private-connection-lib.ps1')
$networks = @($Request.Networks)
$matches = @(Get-PrivateConnectionMatches $networks)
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
