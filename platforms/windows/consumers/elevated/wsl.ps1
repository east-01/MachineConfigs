param([Parameter(Mandatory = $true)]$Request)
# Turns on the Windows feature and installs WSL. It restarts nothing, and also
# exits with 0 when a restart is still needed; wsl.ps1 checks that afterwards.
$process = Start-Process -FilePath "$env:SystemRoot\System32\wsl.exe" -ArgumentList '--install --no-distribution' -NoNewWindow -PassThru
$null = $process.Handle  # without this, ExitCode stays empty
if (-not $process.WaitForExit(1200000)) { return @{ Code = 4; Message = 'the WSL installation is still running after 20 minutes; let it finish, then run apply again.' } }
if ($process.ExitCode -notin 0, 3010) {
    return @{ Code = 1; Message = "wsl --install --no-distribution failed (exit $($process.ExitCode)). Run it in an administrator PowerShell to see why." }
}
return @{ Code = 0; Message = 'WSL installed.' }
