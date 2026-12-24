#requires -Version 5.1
# Hand the tunnel's private key to the runner, which captures stdout in memory.
# Run only with captured output; nothing else may be written to stdout.
. (Join-Path $PSScriptRoot 'lib.ps1')
trap { Stop-Consumer 1 'Could not read the WireGuard key for export.' }
$result = Invoke-Elevated 'wireguard-export' @{} 'Reading the WireGuard key for export.'
if ($result.Code -ne 0) { Stop-WithResult $result }
[Console]::Out.Write([string]$result.Data.PrivateKey)
exit 0
