# Catalog serialization decision

**Decision:** application records are YAML split across every `*.yaml` directly under `catalog/apps/`; each file contains an `applications` mapping. The verifier and application-group catalogs remain `catalog/verification.yaml` and `catalog/application-groups.yaml`. Machine profiles and preserved external inventories remain JSON where they are generated or source-defined. Application IDs are the only identity keys; display names and categories were removed from the catalog. Application IDs are kept alphabetically within each thematic file, and duplicate IDs across files are invalid.

An application's platform target is one scalar: `<provider>@<package-id>`, an HTTPS manual installation page, or `null` for unsupported. Split a package target at the first `@`; package IDs can contain `@` themselves (for example versioned formula IDs). Providers encode install type and source where needed (`homebrew-formula`, `homebrew-cask`, `winget`, `winget-msstore`, `chocolatey`, `apt`). `winget-msstore` means use WinGet with `--source msstore`; it is distinct from the community `winget` repository. Current Windows and Ubuntu apt package mappings and their audit methods are recorded in `docs/specs/windows-package-mappings.md` and `docs/specs/ubuntu-apt-mappings.md`.

Verification records live separately in `catalog/verification.yaml` under the top-level `verification` map, keyed by app ID and platform. Every application has explicit Windows, macOS, and Linux entries in both catalogs. A verification entry is either `null` when no good command-line check is available, or a mapping with a required `status` (`verified`, `manual`, `pending-verification`, or `unsupported`), optional `command` containing a concrete read-only check, optional `files` (below), an optional `note`, and optional `evidence` containing an authoritative HTTPS source. A command is only appropriate when it reliably identifies the installed application. `pending-verification` means research remains unresolved, not that the app is unavailable. An absent application target with a pending state is unresolved, while explicit application-target `null` means unsupported.

`files` lists absolute paths of an app's program file. They are alternatives, for example an all-users and a per-user folder, and one match is enough. A `verified` record needs a `command`, `files` or both.

- Windows paths start with `%ProgramFiles%`, `%ProgramFiles(x86)%`, `%LOCALAPPDATA%` or a drive letter; macOS paths start with `/`. No other variables and no `..`. Linux has no file check yet.
- `*` stands for part of one folder or file name, for versions (`sdk\8.*\dotnet.dll`). It doesn't cross folders.
- A macOS `.app` counts only if it contains `Contents/Info.plist`. If the app also has a macOS launch target, the validator requires the same path.
- Most Windows vendors don't document install folders. A record with only `files` may therefore have a `note` saying where the path was seen, instead of `evidence`. Don't guess a path: leave the app `null` (MANUAL) until it has been seen.
- A command with a pipe or anything else outside the runner's allowlist is never run. Prefer `files` in that case.

An application can need a configuration on one OS, for example Docker needs WSL. It names it in `requires_configurations`, a map from OS to configuration IDs. The configuration then joins the selection, is applied first, and blocks the application until it converges. Excluding it while the application is selected fails the build.

Launch targets live in `catalog/launch-targets.yaml` under `launch_targets`, keyed by application ID or by the ID of an app that ships with the OS (`os_provided: true`). They say what to pin in the Dock, taskbar or Start menu, which a package ID does not tell. `null` means not determined yet. Formats are in [Pinned apps](pinned-apps.md).

Application groups are selection bundles, not dependency declarations or ordering guarantees. `essentials-win` includes the logical `chocolatey` application so Windows profiles can select the bootstrap prerequisite explicitly. Chocolatey itself is installed by winget (`Chocolatey.Chocolatey`). Any application with a `chocolatey@` target makes it a prerequisite automatically, so a profile doesn't have to select the group for ordering. If Chocolatey can't be installed, the applications that need it are BLOCKED.

Machine profiles do not use `roles` or `modules` fields. Application selection uses `application_groups`, `application_includes`, and `application_excludes`; exclusions win over group and direct inclusions. Configuration selection uses `configuration_groups`, `configuration_includes`, and `configuration_excludes` with the same additive-inclusion and exclusion-wins behavior.

**Tradeoff:** YAML is not available in a fresh macOS shell by default. Shell must not parse it with `grep`, `sed`, or assumptions about formatting. Any catalog-consuming command must check for an explicitly supported parser and fail clearly when absent. `yq` is the proposed CLI parser; this project does not yet install or rely on it at runtime, and catalog resolution remains unimplemented.

**Validation:** `distpy/tests/validate-data.py` uses PyYAML and is a development/test dependency only. The project has not added PyYAML to macOS bootstrap. A future parser choice must be evaluated for supported YAML version, JSON conversion semantics, availability on Apple Silicon/Intel, and safe handling of scalar strings before enabling package execution.

Keep application logical IDs independent of Homebrew package names. Package mappings remain marked unverified until checked against live provider metadata.
