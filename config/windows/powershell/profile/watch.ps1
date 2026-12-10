# Example: Watch { Get-Date } -Interval 1
function Watch {
    param(
        [scriptblock]$Command,
        [int]$Interval = 2
    )

    while ($true) {
        Clear-Host
        & $Command
        Start-Sleep -Seconds $Interval
    }
}
