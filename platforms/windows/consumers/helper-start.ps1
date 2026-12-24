#requires -Version 5.1
# Show the run's one UAC prompt and print the helper's process ID.
# The elevated command line is built by the adapter (runner side, unelevated).
[CmdletBinding()]
param([Parameter(Mandatory = $true)][string]$ArgumentsBase64)
$ErrorActionPreference = 'Stop'
# cmd clears what .NET would read at startup, then starts PowerShell (helper.py).
$shell = Join-Path ([Environment]::SystemDirectory) 'cmd.exe'
$arguments = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($ArgumentsBase64))
try {
    $process = Start-Process -FilePath $shell -ArgumentList $arguments -Verb RunAs -WindowStyle Hidden -PassThru
    [Console]::Out.WriteLine($process.Id)
    exit 0
}
catch {
    [Console]::Error.WriteLine("Administrator approval was declined or failed: $($_.Exception.Message)")
    exit 6
}
