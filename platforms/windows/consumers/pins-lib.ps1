# Layout files for the taskbar and Start policies, and the policy values.
$PolicyKey = 'Software\Policies\Microsoft\Windows\Explorer'
# surface -> layout file, the policy value naming it, and the DWORDs that enable it
$PinSurfaces = @{
    taskbar    = @{ File = 'taskbar.xml'; Value = 'StartLayoutFile'; Enable = @('LockedStartLayout', 'ReapplyStartLayoutEveryLogon') }
    start_menu = @{ File = 'start.json'; Value = 'ConfigureStartPinsJSON'; Enable = @('ConfigureStartPins') }
}

# "surface:app=type@value" -> objects; throws on anything else.
function ConvertFrom-PinList([string[]]$Pins) {
    foreach ($pin in $Pins) {
        if ($pin -notmatch '^(taskbar|start_menu):([a-z0-9.-]+)=(aumid|link)@(.+)$') { throw "invalid pin '$pin'." }
        [pscustomobject]@{ Surface = $Matches[1]; App = $Matches[2]; Type = $Matches[3]; Value = $Matches[4] }
    }
}

# "!" separates package and app in the ID of a packaged (Store/MSIX) app.
function Get-TaskbarLayout($Pins) {
    $entries = foreach ($pin in $Pins) {
        $value = [Security.SecurityElement]::Escape($pin.Value)
        if ($pin.Type -eq 'link') { "        <taskbar:DesktopApp DesktopApplicationLinkPath=`"$value`"/>" }
        elseif ($pin.Value.Contains('!')) { "        <taskbar:UWA AppUserModelID=`"$value`"/>" }
        else { "        <taskbar:DesktopApp DesktopApplicationID=`"$value`"/>" }
    }
    @'
<?xml version="1.0" encoding="utf-8"?>
<!-- Managed by MachineConfigs; edit the profile instead. -->
<LayoutModificationTemplate xmlns="http://schemas.microsoft.com/Start/2014/LayoutModification" xmlns:defaultlayout="http://schemas.microsoft.com/Start/2014/FullDefaultLayout" xmlns:start="http://schemas.microsoft.com/Start/2014/StartLayout" xmlns:taskbar="http://schemas.microsoft.com/Start/2014/TaskbarLayout" Version="1">
  <CustomTaskbarLayoutCollection PinListPlacement="Replace">
    <defaultlayout:TaskbarLayout>
      <taskbar:TaskbarPinList>
{0}
      </taskbar:TaskbarPinList>
    </defaultlayout:TaskbarLayout>
  </CustomTaskbarLayoutCollection>
</LayoutModificationTemplate>
'@.Replace("`r`n", "`n").Replace('{0}', ($entries -join "`n")) + "`n"
}

function Get-StartLayoutJson($Pins) {
    $list = @(foreach ($pin in $Pins) {
            if ($pin.Type -eq 'link') { @{ desktopAppLink = $pin.Value } }
            elseif ($pin.Value.Contains('!')) { @{ packagedAppId = $pin.Value } }
            else { @{ desktopAppId = $pin.Value } }
        })
    (ConvertTo-Json ([ordered]@{ applyOnce = $false; pinnedList = $list }) -Depth 4 -Compress) + "`n"
}

function Get-PinLayout([string]$Surface, $Pins) {
    $own = @($Pins | Where-Object Surface -EQ $Surface)
    if ($Surface -eq 'taskbar') { Get-TaskbarLayout $own } else { Get-StartLayoutJson $own }
}
