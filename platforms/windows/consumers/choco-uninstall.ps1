#requires -Version 5.1
param([Parameter(Mandatory = $true)][ValidatePattern('^[A-Za-z0-9][A-Za-z0-9._-]*$')][string]$Package)
. (Join-Path $PSScriptRoot 'lib.ps1')
Stop-WithResult (Invoke-Elevated 'choco-uninstall' @{ Package = $Package } "Removing $Package with Chocolatey.")
