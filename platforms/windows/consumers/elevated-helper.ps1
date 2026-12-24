# The elevated helper: one UAC prompt per run. docs/specs/unattended-apply.md.
#
# The adapter starts this through a short inline command that checks this
# file's SHA-256, so it is never started with -File. It then runs only from a
# copy that just administrators and SYSTEM can write, takes fixed arguments
# only from the copied plan, and exits when the runner does. It never prompts.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$Root,
    [Parameter(Mandatory = $true)][ValidatePattern('^[0-9a-fA-F]{64}$')][string]$ManifestHash,
    [Parameter(Mandatory = $true)][string]$SessionFile,
    [Parameter(Mandatory = $true)][int]$RunnerPid,
    [Parameter(Mandatory = $true)][ValidateSet('apply', 'export')][string]$Mode
)
$ErrorActionPreference = 'Stop'

# The environment comes from the user, who could have pointed any of it at a
# folder they can write. Take it from Windows instead.
function Initialize-HelperEnvironment {
    $system = [Environment]::SystemDirectory
    $windows = [IO.Path]::GetDirectoryName($system)
    $drive = [IO.Path]::GetPathRoot($system).TrimEnd('\')
    $machine = [Microsoft.Win32.RegistryKey]::OpenBaseKey('LocalMachine', 'Registry64')
    $profiles = $machine.OpenSubKey('SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList')
    $current = $machine.OpenSubKey('SOFTWARE\Microsoft\Windows\CurrentVersion')
    $programData = ([string]$profiles.GetValue('ProgramData', $null, 'DoNotExpandEnvironmentNames')) -replace '%SystemDrive%', $drive
    $programFiles = [string]$current.GetValue('ProgramFilesDir')
    if ($programData -notmatch '^[A-Za-z]:\\[^%]+$' -or $programFiles -notmatch '^[A-Za-z]:\\[^%]+$') { throw 'Windows folders could not be resolved.' }

    $env:SystemRoot = $windows
    $env:windir = $windows
    $env:SystemDrive = $drive
    $env:ProgramData = $programData
    $env:ALLUSERSPROFILE = $programData
    $env:ProgramFiles = $programFiles
    ${env:ProgramFiles(x86)} = [string]$current.GetValue('ProgramFilesDir (x86)')
    $env:ComSpec = "$system\cmd.exe"
    $env:PATHEXT = '.COM;.EXE;.BAT;.CMD'
    $env:ChocolateyInstall = "$programData\chocolatey"
    $env:PATH = "$system;$windows;$system\Wbem;$system\WindowsPowerShell\v1.0;$system\OpenSSH"
    $env:PSModulePath = "$system\WindowsPowerShell\v1.0\Modules;$programFiles\WindowsPowerShell\Modules"
    # An allowlist: anything else could steer what runs here (profilers, proxies, caches).
    $keep = @('ALLUSERSPROFILE', 'APPDATA', 'ChocolateyInstall', 'CommonProgramFiles', 'CommonProgramFiles(x86)',
        'CommonProgramW6432', 'COMPUTERNAME', 'ComSpec', 'HOMEDRIVE', 'HOMEPATH', 'LOCALAPPDATA', 'NUMBER_OF_PROCESSORS',
        'OS', 'PATH', 'PATHEXT', 'PROCESSOR_ARCHITECTURE', 'PROCESSOR_ARCHITEW6432', 'PROCESSOR_IDENTIFIER',
        'PROCESSOR_LEVEL', 'PROCESSOR_REVISION', 'ProgramData', 'ProgramFiles', 'ProgramFiles(x86)', 'ProgramW6432',
        'PSExecutionPolicyPreference', 'PSModulePath', 'SystemDrive', 'SystemRoot', 'TEMP', 'TMP', 'USERDOMAIN', 'USERNAME', 'USERPROFILE', 'windir')
    foreach ($name in @([Environment]::GetEnvironmentVariables('Process').Keys)) {
        if ($name -notin $keep) { [Environment]::SetEnvironmentVariable($name, $null, 'Process') }
    }
    $env:PSModuleAnalysisCachePath = 'NUL'
    # How PowerShell carries -ExecutionPolicy; without it the copied scripts would not load.
    $env:PSExecutionPolicyPreference = 'RemoteSigned'
    $env:ProgramW6432 = $programFiles
    $env:CommonProgramFiles = "$programFiles\Common Files"
}

function New-SnapshotFolder {
    $path = Join-Path $env:ProgramData ('MachineConfigs-helper-' + [guid]::NewGuid().ToString('N'))
    if ([IO.Directory]::Exists($path)) { throw 'the snapshot folder already exists.' }
    $acl = New-Object Security.AccessControl.DirectorySecurity
    $acl.SetAccessRuleProtection($true, $false)
    $administrators = New-Object Security.Principal.SecurityIdentifier 'S-1-5-32-544'
    $acl.SetOwner($administrators)
    foreach ($sid in $administrators, (New-Object Security.Principal.SecurityIdentifier 'S-1-5-18')) {
        $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule(
                    $sid, 'FullControl', 'ContainerInherit, ObjectInherit', 'None', 'Allow')))
    }
    # The folder is never writable by others, not even for a moment.
    [IO.Directory]::CreateDirectory($path, $acl) | Out-Null
    if ([IO.Directory]::GetAccessControl($path).GetOwner([Security.Principal.SecurityIdentifier]).Value -ne 'S-1-5-32-544') {
        throw 'the snapshot folder is not owned by Administrators.'
    }
    $path
}

