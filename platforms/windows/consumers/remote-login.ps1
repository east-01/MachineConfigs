#requires -Version 5.1
# OpenSSH Server: installed, automatic, running. The firewall is reported and
# never changed (installing the Windows capability adds its own rule).
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][ValidateSet('apply', 'verify')][string]$Mode,
    [Parameter(Mandatory = $true)][string]$ConfigId
)
. (Join-Path $PSScriptRoot 'lib.ps1')
trap { Stop-Consumer 1 "Could not process ${ConfigId}: $($_.Exception.Message)" }

function Get-PendingState {
    $service = Get-Service -Name sshd -ErrorAction SilentlyContinue
    if (-not $service) { return 'OpenSSH Server is not installed.' }
    if ([string]$service.StartType -ne 'Automatic') { return "the sshd service starts '$($service.StartType)', not automatically." }
    if ([string]$service.Status -ne 'Running') { return 'the sshd service is not running.' }
}

# @{ Blocked; Note } for the networks this PC is connected to.
function Get-FirewallState {
    $rules = @(Get-NetFirewallRule -Name 'OpenSSH-Server-In-TCP' -ErrorAction SilentlyContinue)
    $open = @($rules | Where-Object { [string]$_.Enabled -eq 'True' -and [string]$_.Action -eq 'Allow' })
    if (-not $open) {
        # Perhaps a rule of another name; this search is slow, so only now.
        $open = @(Get-NetFirewallPortFilter -Protocol TCP | Where-Object { @($_.LocalPort) -contains '22' } |
                Get-NetFirewallRule | Where-Object { [string]$_.Enabled -eq 'True' -and [string]$_.Direction -eq 'Inbound' -and [string]$_.Action -eq 'Allow' })
    }
    if (-not $open) { return @{ Blocked = $true; Note = 'no enabled firewall rule allows inbound TCP 22' } }
    $allowed = ($open | ForEach-Object { [string]$_.Profile }) -join ','
    if ($allowed -match 'Any') { return @{ Blocked = $false; Note = '' } }
    $networks = @(Get-NetConnectionProfile -ErrorAction SilentlyContinue)
    $closed = @($networks | Where-Object {
            $category = ([string]$_.NetworkCategory) -replace 'DomainAuthenticated', 'Domain'
            $allowed -notmatch $category })
    if (-not $closed) { return @{ Blocked = $false; Note = '' } }
    $names = ($closed | ForEach-Object { "$($_.InterfaceAlias) ($($_.NetworkCategory))" }) -join ', '
    @{ Blocked = $closed.Count -eq $networks.Count; Note = "the firewall allows SSH on $allowed networks only, not on: $names" }
}

$pending = Get-PendingState
if ($Mode -eq 'verify' -and $pending) { Stop-Consumer 4 "Missing: $pending" }
if ($pending) {
    $result = Invoke-Elevated 'remote-login' @{} 'Turning on OpenSSH Server.'
    if ($result.Code -ne 0) { Stop-WithResult $result }
    $pending = Get-PendingState
    if ($pending) { Stop-Consumer 4 "Unresolved: $pending" }
}
$firewall = Get-FirewallState
if ($firewall.Blocked) {
    Stop-Consumer 5 "Drift: sshd is running, but $($firewall.Note), so this PC is unreachable over SSH. Review Windows Firewall or the network's category (not changed automatically)."
}
$note = if ($firewall.Note) { " Note: $($firewall.Note)." } else { '' }
Stop-Consumer 0 "Verified Remote Login: the sshd service is automatic and running.$note"
