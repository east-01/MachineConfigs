# Windows personalization and trusted networks

## Trusted network categories

`network.private-connection` is Windows-only and takes `trusted_networks` from the selected profile. Every entry identifies a connection by exact network profile name, exact adapter alias, and an IPv4 CIDR that must contain an address on that interface. All three checks must match; no match or ambiguous matches are unresolved. Apply elevates only the `Set-NetConnectionProfile` operation and changes only matching categories to Private. Verify is read-only. It never infers trust from current category, connectivity, or a default route. The Windows `smb.storage` configuration depends on this check.

## Current-user personalization

`desktop.taskbar-settings` and `desktop.system-theme` are user-scoped registry settings. They do not change app theme preferences, do not restart Explorer, and report activation restrictions rather than bypassing them. Taskbar changes may require a sign-out/sign-in to be reflected. Registry values are implementation details and may vary across Windows releases; verification reports drift rather than claiming settings that Windows does not expose as configured.
