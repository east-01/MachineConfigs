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
installations include `windows-base` (which removes OneDrive, disables Windows
settings synchronization, and configures PowerShell execution policy).
`winvm-lean` keeps the full VM profile's configurations while limiting direct
package groups to core, development, and Windows essentials; packages required
by retained configurations (such as Unison and WireGuard) remain selected.
A test profile uses `test_profile_for` (one ID or a list), selects only those
IDs plus their requirements, and skips baseline groups. `mini` tests remote
shutdown and terminal-tab identity; `desktop` tests terminal-tab identity.
See [Remote shutdown](../docs/specs/remote-shutdown.md) and
[Terminal tab identity](../docs/specs/terminal-tab-identity.md).
Enrollment binding remains intentionally unset pending an operator decision.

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
