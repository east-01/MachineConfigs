#requires -Version 5.1
# Shared helpers for the Windows consumers. Dot-source it.
# Exit-code contract: 0 converged, 2 usage, 3 unsupported, 4 missing (apply
# would fix), 5 drift (apply refuses; review manually), other values: failure.
$ErrorActionPreference = 'Stop'
$script:ManagedRoot = Join-Path $env:ProgramData 'MachineConfigs'

function Stop-Consumer([int]$Code, [string]$Message) {
    if ($Code -eq 0) { [Console]::Out.WriteLine($Message) } else { [Console]::Error.WriteLine($Message) }
    exit $Code
}

function Test-Elevated {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    ([Security.Principal.WindowsPrincipal]$identity).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

# True for an administrator account even when this process is not elevated
# (the group is then present but "deny only").
function Test-AdministratorAccount {
    [bool]((& "$env:SystemRoot\System32\whoami.exe" /groups /fo csv /nh) -match '"S-1-5-32-544"')
}

function Test-ReparsePoint([string]$Path) {
    $item = Get-Item -LiteralPath $Path -Force -ErrorAction SilentlyContinue
    [bool]($item -and ($item.Attributes -band [IO.FileAttributes]::ReparsePoint))
}

function Write-TextFile([string]$Path, [string]$Text) {
    # UTF-8 without BOM: sshd, WireGuard and Python all reject or misread a BOM.
    # Written beside the destination, then swapped in.
    $temporary = Join-Path (Split-Path -Parent $Path) ('.mcfg-' + [guid]::NewGuid().ToString('N'))
    try {
        [IO.File]::WriteAllText($temporary, $Text, (New-Object Text.UTF8Encoding($false)))
        Move-Item -LiteralPath $temporary -Destination $Path -Force
    }
    finally { if (Test-Path -LiteralPath $temporary) { Remove-Item -LiteralPath $temporary -Force } }
}

function Read-JsonFile([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return $null }
    try { Get-Content -LiteralPath $Path -Raw -Encoding UTF8 | ConvertFrom-Json } catch { $null }
}

function Get-TextHash([string]$Text) {
    $sha = [Security.Cryptography.SHA256]::Create()
    try { -join ($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($Text)) | ForEach-Object { $_.ToString('x2') }) }
    finally { $sha.Dispose() }
}

# Create a folder only SYSTEM and administrators can change; users can read it.
function Protect-ManagedDirectory([string]$Path) {
    if (Test-ReparsePoint $Path) { throw "$Path is a link; review it manually." }
    [IO.Directory]::CreateDirectory($Path) | Out-Null
    # S-1-5-18 SYSTEM, S-1-5-32-544 Administrators, S-1-5-11 Authenticated Users.
    $null = & "$env:SystemRoot\System32\icacls.exe" $Path /inheritance:r /grant:r '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' '*S-1-5-11:(OI)(CI)RX'
    if ($LASTEXITCODE -ne 0) { throw "could not protect $Path (icacls exit $LASTEXITCODE)." }
}

# sshd ignores the administrators' key file unless only they and SYSTEM have access.
function Protect-ServerKeyFile([string]$Path) {
    $null = & "$env:SystemRoot\System32\icacls.exe" $Path /inheritance:r /grant:r '*S-1-5-32-544:F' '*S-1-5-18:F'
    if ($LASTEXITCODE -ne 0) { throw "could not set permissions on $Path (icacls exit $LASTEXITCODE)." }
}

# Read one 1Password value. stdout only; op's own error text goes to the terminal.
function Read-OpValue([string]$Reference, [string]$What) {
    if (-not (Get-Command op -ErrorAction SilentlyContinue)) { Stop-Consumer 4 'Unresolved: 1Password CLI (op) is not installed.' }
    $value = (& op read $Reference) -join "`n"
    if ($LASTEXITCODE -ne 0) { Stop-Consumer 4 "Unresolved: could not retrieve $What from 1Password; check sign-in and item access." }
    if (-not $value.Trim()) { Stop-Consumer 4 "Unresolved: $What in 1Password is empty." }
    $value
}

# Run one operation from elevated\ with administrator rights and return
# @{ Code; Message }. The request and the result are files in a fresh temporary
# folder; callers must never put a secret in $Request.
function Invoke-Elevated([string]$Operation, [hashtable]$Request, [string]$Why) {
    $work = Join-Path ([IO.Path]::GetTempPath()) ('mcfg-elevated-' + [guid]::NewGuid().ToString('N'))
    [IO.Directory]::CreateDirectory($work) | Out-Null
    try {
        Write-TextFile (Join-Path $work 'request.json') ($Request | ConvertTo-Json -Depth 6)
        $powershell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
        # A UAC child does not inherit this process's execution policy; pass it on.
        $arguments = '-NoProfile -ExecutionPolicy {0} -File "{1}" -Operation {2} -WorkDirectory "{3}"' -f `
            (Get-ExecutionPolicy), (Join-Path $PSScriptRoot 'elevated.ps1'), $Operation, $work
        if (Test-Elevated) {
            # For example an administrator's SSH session, where UAC cannot appear.
            $process = Start-Process -FilePath $powershell -ArgumentList $arguments -NoNewWindow -Wait -PassThru
        }
        else {
            Write-Host "$Why Approve the administrator (UAC) prompt."
            try { $process = Start-Process -FilePath $powershell -ArgumentList $arguments -Verb RunAs -Wait -PassThru }
            catch { return @{ Code = 4; Message = "elevation was declined or failed ($($_.Exception.Message))." } }
        }
        $result = Read-JsonFile (Join-Path $work 'result.json')
        if (-not $result) { return @{ Code = 1; Message = "the elevated $Operation step ended without a result (exit $($process.ExitCode))." } }
        return @{ Code = [int]$result.Code; Message = [string]$result.Message }
    }
    finally { Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue }
}

function Stop-WithResult([hashtable]$Result) {
    $prefix = switch ($Result.Code) { 0 { '' } 5 { 'Drift: ' } default { 'Unresolved: ' } }
    Stop-Consumer $Result.Code ($prefix + $Result.Message)
}