function Get-Sha256([byte[]]$Bytes) {
    $sha = [Security.Cryptography.SHA256]::Create()
    try { [BitConverter]::ToString($sha.ComputeHash($Bytes)).Replace('-', '') } finally { $sha.Dispose() }
}

function Get-RunnerSid([int]$Id) {
    $owner = Get-CimInstance -ClassName Win32_Process -Filter "ProcessId=$Id" | Invoke-CimMethod -MethodName GetOwnerSid
    if ($owner.ReturnValue -ne 0 -or $owner.Sid -notmatch '^S-1-[0-9-]+$') { throw 'the runner''s user could not be determined.' }
    $owner.Sid
}

function New-HelperPipe([string]$Name, [string]$UserSid) {
    $security = New-Object IO.Pipes.PipeSecurity
    $grants = @{ 'S-1-5-18' = 'FullControl'; 'S-1-5-32-544' = 'FullControl' }
    $grants[$UserSid] = 'ReadWrite'
    foreach ($sid in $grants.Keys) {
        $security.AddAccessRule((New-Object IO.Pipes.PipeAccessRule(
                    (New-Object Security.Principal.SecurityIdentifier $sid),
                    [IO.Pipes.PipeAccessRights]$grants[$sid], [Security.AccessControl.AccessControlType]::Allow)))
    }
    # One instance, kept for the whole run, so the name is never free to take.
    New-Object IO.Pipes.NamedPipeServerStream($Name, [IO.Pipes.PipeDirection]::InOut, 1,
        [IO.Pipes.PipeTransmissionMode]::Byte, [IO.Pipes.PipeOptions]::Asynchronous, 65536, 65536, $security)
}

function Read-RequestLine($Pipe) {
    $received = New-Object IO.MemoryStream
    $buffer = New-Object byte[] 8192
    # For the whole request: a trickle must not hold the only instance.
    $deadline = [DateTime]::UtcNow.AddSeconds(10)
    while ($received.Length -lt 1048576) {
        $left = [int]($deadline - [DateTime]::UtcNow).TotalMilliseconds
        if ($left -le 0) { return $null }
        $reading = $Pipe.ReadAsync($buffer, 0, $buffer.Length)
        if (-not $reading.Wait($left) -or $reading.Result -le 0) { return $null }
        $received.Write($buffer, 0, $reading.Result)
        if ($buffer[$reading.Result - 1] -eq 10) { return [Text.Encoding]::UTF8.GetString($received.ToArray()).Trim() }
    }
    $null
}

