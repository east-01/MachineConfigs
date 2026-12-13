#requires -RunAsAdministrator
# Vendored from Z:\Prog\Scripts\WindowsConfig\WireGuard (read-only origin).
# MachineConfigs change: every switcher setting is a parameter, so the catalog
# (catalog/configs/wireguard.yaml) drives the installed task, and users may
# read the SYSTEM task, so verification needs no elevation.
[CmdletBinding()]
param(
    [switch]$Uninstall,
    [string]$TaskName = 'WireGuard Endpoint Auto-Switch',
    [ValidatePattern('^[A-Za-z0-9_.-]+$')]
    [string]$TunnelName = 'TalosVPN',
    [ValidatePattern('^[A-Za-z0-9.-]+$')]
    [string]$EndpointHostname = 'vpn.wg.emullen.net',
    [ValidateRange(1, 65535)]
    [int]$Port = 51821,
    [ValidatePattern('^\d{1,3}(\.\d{1,3}){3}$')]
    [string]$LocalEndpoint = '192.168.8.10',
    [ValidatePattern('^\d{1,3}(\.\d{1,3}){3}$')]
    [string]$RemoteEndpoint = '149.28.74.138',
    [ValidatePattern('^\d{1,3}(\.\d{1,3}){3}$')]
    [string]$ProbeAddress = '10.8.0.10',
    [ValidateRange(0, 3600)]
    [int]$SwitchCooldownSeconds = 20,
    [ValidateRange(1, 120)]
    [int]$VerificationSeconds = 12
)

$ErrorActionPreference = 'Stop'
$installRoot = Join-Path $env:ProgramData 'WireGuardEndpointSwitch'
$installedScript = Join-Path $installRoot 'Set-WireGuardEndpoint.ps1'
$installedNotifier = Join-Path $installRoot 'Show-WireGuardEndpointStatus.ps1'
$installedLauncher = Join-Path $installRoot 'Start-WireGuardEndpointNotifier.js'
$loginTaskName = $TaskName + ' Login Status'

if ($Uninstall) {
    Stop-ScheduledTask -TaskName $loginTaskName -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $loginTaskName -Confirm:$false -ErrorAction SilentlyContinue
    if (Test-Path -LiteralPath $installRoot) { Remove-Item -LiteralPath $installRoot -Recurse -Force }
    Write-Host "Removed tasks '$TaskName' and '$loginTaskName' and their managed files."
    return
}

$sourceScript = Join-Path $PSScriptRoot 'Set-WireGuardEndpoint.ps1'
if (-not (Test-Path -LiteralPath $sourceScript -PathType Leaf)) { throw "Endpoint manager not found: $sourceScript" }
$sourceNotifier = Join-Path $PSScriptRoot 'Show-WireGuardEndpointStatus.ps1'
if (-not (Test-Path -LiteralPath $sourceNotifier -PathType Leaf)) { throw "Login notifier not found: $sourceNotifier" }
$sourceLauncher = Join-Path $PSScriptRoot 'Start-WireGuardEndpointNotifier.js'
if (-not (Test-Path -LiteralPath $sourceLauncher -PathType Leaf)) { throw "Login notifier launcher not found: $sourceLauncher" }
$wscript = Join-Path $env:SystemRoot 'System32\wscript.exe'
if (-not (Test-Path -LiteralPath $wscript -PathType Leaf)) { throw "Windows Script Host not found: $wscript" }
if (-not (Test-Path -LiteralPath $installRoot)) {
    New-Item -ItemType Directory -Path $installRoot -Force | Out-Null
}
$directoryAcl = Get-Acl -LiteralPath $installRoot
$directoryAcl.SetAccessRuleProtection($true, $false)
$directoryAcl.Access | ForEach-Object { [void]$directoryAcl.RemoveAccessRuleAll($_) }
$inheritance = [System.Security.AccessControl.InheritanceFlags]'ContainerInherit, ObjectInherit'
$propagation = [System.Security.AccessControl.PropagationFlags]::None
$allow = [System.Security.AccessControl.AccessControlType]::Allow
foreach ($entry in @(
    @{ Sid = 'S-1-5-18'; Rights = [System.Security.AccessControl.FileSystemRights]::FullControl },
    @{ Sid = 'S-1-5-32-544'; Rights = [System.Security.AccessControl.FileSystemRights]::FullControl },
    @{ Sid = 'S-1-5-11'; Rights = [System.Security.AccessControl.FileSystemRights]::ReadAndExecute }
)) {
    $identity = New-Object System.Security.Principal.SecurityIdentifier($entry.Sid)
    $rule = New-Object System.Security.AccessControl.FileSystemAccessRule($identity, $entry.Rights, $inheritance, $propagation, $allow)
    $directoryAcl.AddAccessRule($rule)
}
Set-Acl -LiteralPath $installRoot -AclObject $directoryAcl
Copy-Item -LiteralPath $sourceScript -Destination $installedScript -Force
Copy-Item -LiteralPath $sourceNotifier -Destination $installedNotifier -Force
Copy-Item -LiteralPath $sourceLauncher -Destination $installedLauncher -Force

$powershell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$arguments = ('-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "{0}" -TunnelName "{1}" -EndpointHostname "{2}" ' +
    '-Port {3} -LocalEndpoint "{4}" -RemoteEndpoint "{5}" -ProbeAddress "{6}" -SwitchCooldownSeconds {7} -VerificationSeconds {8}') -f
    $installedScript, $TunnelName, $EndpointHostname, $Port, $LocalEndpoint, $RemoteEndpoint, $ProbeAddress,
    $SwitchCooldownSeconds, $VerificationSeconds
