# Package installs are a configuration kind

**Decision date:** 2026-12-13. **Status:** implemented; live target validation remains separate.
This specification records the supplied “Update directive: package installs
become a configuration kind.” There are no open design decisions. The
implementation and test record below must distinguish automated validation
from deployment on an actual target.

## One catalog, namespace and dependency graph

- Every `.yaml` file under `catalog/configs/` contributes a `configurations:`
  mapping. See [Catalog layout](catalog-format.md#layout-and-identity).
- Every catalog ID contains a dot, is globally unique, and is alphabetized
  within its file. Packages use `package.` and OS-provided apps use `os.`.
  Builder-generated names contain no dot, avoiding collisions.
- `catalog/groups/*.yaml` files map group names to lists of configuration IDs.
  Groups can mix kinds. Duplicate group names across files are errors.
- `requires: [id, …]` in each OS block is the only catalog dependency field.
  It replaces application `depends_on`, `requires_configurations`, and the
  three application/configuration/readiness requirement lists.
- `common:` may not set `kind`, `requires`, or `source`. Merging is shallow:
  an OS `verify:` replaces a common `verify:` entirely. Profile settings
  remain limited by the existing per-kind override allowlist.
- Selection is one transitive closure with source/reason reporting. Unknown
  IDs, cycles, and required IDs conflicting with exclusions are build errors.
  Every required ID must have a block for the same OS as its owner.
- Selecting **any** configuration with no block for the profile OS is a
  build error, whether selected directly or through a group. The error names
  the ID, OS and selection sources, and suggests `configuration_excludes`.
  Exclusions win over direct/group includes.
- An existing OS block whose kind has no consumer remains a visible
  UNSUPPORTED node. This differs from an absent OS block.
- An absent package OS block means “no install route known”; it does not
  distinguish “not researched” from “none exists”. No all-three-OS rule.

## Package blocks

```yaml
configurations:
  package.onepassword-cli:
    macos:
      kind: package
      provider: homebrew-cask
      package: 1password-cli
      requires: [package.onepassword]
      verify:
        command: op --version
        evidence: https://developer.1password.com/docs/cli/
```

| OS | Allowed providers |
|---|---|
| macos | `homebrew-formula`, `homebrew-cask`, `manual` |
| windows | `winget`, `winget-msstore`, `chocolatey`, `manual` |
| linux | `apt`, `homebrew-formula`, `manual` |

`provider` is required and must be valid for its OS. Non-manual providers
require `package` and forbid `url`; `manual` requires an HTTPS `url`.
Provider-specific IDs stay in the catalog, never profiles. Existing provider
classes remain, with dispatch by these fields rather than `provider@package`.
Normal runs install missing selected packages only, never upgrade everything
or remove unmanaged software. APT remains probe-only until implemented.

`verify` is optional and accepts only `command`, `files`, `evidence`, `note`.
It requires command or files, and evidence or note. There is no `status`.
Commands must pass the runner's read-only argv allowlist. File roots and
single-name `*` matching retain the existing rules; a macOS `.app` must
contain `Contents/Info.plist`. Only command/files enter the execution plan;
evidence/note remain in the catalog. Old null verification means no key.

Probing retains the package-manager → files → command sequence. Installed
packages without automated checks are MANUAL (“verify manually”). A manual
package is CONVERGED (“installed by hand”) when a verify file is found;
otherwise MANUAL with its URL. The old WireGuard macOS manual verification
record becomes a manual package with its App Store URL.

## Kinds and behavior traits (T3)

Nodes have `id`, `kind`, `name`, `selected_via`, `depends_on`, `supported`,
kind-specific arguments, `detail`, and behavior traits. IDs are catalog IDs:
`package.git`, `ssh.config`, `onepassword.session`. There is no node `type`,
prefix translation, symbolic edge marker, or snippet-member alias.
`--only` accepts an exact catalog ID and includes its prerequisites.
Independent ready nodes are ordered by ID alone; dependency order wins.

`CONSUMERS[(OS, kind)]` and `PROVIDER_TRAITS[(OS, provider)]` in
`distpy/build.py` supply traits; no kind-definition file is added.
Chocolatey on Windows is interactive with `uac-per-operation`, so a needed
install is SKIPPED under `--non-interactive`, not a UAC prompt.

| Trait | Purpose |
|---|---|
| `interactive`, `elevation` | Prompt/elevation requirements |
| `refresh_on_apply` | Reapply externally sourced state even after a passing probe |
| `advisory` | Warn without blocking or changing the machine |
| `live_testable` | Offer audit test-or-skip for a missing, unblocked live check |
| `reapply_on_failed` | False for packages: never reinstall a FAILED installed package |
| `replace_on_drift` | Only approved managed-file kinds can offer replacement |
| `section` | Report/build-review grouping without inspecting type or kind |

Adapters dispatch by kind; `package` dispatches to providers. Windows PATH
refresh belongs in its package handler. The engine uses traits, not kind or
type, for behavior; plan-only uses node detail. Reports emit `kind`.
Execution-plan schema is **2**, report schema **4**, profile schema **2**;
unknown plan schemas and old profile application fields are rejected.

## Explicit readiness and prerequisites

Checks are directly selectable configurations with their own kinds and
requirements: `onepassword-session`, `wireguard-path`,
`filevault-unattended-boot` (`execution-policy` was removed on 2026-12-15;
see `windows-target.md`). Separate supported-readiness
and interactive-check lists are folded into `CONSUMERS`.

Secret readers require `onepassword.session`, which requires
`package.onepassword-cli`, which requires `package.onepassword`. Only a node
whose **direct** `depends_on` includes `onepassword.session` receives the
run-scoped token; transitive dependency or kind is not permission. Tokens
stay out of argv, payloads, logs and reports and are released at run end.
`SECRET_BACKED_KINDS` and `OP_KINDS` are removed. The subsequent
[explicit-source directive](unison.md) supersedes this migration's original
string-source rule: all sources are typed mappings; only `repo-file` and
`external-file` copy files, and `onepassword-*` remains reference-only.

There are no implied requirements. The validator enforces:

- A `source.type` beginning `onepassword-` requires `onepassword.session`.
- `provider: chocolatey` requires `package.chocolatey` explicitly.

## Shell snippets (S3)

Every snippet is a separate `bash-profile-snippet`, `zsh-profile-snippet`
or `powershell-profile-snippet` node. It installs/probes only its file in
the shell's managed `snippets/` directory and has its own requirements.
It explicitly requires `shell.bash-loader`, `shell.zsh-loader` or
`shell.powershell-loader` (the corresponding `*-profile-loader` kind).

The builder derives each selected loader's members from selected snippets,
ordered by numeric `order`, then ID. Loader consumers manage only their
generated loader and startup hook. A selected loader alone writes an empty
valid loader, allowing deselection of every snippet. Deselected files are
retained but no longer sourced. Full/light groups explicitly select their
members; no generated aggregate snippet nodes or member aliases remain.

## Managed-file updates (D1)

See [Managed-file updates](managed-file-updates.md) for hash records,
adoption, silent unedited updates, consented replacement, backups and
user-owned block protection. This applies to snippet files and SSH fragments,
not to startup-hook or SSH Include blocks inside user-owned files.

## Launch targets and pinning (Option C)

`launch:` lives in package or `os-app` OS blocks, replacing
`catalog/launch-targets.yaml` and `os_provided`. Formats remain
`app@/absolute/Name.app` on macOS, `aumid@ID` or `link@path.lnk` on Windows.
`os-app` requires launch; other kinds may not set it. If macOS launch and
verify files name an `.app`, paths must agree.

Move the OS-provided records to `os.*` configurations. Finder has no
macOS block because it cannot be moved. Read-only OS-app probes report
CONVERGED if the bundle with Info.plist, Get-StartApps AUMID, or shortcut
exists; absent is FAILED. There is no installation/apply remediation.

Profile pin lists use `package.firefox`, `package.vscode`, `os.terminal`,
etc. Each pin needs a launch on the target OS where pinning is supported.
Pinned OS apps join selection automatically; pinned packages must already
be selected (pinning never installs). `desktop.pinned-apps` depends on
every pinned OS app and every non-manual pinned package. These
profile-derived edges are the sole exception to catalog-declared requirements.

## Migration and acceptance

Remove separate application/group/verification/launch catalogs and builder
application helpers, `node_id`, edge markers, `NODE_TYPE_RANK`, snippet
aliases and aggregate grouping, provider bootstrap inference, and secret-kind
lists. Review selections in one configuration table grouped by section.
Move profile `application_*` selections into `configuration_*`, prefix
package IDs, update inventory reconciliation IDs, and reject stale fields.
A test profile selects only `test_profile_for` plus its requirement closure.

Required validation:

1. Catalog validation: provider/OS rules, verify/launch allowlists, sorted
   dotted unique IDs, groups, explicit requirements with same-OS coverage,
   one intent kind across OSes and no platform-named kinds.
2. Builder tests: schema/IDs/traits; all providers; closure, cycles, unknown
   IDs, exclusions; explicit 1Password/Chocolatey chains; snippet/loader
   selection; pins; selected missing OS errors for packages and non-packages,
   direct and group selections, and exclusion recovery.
3. Runner tests: kind dispatch, trait-driven behavior, report schema/sections,
   direct-edge-only token scope, secret-free output and drift consent paths.
4. Real consumer tests with redirected home/profile: hash adoption,
   outdated unedited backup/update, edited/unknown-origin drift,
   explicit replace and protected hook/Include blocks.
5. OS-app present/absent/no-apply tests; Windows non-interactive Chocolatey
   and package PATH-refresh tests.
6. Build and read-only dry-run every profile. Record commands, OS and
   outcomes, never equating off-target tests with target convergence.

**Directive correction:** its section 13 bullet saying a missing OS block is
UNSUPPORTED conflicts with decisions 5 and 21, sections 3.4 and 12, and the
later explicit test requirement. It means **build error**. An existing
block with no consumer remains UNSUPPORTED.

**Source-count correction:** the directive refers to four `os_provided`
entries, but the committed source launch catalog contains exactly three:
file-explorer, system-settings and terminal. Preserve those three; no fourth
mapping is invented.

**Legacy verification correction:** the macOS/Linux .NET 8 records used
`dotnet --list-sdks | grep '^8\.'`, a shell pipeline the argv-only runner
never accepted. Do not weaken that allowlist or invent an install path.
Those manual-provider blocks omit unusable verification, retain their
evidence URLs in comments, and require manual verification.

### Test record

Environment: Windows 11 build 26200, Python 3.13.13 in
`distpy/.venv-build`, Windows PowerShell 5.1; WSL/Linux for Unix consumers.
Tests use isolated home/profile directories and fake provider/OS tools where
appropriate. No package install, UAC operation, live secret read, Dock change
or real target deployment was performed for this migration.

| Check | Command/method | Result |
|---|---|---|
| Full Windows suite | `distpy/.venv-build/Scripts/python.exe -m unittest discover -s distpy/tests -p "test_*.py"` | PASS, final combined run: 309 tests, 15 skipped (152.670 seconds), including blocker-precedence regressions |
| Final runner regressions | Build-venv unittest discovery for `test_runner.py` | PASS, 91 tests, including trait-only blocker precedence and real-process JSON isolation |
| Catalog/profile validation | `distpy/.venv-build/Scripts/python.exe distpy/tests/validate-data.py` | PASS, 86 configurations and all four profiles |
| Bundle/CLI integration | `python -m unittest discover -s distpy/tests -p test_migration_integration.py` using build venv | PASS, 2 tests; every real profile bundles and emits schema-4 JSON without loading an adapter |
| Real archive builds | Builder CLI, each of desktop/mack/mini/winvm, `--version` current VERSION, `--delivery finish --non-interactive --output-root` a fresh approved temporary directory | PASS, 4/28/9/52 nodes respectively |
| Bundled dry-runs | Build-venv Python `-I <bundle>/platforms/shared/configure.py --root <bundle> --platform <os> --profile <id> --dry-run --json --non-interactive` | PASS for all four; shared CLI on Windows, not native entrypoints on target machines |
| Unix managed-file consumers | `wsl.exe --exec python3 -m unittest discover -s /mnt/c/Sync/MachineConfigs/distpy/tests -p test_managed_files.py` | PASS, 20 discovered: 14 passed, 6 Windows-only skipped |
| Python compatibility syntax | `ast.parse(feature_version=(3, 9))` for shared runner/entrypoint and adapters | PASS, 14 files; syntax check, not execution under Python 3.9 |
| Shell syntax/line endings | WSL `bash -n` over platform shell scripts; byte check for CRLF | PASS, 17 scripts use LF |
| PowerShell syntax | `System.Management.Automation.Language.Parser.ParseFile` over platform scripts | PASS, 39 scripts |
| Patch whitespace | `git diff --check` | PASS |

Earlier integration runs: 294 tests, 9 skips; then 307 tests, 15 skips.
The initial full-suite attempt
hit its 120-second tool timeout; completed runs used a 600-second limit.
No tests were disabled to accommodate that limit.

Two unchanged WireGuard endpoint-switch tests failed intermittently during
a concurrent review run, then passed their focused rerun and four traced
direct-switch repetitions. Their fixture's one-second verification window
is timing-sensitive under load; production scripts, fake `wg`, arguments
and assertions were not changed to mask it. Native macOS, actual Windows
target apply, and reboot/tunnel readiness validation remain outstanding.
