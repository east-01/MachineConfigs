# Path guards for application-owned Include blocks, loaders and known_hosts.
function Assert-SafeDirectory([string]$Path) {
    $pathToCheck = [IO.Path]::GetFullPath($Path)
    while ($pathToCheck) {
        $item = Get-Item -LiteralPath $pathToCheck -Force -ErrorAction SilentlyContinue
        if ($item -and ((($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) -or -not $item.PSIsContainer)) {
            Stop-Consumer 5 "Drift: unsafe managed directory $pathToCheck; review manually."
        }
        $pathToCheck = Split-Path -Parent $pathToCheck
    }
}
function Assert-SafeFile([string]$Path) {
    Assert-SafeDirectory (Split-Path -Parent $Path)
    $item = Get-Item -LiteralPath $Path -Force -ErrorAction SilentlyContinue
    if ($item -and ($item.PSIsContainer -or (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0))) {
        Stop-Consumer 5 "Drift: non-regular or linked file $Path; review manually."
    }
}