# A client that connects and leaves before the wait begins leaves the pipe in a
# state where .NET refuses both to wait and to Disconnect; only Windows' own
# disconnect clears it. Without this the helper never answers again.
function Reset-Pipe($Pipe) {
    try {
        $Pipe.Disconnect()
        return
    }
    catch { }
    try { $null = [MachineConfigs.PipeControl]::DisconnectNamedPipe($Pipe.SafePipeHandle.DangerousGetHandle()) } catch { }
}

# Never WaitForPipeDrain: a client that doesn't read would block it for good.
function Send-Response($Pipe, $Response) {
    $bytes = [Text.Encoding]::UTF8.GetBytes(($Response | ConvertTo-Json -Depth 6 -Compress) + "`n")
    if (-not $Pipe.WriteAsync($bytes, 0, $bytes.Length).Wait(5000)) { return }
    # The client closes once it has read; disconnecting sooner would discard the response.
    try { $null = $Pipe.ReadAsync((New-Object byte[] 1), 0, 1).Wait(5000) } catch { }
}

Initialize-HelperEnvironment
$runner = [Diagnostics.Process]::GetProcessById($RunnerPid)
$null = $runner.Handle  # held, so a reused process ID is never mistaken for the runner
$userSid = Get-RunnerSid $RunnerPid

$manifestBytes = [IO.File]::ReadAllBytes((Join-Path $Root 'BUILD-MANIFEST.json'))
if ((Get-Sha256 $manifestBytes) -ne $ManifestHash) { exit 9 }
$manifest = ConvertFrom-Json ([Text.Encoding]::UTF8.GetString($manifestBytes))
$expected = @{}
foreach ($entry in $manifest.files) { $expected[[string]$entry.path] = [string]$entry.sha256 }

