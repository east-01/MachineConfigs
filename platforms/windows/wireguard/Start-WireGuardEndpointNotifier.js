// Run with wscript.exe so the desktop watcher never needs a visible console.
var shell = new ActiveXObject("WScript.Shell");
var fs = new ActiveXObject("Scripting.FileSystemObject");
var powershell = fs.BuildPath(fs.GetSpecialFolder(1).Path, "WindowsPowerShell\\v1.0\\powershell.exe");
var notifier = fs.BuildPath(fs.GetParentFolderName(WScript.ScriptFullName), "Show-WireGuardEndpointStatus.ps1");
var command = '"' + powershell + '" -NoProfile -NonInteractive -STA -ExecutionPolicy Bypass -File "' + notifier + '" -Watch';

// Hide the child at launch, wait for it, and report its exit code to Task Scheduler.
WScript.Quit(shell.Run(command, 0, true));
