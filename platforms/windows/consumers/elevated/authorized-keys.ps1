param([Parameter(Mandatory = $true)]$Request)
. (Join-Path (Split-Path -Parent $PSScriptRoot) 'ssh-keys-lib.ps1')
$problem = Test-AuthorizedKeysText $Request.Keys
if ($problem) { return @{ Code = 4; Message = $problem } }
if (Test-ReparsePoint $Request.Destination) { return @{ Code = 5; Message = "$($Request.Destination) is a link; review it manually." } }
$existing = if (Test-Path -LiteralPath $Request.Destination) { [IO.File]::ReadAllText($Request.Destination) } else { '' }
Write-TextFile $Request.Destination (Merge-AuthorizedKeys $existing $Request.Keys)
Protect-ServerKeyFile $Request.Destination
Protect-ManagedDirectory (Split-Path -Parent $Request.Marker)
$info = New-Object IO.FileInfo $Request.Destination
Write-TextFile $Request.Marker (@{
        source_sha256 = $Request.SourceHash; length = $info.Length
        # A string: JSON readers lose precision on a number this large.
        written_ticks = $info.LastWriteTimeUtc.Ticks.ToString()
    } | ConvertTo-Json)
return @{ Code = 0; Message = "Installed the public keys at $($Request.Destination); they apply to every administrator on this PC." }
