# Profiles

Schema **2** profiles contain machine identity and desired configuration
selections, not provider identifiers or platform code.
`configuration_groups` and `configuration_includes` are additive;
`configuration_excludes` wins over both. A required excluded configuration
is a build error. The former `application_*`, `roles` and `modules` fields
are rejected: packages now use `package.*` configuration IDs.

All selected configurations must have a block for the profile's OS.
Missing-block errors identify selection sources and suggest an exclusion.
An OS block with an unimplemented consumer remains visibly UNSUPPORTED.
Dependencies join through each block's explicit `requires` list.

Mack selects SSH consumers and Bash/Zsh examples. `winvm` selects the
Windows equivalents with `windows-powershell-full-profile`; a smaller
profile may choose `windows-powershell-workstation`. Snippets require
their catalog shell loader. Selecting a loader alone writes an empty loader;
deselected snippet files are retained but not sourced.

On Windows, `identity.hostname` must match the computer name; baseline
installations include `windows-base` (which puts a setup launcher on the desktop,
removes OneDrive and listed apps, disables Windows settings synchronization, and
configures PowerShell execution policy).
A test profile uses `test_profile_for` (one ID or a list), selects only those
IDs plus their requirements, and skips baseline groups. Requirements still
apply: a test profile that selects a PowerShell snippet also selects OneDrive
removal and the execution policy through `shell.powershell-loader`.

This folder holds the active machine profiles (2026-12-16):

- `winvm`: the testing VM, with every Windows configuration except the hardware
  apps it lists in `configuration_excludes` (renamed from `winvm-full`).
- `desktop`: Ethan-Desktop, the physical workstation. It starts from `winvm`'s
  setup plus the hardware apps installed there (Elgato, Streamlabs, G HUB,
  SignalRGB, AMD Software), without NVIDIA Control Panel. App removal is off
  (`remove` empty, `remove_dropped_packages` false) until the first run has been
  reviewed.
  OneDrive is removed there too, like on every Windows profile (operator
  confirmed 2026-12-16, although a OneDrive account is set up on that PC).
  When it is reset: `network.private-connection` expects `TalosVPN 2`, which a
  fresh install will probably call `TalosVPN`. Change `profile_name` then, not
  before: it matches this installation today.
- `laptop` (Ethan-Laptop) and `mini` (Ethan-Mini): the same workstation
  baseline and desktop experience, without desktop-specific hardware packages.
  Each has distinct SSH, WireGuard and Unison export paths. Export the laptop's
  keys before rebuilding it; use `-BeforeExport` when building that export
  bundle, then build the restore bundle after export. See the [Windows runbook](../docs/runbook-windows.md).
- All Windows workstation profiles select the `ssh` group: OpenSSH Server is
  enabled, trusted public keys are installed, and the shared client config is
  managed. This does not add custom hardening directives to `sshd_config`.
- `golth` and `talos` are partial Linux x64 profiles for each machine's
  currently managed ServerBackups state. New timers are included in each
  canonical profile but gated on a successful manual backup and subsequent
  repository check; reapply the same profile after those succeed. See
  [ServerBackups](../docs/features/serverbackups.md).

Earlier profiles (`mack`, `mini`, the old `desktop` test profile,
`desktop-unison`, the original `winvm`, `winvm-lean` and `winvm-smb`) are kept
for reference in `.archive/`; the builder and validator ignore that folder. Test
copies live in `distpy/tests/fixtures/profiles/` (the old `desktop` test profile
as `desktop-tabs`).
The literal `TODO` files are retired placeholders, not profile documents.
See [Remote shutdown](../docs/specs/remote-shutdown.md) and
[Terminal tab identity](../docs/specs/terminal-tab-identity.md).
Enrollment binding remains intentionally unset pending an operator decision.

A profile that selects `export.store` exports before a reset, and sets its own
path for each unique export (`source_path`, or `export_path` for the tunnel):
see [Export](../docs/specs/export.md). Its hostname needs a `machine-secrets`
root in `distpy/source-roots.json`.

`configuration_settings` permits only allowlisted per-kind overrides.
For `desktop.pinned-apps`, set ordered `taskbar` (Dock on macOS) and/or
Windows `start_menu` lists, for example
`["package.firefox", "package.vscode", "os.terminal"]`.
Targets live in catalog `launch:` fields. Pinned packages must already be
selected; pinned OS apps join selection automatically. Pinning never installs.
See [Pinned apps](../docs/specs/pinned-apps.md).

The USB installer installs only the verified bundle, not packages.
See [Catalog format](../docs/specs/catalog-format.md) and
[Package-kind migration](../docs/specs/package-kind-migration.md).
