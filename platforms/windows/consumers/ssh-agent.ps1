# Start the current user's OpenSSH agent and interactively load the selected key.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][ValidateSet('apply', 'verify')][string]$Mode,
    [Parameter(Mandatory = $true)][string]$ConfigId,
    [Parameter(Mandatory = $true)][ValidatePattern('^[A-Za-z0-9_-]+$')][string]$Identity
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'lib.ps1')
trap { Stop-Consumer 1 "Could not process ${ConfigId}: $($_.Exception.Message)" }
$key = Join-Path (Join-Path $env:USERPROFILE '.ssh') $Identity
if (-not (Test-Path -LiteralPath $key -PathType Leaf)) {
    Stop-Consumer 4 'Unresolved: SSH identity is not installed; resolve ssh.identity first.'
}
if (-not (Get-Command ssh-add.exe -ErrorAction SilentlyContinue)) {
    Stop-Consumer 4 'Unresolved: Windows OpenSSH Client (ssh-add) is not available.'
}
$service = Get-Service -Name ssh-agent -ErrorAction SilentlyContinue
if (-not $service) { Stop-Consumer 4 'Unresolved: Windows OpenSSH Authentication Agent service is unavailable.' }
$wanted = (& ssh-keygen.exe -lf "$key.pub" 2>$null) -join "`n"
if ($LASTEXITCODE -ne 0 -or -not $wanted) { Stop-Consumer 4 'Unresolved: could not read the installed public-key fingerprint.' }
$fingerprint = ($wanted -split '\s+')[1]
if ($Mode -eq 'verify') {
    if ($service.Status -ne 'Running') { Stop-Consumer 4 'Missing: ssh-agent service is not running.' }
    $loaded = (& ssh-add.exe -l 2>$null) -join "`n"
    if ($LASTEXITCODE -ne 0 -or -not $loaded -or $loaded -notmatch [regex]::Escape($fingerprint)) {
        Stop-Consumer 4 'Missing: the configured SSH identity is not loaded in the agent.'
    }
    Stop-Consumer 0 "Verified $ConfigId service and loaded identity (fingerprints not displayed)."
}
if ($service.Status -ne 'Running') {
    try {
        if ($service.StartType -eq 'Disabled') {
            $result = Invoke-Elevated 'ssh-agent-service' @{} 'Enabling and starting the Windows OpenSSH Authentication Agent.'
            if ($result.Code -ne 0) { Stop-WithResult $result }
        } else {
            Start-Service -Name ssh-agent
        }
    } catch { Stop-Consumer 4 'Unresolved: could not start ssh-agent; check the service and required authorization.' }
}
$loaded = (& ssh-add.exe -l 2>$null) -join "`n"
if ($LASTEXITCODE -eq 0 -and $loaded) {
    # Do not assume a different loaded key satisfies this configuration.
    if ($loaded -match [regex]::Escape($fingerprint)) {
        Stop-Consumer 0 "Verified $ConfigId identity already loaded."
    }
}
& ssh-add.exe $key
if ($LASTEXITCODE -ne 0) {
    Stop-Consumer 4 'Unresolved: ssh-add did not load the key. If it is passphrase-protected, complete the interactive unlock prompt and retry.'
}
Stop-Consumer 0 "Started ssh-agent and loaded $ConfigId identity."
