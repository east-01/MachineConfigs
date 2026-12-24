param([Parameter(Mandatory = $true)]$Request)
# Remove one package that windows.clear-apps selected. Its dependencies stay
# (no --remove-dependencies): another package may still need them.
# `all` means every package to choco.
if ($Request.Package -notmatch '\A[A-Za-z0-9][A-Za-z0-9._-]*\z' -or $Request.Package -eq 'all') { return @{ Code = 2; Message = 'invalid package ID.' } }
# Run as administrator, so every part must be out of users' reach.
$chocolatey = Join-Path $env:ProgramData 'chocolatey'
$choco = Join-Path $chocolatey 'bin\choco.exe'
if (-not [IO.File]::Exists($choco)) { return @{ Code = 4; Message = 'Chocolatey is not installed.' } }
Assert-AdminOnly $chocolatey, (Join-Path $chocolatey 'bin'), $choco, (Join-Path $chocolatey 'choco.exe'), (Join-Path $chocolatey 'lib'), (Join-Path $chocolatey 'config'), (Join-Path $chocolatey 'config\chocolatey.config')
$code = Invoke-TimedProgram $choco "uninstall $($Request.Package) --yes --no-progress --execution-timeout=$([int]$Request.Seconds)" $Request.Seconds
if ($null -eq $code) { return @{ Code = 1; Message = "choco uninstall was stopped at its $([int]($Request.Seconds / 60))-minute limit." } }
switch ($code) {
    0 { return @{ Code = 0; Message = 'removed' } }
    { $_ -in 1605, 1614 } { return @{ Code = 0; Message = 'not installed' } }
    { $_ -in 1641, 3010 } { return @{ Code = 0; Message = 'removed; restart Windows to finish' } }
    default { return @{ Code = 1; Message = "choco uninstall failed (exit $code)." } }
}
