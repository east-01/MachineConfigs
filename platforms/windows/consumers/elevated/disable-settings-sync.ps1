param([Parameter(Mandatory = $true)]$Request)
$key = 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\SettingSync'
$policies = [ordered]@{
    DisableSettingSync = 2
    DisableSettingSyncUserOverride = 1
    DisableApplicationSettingSync = 2
    DisableApplicationSettingSyncUserOverride = 1
    DisableAppSyncSettingSync = 2
    DisableAppSyncSettingSyncUserOverride = 1
}
try {
    $null = New-Item -Path $key -Force
    foreach ($policy in $policies.GetEnumerator()) {
        $null = New-ItemProperty -LiteralPath $key -Name $policy.Key -Value $policy.Value -PropertyType DWord -Force
    }
    $current = Get-ItemProperty -LiteralPath $key
    foreach ($policy in $policies.GetEnumerator()) {
        $property = $current.PSObject.Properties[$policy.Key]
        if (-not $property -or [int]$property.Value -ne $policy.Value) {
            return @{ Code = 1; Message = "Windows did not keep policy $($policy.Key)." }
        }
    }
    return @{ Code = 0; Message = 'Windows settings synchronization disabled.' }
}
catch { return @{ Code = 1; Message = "Could not set settings-sync policies: $($_.Exception.Message)" } }
