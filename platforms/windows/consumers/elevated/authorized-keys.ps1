param([Parameter(Mandatory = $true)]$Request)
. (Join-Path (Split-Path -Parent $PSScriptRoot) 'ssh-keys-lib.ps1')
$problem = Test-AuthorizedKeysText $Request.Keys
if ($problem) { return @{ Code = 4; Message = $problem } }
# Paths are derived here, never taken from the request.
$destination = Join-Path $env:ProgramData 'ssh\administrators_authorized_keys'
$marker = Join-Path $ManagedRoot 'ssh\authorized-keys.json'
Protect-ManagedDirectory (Split-Path -Parent $marker)
Assert-AdminOnly (Split-Path -Parent $destination), $destination, $marker
$existing = if (Test-Path -LiteralPath $destination) { [IO.File]::ReadAllText($destination) } else { '' }
Write-TextFile $destination (Merge-AuthorizedKeys $existing $Request.Keys)
Protect-ServerKeyFile $destination
$info = New-Object IO.FileInfo $destination
Write-TextFile $marker (@{
        source_sha256 = (Get-TextHash $Request.Keys); length = $info.Length
        # A string: JSON readers lose precision on a number this large.
        written_ticks = $info.LastWriteTimeUtc.Ticks.ToString()
    } | ConvertTo-Json)
return @{ Code = 0; Message = "Installed the public keys at $destination; they apply to every administrator on this PC." }
