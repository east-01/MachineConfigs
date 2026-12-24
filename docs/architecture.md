# Architecture decisions

## Layers

Profiles hold machine identity and desired intent. YAML catalogs hold stable
configuration IDs and OS implementations/parameters. The Python builder
resolves selections into an ordered JSON plan; a standard-library runner
audits/applies it through platform adapters, consumers and package providers.
PyYAML is a build-time dependency only; shell never parses YAML.

## Unified model

- A package install is `kind: package`, not a separate application track.
  IDs are `package.*`, with provider identifiers only in OS catalog blocks.
- Readiness checks and OS-provided launchable apps are configurations too.
  Every dependency is a catalog ID in `requires`; pin-order-derived edges
  are the documented exception.
- Plans use bare catalog IDs, kinds and builder-emitted behavior traits.
  The engine never chooses behavior by node type or kind. Consumers dispatch
  by `(OS, kind)`; packages then dispatch by provider.
- Missing selected OS definitions fail builds. Existing definitions without
  consumers remain visible as UNSUPPORTED.
- Profile schema 2, and the execution-plan (now 3) and report (now 5) schemas, deliberately
  break the old application fields, prefixed IDs and node `type`.

See [Package-kind migration](specs/package-kind-migration.md),
[Catalog format](specs/catalog-format.md) and
[Execution pool](specs/execution-pool-and-audit.md).

## Safety

Validate machine identity, OS and architecture before mutation. Mack checks
model family; do not invent hardware identifiers. Enrollment binding is an
operator decision. Normal runs install only selected missing packages,
never upgrade all packages or remove unmanaged software. Elevate individual
operations, never the whole framework.

Keep secrets out of bundles, argv and reports. Only direct dependents of
`onepassword.session` receive its run-scoped token. Managed-file updates
distinguish unedited outdated files from local edits; replacements require
consent and a backup. User-owned hook/Include blocks are never forced.
See [Managed-file updates](specs/managed-file-updates.md).

## Target validation

Off-target tests do not establish actual Homebrew behavior, macOS
authorization, Windows UAC/policies or live tunnel readiness. Validate those
on the intended machines; report manual/unsupported/unresolved state.
