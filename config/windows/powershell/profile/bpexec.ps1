# Runs a PowerShell script in a child Windows PowerShell process.
# NOTE: -ExecutionPolicy Bypass applies to that process; review before selecting.
function bpexec {
    param(
        [Parameter(Mandatory = $true, Position = 0)]
        [string]$FilePath,

        [Parameter(ValueFromRemainingArguments = $true)]
        $ScriptArgs
    )

    powershell.exe -ExecutionPolicy Bypass -File $FilePath @ScriptArgs
}
