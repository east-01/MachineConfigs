#requires -Version 5.1
# WSL 2 itself, without a Linux distribution. Never restarts Windows.
# verify reads Windows' own state and never calls wsl.exe: where WSL is not
# installed, that command offers to install it.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][ValidateSet('apply', 'verify')][string]$Mode,
    [Parameter(Mandatory = $true)][string]$ConfigId
)
. (Join-Path $PSScriptRoot 'lib.ps1')
trap { Stop-Consumer 1 "Could not process ${ConfigId}: $($_.Exception.Message)" }

$program = Join-Path $env:ProgramFiles 'WSL\wsl.exe'

# What `wsl --install` would add.
function Get-MissingPart {
    if (-not (Test-Path -LiteralPath $program)) { 'WSL is not installed' }
    $feature = Get-CimInstance -ClassName Win32_OptionalFeature -Filter "Name='VirtualMachinePlatform'"
    if ($feature.InstallState -ne 1) { 'the Windows feature Virtual Machine Platform is off' }
}

# This service exists only once the feature is active, which takes a restart.
function Test-Active { [bool](Get-Service -Name vmcompute -ErrorAction SilentlyContinue) }

# Once a hypervisor runs (for example after Virtual Machine Platform turns on),
# Windows reports VirtualizationFirmwareEnabled as false: the hypervisor hides
# the processor's virtualization features. A running hypervisor is proof enough.
function Test-Virtualization {
    if ((Get-CimInstance -ClassName Win32_ComputerSystem).HypervisorPresent) { return $true }
    [bool]@(Get-CimInstance -ClassName Win32_Processor | Where-Object VirtualizationFirmwareEnabled)
}

$restart = 'Restart Windows and sign in. If recovery does not start, run mcfg resume.'
if (-not (Test-Virtualization)) {
    Stop-Consumer 4 ('Unresolved: Windows reports no hardware virtualization, which WSL 2 needs. On a PC, turn it on in the ' +
        'firmware (BIOS/UEFI). In a virtual machine, turn on nested virtualization on its host while the machine is off.')
}
$missing = @(Get-MissingPart)
if (-not $missing -and (Test-Active)) {
    Stop-Consumer 0 "Verified: WSL $((Get-Item -LiteralPath $program).VersionInfo.ProductVersion) is installed and its Windows feature is active."
}
if (-not $missing) { Stop-Consumer 4 "Unresolved: WSL is installed but not active yet. $restart" }
if ($Mode -eq 'verify') { Stop-Consumer 4 "Missing: $($missing -join '; ')." }

$result = Invoke-Elevated 'wsl' @{} 'Installing WSL.'
if ($result.Code -ne 0) { Stop-WithResult $result }
$missing = @(Get-MissingPart)
if ($missing -or -not (Test-Active)) { Stop-Consumer 4 "Unresolved: WSL was set up, but Windows has to restart to finish. $restart" }
Stop-Consumer 0 'Installed WSL.'
