# Desktop and system

## App pins

`desktop.pinned-apps` sets the exact app order on the macOS Dock or Windows taskbar and Start menu. Under the ID in `configuration_settings`, provide at least one nonempty, ordered list of unique IDs:

- `taskbar`: macOS Dock or Windows taskbar.
- `start_menu`: Windows Start menu.

Use apps that have a launch target on the selected OS. Packages in a list must already be selected. Built-in apps join automatically: `os.file-explorer` (Windows), `os.system-settings` (macOS/Windows), `os.terminal` (macOS/Windows), `os.windows-powershell` (Windows) and `os.remote-desktop` (Windows). Apps omitted from a managed list are unpinned. See [pinned apps](../specs/pinned-apps.md).

## Power and Windows setup

## Windows personalization

The `windows-desktop-experience` group selects the shared desktop personalization and app-pin configurations listed below.

| Configuration ID | Behavior and options |
|---|---|
| `desktop.system-theme` | Sets the current user's Windows system UI to `dark` or `light`; app theme is not changed. |
| `desktop.taskbar-settings` | Sets taskbar Search to `hide`, and Widgets/Resume to booleans. Changes are user-scoped; sign out and back in if Explorer does not update immediately. Windows blocks scripts from changing some of these (such as Widgets); the run then names the switch to change in Settings. |
| `desktop.explorer-pins` | Pins folders to File Explorer's Quick access in the profile's exact order, for example `"folders": ["C:\\", "%USERPROFILE%\\Desktop", "Z:\\"]`. Other pins are unpinned; frequently used folders are left alone, and folders are never moved or deleted. A listed folder that doesn't exist is created by apply; one that can't be created (such as an unmapped drive) is skipped and reported. A drive letter mapped by a selected share (such as `Z:` from `smb.storage`) waits for that mapping. Option: `folders` (required; absolute paths, `%VARIABLES%` allowed). |
| `desktop.wallpaper` | Sets the desktop wallpaper. Options: `image` (required), a file under the build machine's `wallpapers` source root (`Z:\\Pictures\\Wallpapers`), such as `"MountainWorld.jpg"`; `fit`: `fill` (default), `fit`, `stretch`, `center`, `tile` or `span`. Only the named image is bundled. Needs activated Windows. |
| `desktop.setup-launcher` | Legacy opt-in desktop batch file for `-Apply`. New deployments use [mcfg](mcfg.md); existing launchers are left alone. |

Select either configuration explicitly. See [Windows personalization and trusted networks](../specs/windows-personalization-and-trusted-networks.md) for implementation details and limitations.

## Trusted Windows networks

`network.private-connection` sets only profile-configured exact Windows network matches to Private. Configure `trusted_networks` under that ID with `profile_name`, `interface_alias`, and strict IPv4 `ipv4_subnet` for each trusted connection. Unmatched networks are reported and left unchanged. `smb.storage` requires this check on Windows. It runs after the WireGuard tunnel, whose network it matches.

| Configuration ID | Platform | Behavior and options |
|---|---|---|
| `power.always-on` | macOS, Windows | Keeps the machine awake. Override `settings` to replace the defaults. On macOS: `sleep`, `displaysleep`, and `disksleep` are minutes (0 disables the timer); `womp`, `autorestart`, `powernap`, and `tcpkeepalive` are toggles (`0`/`1`). Defaults: `sleep: 0`, `womp: 1`, `autorestart: 1`. On Windows: `sleep`, `hibernate`, and `displaysleep` are plugged-in minutes (0 means never); defaults: `sleep: 0`, `hibernate: 0`. Configure Windows wake-on-LAN and power-loss restart in firmware. |
| `windows.clear-apps` | Windows | Uninstalls OneDrive and blocks sync. Then puts user folders that point into OneDrive or `OneDriveOld` back at their standard places under `%USERPROFILE%`, and archives everything else in `%USERPROFILE%\OneDriveOld`. On a name conflict it asks you to resolve it and press Enter, or press `m` to keep the OneDrive copy in `OneDriveOld`; nothing is overwritten. Then removes the apps listed in `remove` (exact `winget:`, `winget-msstore:` or `chocolatey:` IDs) and, with `remove_dropped_packages: true`, packages MachineConfigs installed that the profile no longer selects. Software that was already installed is never recorded, so only `remove` removes it. Essential runtimes, winget, WSL, Windows Terminal and Python can't be removed. Selecting this feature and listing apps authorizes removal. See [Clearing apps](../specs/clear-apps.md). |
| `windows.disable-settings-sync` | Windows | Disables Remember my preferences, application settings, and application list synchronization by machine policy. Requires elevation. No settings. |
| `windows.wsl` | Windows | Enables WSL 2; joins automatically for packages that require it. Reboot if requested. `package.wsl-ubuntu` installs Ubuntu and sets it as your default, even if Docker registered first. Run `wsl` to create your Linux user, then `mcfg apply -Only package.wsl-ubuntu` to verify. No profile settings. |

The `windows-base` group selects [Windows Terminal](applications.md) (`package.windows-terminal`), [`mcfg.auto-resume`](mcfg.md) (including `mcfg.command`), [`extfd.command`](external-files.md), `windows.clear-apps`, `windows.disable-settings-sync`, and `windows.powershell-execution-policy`. See [Windows setup](../specs/windows-target.md).

## Linux system configuration

Linux profiles can select `managed-file` for root-owned files or
`systemd-units` for bundled unit files. File mode is configurable; unit enablement
and any requested start are explicit. Apply elevates only the individual
operation through sudo. Dry-run never probes; protected audit uses `sudo -n`
and reports unavailable authorization. Install the reviewed, root-owned
[approved release](../specs/extfd.md#linux-approval) before using these operations. See
[Linux system consumers](../specs/linux-system-configuration.md) for drift,
backup, 1Password, and activation semantics.

| Configuration kind | Required settings | Optional settings |
|---|---|---|
| `managed-file` | bundled `source`, absolute `destination` | `mode` (four-digit octal, default `0644`); owner/group are root |
| `managed-directory` | absolute `path` | `mode` (default `0755`), `preserve_permissions` (default false). Metadata only; never deletes children. |
| `systemd-dropins` | `source`, service `templates` | Deploys `machineconfigs-metrics.conf` for each named template. |
| `systemd-units` | bundled unit-directory `source`, `units` | Deploys files only; it does not enable or start them. |
| `systemd-unit-state` | `units` | `enabled` / `disabled` (persistent enablement), `active` (start during apply; runtime state is transient). Unlisted units are untouched. |
