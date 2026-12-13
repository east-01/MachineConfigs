# setting name -> powercfg /query subgroup, setting alias and /change name
$PowerNames = @{
    sleep        = @('SUB_SLEEP', 'STANDBYIDLE', 'standby-timeout-ac')
    hibernate    = @('SUB_SLEEP', 'HIBERNATEIDLE', 'hibernate-timeout-ac')
    displaysleep = @('SUB_VIDEO', 'VIDEOIDLE', 'monitor-timeout-ac')
}

# Plugged-in timeout in minutes, or nothing when Windows does not report it.
# The text is localized, but the last two hex values are always AC then DC.
function Get-PowerMinutes([string]$Name) {
    $ErrorActionPreference = 'Continue'  # 5.1 makes redirected stderr a terminating error
    $group, $alias, $null = $PowerNames[$Name]
    $output = (& powercfg.exe /qh SCHEME_CURRENT $group $alias 2>$null) -join "`n"
    $values = [regex]::Matches($output, '0x([0-9a-fA-F]{8})')
    if ($values.Count -lt 2) { return $null }
    # Rounded up: a 30-second timeout must not read as 0 ("never").
    [int][Math]::Ceiling([Convert]::ToUInt32($values[$values.Count - 2].Groups[1].Value, 16) / 60)
}

function Set-PowerMinutes($Settings) {
    $ErrorActionPreference = 'Continue'
    foreach ($name in $Settings.Keys) { $null = & powercfg.exe /change $PowerNames[$name][2] $Settings[$name] 2>$null }
}
