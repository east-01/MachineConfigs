# D1 helpers; Stop-Consumer is supplied by the consumer.
function Assert-SafeDirectory([string]$Path) {
    $pathToCheck = [IO.Path]::GetFullPath($Path)
    while ($pathToCheck) {
        $item = Get-Item -LiteralPath $pathToCheck -Force -ErrorAction SilentlyContinue
        if ($item -and ((($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) -or -not $item.PSIsContainer)) {
            Stop-Consumer 5 "Drift: unsafe managed directory $pathToCheck; review manually."
        }
        $pathToCheck = Split-Path -Parent $pathToCheck
    }
}
function Assert-SafeFile([string]$Path) {
    Assert-SafeDirectory (Split-Path -Parent $Path)
    $item = Get-Item -LiteralPath $Path -Force -ErrorAction SilentlyContinue
    if ($item -and ($item.PSIsContainer -or (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0))) {
        Stop-Consumer 5 "Drift: non-regular or linked file $Path; review manually."
    }
}
function Protect-PrivateFile([string]$Path) {
    $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User
    $acl = New-Object Security.AccessControl.FileSecurity
    $acl.SetAccessRuleProtection($true, $false)
    $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($sid, 'FullControl', 'Allow')))
    Set-Acl -LiteralPath $Path -AclObject $acl
}
function Get-ManagedFileState([string]$Path, [string]$Hash) {
    Assert-SafeFile $Path
    Assert-SafeFile "$Path.sha256"
    if (-not [IO.File]::Exists($Path)) { return 4 }
    $current = (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash
    if ([IO.File]::Exists("$Path.sha256")) {
        if ($current -ne [IO.File]::ReadAllText("$Path.sha256").Trim()) { return 5 }
    } elseif ($current -ne $Hash) { return 5 }
    if ($current -ne $Hash) { return 4 }
    return 0
}
function Set-ManagedFile([string]$Mode, [string]$Path, [byte[]]$Bytes) {
    $sha = [Security.Cryptography.SHA256]::Create()
    try { $hash = [BitConverter]::ToString($sha.ComputeHash($Bytes)).Replace('-', '') }
    finally { $sha.Dispose() }
    $state = Get-ManagedFileState $Path $hash
    if ($Mode -eq 'verify') {
        if ($state -eq 5) { Stop-Consumer 5 "Drift: $Path was edited on this machine or has unknown origin; review manually." }
        if ($state -eq 4) { Stop-Consumer 4 "Missing: $Path is absent or out of date with the bundle." }
        return
    }
    if ($state -eq 5 -and $Mode -ne 'replace') { Stop-Consumer 5 "Drift: $Path was edited on this machine or has unknown origin." }
    $parent = Split-Path -Parent $Path
    if ([IO.File]::Exists($Path) -and ($state -eq 5 -or (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash -ne $hash)) {
        $backupRoot = Join-Path $parent 'backup'
        Assert-SafeDirectory $backupRoot
        [IO.Directory]::CreateDirectory($backupRoot) | Out-Null
        $backup = Join-Path $backupRoot ((Split-Path -Leaf $Path) + '.' + [DateTime]::UtcNow.ToString('yyyyMMddTHHmmssfffffffZ') + '.' + [guid]::NewGuid().ToString('N'))
        # Protect the empty file before writing any potentially private content.
        [IO.File]::WriteAllBytes($backup, [byte[]]@())
        Protect-PrivateFile $backup
        [IO.File]::WriteAllBytes($backup, [IO.File]::ReadAllBytes($Path))
        Write-Output "Backed up current file to $backup."
    }
    [IO.Directory]::CreateDirectory($parent) | Out-Null
    if ($state -ne 0) {
        $temp = Join-Path $parent ('.managed-' + [guid]::NewGuid().ToString('N'))
        try {
            [IO.File]::WriteAllBytes($temp, [byte[]]@())
            Protect-PrivateFile $temp
            [IO.File]::WriteAllBytes($temp, $Bytes)
            Move-Item -LiteralPath $temp -Destination $Path -Force
        } finally { if (Test-Path -LiteralPath $temp) { Remove-Item -LiteralPath $temp -Force } }
    }
    $record = Join-Path $parent ('.hash-' + [guid]::NewGuid().ToString('N'))
    try {
        [IO.File]::WriteAllText($record, $hash)
        Protect-PrivateFile $record
        Move-Item -LiteralPath $record -Destination "$Path.sha256" -Force
    } finally { if (Test-Path -LiteralPath $record) { Remove-Item -LiteralPath $record -Force } }
}
