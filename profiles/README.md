# Profiles

Profiles contain machine identity and desired selections; they do not duplicate platform code or provider identifiers. Application groups and direct `application_includes` are additive; `application_excludes` win over both. Enrollment binding is intentionally unset pending administrator decision.

Profiles select reusable configuration groups with `configuration_groups`, add individual IDs with `configuration_includes`, and remove selections with `configuration_excludes`; exclusions win over groups and direct includes. Mack explicitly selects SSH consumers and Bash/Zsh profile examples. A future Windows workstation could choose `windows-powershell-workstation`; another Windows profile could choose `windows-powershell-full-profile`. Windows/Linux bundles support profile-snippet consumers only; application and broader system setup remain unsupported. The former `modules` list is removed; modules were not consumed by the selection resolver.

`desktop.pinned-apps` takes its ordered app list from the profile: `configuration_settings` → `desktop.pinned-apps` → `taskbar` (macOS Dock or Windows taskbar) and, on Windows, `start_menu`. Use IDs from `catalog/launch-targets.yaml`. See [Pinned apps](../docs/specs/pinned-apps.md).

Application prerequisites are derived from selected configuration dependencies; profiles should not carry per-application installer switches. The USB installer only installs the verified bundle, not applications.
