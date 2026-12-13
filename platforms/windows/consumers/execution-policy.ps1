#requires -Version 5.1
# Readiness (advisory): will PowerShell load the managed profile? The process
# scope is left out because it only describes this run.
. (Join-Path $PSScriptRoot 'lib.ps1')
$policy = 'Restricted'  # the default of Windows client editions
foreach ($scope in 'MachinePolicy', 'UserPolicy', 'CurrentUser', 'LocalMachine') {
    $value = [string](Get-ExecutionPolicy -Scope $scope)
    if ($value -ne 'Undefined') { $policy = $value; break }
}
if ($policy -in 'Restricted', 'AllSigned') {
    Stop-Consumer 4 "the PowerShell execution policy is $policy, so PowerShell will not load the managed profile. To allow local scripts, run: Set-ExecutionPolicy -Scope CurrentUser RemoteSigned"
}
Stop-Consumer 0 "The PowerShell execution policy is $policy; the managed profile can load."
