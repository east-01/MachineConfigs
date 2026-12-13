# MachineConfigs

Configuration-as-code for personal computers. This foundation keeps machine intent in profiles, logical application identities in a central catalog, and OS mechanisms in platform implementations. macOS is operational. Windows supports everything macOS does, but has not been applied on a real target yet (see [Windows target](docs/specs/windows-target.md)). Linux handles shell profiles only.

## Status

This phase is a reviewable foundation, not an unattended rebuild system. The Mack application selection is proposed and requires administrator review. `apps.json` is a preserved WinGet export, not desired state. `docs/inventory-reconciliation.md` records normalization; source warning output was supplied in the project request and is summarized in that report.

## First review on Mack

See [the concise machine setup runbooks](docs/runbooks.md) for the Mack deployment steps and Windows/Linux support status.

Build the Mack distribution locally. On Windows, the PowerShell wrapper prepares the Python environment:

```powershell
.\Build-Distribution.ps1 -Profile mack
```

Double-click `Build-Distribution.ps1` on Windows to set up the local Python environment and open the interactive menus. The build prompts for a profile if `--profile` was not provided, then offers the current version, a major/minor/patch bump, or a custom target version. After the archive is created, press Enter to finish, `u` to copy it to a selected USB volume, or `s` to copy it to a configured SSH target.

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

- `profiles/`: machine identities and desired application groups/selections.
- `catalog/`: stable logical application IDs and provider mappings.
- `inventory/imports/`: preserved source exports, never direct desired state.
- `platforms/`: OS-specific execution and provider implementations.
- `config/`: shared and platform-specific intent.
- `schemas/`, `distpy/tests/`, `docs/`: validation, tests, decisions and operator guidance.

See [architecture](docs/architecture.md), [Windows script review](docs/existing-scripts-review.md), [outstanding decisions](docs/outstanding-decisions.md), and the [2026-12-10 project audit](docs/project-audit-2026-12-10.md).
See [pinned apps](docs/specs/pinned-apps.md) for the Dock, taskbar and Start menu order.
See the [distribution pipeline specification](docs/specs/distribution-pipeline.md) for bundle contents and delivery behavior.
