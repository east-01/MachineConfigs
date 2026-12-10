# Replaces the default history alias with a searchable, numbered history view.
Remove-Item Alias:history
Set-Alias sessionhistory Get-History

function history {
    param(
        [string]$Pattern
    )

    $path = (Get-PSReadLineOption).HistorySavePath
    $lines = Get-Content $path

    if ($Pattern) {
        $lines = $lines | Where-Object { $_ -match $Pattern }
    }

    $lines |
        Select-Object -Unique |
        ForEach-Object -Begin { $i = 1 } {
            "{0,5}: {1}" -f $i++, $_
        }
}
