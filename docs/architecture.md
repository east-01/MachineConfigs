# Architecture decisions

## Configuration format and bootstrap

Use YAML for administrator-edited catalogs and JSON for the Mack profile and preserved WinGet import. YAML has no parser guaranteed on a fresh macOS install, so catalog-reading commands must explicitly require a parser (currently `yq`); do not silently fall back to ad-hoc shell parsing. The configuration runner does not yet resolve YAML catalogs. See `docs/specs/catalog-format.md`.

The intended layers are profiles, shared intent, platform implementations, package providers and an execution framework. Avoid requiring Ansible/Chef/Puppet: the initial shell implementation has no framework dependency, and macOS system settings have distinct authorization semantics.

## Decisions

- Profiles request logical application IDs and groups, never provider package names.
- Profiles state a machine class and optional enrollment binding. Mack's initial binding checks OS, architecture and the model family; hostname is set/validated as a separate step, not trusted as the only identity. No serial/MAC/IP is stored. Enrollment binding remains an administrator decision.
- Reports distinguish package mapping availability from existing app detection. Manual apps are not downloaded arbitrarily.
- Normal runs install only explicitly selected, resolved packages; no upgrades/removals.
- macOS modules are separately selectable. Initial system/preferences/network/security/storage/automation modules are report-only placeholders until explicit desired values are approved.
- Reports avoid command output likely to contain credentials; never dump environment or secret-bearing config.

## macOS testing

Shell syntax/static checks can run off-Mac. Homebrew behavior, Xcode CLT installation, macOS permissions, identity detection and application verification require validation on Mack. Do not infer macOS validation from a non-Mac host.
