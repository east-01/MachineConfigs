# Remote shutdown over SSH: shared by the consumer and its elevated step.
# docs/specs/remote-shutdown.md has the design.

$script:ShutdownBegin = '# BEGIN MachineConfigs remote-shutdown'
$script:ShutdownEnd = '# END MachineConfigs remote-shutdown'
$script:ShutdownRights = @(
    'SeShutdownPrivilege', 'SeRemoteShutdownPrivilege',
    'SeDenyInteractiveLogonRight', 'SeDenyRemoteInteractiveLogonRight')

# Local account names this kind accepts: lowercase, because sshd matches
# Windows user names in lowercase.
function Test-ShutdownAccountName([string]$Name) { $Name -cmatch '^[a-z][a-z0-9-]{0,19}$' }

# IPv4/IPv6 addresses or networks for the key's from= option.
function Test-AllowedFrom([string]$Value) {
    $entries = @($Value -split ',')
    if (-not $Value -or -not $entries) { return $false }
    foreach ($entry in $entries) {
        $address, $length = $entry -split '/', 2
        $parsed = $null
        # TryParse alone takes "10" for 0.0.0.10.
        $shape = if ($address.Contains(':')) { '^[0-9A-Fa-f:]+$' } else { '^\d{1,3}(\.\d{1,3}){3}$' }
        if ($address -notmatch $shape -or -not [Net.IPAddress]::TryParse($address, [ref]$parsed)) { return $false }
        $max = if ($parsed.AddressFamily -eq 'InterNetworkV6') { 128 } else { 32 }
        if ($null -ne $length -and ($length -notmatch '^\d{1,3}$' -or [int]$length -gt $max)) { return $false }
    }
    $true
}

# The 1Password value must be exactly one public key without options.
# Returns @{ Key; Problem }.
function Read-ShutdownKey([string]$Text) {
    $entries = @($Text -split "\r?\n" | Where-Object { $_.Trim() -and -not $_.Trim().StartsWith('#') })
    if ($entries.Count -ne 1) { return @{ Problem = 'the 1Password value must hold exactly one public key line.' } }
    $problem = Test-AuthorizedKeysText $entries[0]
    if ($problem) { return @{ Problem = $problem } }
    @{ Key = $entries[0].Trim() }
}

