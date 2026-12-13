param([Parameter(Mandatory = $true)]$Request)
. (Join-Path (Split-Path -Parent $PSScriptRoot) 'power-lib.ps1')
$settings = @{}
foreach ($property in $Request.Settings.PSObject.Properties) { $settings[$property.Name] = [int]$property.Value }
foreach ($name in $settings.Keys) { if (-not $PowerNames.Contains($name)) { return @{ Code = 2; Message = "unknown power setting '$name'." } } }
Set-PowerMinutes $settings
foreach ($name in $settings.Keys) {
    if ((Get-PowerMinutes $name) -ne $settings[$name]) { return @{ Code = 1; Message = "Windows did not accept $name=$($settings[$name])." } }
}
return @{ Code = 0; Message = 'power settings applied.' }
