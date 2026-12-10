[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('apply', 'verify')]
    [string]$Mode,

    [Parameter(Mandatory = $true)]
    [string]$Kind,

    # Base64-encoded UTF-8 JSON array of { Id, Source, Order } objects, as
    # emitted by the shared runner's Windows adapter.
    [Parameter(Mandatory = $true)]
    [AllowEmptyString()]
    [string]$SnippetsBase64
)

# Exit-code contract: 0 converged, 2 usage, 3 unsupported, 4 missing, 5 drift.
$ErrorActionPreference = 'Stop'
if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT) {
    [Console]::Error.WriteLine('No Windows configuration consumer can run on this operating system.')
    exit 3
}

try {
    $json = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($SnippetsBase64))
    $parsed = ConvertFrom-Json -InputObject $json
    # Enumerate explicitly: Windows PowerShell 5.1 emits a JSON array as one object.
    $Snippets = @(foreach ($entry in $parsed) { $entry })
} catch {
    [Console]::Error.WriteLine('Invalid snippet selection payload.')
    exit 2
}

switch ($Kind) {
    'powershell-profile-snippet' {
        & (Join-Path $PSScriptRoot 'profile-snippets.ps1') -Mode $Mode -Snippets $Snippets
        exit $LASTEXITCODE
    }
    default {
        [Console]::Error.WriteLine("Unsupported Windows configuration kind: $Kind")
        exit 3
    }
}