function New-ShutdownKeyLine([string]$AllowedFrom, [string]$Key) {
    "from=`"$AllowedFrom`",no-port-forwarding,no-agent-forwarding,no-X11-forwarding,no-pty $Key"
}

function Get-ShutdownCommand { Join-Path $env:SystemRoot 'System32\shutdown.exe' }

# The managed sshd_config block, lines joined with "`n". It must stay the last
# thing in the file: a Match block runs to the next Match or the end.
function Get-ShutdownBlock([string]$Account) {
    @(
        $ShutdownBegin
        "Match User $Account"
        "    AuthorizedKeysFile __PROGRAMDATA__/ssh/${Account}_authorized_keys"
        "    ForceCommand $(Get-ShutdownCommand) /s /t 0"
        '    PasswordAuthentication no'
        # Key only: keyboard-interactive (which asks for the Windows password)
        # stays on otherwise, as seen on Ethan-Mini.
        '    AuthenticationMethods publickey'
        '    PermitTTY no'
        '    AllowTcpForwarding no'
        '    AllowAgentForwarding no'
        '    X11Forwarding no'
        $ShutdownEnd
    ) -join "`n"
}

# Where sshd_config stands. State is one of:
#   absent    no managed block
#   current   the block is the expected one and nothing follows it
#   stale     an earlier MachineConfigs version of the block (its hash is recorded)
#   edited    the block was changed by hand
#   followed  settings follow the block, so they would apply to this account only
#   malformed markers missing, repeated or out of order
# Before: the lines ahead of the block (all lines when it is absent).
function Get-ShutdownBlockState([string]$Text, [string]$Account, [string]$RecordedHash) {
    $lines = @($Text -split "\r?\n")
    $begins = @(for ($i = 0; $i -lt $lines.Count; $i++) { if ($lines[$i].Trim() -eq $ShutdownBegin) { $i } })
    $ends = @(for ($i = 0; $i -lt $lines.Count; $i++) { if ($lines[$i].Trim() -eq $ShutdownEnd) { $i } })
    if (-not $begins -and -not $ends) { return @{ State = 'absent'; Before = $lines } }
    if ($begins.Count -ne 1 -or $ends.Count -ne 1 -or $ends[0] -lt $begins[0]) { return @{ State = 'malformed' } }
    $before = @(if ($begins[0] -gt 0) { $lines[0..($begins[0] - 1)] })
    $block = (@($lines[$begins[0]..$ends[0]]) | ForEach-Object { $_.TrimEnd() }) -join "`n"
    for ($i = $ends[0] + 1; $i -lt $lines.Count; $i++) {
        $line = $lines[$i].Trim()
        if ($line -and -not $line.StartsWith('#')) { return @{ State = 'followed'; Before = $before } }
    }
    $state = if ($block -ceq (Get-ShutdownBlock $Account)) { 'current' }
    elseif ($RecordedHash -and (Get-TextHash $block) -eq $RecordedHash) { 'stale' }
    else { 'edited' }
    @{ State = $state; Before = $before }
}

# Why the block cannot be left to apply, or nothing.
function Get-ShutdownBlockDrift([string]$State, [string]$Path) {
    switch ($State) {
        'edited' { "the MachineConfigs remote-shutdown block in $Path was edited; review it manually." }
        'followed' { "settings follow the MachineConfigs remote-shutdown block in $Path, so they apply to that account only; move them above the block." }
        'malformed' { "the MachineConfigs remote-shutdown markers in $Path are missing, repeated or out of order; review it manually." }
    }
}

# sshd_config with the managed block at the end, in the file's own line endings.
function New-ShutdownConfigText([string]$Text, [string[]]$Before, [string]$Account) {
    $newline = if ($Text -match "\r\n") { "`r`n" } else { "`n" }
    $kept = New-Object 'Collections.Generic.List[string]'
    foreach ($line in $Before) { $kept.Add($line) }
    while ($kept.Count -and -not $kept[$kept.Count - 1].Trim()) { $kept.RemoveAt($kept.Count - 1) }
    $head = if ($kept.Count) { ($kept -join $newline) + $newline + $newline } else { '' }
    $head + ((Get-ShutdownBlock $Account) -replace "`n", $newline) + $newline
}

# The local account, or $null.
function Get-ShutdownAccount([string]$Account) {
    Get-LocalUser -Name $Account -ErrorAction SilentlyContinue
}

function Test-LocalAdministrator($User) {
    try {
        $members = @(Get-LocalGroupMember -SID 'S-1-5-32-544' -ErrorAction Stop)
        return [bool]($members | Where-Object { [string]$_.SID -eq [string]$User.SID })
    }
    catch {
        # Get-LocalGroupMember fails on groups holding a deleted account's SID.
        $group = ([Security.Principal.SecurityIdentifier]'S-1-5-32-544').Translate([Security.Principal.NTAccount]).Value.Split('\')[-1]
        $names = @(([ADSI]"WinNT://./$group,group").Invoke('Members') | ForEach-Object { $_.GetType().InvokeMember('Name', 'GetProperty', $null, $_, $null) })
        return $names -contains [string]$User.Name
    }
}

# Why the account cannot be used, or nothing. A missing account is not drift.
function Get-ShutdownAccountDrift($User) {
    if (-not $User) { return }
    if (Test-LocalAdministrator $User) {
        return "the local account '$($User.Name)' is an administrator; remote shutdown needs a standard account of its own. Review it manually."
    }
    if (-not $User.Enabled) {
        return "the local account '$($User.Name)' is disabled; enable it, or deselect power.remote-shutdown and remove it."
    }
}
