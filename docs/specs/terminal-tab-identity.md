# Windows Terminal tab identity

## Behavior (2026-12-21)

Color identifies the target machine. The local title shows its first three
letters in uppercase and the current folder. SSH replaces the folder with a
leading `↗` and the target ID. Elevation uses Terminal's native shield.

| Session on Ethan-Laptop | Title | Color |
|---|---|---|
| Home | `LAP · ~` | Laptop |
| `C:\Sync\MachineConfigs` | `LAP · MachineConfigs` | Laptop |
| `C:\Sync\MachineConfigs\docs` | `LAP · docs` | Laptop |
| Drive root | `LAP · C:\` | Laptop |
| Non-filesystem location | `LAP` | Laptop |
| `ssh talos` | `↗ TAL` | Talos |
| `ssh elsewhere` | `↗ ELS` | Fallback gray |
| SSH returns, including failure | Current local title | Laptop |

This replaces the 2026-12-11 directory color rules and `ADMIN` prefix.
There is no remote prompt integration or remote directory tracking. A remote
application can still write its own title. Kubernetes context remains outside
the feature because a shared kubeconfig can change across unrelated tabs.

## Configuration and mechanics

Both `windows-powershell-workstation` and `windows-powershell-full-profile`
select two managed snippets in `config/windows/powershell/profile/`:

1. `powershell.terminal-tab-identity-table` (order 80) loads
   `terminal-tab-identity.table.ps1`. `Machines` maps logical names to
   `#RRGGBB`, `Aliases` maps computer names such as `Ethan-Laptop` to
   `laptop`, and `Default.Color` covers unknown or invalid entries.
2. `powershell.terminal-tab-identity` (order 81) loads `terminal-tab-identity.ps1`.
   The existing prompt runs first. At startup and after commands the wrapper
   reads `COMPUTERNAME` and the filesystem location, sending only changes.
   The home path matches case-insensitively. Other paths use the literal
   leaf, including UNC locations. Short machine names keep all their letters.

The local `ssh` function resolves the alias and hostname using `ssh.exe -G`
with the original arguments. The first known name wins, alias first. An
unknown target uses the supplied alias. The wrapper calls `ssh.exe` and
restores the local identity in `finally`, preserving the SSH exit code.
Unresolved commands pass through. Direct `ssh.exe` invocations bypass the
wrapper. The feature is inactive outside Windows Terminal, with redirected
output, and inside inbound SSH sessions.

## Escape sequences

`windows-base` manages `package.windows-terminal` with minimum version
[1.22.11141.0](https://github.com/microsoft/terminal/releases/tag/v1.22.11141.0),
which introduced OSC 104. `os.terminal` remains the pin target.
`OSC 4 ; 264 ; rgb:RR/GG/BB ST` sets the tab background. Returning from SSH
normally writes the local color explicitly. `OSC 104 ; 264 ST` resets the
color when no usable color is configured. PowerShell uses `RawUI.WindowTitle`
and constructs Unicode symbols from character codes for PowerShell 5.1.

The snippets leave Terminal settings untouched. `suppressApplicationTitle`
can hide title updates, and an explicit `--tabColor` or profile `tabColor`
may override the color. See [Terminal discussion 16490](https://github.com/microsoft/terminal/discussions/16490)
and [Console-Docs issue 267](https://github.com/MicrosoftDocs/Console-Docs/issues/267).

## Verification

`distpy/tests/test_terminal_tab_identity.py` uses Windows PowerShell, a fake
SSH client and captured output. For visual verification, open a fresh tab
on the laptop, change from home to MachineConfigs, then a subfolder. Check
that only the folder label changes. Run `ssh talos` and `exit` to check that
the local title and color return. Check elevation using the native shield.

2026-12-21, Windows 11 x64 build 26300: all nine tab tests passed. Both
managed snippets applied and verified on Ethan-Laptop. A fresh PowerShell
process returned `LAP · MachineConfigs` and `rgb:c0/60/7a` after the palette
update. The simulated Talos session switched from blue back to rose. Live tab
rendering and a remote connection were not tested.
