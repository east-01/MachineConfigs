# Windows Terminal tab identity: an ADMIN prefix for elevated shells, a title
# and color by directory, and by machine while `ssh` runs. Colors come from
# terminal-tab-identity.table.ps1. See docs/specs/terminal-tab-identity.md.
# Does nothing outside Windows Terminal or inside an inbound SSH session.

# '#RRGGBB' -> 'rgb:rr/gg/bb' for OSC 4, or $null when not a valid color.
function ConvertTo-TabColorSpec {
    param([string]$Color)
    if ($Color -match '^#([0-9A-Fa-f]{2})([0-9A-Fa-f]{2})([0-9A-Fa-f]{2})$') {
        return ('rgb:{0}/{1}/{2}' -f $Matches[1], $Matches[2], $Matches[3]).ToLowerInvariant()
    }
    $null
}

# The Directories entry containing $Path (the longest one wins), as
# @{ Title; Color }, or $null. A value is a color, or @{ Color; Title }.
function Find-TabIdentityDirectory {
    param($Directories, [string]$Path)
    if (-not $Directories -or -not $Path) { return $null }
    $Path = $Path.TrimEnd('\')
    $best = $null
    foreach ($key in @($Directories.Keys)) {
        $root = ([string]$key).TrimEnd('\')
        if (-not $root) { continue }
        $inside = $Path -ieq $root -or
            $Path.StartsWith($root + '\', [StringComparison]::OrdinalIgnoreCase)
        if ($inside -and (-not $best -or $root.Length -gt $best.Root.Length)) {
            $best = @{ Root = $root; Value = $Directories[$key] }
        }
    }
    if (-not $best) { return $null }
    $value = $best.Value
    if ($value -is [Collections.IDictionary]) {
        $title = if ($value.Title) { [string]$value.Title } else { Split-Path -Leaf $best.Root }
        return @{ Title = $title; Color = (ConvertTo-TabColorSpec $value.Color) }
    }
    @{ Title = (Split-Path -Leaf $best.Root); Color = (ConvertTo-TabColorSpec $value) }
}

# Pure: what the tab should show. Title or Color $null means Terminal's default.
# An SSH machine wins over a directory, which wins over the admin color; an
# elevated shell always keeps the title prefix.
function Get-TabIdentity {
    param(
        $Table,
        [bool]$Elevated,
        [string]$Machine,
        [string]$HostName,
        [string]$Path
    )
    if ($null -eq $Table) { $Table = @{} }
    $admin = if ($Table.Admin) { $Table.Admin } else { @{} }
    $prefix = if ($admin.Prefix) { [string]$admin.Prefix } else { 'ADMIN' }
    $adminColor = if ($Elevated) { ConvertTo-TabColorSpec $admin.Color } else { $null }

    if ($Machine) {
        $color = $null
        $machines = if ($Table.Machines) { $Table.Machines } else { @{} }
        foreach ($candidate in @($Machine, $HostName)) {
            if (-not $candidate) { continue }
            foreach ($key in @($machines.Keys)) {
                if ([string]$key -ieq $candidate) { $color = ConvertTo-TabColorSpec $machines[$key]; break }
            }
            if ($color) { break }
        }
        if (-not $color -and $Table.Default) { $color = ConvertTo-TabColorSpec $Table.Default.Color }
        if (-not $color) { $color = $adminColor }
        $name = $Machine
    } else {
        $directory = Find-TabIdentityDirectory -Directories $Table.Directories -Path $Path
        if (-not $directory) {
            if (-not $Elevated) { return [pscustomobject]@{ Title = $null; Color = $null } }
            return [pscustomobject]@{ Title = $prefix; Color = $adminColor }
        }
        $color = if ($directory.Color) { $directory.Color } else { $adminColor }
        $name = $directory.Title
    }
    $title = if ($Elevated) { "$prefix $([char]0x00B7) $name" } else { $name }
    [pscustomobject]@{ Title = $title; Color = $color }
}

function Test-TabIdentityTerminal {
    [bool]$env:WT_SESSION -and -not $env:SSH_CONNECTION -and -not [Console]::IsOutputRedirected
}

function Test-TabIdentityElevated {
    $principal = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
    $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Get-TabIdentityLocation {
    $location = Get-Location
    if ($location.Provider.Name -eq 'FileSystem') { return $location.ProviderPath }
    $null
}

function Get-TabTitle { $Host.UI.RawUI.WindowTitle }
function Set-TabTitle { param([string]$Title) $Host.UI.RawUI.WindowTitle = $Title }

# OSC 4;264 sets the tab background; an empty spec resets it (OSC 104;264).
function Set-TabColor {
    param([string]$Spec)
    $e = [char]27
    if ($Spec) { [Console]::Write("$e]4;264;$Spec$e\") } else { [Console]::Write("$e]104;264$e\") }
}

# Shows $Identity, sending only what changed since the last call. A $null
# title restores the title the tab had before the first change.
function Sync-TabIdentity {
    param($Identity)
    $last = $global:TabIdentityState
    if ($null -eq $last) { $last = [pscustomobject]@{ Title = $null; Color = $null } }
    if ([string]$Identity.Title -cne [string]$last.Title) {
        if ($null -eq $last.Title -and $null -eq $global:TabIdentityBaseTitle) {
            $global:TabIdentityBaseTitle = Get-TabTitle
        }
        $title = if ($null -ne $Identity.Title) { $Identity.Title } else { $global:TabIdentityBaseTitle }
        Set-TabTitle $title
    }
    if ([string]$Identity.Color -cne [string]$last.Color) {
        Set-TabColor ([string]$Identity.Color)
    }
    $global:TabIdentityState = [pscustomobject]@{ Title = $Identity.Title; Color = $Identity.Color }
}

function Get-TabIdentityHere {
    Get-TabIdentity -Table $global:TerminalTabIdentity -Elevated (Test-TabIdentityElevated) `
        -Path (Get-TabIdentityLocation)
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

    $remote = Get-TabIdentity -Table $global:TerminalTabIdentity -Elevated (Test-TabIdentityElevated) `
        -Machine $target.Host -HostName $target.HostName
    try {
        Sync-TabIdentity $remote
        & $exe @args
    } finally {
        Sync-TabIdentity (Get-TabIdentityHere)
    }
}

# Shows the identity for the current directory now, and after every command
# by wrapping the existing prompt (which runs first, so it still sees $?).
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
