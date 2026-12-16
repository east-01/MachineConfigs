param([Parameter(Mandatory = $true)]$Request)
# Remove one package that windows.clear-apps selected. Its dependencies stay
# (no --remove-dependencies): another package may still need them.
if ($Request.Package -notmatch '^[A-Za-z0-9][A-Za-z0-9._-]*$') { return @{ Code = 2; Message = 'invalid package ID.' } }
& choco uninstall $Request.Package --yes --no-progress | Out-Host
switch ($LASTEXITCODE) {
    0 { return @{ Code = 0; Message = 'removed' } }
    { $_ -in 1605, 1614 } { return @{ Code = 0; Message = 'not installed' } }
    { $_ -in 1641, 3010 } { return @{ Code = 0; Message = 'removed; restart Windows to finish' } }
    default { return @{ Code = 1; Message = "choco uninstall failed (exit $LASTEXITCODE)." } }
}