$subscription = @'
<QueryList><Query Id="0" Path="Microsoft-Windows-NetworkProfile/Operational"><Select Path="Microsoft-Windows-NetworkProfile/Operational">*[System[Provider[@Name='Microsoft-Windows-NetworkProfile'] and (EventID=10000 or EventID=10001)]]</Select></Query></QueryList>
'@.Trim()
$resumeSubscription = @'
<QueryList><Query Id="0" Path="System"><Select Path="System">*[System[Provider[@Name='Microsoft-Windows-Power-Troubleshooter'] and EventID=1]]</Select></Query></QueryList>
'@.Trim()

# One event trigger handles network connect/disconnect; startup supplies a recovery pass after boot.
$escapedArgs = [System.Security.SecurityElement]::Escape($arguments)
$escapedCommand = [System.Security.SecurityElement]::Escape($powershell)
$escapedSubscription = [System.Security.SecurityElement]::Escape($subscription)
$escapedResumeSubscription = [System.Security.SecurityElement]::Escape($resumeSubscription)
$escapedInstallRoot = [System.Security.SecurityElement]::Escape($installRoot)
$xml = @"
<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>Re-selects the WireGuard runtime endpoint after network transitions. Managed by Install-WireGuardEndpointTask.ps1.</Description></RegistrationInfo>
  <Triggers>
    <EventTrigger><Enabled>true</Enabled><Subscription>$escapedSubscription</Subscription><Delay>PT8S</Delay></EventTrigger>
    <EventTrigger><Enabled>true</Enabled><Subscription>$escapedResumeSubscription</Subscription><Delay>PT15S</Delay></EventTrigger>
    <BootTrigger><Enabled>true</Enabled><Delay>PT20S</Delay></BootTrigger>
  </Triggers>
  <Principals><Principal id="Author"><UserId>S-1-5-18</UserId><RunLevel>HighestAvailable</RunLevel></Principal></Principals>
  <Settings><MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy><DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries><StopIfGoingOnBatteries>false</StopIfGoingOnBatteries><ExecutionTimeLimit>PT3M</ExecutionTimeLimit><Enabled>true</Enabled><StartWhenAvailable>true</StartWhenAvailable></Settings>
  <Actions Context="Author"><Exec><Command>$escapedCommand</Command><Arguments>$escapedArgs</Arguments><WorkingDirectory>$escapedInstallRoot</WorkingDirectory></Exec></Actions>
</Task>
"@

$null = Register-ScheduledTask -TaskName $TaskName -Xml $xml -User 'SYSTEM' -Force -ErrorAction Stop
$registeredTask = Get-ScheduledTask -TaskName $TaskName -ErrorAction Stop
if ($registeredTask.Principal.UserId -notin @('SYSTEM', 'NT AUTHORITY\SYSTEM', 'S-1-5-18')) {
    throw "Task '$TaskName' registered under unexpected principal '$($registeredTask.Principal.UserId)'."
}

# By default only administrators and SYSTEM can even see this task. Let users
# read it (FR); they still cannot change or run it.
$scheduler = New-Object -ComObject Schedule.Service
$scheduler.Connect()
$scheduler.GetFolder('\').GetTask($TaskName).SetSecurityDescriptor('D:P(A;;FA;;;BA)(A;;FA;;;SY)(A;;FR;;;AU)', 0)

# The companion task shows the sign-in summary and watches for verified switches in the desktop session.
$currentIdentity = [System.Security.Principal.WindowsIdentity]::GetCurrent()
$loginAction = New-ScheduledTaskAction -Execute $wscript -Argument ('//B //E:JScript "{0}"' -f $installedLauncher) -WorkingDirectory $installRoot
$loginTrigger = New-ScheduledTaskTrigger -AtLogOn -User $currentIdentity.Name
$loginTrigger.Delay = 'PT25S'
$loginPrincipal = New-ScheduledTaskPrincipal -UserId $currentIdentity.Name -LogonType Interactive -RunLevel Limited
$loginSettings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable
$null = Register-ScheduledTask -TaskName $loginTaskName -Action $loginAction -Trigger $loginTrigger -Principal $loginPrincipal -Settings $loginSettings -Description 'Shows WireGuard status at sign-in and notifies the signed-in user of verified endpoint switches.' -Force -ErrorAction Stop
$registeredLoginTask = Get-ScheduledTask -TaskName $loginTaskName -ErrorAction Stop
try {
    $registeredUserId = [string]$registeredLoginTask.Principal.UserId
    if ($registeredUserId -match '^S-\d-') {
        $registeredUserSid = $registeredUserId
    }
    else {
        $registeredUserSid = (New-Object System.Security.Principal.NTAccount($registeredUserId)).Translate([System.Security.Principal.SecurityIdentifier]).Value
    }
}
catch {
    throw "Could not resolve login task principal '$($registeredLoginTask.Principal.UserId)' to a Windows account SID: $($_.Exception.Message)"
}
if ($registeredUserSid -ne $currentIdentity.User.Value) {
    throw "Login notification task '$loginTaskName' registered under unexpected principal '$($registeredLoginTask.Principal.UserId)'."
}

Write-Host "Installed/updated headless task '$TaskName' and login status task '$loginTaskName'."
Write-Host "Managed scripts: $installedScript, $installedNotifier, and $installedLauncher"
Write-Host 'Endpoint switching runs as Local System. The desktop notifier starts at sign-in and watches for verified switches. No active endpoint was changed during installation.'
