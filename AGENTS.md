# Repository conventions

- Keep desired intent separate from platform implementations; machine-specific intent belongs in profiles.
- Applications have stable logical IDs. Provider-specific identifiers belong only in catalog platform mappings.
- Treat package availability as unverified until checked against authoritative provider data.
- Configuration must be idempotent. Normal runs never upgrade all packages or remove unmanaged software.
- Destructive/disruptive operations require explicit authorization. Dry-run and verification are read-only.
- Validate machine identity, OS, and architecture before mutations. Never invent unique hardware identifiers.
- Elevate only individual operations that require it; never run the framework wholesale as administrator. One exception is approved: one UAC prompt per Windows run starts the hardened elevated helper, which runs only allowlisted operations from the approved plan (`docs/specs/unattended-apply.md`). Nothing else may start UAC.
- Tests never elevate or change the machine they run on. Windows harnesses use `distpy/tests/windows_guard.py`.
- Missing applications, unsupported targets, manual steps, failures and unresolved state must be reported. Do not claim convergence while required state is unresolved.
- Secrets must never be committed or logged. Do not bypass platform privacy or authorization controls.
- New modules require verification logic, documented unsupported/manual settings, and tests.
- Preserve existing user configuration; do not silently overwrite it.
- Imported inventory is evidence, not desired state. Every imported item must receive an explicit reconciliation disposition.
- Add appropriate tests and document which tests were actually run and on which OS.
- Record design decisions and project specifications in `docs/specs/` so they remain part of the repository.
- Keep `docs/features/` up to date whenever user-facing configurations, groups, platform support, or options change. Group related features logically. Document what each feature does, how to select it, and its available options concisely. Link to `docs/specs/` for design details.

## Maintining project specifications

Design decisions and project specifications should go in the `docs/specs` directory to ensure that those choices are never lost.
