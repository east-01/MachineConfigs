function Ensure-LineInFile {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)]
        [string]$FilePath,

        [Parameter(Mandatory)]
        [string]$Line,

        [ValidateSet('Top', 'Bottom')]
        [string]$Position = 'Top'
    )

    if (-not (Test-Path -LiteralPath $FilePath)) {
        throw "Can't ensure line in file, file not found: $FilePath"
    }

    $exists = Select-String -SimpleMatch -Pattern $Line -Path $FilePath -Quiet
    if ($exists) {
        Write-Host "Line already present: '$Line'"
        return
    }

    $content = Get-Content -LiteralPath $FilePath
    switch ($Position) {
        'Top'    { $newContent = @($Line) + $content }
        'Bottom' { $newContent = $content + $Line }
    }

    Set-Content -LiteralPath $FilePath -Value $newContent
}
