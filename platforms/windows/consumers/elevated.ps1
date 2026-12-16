#requires -Version 5.1
# Runs exactly one named operation from elevated\ as administrator. Started by
# Invoke-Elevated (lib.ps1), which also reads result.json.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('authorized-keys', 'choco-install', 'choco-uninstall', 'disable-settings-sync', 'pinned-apps', 'power-settings', 'private-connection', 'remote-login', 'remote-shutdown', 'ssh-agent-service', 'strip-onedrive', 'wireguard-tunnel', 'wsl')]
    [string]$Operation,
    [Parameter(Mandatory = $true)][string]$WorkDirectory
)
. (Join-Path $PSScriptRoot 'lib.ps1')
try {
    if (-not (Test-Elevated)) { throw 'this step needs administrator rights.' }
    $request = Read-JsonFile (Join-Path $WorkDirectory 'request.json')
    if (-not $request) { throw 'the request could not be read.' }
    # Anything else the operation prints is progress for the operator.
    $result = @(& (Join-Path $PSScriptRoot "elevated\$Operation.ps1") -Request $request)[-1]
    if ($result -isnot [hashtable]) { throw 'the operation returned no result.' }
}
catch { $result = @{ Code = 1; Message = $_.Exception.Message } }
Write-TextFile (Join-Path $WorkDirectory 'result.json') ($result | ConvertTo-Json)
exit $result.Code
