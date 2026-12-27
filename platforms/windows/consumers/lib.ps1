#requires -Version 5.1
# Shared helpers for the Windows consumers. Dot-source it.
# Exit-code contract: 0 converged, 2 usage, 3 unsupported, 4 missing (apply
# would fix), 5 drift (apply refuses; review manually), 6 skipped (needed
# approval this run did not have), other values: failure.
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

# %ProgramData% lets every user create folders, and whoever creates one owns it
# and can always change its permissions. Elevated steps therefore check.
$script:TrustedOwners = @('S-1-5-18', 'S-1-5-32-544',
    'S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464')  # SYSTEM, Administrators, TrustedInstaller

# Why an elevated step must not use this path, or nothing (also when it is absent).
#   -OwnerOnly: for a folder whose permissions are about to be replaced
function Get-UntrustedReason([string]$Path, [switch]$OwnerOnly) {
    $directory = [IO.Directory]::Exists($Path)
    if (-not $directory -and -not [IO.File]::Exists($Path)) { return }
    if (([IO.File]::GetAttributes($Path) -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
        return "$Path is a link; review it manually."
    }
    $acl = if ($directory) { [IO.Directory]::GetAccessControl($Path) } else { [IO.File]::GetAccessControl($Path) }
    $owner = $acl.GetOwner([Security.Principal.SecurityIdentifier]).Value
    if ($owner -notin $TrustedOwners) {
        return "$Path is not owned by administrators ($owner), so another program could control it; review it manually."
    }
    if ($OwnerOnly) { return }
    # Write, append, delete, change permissions or owner, and their generic forms.
    $writes = 0x2 -bor 0x4 -bor 0x10 -bor 0x40 -bor 0x100 -bor 0x10000 -bor 0x40000 -bor 0x80000 -bor 0x40000000 -bor 0x10000000
    foreach ($rule in $acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier])) {
        if ([string]$rule.AccessControlType -ne 'Allow' -or $rule.IdentityReference.Value -in $TrustedOwners) { continue }
        # An inherit-only entry applies to children, which are checked themselves.
        if (([int]$rule.PropagationFlags -band 2) -ne 0) { continue }
        if (([int]$rule.FileSystemRights -band $writes) -ne 0) {
            return "$Path can be changed without administrator rights ($($rule.IdentityReference.Value)); review it manually."
        }
    }
}

function Assert-AdminOnly([string[]]$Paths) {
    foreach ($path in $Paths) {
        $reason = Get-UntrustedReason $path
        if ($reason) { throw $reason }
    }
}

function New-AdminOnlyAcl {
    $acl = New-Object Security.AccessControl.DirectorySecurity
    $acl.SetAccessRuleProtection($true, $false)
    $acl.SetOwner((New-Object Security.Principal.SecurityIdentifier 'S-1-5-32-544'))
    $grants = @{ 'S-1-5-18' = 'FullControl'; 'S-1-5-32-544' = 'FullControl'; 'S-1-5-11' = 'ReadAndExecute' }
    foreach ($sid in $grants.Keys) {
        $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule(
                    (New-Object Security.Principal.SecurityIdentifier $sid), [Security.AccessControl.FileSystemRights]$grants[$sid],
                    'ContainerInherit, ObjectInherit', 'None', 'Allow')))
    }
    $acl
}

# Create or repair one folder only SYSTEM and administrators can change; users can read it.
function Protect-Directory([string]$Path) {
    if ([IO.File]::Exists($Path)) { throw "$Path is a file; review it manually." }
    if ([IO.Directory]::Exists($Path)) {
        $reason = Get-UntrustedReason $Path -OwnerOnly
        if ($reason) { throw $reason }
        # Replaces every explicit entry, and stops inheriting "users may create".
        [IO.Directory]::SetAccessControl($Path, (New-AdminOnlyAcl))
    }
    else { [IO.Directory]::CreateDirectory($Path, (New-AdminOnlyAcl)) | Out-Null }
    # Also catches a folder someone created between the check and the creation.
    Assert-AdminOnly $Path
}

