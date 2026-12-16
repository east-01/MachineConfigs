# Distribution build and delivery pipeline

## Operator entry point

`distpy/build.py` implements local building and delivery. `Build-Distribution.ps1` is a Windows double-click launcher: it creates `distpy/.venv-build`, installs the pinned dependencies from `distpy/requirements-build.txt`, and invokes the Python builder. It forwards supported options. From the repository root:

```powershell
.\Build-Distribution.ps1 -Profile mack
```

The Python CLI accepts `--profile`, `--version` or `--bump major|minor|patch`, `--delivery finish|usb|scp`, `--usb-drive`, `--ssh-target`, `--output-root`, `--overwrite`, and `--non-interactive`. If `--profile` is omitted, it prompts from the profiles found in `profiles/*.json`. Omitted version/delivery options are also interactive. The selected profile supplies the target OS and architecture. The build packages scripts/data and generates quoted PATH snippets; it never executes the bundle or configures the local build machine.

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

## Post-build delivery prompt

After building, the operator chooses one of:

- **Enter (default):** finish and print the completed distribution directory.
- **u:** enumerate mounted USB disk volumes, let the operator choose one, and copy the archive, checksum, and versioned install script (for example `install1-4.sh`) to its root. The installer validates OS/architecture and archive integrity, stages extraction, and retains an existing `~/mcfg` as a backup. It never installs applications, authenticates to 1Password, or runs configuration.
- **s:** ask for an SSH host alias or `user@host`, upload the archive, verify its checksum remotely, extract to a temporary directory, then replace `~/mcfg`.

SCP unpacks the archive on the target but never runs the configurator. USB is the alternative when the target has no SSH server.

**Windows targets.** The remote shell may be cmd or PowerShell, so there is no remote script text to quote. The builder uploads the archive and the same PowerShell installer that USB media carry, and runs it with one `powershell -File` command. The installer checks the hash and architecture, extracts with Windows' own `tar.exe`, replaces `%USERPROFILE%\mcfg`, and deletes both uploads. The printed command is `ssh -t <target> 'powershell -NoProfile -ExecutionPolicy RemoteSigned -File mcfg\configuremachine.ps1 -Profile winvm -Apply'`. The execution policy applies to that process only.

On macOS and Linux, SCP delivery verifies the archive before extraction and requires the bundle entrypoint and build manifest before installation. It replaces the entire `~/mcfg` directory (a symlink or non-directory at that path is rejected). An existing directory is renamed to a unique `~/mcfg.previous-*` backup and retained for manual rollback. Configuration is never run remotely by the builder. After installing, it prints two commands the operator can paste to run the configurator over SSH, for example `ssh -t ethan@host 'bash ~/mcfg/configuremachine.sh --profile mack --apply'` and the same with `--audit` for a read-only report. The target and profile ID are validated against a strict character set before they are printed. `-t` allocates a terminal, so sudo, `op signin` and the WireGuard walkthrough can still prompt. `ssh host 'command'` runs a non-login shell that skips `~/.zprofile`, so the macOS entry script falls back to Homebrew at the architecture's standard prefix (`/opt/homebrew` on arm64) when `brew` is not on PATH.

**Signing in.** SSH may ask for a password, a key passphrase or a new host key, because a fresh target has no authorized key yet. Delivery uses two connections (upload, then install), so a password is asked for twice. With `-NonInteractive` every prompt is refused (`BatchMode=yes`) and a key is required. Until 2026-12-10 prompts were always refused, so a target with password login only failed with "Permission denied". The builder never sees or stores the password.

## External payloads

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
