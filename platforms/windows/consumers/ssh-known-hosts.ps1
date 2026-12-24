#requires -Version 5.1
# Trust the SSH host keys kept in 1Password (docs/specs/ssh-known-hosts.md).
#
# Append-only and unelevated. A different key already trusted for the same host
# and key type is DRIFT and is never replaced: that is also what an
# impersonated server looks like. verify never reads 1Password; it checks that
# the lines recorded at the last apply are still there.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][ValidateSet('apply', 'verify')][string]$Mode,
    [Parameter(Mandatory = $true)][ValidatePattern('\A[A-Za-z0-9_.-]+\z')][string]$ConfigId,
    [Parameter(Mandatory = $true)][string]$Vault,
    [Parameter(Mandatory = $true)][string]$Item,
    [Parameter(Mandatory = $true)][string]$Field
)
. (Join-Path $PSScriptRoot 'lib.ps1')
. (Join-Path $PSScriptRoot 'managed-files.ps1')
trap { Stop-Consumer 1 "Could not process ${ConfigId}: $($_.Exception.Message)" }

$path = Join-Path $env:USERPROFILE '.ssh\known_hosts'
$recordPath = Join-Path $env:LOCALAPPDATA "MachineConfigs\known-hosts\$ConfigId.json"
Assert-SafeFile $path
Assert-SafeFile $recordPath

# Whether the first field of a known_hosts line names this host.
function Test-HostField([string]$HostField, [string]$Name) {
    if ($HostField.StartsWith('|1|')) {
        $parts = $HostField.Split('|')
        if ($parts.Count -ne 4) { return $false }
        try {
            $hmac = New-Object Security.Cryptography.HMACSHA1
            $hmac.Key = [Convert]::FromBase64String($parts[2])
            return [Convert]::ToBase64String($hmac.ComputeHash([Text.Encoding]::ASCII.GetBytes($Name))) -ceq $parts[3]
        }
        catch { return $false }
    }
    @($HostField.Split(',')) -contains $Name
}

# Returns the key state for one wanted entry: present, absent or conflict.
function Get-HostKeyState([string[]]$Lines, $Entry) {
    $state = 'absent'
    foreach ($line in $Lines) {
        $fields = @($line.Trim() -split '\s+')
        if ($fields[0] -eq '@revoked' -and $fields.Count -ge 4 -and $fields[3] -ceq $Entry.Key) { return 'conflict' }
        if ($fields.Count -lt 3 -or $fields[0] -match '^[#@]') { continue }
        if ($fields[1] -cne $Entry.Type -or -not (Test-HostField $fields[0] $Entry.Name)) { continue }
        # ssh accepts any listed key, so a second, different one is a conflict too.
        if ($fields[2] -cne $Entry.Key) { return 'conflict' }
        $state = 'present'
    }
    $state
}

$text = if ([IO.File]::Exists($path)) { [IO.File]::ReadAllText($path) } else { '' }
$lines = @($text -split "\r?\n")

if ($Mode -eq 'verify') {
    $record = Read-JsonFile $recordPath
    if (-not $record -or -not $record.entries) { Stop-Consumer 4 'Missing: the host keys from 1Password were not installed yet.' }
    foreach ($saved in $record.entries) {
        switch (Get-HostKeyState $lines $saved) {
            'absent' { Stop-Consumer 4 "Missing: $($saved.Name) is no longer in $path." }
            'conflict' { Stop-Consumer 5 "Drift: $path holds a different or revoked $($saved.Type) key for $($saved.Name); review it manually." }
        }
    }
    Stop-Consumer 0 "Verified the trusted host keys in $path (vault contents not compared)."
}

$value = Read-OpValue "op://$Vault/$Item/$Field" 'the trusted SSH host keys'
$wanted = New-Object 'Collections.Generic.List[object]'
$types = @{}
foreach ($line in @($value -split "\r?\n")) {
    $line = $line.Trim()
    if (-not $line -or $line.StartsWith('#')) { continue }
    # Whole keys of named hosts only: a fingerprint can't be trusted by ssh, and
    # markers, wildcards and hashes would trust more than can be reviewed.
    if ($line -cnotmatch '\A(?<hosts>[A-Za-z0-9\[][A-Za-z0-9.,:\[\]_-]*)[ \t]+(?<type>ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp(?:256|384|521))[ \t]+(?<key>[A-Za-z0-9+/]{40,}={0,2})(?:[ \t][^\x00-\x1f]*)?\z') {
        Stop-Consumer 4 'Unresolved: the 1Password value must hold known_hosts lines (host[,host] type public-key), without markers, wildcards, hashes or bare fingerprints.'
    }
    $hosts, $type, $key = $Matches.hosts, $Matches.type, $Matches.key
    try {
        # The key itself repeats its type, so a damaged paste is caught here.
        $bytes = [Convert]::FromBase64String($key)
        $length = ([int]$bytes[0] -shl 24) -bor ([int]$bytes[1] -shl 16) -bor ([int]$bytes[2] -shl 8) -bor [int]$bytes[3]
        if ([Text.Encoding]::ASCII.GetString($bytes, 4, $length) -cne $type) { throw 'type' }
    }
    catch { Stop-Consumer 4 "Unresolved: the 1Password $type key for $hosts is damaged." }
    foreach ($name in @($hosts.Split(',') | Where-Object { $_ })) {
        $name = $name.ToLowerInvariant()
        if ($types.ContainsKey("$name $type") -and $types["$name $type"] -cne $key) {
            Stop-Consumer 4 "Unresolved: 1Password lists two different $type keys for $name."
        }
        if (-not $types.ContainsKey("$name $type")) {
            $types["$name $type"] = $key
            $wanted.Add([pscustomobject]@{ Name = $name; Type = $type; Key = $key })
        }
    }
}
if (-not $wanted.Count) { Stop-Consumer 4 'Unresolved: the 1Password value lists no host keys.' }

$add, $conflicts = @(), @()
foreach ($entry in $wanted) {
    switch (Get-HostKeyState $lines $entry) {
        'absent' { $add += "$($entry.Name) $($entry.Type) $($entry.Key)" }
        'conflict' { $conflicts += "$($entry.Name) ($($entry.Type))" }
    }
}
if ($conflicts) {
    Stop-Consumer 5 "Drift: $path already trusts or revokes a different key for $($conflicts -join ', '); nothing was changed. Confirm the key on the server before removing the old line (ssh-keygen -R <host>)."
}
if ($add) {
    [IO.Directory]::CreateDirectory((Split-Path -Parent $path)) | Out-Null
    $newline = if ($text.Contains("`r`n")) { "`r`n" } else { "`n" }
    if ($text -and -not $text.EndsWith("`n")) { $text += $newline }
    Write-TextFile $path ($text + ($add -join $newline) + $newline)
}
[IO.Directory]::CreateDirectory((Split-Path -Parent $recordPath)) | Out-Null
Write-TextFile $recordPath (@{ entries = $wanted.ToArray() } | ConvertTo-Json -Depth 4)
Stop-Consumer 0 "Trusted host keys are current in $path ($($add.Count) added)."
