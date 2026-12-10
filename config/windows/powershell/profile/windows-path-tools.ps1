function New-WindowsPathSymlink {
    [CmdletBinding(SupportsShouldProcess)]
    param(
        [Parameter(
            Mandatory,
            ValueFromPipeline,
            ValueFromPipelineByPropertyName
        )]
        [ValidateScript({ Test-Path -LiteralPath $_ })]
        [string[]]$TargetScript,

        [Parameter(Mandatory)]
        [ValidateNotNullOrEmpty()]
        [string]$DestinationPath
    )

    process {
        foreach ($script in $TargetScript) {
            $fileName = Split-Path $script -Leaf
            $resultPath = Join-Path $DestinationPath $fileName

            if (Test-Path -LiteralPath $resultPath) {
                Write-Verbose "Symlink already exists: $resultPath"
                Write-Host "Already linked script $script as $resultPath"
            }
            elseif ($PSCmdlet.ShouldProcess($resultPath, "Create symbolic link to $script")) {
                Write-Host "Writing $script -> $resultPath" -ForegroundColor Cyan
                New-Item -Path $resultPath -ItemType SymbolicLink -Value $script | Out-Null
            }
        }
    }
}
