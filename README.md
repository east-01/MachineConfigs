# MachineConfigs

Configuration-as-code for personal computers. Machine intent lives in profiles; packages, settings and readiness checks share one configuration catalog and dependency graph. OS mechanisms stay in platform implementations. macOS is operational. Windows supports everything macOS does, but has not been applied on a real target yet (see [Windows target](docs/specs/windows-target.md)). Linux handles shell profiles, Homebrew formula installs and read-only APT probes.

## Status

This remains a reviewable configuration system, not an unattended rebuild
system. Review each machine's selections before applying them. Imported
WinGet inventory is evidence, never desired state.
`docs/inventory-reconciliation.md` records the historical normalization and
notes that the referenced source inventory artifacts are absent from this
checkout.

The package-kind migration uses profile/plan schema 2 and report schema 4.
Rebuild distributions; do not mix old plans with the new runner. Automated
tests and dry-runs do not replace validation on the target machines.

## Using an installed bundle

After the first apply on Windows or Mack, open a new terminal and run `mcfg status`
for saved progress or `mcfg audit` for live checks. `mcfg apply` reuses eligible
successful validations until their inputs or the distribution version change.
Use `mcfg apply --full` to recheck everything. An interrupted interactive apply
can resume at sign-in or via `mcfg resume`. See [commands and recovery](docs/features/mcfg.md).

## First review on Mack

See the machine setup runbooks: [Windows](docs/runbook-windows.md) for the install steps (including what to save before a reset) and [Mac](docs/runbook-mac.md) for the Mack deployment steps. The partial Linux profiles for Golth and Talos use the native entry point and save apply progress without installing the command or login hook.

Build the Mack distribution locally. On Windows, the PowerShell wrapper prepares the Python environment:

```powershell
.\Build-Distribution.ps1 -Profile mack
```

Double-click `Build-Distribution.ps1` on Windows to set up the local Python environment and open the interactive menus. The build prompts for a profile if `--profile` was not provided, then offers the current version, a major/minor/patch bump, or a custom target version. Choose Enter to finish, `u` for USB, `s` for SCP, or `l` for LOCAL.

To install the bundle on the build machine, use `.\Build-Distribution.ps1 -Profile laptop -Delivery local` (Python: `--delivery local`). Choose the profile matching this computer. LOCAL installs the runner and its files under the current user's `~/mcfg`, retains any previous directory as `~/mcfg.previous-*`, and leaves configuration for a separate run.

If a share is slow or disconnected, use `.\Build-Distribution.ps1 -Profile laptop -Delivery local -Offline` (Python: `--offline`) to skip all external payloads without probing their folders. The PowerShell launcher needs the pinned dependencies installed locally.

To keep reachable sources, choose `retry`, `partial`, or `cancel` (default) during review. `-AllowPartial` (`--allow-partial`) explicitly permits a partial build after probing the folders. Missing configurations stay unresolved and existing settings are preserved. **Reconnect and rebuild without either flag before a reset.** See [partial builds](docs/specs/distribution-pipeline.md#partial-builds).

Python can also be invoked directly after preparing the build environment:

```powershell
py -3 -m venv .\distpy\.venv-build
.\distpy\.venv-build\Scripts\python.exe -m pip install -r .\distpy\requirements-build.txt
.\distpy\.venv-build\Scripts\python.exe .\distpy\build.py --profile mack --bump patch --delivery finish
```

Omit `--profile` for an interactive profile menu. Supported arguments are shown by `.\distpy\.venv-build\Scripts\python.exe .\distpy\build.py --help` on Windows (or the corresponding `distpy/.venv-build` Python executable on another host); omitted version and delivery choices are prompted interactively. Existing output for the selected version triggers a default-no overwrite confirmation; automation must pass `--overwrite` to authorize replacement. SCP delivery works for macOS, Windows and Linux targets. It verifies and extracts on the target, replacing `~/mcfg`; any previous directory is retained as `~/mcfg.previous-*`. It does not run configuration.

From a fresh macOS installation, open Terminal and run:

```sh
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
```

Follow the official installer prompts, including Xcode Command Line Tools and administrator authentication. Add Homebrew to the current shell as directed (Apple Silicon default):

```sh
eval "$(/opt/homebrew/bin/brew shellenv)"
```

Obtain the distribution archive using the approved method, verify its published SHA-256, and extract its contents into `~/mcfg`. The target entry point validates the machine identity before configuration; `--bootstrap` runs only those checks:

```sh
mkdir -p "$HOME/mcfg"
tar -xzf mack-macos-arm64-v0.1.0.tar.gz -C "$HOME/mcfg"
bash "$HOME/mcfg/configuremachine.sh" --profile mack --dry-run
```

Review the dry run (the execution order), then `--audit` for a read-only report of where the machine stands. `--apply` converges the pool of selected apps and configurations in dependency order and reports anything it couldn't converge. See `docs/macos-bootstrap.md` and `docs/specs/execution-pool-and-audit.md`.

## Layout

- `profiles/`: machine identities and desired configuration groups/selections (schema 2).
- `catalog/configs/`: stable configuration IDs, with package collections in `packages/` and shell profile definitions in `profiles/`.
- `catalog/groups/`: reusable configuration groups, which can mix packages and settings.
- `inventory/imports/`: preserved source exports, never direct desired state.
- `platforms/`: OS-specific execution and provider implementations.
- `config/`: shared and platform-specific intent.
- `schemas/`, `distpy/tests/`, `docs/`: validation, tests, decisions and operator guidance.

See [architecture](docs/architecture.md), [Windows script review](docs/existing-scripts-review.md), and [outstanding decisions](docs/outstanding-decisions.md).
See [pinned apps](docs/specs/pinned-apps.md) for the Dock, taskbar and Start menu order.
See the [feature reference](docs/features/README.md) for available configurations and profile options.
See the [distribution pipeline specification](docs/specs/distribution-pipeline.md) for bundle contents and delivery behavior.
See the [package-kind migration](docs/specs/package-kind-migration.md) for the unified catalog, explicit prerequisites and schema changes, and [managed-file updates](docs/specs/managed-file-updates.md) for backups and consented replacement of local edits.
