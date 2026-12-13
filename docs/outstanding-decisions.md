# Outstanding administrator decisions

- Review Mack's proposed app list and groups in `profiles/mack.json`.
- Decide approved repository hosting/authentication and enrollment binding method.
- Verify package mappings against current Homebrew metadata; especially RustDesk, Xcode and command-line developer tools.
- Decide whether 1Password CLI is an approved secret reference mechanism; do not put secrets in profiles.
- 1Password over SSH currently uses a full-account password session (in memory, signed out at run end). Decide whether to replace it with a read-only MachineConfigs service account (least privilege, no master password over SSH) — see `docs/specs/execution-pool-and-audit.md`, "1Password over SSH".
- WireGuard: the TalosVPN endpoint, AllowedIPs and switching endpoints are now catalog/profile data (confirmed by the operator, modelled on the Windows scripts). Windows now creates and manages the tunnel. Still open: adopting a tunnel imported by hand (reported as drift today), the trusted-client firewall rule, and a Linux implementation.
- Approve any macOS privacy permissions, firewall changes, disk-encryption policy, preferences, scheduled jobs or remote-access settings individually. The Mack SMB share is selected in its profile; confirm the `smb_storage` 1Password item exists and approve the Keychain/Finder prompt during the first connection.
- Validate all bootstrap and application behavior on Mack.
- Decide whether to harden `sshd_config` (for example disable password authentication once key login is confirmed), and whether to accept FileVault pre-boot unlock after unplanned reboots (the audit now warns when FileVault is on; it is never changed). Remote Login (`ssh.remote-login`) and always-on power settings (`power.always-on`) are now managed; the firewall is reported, not changed.
- Review Mack's example Dock order in `profiles/mack.json` (`desktop.pinned-apps`) before building. The list is exact: `--apply` unpins every app it does not name.
- Review the example taskbar and Start order in `profiles/winvm.json` before building, and confirm the `windows` launch targets on the VM; see `docs/specs/pinned-apps.md`.
- Work through "Needs validation on the VM" in `docs/specs/windows-target.md` during the first Windows run.
- Windows OpenSSH's firewall rule allows Private networks only, and Windows treats the TalosVPN tunnel as Public. Decide whether SSH should be reachable through the tunnel; the firewall is reported, never changed.
- Write Linux consumers and package installation (cataloged, currently UNSUPPORTED).
- Supply missing WinGet export warning source as a file if exact line-level preservation is required; the warning text in the request is summarized/reconciled in `docs/inventory-reconciliation.md`.
