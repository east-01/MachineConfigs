# Project audit, 2026-12-10

A snapshot of structure, outstanding work and improvements at bundle v0.1.11. It comes from reading the code and docs, the test suite on Windows 11, and the operator's `--audit` output from Mack. Findings are reported here, not fixed.

**Update, later on 2026-12-10:** items 1–4 under "Must fix before the Windows VM" and the profile validation gap (improvement 5) are done; see [Windows target](specs/windows-target.md). Python still has to be installed by hand first (item 5), and the runbook says how. The folder is now a git repository (improvement 1). The stale runbook and the execution spec's Mack row are corrected. Firefox, RustDesk and Xcode are now checked by their program file. The other findings are still open.

## Where it stands

- **Structure is sound.** Profiles and catalogs feed `distpy/build.py`, which emits one ordered `execution-plan.json`. A shared runner walks it through a per-OS adapter and consumer scripts. Intent, provider IDs and OS code are kept apart, as `AGENTS.md` asks.
- **macOS (Mack):** 19 CONVERGED, 3 MANUAL (Firefox, RustDesk, Xcode), 1 MISSING. The last was the signed-out 1Password check, which audit can now test or skip (see [Execution pool, audit and apply](specs/execution-pool-and-audit.md#testing-or-skipping-the-1password-check-in-an-audit)). That change is not yet validated on Mack.
- **Windows:** PowerShell snippets and WireGuard endpoint switching. No app installation.
- **Linux:** Bash snippets and a read-only apt probe.
- **Tests:** mostly run on Windows with fakes. Real Mack runs are recorded in the specs.

## Must fix before the Windows VM

1. **`profiles/winvm.json` cannot build.**
   - `operating_system` is `"Windows 11"`; the builder accepts only `windows`.
   - `architecture` is `x86`; Windows 11 is x64 or ARM64 only.
   - It selects `xcode`, Bash/Zsh snippets, and SSH/SMB configurations that have no Windows definition.
2. **No winget or Chocolatey provider.** Every package-mapped Windows app reports UNSUPPORTED. This is the largest piece of work. The package IDs are already researched in [Windows package mappings](specs/windows-package-mappings.md).
3. **SCP delivery is POSIX-only.** It runs `sh` commands remotely and requires `configuremachine.sh`. Use the USB installer for the VM, or add a Windows path.
4. **Missing Windows consumers:** tunnel import, `remote-login`, `power-settings`, SSH keys and config, SMB, and the 1Password session check.
5. **Python 3.9+ must be installed by hand first**, although Python is also one of the managed apps.

## Outstanding on Mack

- Reboot test: the tunnel, SSH and SMB coming back without a visit.
- `op whoami` under desktop-app integration (a local run, not SSH).
- Decision: a read-only 1Password service account instead of a full-account session.
- Decision: `sshd_config` hardening.
- Firefox and RustDesk have no automated check, so they stay MANUAL.

## Improvements, in priority order

1. **No version control.** The project folder has no `.git`. Bundles say "revision unknown", and the only history is `dist/`.
2. **`--json` output is not clean JSON.** The entry scripts on all three OSes print a banner to stdout before the runner's report.
3. **Mack's identity check is weak and hard-coded.** `platforms/macos/configuremachine.sh` accepts any `Macmini*` and only the profile name `mack`. It never compares the hostname (profile `mack`, actual `ethans-Mac-mini.lan`). A second Mac needs code changes.
4. **The Homebrew-missing hint is broken.** In the same script, `$(...)` is unescaped inside double quotes, so the script tries to run the missing `brew` instead of printing the command.
5. **Profile validation gap.** `distpy/tests/validate-data.py` never applies `schemas/profile.schema.json`, so it passes with the invalid `winvm.json`.
6. **Stale docs.**
   - README and `inventory-reconciliation.md` cite `apps.json` and `inventory/imports/`, which are absent.
   - `runbooks.md` says no Windows profile exists.
   - `architecture.md` still describes `yq` at runtime.
   - The execution spec's "Not yet run" test-record row for Mack is out of date.
7. **`distpy/build.py` is about 1,800 lines** covering catalogs, planning, bundling, USB and SCP. Split it when Windows delivery is added, not before.
