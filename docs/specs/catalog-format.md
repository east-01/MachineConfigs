# Catalog serialization and configuration model

Packages are ordinary configurations of kind `package`; the agreed design
and migration details are in [Package-kind migration](package-kind-migration.md).
Administrator-edited catalogs are YAML, profiles are JSON. The builder uses
PyYAML with duplicate-key rejection; the bundled runner consumes the generated
JSON execution plan, never parses YAML with shell text tools.

## Layout and identity

- The builder discovers `.yaml` files recursively under `catalog/configs/`.
  Each has a top-level `configurations:` mapping. Package collections live
  in `packages/`; shell loaders and snippets live in `profiles/`. Small
  feature catalogs may stay at the root and group related entries of
  different kinds.
- IDs contain a dot, are globally unique and alphabetized within every file.
  Packages use `package.*`; OS-provided launchable apps use `os.*`.
- `catalog/groups/*.yaml` maps group names to explicit ID lists. Groups may
  mix kinds. Duplicate group names across files are errors.
- Profiles use only `configuration_groups`, `configuration_includes`,
  `configuration_excludes`; exclusions win over direct/group inclusion.
- Every OS block uses one `requires: [id, …]` list. Unknown IDs, cycles,
  excluded prerequisites and requirements lacking same-OS blocks are errors.

```yaml
configurations:
  package.git:
    macos:
      kind: package
      provider: homebrew-formula
      package: git
      verify:
        command: git --version
        evidence: https://formulae.brew.sh/formula/git
```

OS blocks are present only where an install route is known. Selecting an
entry with no block for the profile OS fails the build with selection
sources and an exclusion hint. An existing block with an unimplemented
kind remains UNSUPPORTED. Absence does not distinguish unresearched from
unavailable; package availability still requires authoritative evidence.

## Packages

`provider` is required. macOS allows `homebrew-formula`, `homebrew-cask`,
`manual`; Windows `winget`, `winget-msstore`, `chocolatey`, `manual`;
Linux `apt`, `homebrew-formula`, `manual`. Wrong-OS providers fail builds.
Non-manual providers require `package` and forbid `url`; manual requires
HTTPS `url`. Provider IDs stay here, not in profiles.
Chocolatey blocks explicitly require `package.chocolatey`.

Research records and caveats remain in [Windows mappings](windows-package-mappings.md)
and [Ubuntu mappings](ubuntu-apt-mappings.md). Migration changes representation,
not evidence that a package exists.

## Export and elevated installs

An unelevated Windows `winget` mapping may set `minimum_version` to a quoted
four-part numeric version. Verification compares components numerically.
Apply checks again before requesting an exact-ID upgrade and verifies the
result. Ambiguous versions and failed queries stay unresolved. Existing
installs upgraded this way do not enter the fresh-install removal record.

An OS block may carry `export:` ([Export](export.md)), and a winget package
`elevated_install: true`; any installable Windows package may set
`install_timeout_minutes` ([Unattended apply](unattended-apply.md)). There is no
stage field: stages are derived from `requires` and consumer traits.

## Inline verification and launch

Optional `verify:` accepts `command`, `files`, `evidence`, `note`, never
`status`. Require command or files, plus evidence or note. No verify key
means “verify manually” after install. Only command/files enter plan nodes.

- Commands must pass the runner's read-only argv allowlist; no shell operators.
- Windows paths use the existing allowed environment roots or drive letters;
  macOS paths are absolute. No `..` or arbitrary variable expansion.
- `*` matches within one name, never across folders; alternatives are ORed.
- macOS `.app` existence requires `Contents/Info.plist`.
- `launch:` is allowed only on `package` and `os-app` blocks, required for
  `os-app`. Launch syntax and macOS verify-file paths must agree; see
  [Pinned apps](pinned-apps.md).

`common:` merges shallowly under existing OS blocks; it cannot set `kind`,
`requires` or `source` or create OS support. An OS `verify` replaces the
entire common verify mapping. Profile overrides remain allowlisted by kind.

## Validation

### Sources and script kinds

Per-OS `source` is always a typed mapping: `repo-file` (`path`),
`external-file` (`root`, `path`), `onepassword-field` (`vault`, `item`,
`field`, optional `section`) or `onepassword-attachment` (`vault`, `item`,
`attachment`, optional `section`). Existing per-kind credential fields remain
supported. File paths are relative and traversal/link-free. Only the first
two types carry bundled files; string/unknown sources are errors.

* `path-item`: required `directory`; Unix requires a shell loader.
* `bin-script`: safe `command`, `interpreter: python`, file source,
  directory-only relative `entry`; requires `path.machineconfigs-bin`.
* `unison-hub-login`: safe SSH `hub`, profile-overridable; read-only readiness.

Full rules, external root mapping and test record: [Unison/scripts](unison.md).

Run `distpy/tests/validate-data.py` and the builder tests. They enforce the
catalog contract, profile schema 2 and buildable profile closures.
Tests and OS-specific limitations are recorded in the migration specification.

### Migration test record

2026-12-13, Windows 11 build 26200, Python 3.13 build venv:
`validate-data.py`, builder tests and all-profile bundle/JSON dry-run
integration tests passed. See the [integration record](package-kind-migration.md#test-record)
for commands and totals. No provider availability research was rerun.

Catalog directory reorganization, Windows 11 build 26300, Python 3.12.6:

* `python distpy/tests/validate-data.py`: all profiles and 90 configurations passed.
* `python -m unittest discover -s distpy/tests -p test_build.py`: 49 passed,
  including nested catalog discovery and cross-directory duplicate detection.
* `python -m unittest discover -s distpy/tests -p test_migration_integration.py`:
  2 passed, including bundle creation and dry-run for every profile.
* The [feature reference](../features/README.md) was checked against the
  catalog IDs, groups, profile override keys, and package platform mappings.