function Read-ApprovedFile([string]$Relative) {
    if (-not $expected.ContainsKey($Relative) -or $Relative -match '(^|/)\.\.?(/|$)|\\|:|^/') { throw "$Relative is not in the approved bundle." }
    $bytes = [IO.File]::ReadAllBytes((Join-Path $Root $Relative.Replace('/', '\')))
    if ((Get-Sha256 $bytes) -ne $expected[$Relative]) { throw "$Relative differs from the approved bundle." }
    , $bytes
}

$snapshot = New-SnapshotFolder
$pipe = $null
try {
    foreach ($relative in @($expected.Keys)) {
        if ($relative -cne 'execution-plan.json' -and $relative -cnotmatch '^platforms/windows/(consumers|wireguard)/') { continue }
        $bytes = Read-ApprovedFile $relative
        $target = Join-Path $snapshot $relative.Replace('/', '\')
        [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($target)) | Out-Null
        [IO.File]::WriteAllBytes($target, $bytes)
    }
    # Compilers and installers write to TEMP; the user's is writable by the user.
    $env:TEMP = [IO.Directory]::CreateDirectory((Join-Path $snapshot 'temp')).FullName
    $env:TMP = $env:TEMP
    [IO.Directory]::SetCurrentDirectory($snapshot)
    # Compiled into the snapshot's temp folder, which users can't write.
    Add-Type -Namespace MachineConfigs -Name PipeControl -MemberDefinition @'
[System.Runtime.InteropServices.DllImport("kernel32.dll", SetLastError = true)]
public static extern bool DisconnectNamedPipe(System.IntPtr pipe);
'@

    $plan = ConvertFrom-Json ([IO.File]::ReadAllText((Join-Path $snapshot 'execution-plan.json')))
    # Exported keys are read now and kept in memory; the bundle is not read again.
    $restores = @{}
    foreach ($planned in $plan.nodes) {
        if ($planned.kind -cne 'wireguard-client-tunnel' -or @($planned.args).Count -lt 9 -or -not $planned.export.private_key) { continue }
        $prefix = [string]$planned.args[8]
        $recordPath = "$prefix/$($planned.args[0]).client.json"
        $keyPath = "$prefix/$($planned.export.private_key)"
        if ($expected.ContainsKey($recordPath) -and $expected.ContainsKey($keyPath)) {
            $restores[$prefix] = @{
                Record = [Text.Encoding]::UTF8.GetString((Read-ApprovedFile $recordPath))
                Key    = [Text.Encoding]::UTF8.GetString((Read-ApprovedFile $keyPath)).Trim()
            }
        }
    }
    $restore = {
        param($BundlePath, $Tunnel, $Node)
        if (-not $restores.ContainsKey($BundlePath)) { throw 'the approved bundle holds no exported tunnel key.' }
        $restores[$BundlePath]
    }

    $consumers = Join-Path $snapshot 'platforms\windows\consumers'
    . (Join-Path $consumers 'lib.ps1')
    . (Join-Path $consumers 'elevated-lib.ps1')

    $session = ConvertFrom-Json ([IO.File]::ReadAllText($SessionFile))
    $name, $token = [string]$session.pipe, [string]$session.token
    if ($name -cnotmatch '^mcfg-[0-9a-f]{32}$' -or $token -cnotmatch '^[0-9a-f]{64}$') { throw 'invalid session.' }
    $pipe = New-HelperPipe $name $userSid
    $attendedOpen = $true
    $state = @{}
    $serving = $true

    while ($serving) {
        try { $waiting = $pipe.BeginWaitForConnection($null, $null) }
        catch {
            # A client that connected and left before the wait began.
            Reset-Pipe $pipe
            if ($runner.HasExited) { break }
            Start-Sleep -Milliseconds 100
            continue
        }
        # No idle timeout: an hour of downloads may come before the next request.
        while (-not $waiting.AsyncWaitHandle.WaitOne(1000)) {
            if ($runner.HasExited) { $serving = $false; break }
        }
        if (-not $serving) { break }
        try {
            $pipe.EndWaitForConnection($waiting)
            $line = Read-RequestLine $pipe
            if (-not $line) { continue }
            $response = @{ Code = 2; Message = 'refused.' }
            try {
                $received = ConvertFrom-Json $line
                if ([string]$received.token -cne $token) { throw 'invalid token.' }
                switch -CaseSensitive ([string]$received.operation) {
                    'ping' { $response = @{ Code = 0; Message = 'ready' } }
                    'close-attended' {
                        # One way: nothing can open it again.
                        $attendedOpen = $false
                        $state.Clear()
                        $response = @{ Code = 0; Message = 'closed' }
                    }
                    'shutdown' {
                        $serving = $false
                        $response = @{ Code = 0; Message = 'bye' }
                    }
                    default {
                        $operation = [string]$received.operation
                        $request = Resolve-ElevatedRequest -Plan $plan -NodeId ([string]$received.node) -Operation $operation `
                            -Values $received.values -Mode $Mode -AttendedOpen $attendedOpen -UserSid $userSid -Restore $restore
                        $response = Invoke-ElevatedOperation $consumers $operation $request $state
                    }
                }
            }
            catch { $response = @{ Code = 2; Message = "the elevated helper refused: $($_.Exception.Message)" } }
            Send-Response $pipe $response
        }
        catch { }  # a client that went away must not end the run's helper
        finally { Reset-Pipe $pipe }
    }
}
finally {
    if ($pipe) { $pipe.Dispose() }
    [IO.Directory]::SetCurrentDirectory([Environment]::SystemDirectory)
    Remove-Item -LiteralPath $snapshot -Recurse -Force -ErrorAction SilentlyContinue
}
