#requires -Version 5.1
# Managed OpenSSH client fragment plus one Include line, as on macOS.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][ValidateSet('apply', 'verify', 'replace')][string]$Mode,
    [Parameter(Mandatory = $true)][string]$ConfigId,
    [Parameter(Mandatory = $true)][string]$Source,
    [string]$SshDirectory = (Join-Path $env:USERPROFILE '.ssh')
)
. (Join-Path $PSScriptRoot 'lib.ps1')
. (Join-Path $PSScriptRoot 'managed-files.ps1')
trap { Stop-Consumer 1 "Could not process ${ConfigId}: $($_.Exception.Message)" }

$header = '# Managed by MachineConfigs; edit the source payload instead.'
$include = 'Include ~/.ssh/config.d/*.conf'
$begin = '# BEGIN MachineConfigs managed SSH include'
$end = '# END MachineConfigs managed SSH include'
$config = Join-Path $SshDirectory 'config'
$fragmentDirectory = Join-Path $SshDirectory 'config.d'
$fragment = Join-Path $fragmentDirectory 'machineconfigs-extended.conf'
if (-not (Test-Path -LiteralPath $Source -PathType Leaf)) { Stop-Consumer 4 'Unresolved: SSH config source is missing.' }
$desired = $header + "`n" + [IO.File]::ReadAllText($Source)
Assert-SafeDirectory $fragmentDirectory
Assert-SafeFile $config

foreach ($path in $SshDirectory, $fragmentDirectory, $fragment, $config) {
    if (Test-ReparsePoint $path) { Stop-Consumer 5 "Drift: $path is a link; review it manually." }
}
foreach ($path in $fragment, $config) {
    if (Test-Path -LiteralPath $path -PathType Container) { Stop-Consumer 5 "Drift: $path is not a regular file." }
}
$configText = if (Test-Path -LiteralPath $config) { [IO.File]::ReadAllText($config) } else { '' }
$lines = $configText -split "\r?\n"
$included = $lines -ccontains $include
$beginCount = @($lines | Where-Object { $_ -ceq $begin }).Count
$endCount = @($lines | Where-Object { $_ -ceq $end }).Count
if ($beginCount -ne 0 -or $endCount -ne 0) {
    $normalized = $configText -replace "`r`n", "`n"
    $block = ($begin, $include, $end -join "`n")
    if ($beginCount -ne 1 -or $endCount -ne 1 -or -not $normalized.Contains($block + "`n") -and -not $normalized.EndsWith($block)) {
        Stop-Consumer 5 'Drift: the managed Include block in ~/.ssh/config was modified; review manually.'
    }
}

Set-ManagedFile $Mode $fragment ([Text.Encoding]::UTF8.GetBytes($desired))

if ($Mode -eq 'verify') {
    if (-not $included) { Stop-Consumer 4 'Missing: ~/.ssh/config does not include the managed fragment.' }
    Stop-Consumer 0 "Verified $ConfigId managed SSH config (contents not displayed)."
}
[IO.Directory]::CreateDirectory($fragmentDirectory) | Out-Null
if (-not $included) {
    # First, so that host blocks already in the file cannot swallow it.
    $newline = if ($configText.Contains("`r`n")) { "`r`n" } else { "`n" }
    $block = ($begin, $include, $end -join $newline) + $newline
    if ($configText) { $block += $newline }
    Write-TextFile $config ($block + $configText)
}
Stop-Consumer 0 "Installed $ConfigId managed SSH config (contents not displayed)."
