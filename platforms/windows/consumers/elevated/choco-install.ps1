param([Parameter(Mandatory = $true)]$Request)
# Install one missing package. Selecting it in the profile accepts its license.
if ($Request.Package -notmatch '^[A-Za-z0-9][A-Za-z0-9._-]*$') { return @{ Code = 2; Message = 'invalid package ID.' } }
& choco install $Request.Package --yes --no-progress | Out-Host
switch ($LASTEXITCODE) {
    0 { return @{ Code = 0; Message = 'installed' } }
    { $_ -in 1641, 3010 } { return @{ Code = 0; Message = 'installed; restart Windows to finish' } }
    default { return @{ Code = 1; Message = "choco install failed (exit $LASTEXITCODE)." } }
}
