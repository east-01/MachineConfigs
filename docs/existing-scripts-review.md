# Existing Windows scripts review

Reviewed read-only at `Z:\Prog\Scripts` (the source was not modified). The tree contains Windows setup/profile/path/SSH scripts, WireGuard client and endpoint tooling, DNS helper, backup/sleep utilities, Python helpers, and documentation. There is no supplied application export in that directory; the WinGet export is preserved separately from `C:\Users\mulle\apps.json`.

## Reusable requirements and strengths

- `ConfigureWindows.ps1` checks required shared sources before changes, orders setup steps, conditionally configures WireGuard, and reports/skips missing prerequisites.
- `CONFIGURE_WINDOWS.md` documents invocation, scope, execution policy, privilege and recovery. Configuration scripts are intentionally rerunnable.
- `ConfigurationHelpers.ps1` migrates managed PATH/profile entries while preserving unrelated entries.
- SSH setup has explicit ACL handling and include-based configuration, but copies shared configs and prunes obsolete managed copies.
- WireGuard automation is unusually cautious: DNS-driven selection, no action on DNS failure, no stored key/tunnel edits, handshake or transfer-counter verification, cooldown, diagnostics/WhatIf, split system and user tasks, capped logs, and conservative firewall scoping.
- WireGuard diagnostics produce JSON and avoid printing peer secrets. Admin-only firewall and endpoint operations are documented.
- File-share trust is scoped to the user's zone mapping and execution policy itself is not changed.
- Fail-fast baseline behavior and warnings for missing WireGuard are useful; MachineConfigs should instead isolate independent application failures while retaining fatal prerequisite handling.

## Risks/opportunities

- Baseline requires elevation wholesale, although some steps are per-user; new design should elevate narrowly.
- SSH synchronization removes stale cloned files and changes ACLs; MachineConfigs must avoid overwriting user-owned state without explicit ownership/authorization.
- Shared UNC configuration is a live dependency; new repository should support an authenticated checkout and pinned/reviewed source.
- Windows behavior is not portable; preserve semantics, not directory layout or implementation.
- No evidence of credentials/secrets being embedded in reviewed configuration text. Still inspect any private tunnel/profile data separately before import; never commit keys or credentials.
- Existing setup has no unified desired-state catalog, cross-platform profile, structured convergence report, or general dry-run/verification framework.
- DNS helper and networking behavior include environment-specific assumptions. Do not transplant network addresses, firewall rules or VPN behavior to Mack.

Capabilities to consider in later phases: safe PATH/profile migration, SSH client setup with local ownership, diagnostic-first WireGuard configuration and endpoint verification, limited scheduled automation, reporting, and explicit recovery documentation. WireGuard tunnels, firewall rules, DNS and remote-access permissions require administrator-supplied intent and platform-specific security review.
