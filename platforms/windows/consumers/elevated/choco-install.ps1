param([Parameter(Mandatory = $true)]$Request)
# Install one missing package. Selecting it in the profile accepts its license.
# `all` means every package to choco.
if ($Request.Package -notmatch '\A[A-Za-z0-9][A-Za-z0-9._-]*\z' -or $Request.Package -eq 'all') { return @{ Code = 2; Message = 'invalid package ID.' } }
# Run as administrator, so every part must be out of users' reach.
$chocolatey = Join-Path $env:ProgramData 'chocolatey'
$choco = Join-Path $chocolatey 'bin\choco.exe'
if (-not [IO.File]::Exists($choco)) { return @{ Code = 4; Message = 'Chocolatey is not installed.' } }
Assert-AdminOnly $chocolatey, (Join-Path $chocolatey 'bin'), $choco, (Join-Path $chocolatey 'choco.exe'), (Join-Path $chocolatey 'lib'), (Join-Path $chocolatey 'config'), (Join-Path $chocolatey 'config\chocolatey.config')
$code = Invoke-TimedProgram $choco "install $($Request.Package) --yes --no-progress --execution-timeout=$([int]$Request.Seconds)" $Request.Seconds
if ($null -eq $code) { return @{ Code = 1; Message = "choco install was stopped at its $([int]($Request.Seconds / 60))-minute limit." } }
switch ($code) {
    0 { return @{ Code = 0; Message = 'installed' } }
    { $_ -in 1641, 3010 } { return @{ Code = 0; Message = 'installed; restart Windows to finish' } }
    default { return @{ Code = 1; Message = "choco install failed (exit $code)." } }
}
