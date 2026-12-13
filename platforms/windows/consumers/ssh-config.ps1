#requires -Version 5.1
# Managed OpenSSH client fragment plus one Include line, as on macOS.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][ValidateSet('apply', 'verify')][string]$Mode,
    [Parameter(Mandatory = $true)][string]$ConfigId,
    [Parameter(Mandatory = $true)][string]$Source,
    [string]$SshDirectory = (Join-Path $env:USERPROFILE '.ssh')
)
. (Join-Path $PSScriptRoot 'lib.ps1')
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

foreach ($path in $SshDirectory, $fragmentDirectory, $fragment, $config) {
    if (Test-ReparsePoint $path) { Stop-Consumer 5 "Drift: $path is a link; review it manually." }
}
foreach ($path in $fragment, $config) {
    if (Test-Path -LiteralPath $path -PathType Container) { Stop-Consumer 5 "Drift: $path is not a regular file." }
}
$haveFragment = Test-Path -LiteralPath $fragment
if ($haveFragment) {
    $current = [IO.File]::ReadAllText($fragment)
    if (($current -split "\r?\n")[0] -ne $header) { Stop-Consumer 5 "Drift: an unmanaged file occupies the $ConfigId fragment path." }
    if ($current -cne $desired) { Stop-Consumer 5 "Drift: $ConfigId fragment differs from the bundled source; review and remove it to reinstall." }
}
$configText = if (Test-Path -LiteralPath $config) { [IO.File]::ReadAllText($config) } else { '' }
$lines = $configText -split "\r?\n"
$included = $lines -ccontains $include
if (-not $included -and $lines -ccontains $begin) { Stop-Consumer 5 'Drift: the managed Include block in ~/.ssh/config was modified.' }

if ($Mode -eq 'verify') {
    if (-not $haveFragment) { Stop-Consumer 4 "Missing: $ConfigId fragment is not installed." }
    if (-not $included) { Stop-Consumer 4 'Missing: ~/.ssh/config does not include the managed fragment.' }
    Stop-Consumer 0 "Verified $ConfigId managed SSH config (contents not displayed)."
}
[IO.Directory]::CreateDirectory($fragmentDirectory) | Out-Null
if (-not $haveFragment) { Write-TextFile $fragment $desired }
if (-not $included) {
    # First, so that host blocks already in the file cannot swallow it.
    $newline = if ($configText.Contains("`r`n")) { "`r`n" } else { "`n" }
    $block = ($begin, $include, $end -join $newline) + $newline
    if ($configText) { $block += $newline }
    Write-TextFile $config ($block + $configText)
}
Stop-Consumer 0 "Installed $ConfigId managed SSH config (contents not displayed)."
