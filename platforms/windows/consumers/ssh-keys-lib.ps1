# Public-key text handling shared by the consumer and its elevated step.

# Returns why the text is not authorized_keys data, or nothing.
function Test-AuthorizedKeysText([string]$Text) {
    $entries = @($Text -split "\r?\n" | Where-Object { $_.Trim() -and -not $_.Trim().StartsWith('#') })
    if (-not $entries) { return 'the 1Password value contains no public keys.' }
    foreach ($entry in $entries) {
        if ($entry -notmatch '^\s*(ssh-|ecdsa-|sk-)\S+\s+[A-Za-z0-9+/]+=*(\s|$)') {
            return 'the 1Password value must contain only authorized_keys public-key lines.'
        }
    }
}

# Existing lines first and unchanged, then new ones; duplicates removed.
function Merge-AuthorizedKeys([string]$Existing, [string]$New) {
    $seen = New-Object 'Collections.Generic.HashSet[string]'
    $lines = New-Object 'Collections.Generic.List[string]'
    foreach ($line in (($Existing -split "\r?\n") + ($New -split "\r?\n"))) {
        if ($line -and $seen.Add($line)) { $lines.Add($line) }
    }
    ($lines -join "`n") + "`n"
}
