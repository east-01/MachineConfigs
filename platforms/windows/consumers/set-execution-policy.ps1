#requires -Version 5.1
# Persist a safe policy for the current user; higher-precedence Group Policy wins.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][ValidateSet('apply', 'verify')][string]$Mode,
    [Parameter(Mandatory = $true)][string]$ConfigId
)
. (Join-Path $PSScriptRoot 'lib.ps1')
trap { Stop-Consumer 1 "Could not process ${ConfigId}: $($_.Exception.Message)" }

$currentUser = [string](Get-ExecutionPolicy -Scope CurrentUser)
$effective = [string](Get-ExecutionPolicy)
if ($currentUser -eq 'RemoteSigned' -and $effective -eq 'RemoteSigned') {
    Stop-Consumer 0 'Verified: CurrentUser execution policy is RemoteSigned and effective.'
}
if ($Mode -eq 'verify') {
    Stop-Consumer 4 "CurrentUser execution policy is $currentUser and effective policy is $effective; expected RemoteSigned. Group Policy may override this setting."
}
try {
    Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned -Force -ErrorAction Stop
} catch {
    Stop-Consumer 4 "Could not set CurrentUser execution policy to RemoteSigned: $($_.Exception.Message)"
}
$currentUser = [string](Get-ExecutionPolicy -Scope CurrentUser)
$effective = [string](Get-ExecutionPolicy)
if ($currentUser -ne 'RemoteSigned' -or $effective -ne 'RemoteSigned') {
    Stop-Consumer 4 "Policy remains unresolved: CurrentUser is $currentUser and effective policy is $effective; Group Policy may override this setting."
}
Stop-Consumer 0 'Set CurrentUser execution policy to RemoteSigned.'
