# Desktop and system

## App pins

`desktop.pinned-apps` sets the exact app order on the macOS Dock or Windows taskbar and Start menu. Under the ID in `configuration_settings`, provide at least one nonempty, ordered list of unique IDs:

- `taskbar`: macOS Dock or Windows taskbar.
- `start_menu`: Windows Start menu.

Use apps that have a launch target on the selected OS. Packages in a list must already be selected. Built-in apps join automatically: `os.file-explorer` (Windows), `os.system-settings` (macOS/Windows), and `os.terminal` (macOS/Windows). Apps omitted from a managed list are unpinned. See [pinned apps](../specs/pinned-apps.md).

## Power and Windows setup

## Windows personalization

| Configuration ID | Behavior and options |
|---|---|
| `desktop.system-theme` | Sets the current user's Windows system UI to `dark` or `light`; app theme is not changed. |
| `desktop.taskbar-settings` | Sets taskbar Search to `hide`, and Widgets/Resume to booleans. Changes are user-scoped; sign out and back in if Explorer does not update immediately. |

Select either configuration explicitly. See [Windows personalization and trusted networks](../specs/windows-personalization-and-trusted-networks.md) for implementation details and limitations.

## Trusted Windows networks

`network.private-connection` sets only profile-configured exact Windows network matches to Private. Configure `trusted_networks` under that ID with `profile_name`, `interface_alias`, and strict IPv4 `ipv4_subnet` for each trusted connection. Unmatched networks are reported and left unchanged. `smb.storage` requires this check on Windows.

| Configuration ID | Platform | Behavior and options |
|---|---|---|
| `power.always-on` | macOS, Windows | Keeps the machine awake. Override `settings` to replace the defaults. On macOS: `sleep`, `displaysleep`, and `disksleep` are minutes (0 disables the timer); `womp`, `autorestart`, `powernap`, and `tcpkeepalive` are toggles (`0`/`1`). Defaults: `sleep: 0`, `womp: 1`, `autorestart: 1`. On Windows: `sleep`, `hibernate`, and `displaysleep` are plugged-in minutes (0 means never); defaults: `sleep: 0`, `hibernate: 0`. Configure Windows wake-on-LAN and power-loss restart in firmware. |
| `windows.strip-onedrive` | Windows | Uninstalls OneDrive, blocks sync, and moves redirected user folders under `%USERPROFILE%\OneDriveOld` without overwriting existing destinations. Selecting this feature authorizes removal. No settings. |
| `windows.disable-settings-sync` | Windows | Disables Remember my preferences, application settings, and application list synchronization by machine policy. Requires elevation. No settings. |
| `windows.wsl` | Windows | Enables WSL 2; joins automatically for packages that require it. Reboot if requested. Select `package.wsl-ubuntu` separately for Ubuntu and complete its first launch manually. No settings. |

The `windows-base` group selects `windows.strip-onedrive`, `windows.disable-settings-sync`, and `windows.powershell-execution-policy`. See [Windows setup](../specs/windows-target.md).
