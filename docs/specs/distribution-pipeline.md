# Distribution build and delivery pipeline

## Operator entry point

`distpy/build.py` implements local building and delivery. `Build-Distribution.ps1` is a Windows double-click launcher: it creates `distpy/.venv-build`, installs the pinned dependencies from `distpy/requirements-build.txt`, and invokes the Python builder. It forwards supported options. From the repository root:

```powershell
.\Build-Distribution.ps1 -Profile mack
```

The Python CLI accepts `--profile`, `--version` or `--bump major|minor|patch`, `--delivery finish|usb|scp|local`, `--usb-drive`, `--ssh-target`, `--output-root`, `--overwrite`, `--before-export` (see [Export](export.md#building-before-anything-was-exported)), and `--non-interactive`. If `--profile` is omitted, it prompts from the profiles found in `profiles/*.json`. Omitted version/delivery options are also interactive. The selected profile supplies the target OS and architecture. The build packages scripts/data and generates quoted PATH snippets; it never executes the bundle or configures the local build machine.

The repository-root `VERSION` file is the authoritative `major.minor.patch` version. Before building, the script offers the current version, patch bump (`p`), minor bump (`n`), major bump (`m`), or a custom version (`v`). A bump is written back only after archive creation succeeds. Existing versioned outputs require explicit confirmation before replacement; the old artifacts are restored if the build fails.

## Build output

Before building, the script checks for an expanded directory, archive, or checksum already using that profile/version. Interactively, it lists existing artifacts and asks whether to overwrite (default: no); this happens before the delivery prompt. With `--non-interactive`, a collision fails unless `--overwrite` is supplied. Replacement is staged: prior artifacts are backed up until all new outputs are committed, and restored if generation or commit fails.

The script creates an expanded, human-readable bundle directory under `dist/`, plus a compressed archive and checksum alongside it:

```text
dist/
├── mack-macos-arm64-v0.1.0/             # expanded build, convenient to inspect
│   ├── BUILD-MANIFEST.json
│   ├── catalog/
│   ├── configuremachine.sh
│   ├── platforms/
│   └── profiles/
├── mack-macos-arm64-v0.1.0.tar.gz       # artifact sent to targets
└── mack-macos-arm64-v0.1.0.tar.gz.sha256
```

The archive contains a root-level `configuremachine.sh` (or `.ps1`), selected schema-2 profile, unified catalogs/groups, profile schema, schema-2 `execution-plan.json`, shared runner, target adapter/consumers and bootstrap guidance. Generated dispatchers and the separate application plan are gone; see [Execution pool](execution-pool-and-audit.md). The entrypoint checks prerequisites/identity before configuration, with bootstrap-only available. Imported inventory, tests, other OS implementations, caches, reports and secrets are excluded. `BUILD-MANIFEST.json` records the resolved configuration selection (including packages), target, revision/tree state, build time and file hashes.

Before building, the builder reviews one configuration selection grouped by
section, with kinds, package targets/payloads and selection sources. Missing
selected OS blocks fail the build with an exclusion hint; an existing block
with no consumer remains UNSUPPORTED. The builder installs no packages and
applies no target configuration.

After a build, the builder prints a command that repeats it. A version chosen by bump (interactive `p`/`n`/`m`, or `--bump`) repeats as `-Bump patch|minor|major`. Only a current or custom version repeats as `-Version X.Y.Z`.

The expanded directory is kept in `dist/` for review. USB delivery copies the compressed archive, its SHA-256 sidecar, and a target-specific installer script to the USB root. SCP delivery works for every target OS. It uploads the archive (and, for Windows, a small installer that deletes itself) and verifies the hash on the target before reporting success.

## Partial builds

`-Offline` (`--offline`) skips every external payload, including reachable ones. It takes precedence over `-AllowPartial`. The builder derives affected IDs from catalog metadata, bypasses source folder probes and reads, and records `offline` separately from `partial` in the manifest. Repeat commands preserve `-Offline`. The Windows launcher uses pip's `--no-index`, so prepare the pinned dependencies beforehand. Delivery remains independent: SCP still needs a connection to the target. The flag has no effect on network use during a later configuration run.

Validation (2026-12-21, Windows 11 x64): 15 partial-build, version and source tests passed. An offline laptop build through the PowerShell launcher finished in 5.7 seconds with six omitted configurations and zero external sources. It used temporary output and `-Delivery finish`.

Before reading external files, the builder checks only the mapped folders needed by the selected configurations. It checks distinct paths in parallel, with a five-second deadline per probe. Each probe runs in a separate local process because a disconnected SMB drive can stall filesystem calls even after cancellation. [Review and copying](#external-payloads) have separate deadlines.

If a folder is unavailable, review lists affected IDs by logical root. Choose `retry` after reconnecting, `partial` to continue, or `cancel` (default) to stop before publishing. Automation requires `-AllowPartial` / `--allow-partial` to continue. This permission applies to unavailable roots only. Invalid mappings, unsafe paths, incomplete key pairs and missing required files under reachable roots still fail. `-BeforeExport` remains a separate [export option](export.md#building-before-anything-was-exported).

Partial builds keep the full profile and dependencies. The manifest records `partial` and `omitted_payloads` (configuration ID to root name); the README lists omissions. Dry-run, audit and apply report the affected nodes as `UNSUPPORTED` in this bundle, with a reason and rebuild instructions. Their consumers cannot replace installed files or generate new keys. Independent steps remain available. Reconnect and rebuild without the flag before a reset; reconnecting alone cannot add missing payloads to an existing archive.

Validation (2026-12-21, Windows 11 x64): 50 focused tests passed across partial builds, source handling, exports, runner safeguards, delivery and version handling. With the laptop's real `Z:` unavailable, a temporary finish-only build took 6.7 seconds, recorded six omitted payloads and verified all 127 file hashes. No live installation or configuration was run. macOS and Linux were not exercised.

## Post-build delivery prompt

Before confirming the build, the operator chooses how to deliver the finished archive:

- **Enter (default):** finish and print the completed distribution directory.
- **u:** enumerate mounted USB disk volumes, let the operator choose one, and copy the archive, checksum, and versioned install script (for example `install1-4.sh`) to its root. The installer validates OS/architecture and archive integrity, stages extraction, and retains an existing `~/mcfg` as a backup. It never installs applications, authenticates to 1Password, or runs configuration.
- **s:** ask for an SSH host alias or `user@host`, upload the archive, verify its checksum remotely, extract to a temporary directory, then replace `~/mcfg`.
- **l (LOCAL):** install under the current user's `~/mcfg` (`%USERPROFILE%\mcfg` on Windows). No SSH target, removable drive, elevation or automatic configuration is required.

LOCAL checks the profile hostname, OS and architecture before publishing build outputs and again before installation. Keep the repository and build outputs outside `~/mcfg`. The builder runs the same installer as USB from a temporary folder under the user's home. It verifies SHA-256, stages extraction, checks the manifest and runner, and retains a previous directory as `~/mcfg.previous-*` for rollback. Protect backups like the original bundle. `--overwrite` controls build artifacts only.

SCP unpacks the archive on the target but never runs the configurator. USB is the alternative when the target has no SSH server.

Validation (2026-12-21, Windows 11 x64): all 16 tests in `LocalDeliveryTests`, `VersionTests` and `ScpDeliveryTests` passed. LOCAL ran against a disposable home, including replacement, backup and rejection cases. The laptop profile passed the live identity check. No live home installation or macOS/Linux execution was performed.

**Windows targets.** The remote shell may be cmd or PowerShell, so there is no remote script text to quote. The builder uploads the archive and the same PowerShell installer that USB media carry, and runs it with one `powershell -File` command. The installer checks the hash and architecture, extracts with Windows' own `tar.exe`, replaces `%USERPROFILE%\mcfg`, and deletes both uploads. The printed command is `ssh -t <target> 'powershell -NoProfile -ExecutionPolicy RemoteSigned -File mcfg\configuremachine.ps1 -Profile winvm -Apply'`. The execution policy applies to that process only.

On macOS and Linux, SCP delivery verifies the archive before extraction and requires the bundle entrypoint and build manifest before installation. It replaces the entire `~/mcfg` directory (a symlink or non-directory at that path is rejected). An existing directory is renamed to a unique `~/mcfg.previous-*` backup and retained for manual rollback. Configuration is never run remotely by the builder. After installing, it prints two commands the operator can paste to run the configurator over SSH, for example `ssh -t ethan@host 'bash ~/mcfg/configuremachine.sh --profile mack --apply'` and the same with `--audit` for a read-only report. The target and profile ID are validated against a strict character set before they are printed. `-t` allocates a terminal, so sudo, `op signin` and the WireGuard walkthrough can still prompt. `ssh host 'command'` runs a non-login shell that skips `~/.zprofile`, so the macOS entry script falls back to Homebrew at the architecture's standard prefix (`/opt/homebrew` on arm64) when `brew` is not on PATH.

**Signing in.** SSH may ask for a password, a key passphrase or a new host key, because a fresh target has no authorized key yet. Delivery uses two connections (upload, then install), so a password is asked for twice. With `-NonInteractive` every prompt is refused (`BatchMode=yes`) and a key is required. Until 2026-12-10 prompts were always refused, so a target with password login only failed with "Permission denied". The builder never sees or stores the password.

## External payloads

All bundles, including offline ones, carry the [locked extfd runtime](extfd.md)
under `config/shared/extfd`. Both manifest and plan record `extfd_version`.
The plan distinguishes the initial bundle path from the absolute target
`runtime_source` for live resources. Only complete selections may retire
obsolete registrations.

`repo-file` copies from `config/`; `external-file` copies to
`external/<root>/<path>`. Committed `distpy/source-roots.json` resolves named
roots by case-insensitive build hostname, with no override. Missing mappings/
folders fail only for selected external sources. Validation checks shape,
not local availability. Secret references are never copied.

Review lists external paths/hashes before consent. Manifest fields
`build_machine` and `external_sources` record root names, Git revision/state
or `not-a-git-checkout`, and bundled-file SHA-256, never absolute source paths.
Generated Unix PATH snippets live under `generated/path/`. No generated
snippet is executed during builds. See [design and test record](unison.md).

### External file review and staging

The builder processes independent logical roots in parallel, with one local
worker per root. Configurations sharing a root run in order. The console names
each configuration as it starts and lists outstanding work every five seconds.
Review and copying each allow 60 seconds per configuration, including active
transfers. Git commands have a 15-second limit each. A timeout stops the
workers and fails the build before publication, even with `-AllowPartial`.
Check share connectivity and retry.

Each scan checks the selected path's ancestors and rejects links and Windows
reparse points. For directory sources it checks each child using the directory
listing without following links. An export checks only the named files and can
share parent checks within a pair. The private-key warning uses the same
inventory as the SHA-256 review. Git state is collected once per root during
review; ordinary folders without `.git` skip Git discovery.

After approval, a new set of workers checks paths and membership again before
copying to staging. The builder compares the staged external paths and hashes
with the review before publication. Any difference requires a fresh review.
The manifest uses the verified review records without another network scan.
No source checks or file contents are cached across builds.

Verification (2026-12-25, Windows 11 x64, Python 3.13.17): 181 tests passed
across `test_build`, `test_export`, `test_windows`, `test_script_sources`,
`test_partial_build`, `test_migration_integration` and `test_serverbackups_integration`.
The catalog validator passed for 131 configurations. Tests used temporary
sources, including dummy keys, with simulated worker timeouts. A separate
metadata-only measurement on the laptop's mapped drive covered 11 files
in 10.65 seconds, versus 151.3 seconds summed across the earlier sequential
checks. The measurements exclude content hashes and copying. Network
conditions vary. Native macOS and Linux builds were not tested.

## Line endings

`.gitattributes` makes Git check out every text file with LF, whatever `core.autocrlf` is set to on the build workstation. The builder ships files as they are in the working folder, and a shell script with CRLF doesn't run on macOS or Linux. It also keeps the vendored WireGuard files byte-identical to their origin after a checkout. PowerShell 5.1 reads LF scripts without trouble.

## Current limitations

- Profiles can target macOS, Windows, or Linux when the corresponding runner exists. All three platforms share one runner core. macOS and Windows install applications and have consumers for every configuration they select (see [Windows target](windows-target.md)). Linux supports Bash snippets/loaders, PATH items, script commands and Unison readiness; its apt provider remains probe-only. Other unimplemented kinds report UNSUPPORTED. Profiles include `mack` (macOS), `winvm` (Windows) and the opt-in `desktop-unison` test profile. SCP delivery to a real Windows or Linux host has not been run yet.
- There is no 1Password installer flag. Secret readers explicitly require
  `onepassword.session` → `package.onepassword-cli` → `package.onepassword`.
- The build uses Python 3 plus the pinned local dependencies in `distpy/requirements-build.txt`; archive and checksum creation use Python's standard library.
- USB enumeration uses Windows Storage cmdlets on Windows; on macOS/Linux it offers mounted volumes under standard mount locations, which may require the operator to confirm the selected volume is removable media.
- SCP requires OpenSSH `ssh` and `scp`, target-side SSH access, and on macOS and Linux a POSIX SHA-256 utility.
- Hashes detect transfer corruption; authenticity still depends on trusting the source repository/build machine. Signing is a future decision.
- Building or distributing a profile is not approval to apply its configuration; review machine identity and selections before execution.
