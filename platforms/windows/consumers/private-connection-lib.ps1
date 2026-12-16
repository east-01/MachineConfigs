# Match only explicitly trusted Windows network profiles. Names and adapter
# aliases alone are insufficient; the interface must also have an address in
# the configured IPv4 prefix.
function Test-IPv4InSubnet([string]$Address, [string]$Subnet) {
    try {
        $parts = $Subnet.Split('/')
        if ($parts.Count -ne 2) { return $false }
        $addressBytes = [Net.IPAddress]::Parse($Address).GetAddressBytes()
        $networkBytes = [Net.IPAddress]::Parse($parts[0]).GetAddressBytes()
        if ($addressBytes.Length -ne 4 -or $networkBytes.Length -ne 4) { return $false }
        $remaining = [int]$parts[1]
        if ($remaining -lt 0 -or $remaining -gt 32) { return $false }
        for ($index = 0; $index -lt 4; $index++) {
            $bits = [Math]::Min(8, [Math]::Max(0, $remaining))
            $mask = if ($bits -eq 8) { 255 } elseif ($bits -eq 0) { 0 } else { (255 -shl (8 - $bits)) -band 255 }
            if (($addressBytes[$index] -band $mask) -ne ($networkBytes[$index] -band $mask)) { return $false }
            $remaining -= 8
        }
        return $true
    }
    catch { return $false }
}

function Get-PrivateConnectionMatches([object[]]$Networks) {
    $profiles = @(Get-NetConnectionProfile -ErrorAction Stop)
    $results = New-Object 'Collections.Generic.List[object]'
    foreach ($expected in $Networks) {
        $candidates = @($profiles | Where-Object {
            $_.Name -ceq $expected.profile_name -and $_.InterfaceAlias -ceq $expected.interface_alias
        })
        $matching = @()
        foreach ($profile in $candidates) {
            $addresses = @(Get-NetIPAddress -InterfaceIndex $profile.InterfaceIndex -AddressFamily IPv4 -ErrorAction SilentlyContinue)
            if (@($addresses | Where-Object {
                $_.IPAddress -and (Test-IPv4InSubnet $_.IPAddress $expected.ipv4_subnet)
            }).Count -gt 0) {
                $matching += $profile
            }
        }
        $results.Add([pscustomobject]@{
            Expected = $expected
            Count = $matching.Count
            Profile = if ($matching.Count -eq 1) { $matching[0] } else { $null }
        })
    }
    # @() on a List[object] throws "Argument types do not match" in Windows PowerShell 5.1.
    $results.ToArray()
}

function Get-PrivateConnectionUnmatched([object[]]$Matches) {
    @($Matches | Where-Object { $_.Count -ne 1 } | ForEach-Object {
        "$($_.Expected.profile_name) on $($_.Expected.interface_alias) ($($_.Expected.ipv4_subnet))"
    })
}
