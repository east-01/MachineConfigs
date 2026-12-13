[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][ValidateSet('apply', 'verify', 'replace')][string]$Mode,
    [Parameter(Mandatory = $true)][string]$Kind,
    [string]$ConfigId,
    [string]$Source,
    [int]$Order = 0,
    [AllowEmptyString()][string]$SnippetsBase64
)
$ErrorActionPreference = 'Stop'
if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT) { exit 3 }
switch ($Kind) {
    'powershell-profile-snippet' {
        & (Join-Path $PSScriptRoot 'profile-snippets.ps1') -Mode $Mode -Kind $Kind -ConfigId $ConfigId -Source $Source -Order $Order
        exit $LASTEXITCODE
    }
    'powershell-profile-loader' {
        try {
            $json = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($SnippetsBase64))
            if (-not $json.TrimStart().StartsWith('[')) { throw 'Expected JSON array' }
            $parsed = ConvertFrom-Json -InputObject $json
            $Snippets = @(foreach ($entry in $parsed) { $entry })
        } catch {
            [Console]::Error.WriteLine('Invalid snippet selection payload.')
            exit 2
        }
        & (Join-Path $PSScriptRoot 'profile-snippets.ps1') -Mode $Mode -Kind $Kind -Snippets $Snippets
        exit $LASTEXITCODE
    }
    default { [Console]::Error.WriteLine("Unsupported Windows configuration kind: $Kind"); exit 3 }
}
