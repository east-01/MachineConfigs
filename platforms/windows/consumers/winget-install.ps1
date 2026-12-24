#requires -Version 5.1
# A winget package marked elevated_install: installed by the elevated helper,
# so its installer shows no UAC prompt of its own. The plan names the package.
. (Join-Path $PSScriptRoot 'lib.ps1')
Stop-WithResult (Invoke-Elevated 'winget-install' @{} 'Installing a package that needs administrator rights.')
