# Shared by the unelevated verifier and the approved task installer.
function Get-NotifierAction([string]$Root) {
    # The WinForms tray icon is the UI. Use the user's normal script policy.
    $notifier = Join-Path $Root 'Show-WireGuardEndpointStatus.ps1'
    @{
        Execute = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
        Argument = '-NoProfile -NonInteractive -STA -WindowStyle Hidden -File "{0}" -Watch' -f $notifier
        WorkingDirectory = $Root
    }
}

function Test-NotifierAccount([string]$Account, [string]$Sid) {
    if ($Account -match '^S-1-') { return $Account -eq $Sid }
    try { return ([Security.Principal.NTAccount]$Account).Translate([Security.Principal.SecurityIdentifier]).Value -eq $Sid }
    catch { return $false }
}

function Get-NotifierTaskProblem($Task, [string]$Root, [string]$Sid) {
    if ($Task.Principal.RunLevel -ne 'Limited' -or $Task.Principal.LogonType -ne 'Interactive' -or
        -not (Test-NotifierAccount $Task.Principal.UserId $Sid)) {
        throw 'DRIFT:the WireGuard login task must run as the current interactive user with limited rights; review it manually.'
    }
    $triggers = @($Task.Triggers)
    if ($triggers.Count -ne 1 -or $triggers[0].CimClass.CimClassName -ne 'MSFT_TaskLogonTrigger' -or
        -not (Test-NotifierAccount $triggers[0].UserId $Sid) -or
        -not $triggers[0].Enabled -or -not $Task.Settings.Enabled) {
        throw 'DRIFT:the WireGuard login task is disabled or has unexpected triggers; review it manually.'
    }
    $expected = Get-NotifierAction $Root
    $actions = @($Task.Actions)
    if ($actions.Count -eq 1 -and $actions[0].WorkingDirectory -eq $Root) {
        $action = $actions[0]
        if ($action.Execute -eq $expected.Execute -and $action.Arguments -eq $expected.Argument) { return }
        # Identify the old registration even when Defender has removed its file.
        if ($action.Execute -eq (Join-Path $env:SystemRoot 'System32\wscript.exe') -and
            $action.Arguments -eq ('//B //E:JScript "{0}\Start-WireGuardEndpointNotifier.js"' -f $Root)) {
            return 'the WireGuard login task uses the retired launcher; apply updates it to the PowerShell notifier.'
        }
    }
    throw 'DRIFT:the WireGuard login task has an unexpected action; review it manually.'
}
