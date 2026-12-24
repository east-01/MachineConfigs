# Windows Terminal: color by machine, local directory or SSH target in the title.
# See docs/specs/terminal-tab-identity.md. Keep source ASCII for Windows PowerShell.
function ConvertTo-TabColorSpec {
    param([string]$Color)
    if ($Color -match '^#([0-9A-Fa-f]{2})([0-9A-Fa-f]{2})([0-9A-Fa-f]{2})$') {
        return ('rgb:{0}/{1}/{2}' -f $Matches[1], $Matches[2], $Matches[3]).ToLowerInvariant()
    }
    $null
}

function Get-TabIdentity {
    param(
        $Table,
        [string]$Machine,
        [string]$HostName,
        [switch]$Remote,
        [string]$Path,
        [string]$HomePath = $HOME
    )
    if (-not $Machine) { $Machine = 'unknown' }
    $name = $Machine
    $color = $null
    foreach ($candidate in @($Machine, $HostName)) {
        if (-not $candidate) { continue }
        $key = if ($Table.Aliases -and $Table.Aliases[$candidate]) { $Table.Aliases[$candidate] } else { $candidate }
        if ($Table.Machines -and $Table.Machines.ContainsKey($key)) {
            $name = $key
            $color = ConvertTo-TabColorSpec $Table.Machines[$key]
            break
        }
    }
    if (-not $color) { $color = ConvertTo-TabColorSpec $Table.Default.Color }
    $title = $name.Substring(0, [Math]::Min(3, $name.Length)).ToUpperInvariant()
    if ($Remote) {
        $title = "$([char]0x2197) $title"
    } elseif ($Path) {
        $trimmed = $Path.TrimEnd('\')
        $leaf = if ($trimmed -ieq $HomePath.TrimEnd('\')) { '~' }
                elseif ($trimmed -match '^[a-z]:$') { $trimmed + '\' }
                else { [IO.Path]::GetFileName($trimmed) }
        if ($leaf) { $title += " $([char]0x00B7) $leaf" }
    }
    [pscustomobject]@{ Title = $title; Color = $color }
}

function Test-TabIdentityTerminal {
    [bool]$env:WT_SESSION -and -not $env:SSH_CONNECTION -and -not [Console]::IsOutputRedirected
}

function Get-TabIdentityLocation {
    $location = Get-Location
    if ($location.Provider.Name -eq 'FileSystem') { return $location.ProviderPath }
    $null
}

function Set-TabTitle { param([string]$Title) $Host.UI.RawUI.WindowTitle = $Title }

function Set-TabColor {
    param([string]$Spec)
    $e = [char]27
    if ($Spec) { [Console]::Write("$e]4;264;$Spec$e\") } else { [Console]::Write("$e]104;264$e\") }
}

function Sync-TabIdentity {
    param($Identity)
    $last = $global:TabIdentityState
    if ($Identity.Title -cne $last.Title) { Set-TabTitle $Identity.Title }
    if ($Identity.Color -cne $last.Color) { Set-TabColor $Identity.Color }
    $global:TabIdentityState = $Identity
}

function Get-TabIdentityHere {
    Get-TabIdentity -Table $global:TerminalTabIdentity -Machine $env:COMPUTERNAME -Path (Get-TabIdentityLocation)
}

# The SSH target as OpenSSH resolves it (alias and HostName), or $null.
function Resolve-TabIdentitySshTarget {
    param([string]$Exe, [object[]]$Arguments)
    try { $lines = & $Exe -G @Arguments 2>$null } catch { return $null }
    if ($LASTEXITCODE -ne 0) { return $null }
    $target = @{ Host = $null; HostName = $null }
    foreach ($line in @($lines)) {
        $line = ([string]$line).Trim()
        if ($line -match '^host (\S+)$') { $target.Host = $Matches[1] }
        elseif ($line -match '^hostname (\S+)$') { $target.HostName = $Matches[1] }
    }
    if (-not $target.Host) { return $null }
    $target
}

function ssh {
    $exe = @(Get-Command ssh.exe -CommandType Application -ErrorAction Stop)[0].Source
    if (-not (Test-TabIdentityTerminal)) { & $exe @args; return }

    $savedExit = $global:LASTEXITCODE
    $target = Resolve-TabIdentitySshTarget -Exe $exe -Arguments $args
    $global:LASTEXITCODE = $savedExit
    if (-not $target) { & $exe @args; return }

    $remote = Get-TabIdentity -Table $global:TerminalTabIdentity -Remote `
        -Machine $target.Host -HostName $target.HostName
    try {
        Sync-TabIdentity $remote
        & $exe @args
    } finally {
        Sync-TabIdentity (Get-TabIdentityHere)
    }
}

function Initialize-TabIdentity {
    if (-not (Test-TabIdentityTerminal)) { return }
    if ($null -eq $global:TabIdentityInnerPrompt) {
        $global:TabIdentityInnerPrompt = $function:prompt
        function global:prompt {
            $text = & $global:TabIdentityInnerPrompt
            try { Sync-TabIdentity (Get-TabIdentityHere) } catch { }
            $text
        }
    }
    Sync-TabIdentity (Get-TabIdentityHere)
}

Initialize-TabIdentity