# The same for every level from %ProgramData%\MachineConfigs down to $Path.
function Protect-ManagedDirectory([string]$Path) {
    $full = [IO.Path]::GetFullPath($Path).TrimEnd('\')
    $root = [IO.Path]::GetFullPath($ManagedRoot).TrimEnd('\')
    if ($full -ne $root -and -not $full.StartsWith("$root\", 'OrdinalIgnoreCase')) { throw "$Path is outside $root." }
    $current = $root
    Protect-Directory $current
    foreach ($part in @($full.Substring($root.Length) -split '\\' | Where-Object { $_ })) {
        $current = Join-Path $current $part
        Protect-Directory $current
    }
}

# sshd ignores the administrators' key file unless only they and SYSTEM have access.
function Protect-ServerKeyFile([string]$Path) {
    $null = & "$env:SystemRoot\System32\icacls.exe" $Path /inheritance:r /grant:r '*S-1-5-32-544:F' '*S-1-5-18:F'
    if ($LASTEXITCODE -ne 0) { throw "could not set permissions on $Path (icacls exit $LASTEXITCODE)." }
}

# Ask the same runner process that signed in. Requests occur only after the
# consumer's live gates; neither pipe replaces the terminal used by Read-Host.
$script:OpReader = $null
$script:OpWriter = $null
function Read-OpValue([string]$Reference, [string]$What) {
    if ($env:MCFG_OP_REQUEST) {
        try {
            if (-not $script:OpReader) {
                $outPipe = [IO.Pipes.AnonymousPipeClientStream]::new([IO.Pipes.PipeDirection]::Out, $env:MCFG_OP_REQUEST)
                $inPipe = [IO.Pipes.AnonymousPipeClientStream]::new([IO.Pipes.PipeDirection]::In, $env:MCFG_OP_REPLY)
                $script:OpWriter = [IO.StreamWriter]::new($outPipe, [Text.Encoding]::ASCII)
                $script:OpReader = [IO.StreamReader]::new($inPipe, [Text.Encoding]::ASCII)
            }
            $script:OpWriter.WriteLine([Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($Reference)))
            $script:OpWriter.Flush()
            $line = $script:OpReader.ReadLine()
            if ($null -eq $line) { throw 'closed' }
            $value = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($line))
        } catch {
            Stop-Consumer 4 "Unresolved: could not retrieve $What from 1Password; check sign-in and item access."
        }
        if (-not $value.Trim()) { Stop-Consumer 4 "Unresolved: $What in 1Password is empty." }
        return $value
    }
    # Standalone consumer invocations have no runner.
    if (-not (Get-Command op -ErrorAction SilentlyContinue)) { Stop-Consumer 4 'Unresolved: 1Password CLI (op) is not installed.' }
    $value = (& op read $Reference) -join "`n"
    if ($LASTEXITCODE -ne 0) { Stop-Consumer 4 "Unresolved: could not retrieve $What from 1Password; check sign-in and item access." }
    if (-not $value.Trim()) { Stop-Consumer 4 "Unresolved: $What in 1Password is empty." }
    $value
}

# Values that live between two elevated requests in an already elevated session.
$script:ElevatedState = @{}

# Run one allowlisted operation for this plan node (MCFG_NODE) with administrator
# rights and return @{ Code; Message; Data }.
#   the run's helper     through its pipe (MCFG_HELPER names the session file)
#   already elevated     here, for example an administrator's SSH session
#   neither              code 6: it never starts a UAC prompt of its own
# $Values holds only what the plan can't: never a path, never a private key.
function Invoke-Elevated([string]$Operation, [hashtable]$Values, [string]$Why) {
    if ($env:MCFG_HELPER) {
        Write-Host $Why
        return Send-HelperRequest $Operation $Values
    }
    if (-not (Test-Elevated)) {
        $reason = if ($env:MCFG_ELEVATION) { $env:MCFG_ELEVATION } else { 'administrator approval is needed; start it with configuremachine.ps1 -Apply' }
        return @{ Code = 6; Message = "$reason ($Operation)." }
    }
    Write-Host $Why
    try {
        . (Join-Path $PSScriptRoot 'elevated-lib.ps1')
        $root = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..\..'))
        $plan = Read-JsonFile (Join-Path $root 'execution-plan.json')
        if (-not $plan) { throw 'this bundle has no readable execution plan.' }
        $restore = {
            param($BundlePath, $Tunnel, $Node)
            $folder = Join-Path $root ([string]$BundlePath).Replace('/', '\')
            @{
                Record = [IO.File]::ReadAllText((Join-Path $folder "$Tunnel.client.json"))
                Key    = [IO.File]::ReadAllText((Join-Path $folder $Node.export.private_key)).Trim()
            }
        }
        $mode = if ($Operation -eq 'wireguard-export') { 'export' } else { 'apply' }
        $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
        $request = Resolve-ElevatedRequest -Plan $plan -NodeId $env:MCFG_NODE -Operation $Operation -Values $Values `
            -Mode $mode -AttendedOpen $true -UserSid $sid -Restore $restore
        return Invoke-ElevatedOperation $PSScriptRoot $Operation $request $script:ElevatedState
    }
    catch { return @{ Code = 1; Message = "the elevated $Operation step failed: $($_.Exception.Message)" } }
}

function Send-HelperRequest([string]$Operation, [hashtable]$Values) {
    $pipe = $null
    try {
        $session = Read-JsonFile $env:MCFG_HELPER
        if (-not $session) { throw 'its session file is unreadable.' }
        if (-not ('MachineConfigs.PipeServer' -as [type])) {
            Add-Type -Namespace MachineConfigs -Name PipeServer -MemberDefinition @'
[System.Runtime.InteropServices.DllImport("kernel32.dll", SetLastError = true)]
public static extern bool GetNamedPipeServerProcessId(System.IntPtr pipe, out uint processId);
'@
        }
        $pipe = New-Object IO.Pipes.NamedPipeClientStream('.', [string]$session.pipe, [IO.Pipes.PipeDirection]::InOut,
            [IO.Pipes.PipeOptions]::None, [Security.Principal.TokenImpersonationLevel]::Anonymous)
        $pipe.Connect(30000)
        # Not a program that took the name first.
        [uint32]$serverId = 0
        if (-not [MachineConfigs.PipeServer]::GetNamedPipeServerProcessId($pipe.SafePipeHandle.DangerousGetHandle(), [ref]$serverId) -or
            $serverId -ne [uint32]$session.helper_pid) { throw 'the pipe does not belong to this run''s helper.' }
        $message = @{ token = [string]$session.token; node = [string]$env:MCFG_NODE; operation = $Operation; values = $Values }
        $bytes = [Text.Encoding]::UTF8.GetBytes(($message | ConvertTo-Json -Depth 6 -Compress) + "`n")
        $pipe.Write($bytes, 0, $bytes.Length)
        $pipe.Flush()
        $line = (New-Object IO.StreamReader($pipe, [Text.Encoding]::UTF8)).ReadLine()
        if (-not $line) { throw 'it ended without a result.' }
        $answer = ConvertFrom-Json $line
        return @{ Code = [int]$answer.Code; Message = [string]$answer.Message; Data = $answer.Data }
    }
    catch { return @{ Code = 1; Message = "the elevated helper could not run ${Operation}: $($_.Exception.Message)" } }
    finally { if ($pipe) { $pipe.Dispose() } }
}

# For elevated steps: run a program by full path with CreateProcess and stop it,
# with what it started, at the limit. Returns the exit code, or $null at the limit.
# Never through a pipeline: an app the installer starts would hold that pipe open.
function Invoke-TimedProgram([string]$FilePath, [string]$Arguments, [int]$Seconds) {
    $start = New-Object Diagnostics.ProcessStartInfo $FilePath, $Arguments
    $start.UseShellExecute = $false
    $start.RedirectStandardInput = $true
    $program = [Diagnostics.Process]::Start($start)
    try {
        $program.StandardInput.Close()  # a question gets end of input
        if ($program.WaitForExit($Seconds * 1000)) { return $program.ExitCode }
        $stop = New-Object Diagnostics.ProcessStartInfo "$([Environment]::SystemDirectory)\taskkill.exe", "/PID $($program.Id) /T /F"
        $stop.UseShellExecute = $false
        $stop.CreateNoWindow = $true
        $null = [Diagnostics.Process]::Start($stop).WaitForExit(30000)
        return $null
    }
    finally { $program.Dispose() }
}

function Stop-WithResult([hashtable]$Result) {
    # Preserve the helper's package outcome across the stdout/stderr bridge.
    if ($Result.Code -eq 0 -and $Result.Message -in @('already installed', 'installed; restart Windows to finish', 'removed; restart Windows to finish')) {
        [Console]::Error.WriteLine("MCFG package: $($Result.Message)")
    }
    $prefix = switch ($Result.Code) { 0 { '' } 5 { 'Drift: ' } 6 { 'Skipped: ' } default { 'Unresolved: ' } }
    Stop-Consumer $Result.Code ($prefix + $Result.Message)
}
