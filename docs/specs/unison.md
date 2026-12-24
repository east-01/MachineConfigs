# Explicit sources, scripts, PATH and Unison

**Decision / implementation:** 2026-12-13, extending the
[package-kind migration](package-kind-migration.md). No package version pins.

## Explicit sources and external roots

Every per-OS `source` is a mapping with a known `type`; strings, absent types
and unknown types are errors. `common` still forbids `source`.

| Type | Fields | Bundle behavior |
|---|---|---|
| `repo-file` | `path`, relative to `config/` | copy to `config/<path>` |
| `external-file` | `root`, relative `path` | copy to `external/<root>/<path>` |
| `onepassword-field` | `vault`, `item`, `field`, optional `section` | reference only |
| `onepassword-attachment` | `vault`, `item`, `attachment`, optional `section` | reference only |

Existing per-kind credential fields (SMB `username_field` / `password_field`)
remain valid. All secret sources require `onepassword.session`; retrieved
content never enters bundles. Existing `config/` files have not moved.

File paths are relative slash-separated paths without empty, dot or parent
components, drive letters or control characters. Files and directories are
supported; `__pycache__` and `*.pyc` are omitted. Symlinks and Windows
junctions/reparse points are refused throughout source paths and descendants.

`distpy/source-roots.json` is committed, schema version 1:

```json
{"schema_version": 1, "machines": {
   "Ethan-Desktop": {"roots": {
     "scripts": "Z:\\Prog\\Scripts",
     "machine-secrets": "Z:\\Documents\\MachineSecrets"
   }}
}}
```

No CLI override. `socket.gethostname()` selects a case-insensitive machine
key; root names match `[a-z][a-z0-9-]*`. Add machines/roots here. Only selected
external sources require an available mapping/folder; errors name the
hostname, root and file to edit. Validation checks shape, known keys,
case-insensitive duplicate hostnames, root names and string paths, never
folder existence. Other profiles build on unlisted machines.

Review lists external files and SHA-256 before consent. The manifest adds
`build_machine` and `external_sources`: root name, Git revision and
`clean` / `dirty` state, or `not-a-git-checkout`, plus bundled-file hashes.
Absolute root paths are never recorded. `Z:\Prog\Scripts` is not a Git
checkout; file hashes provide provenance. Targets need no source roots;
rebuilding elsewhere needs that build machine's own mapping.

## `path-item`

One configuration appends one `directory`, never creates it or prepends it.
Windows accepts `%LOCALAPPDATA%`, `%USERPROFILE%`, `%ProgramFiles%`,
`%ProgramFiles(x86)%` or drive-rooted paths. Unix accepts `~/` or `/`.
Parent traversal/arbitrary variable expansion is refused.

Windows verifies user `HKCU\Environment\Path` read-only, comparing expanded
paths case-insensitively without trailing backslashes. Apply preserves raw
references and entry order, appends only if absent, writes `REG_EXPAND_SZ`,
and broadcasts `WM_SETTINGCHANGE`. No elevation or
`Environment.SetEnvironmentVariable`. The adapter refreshes process PATH
before subsequent package probes. Deselection never removes registry entries.

Unix requires at least one shell loader. The builder creates a quoted
`export PATH="$PATH":<directory>` snippet per required shell, expanding
leading `~` to `$HOME`. Generated files live in `generated/path/` in the
bundle. Loader members include selected path items before ordinary snippets.
The existing managed-file consumer installs them; deselection drops members
from loaders but keeps files. Unix traits: `replace_on_drift`,
`refresh_on_apply`; Windows: neither.

`path.machineconfigs-bin` uses `%LOCALAPPDATA%\MachineConfigs\bin` on Windows,
`~/.config/machineconfigs/bin` on Unix; requires Bash/Zsh loaders on macOS,
Bash on Linux.

## `bin-script`

Required: `command` matching `[a-z0-9][a-z0-9-]*`, `interpreter: python`,
a `repo-file` or `external-file` source, and `path.machineconfigs-bin` in
`requires`. Directory sources require relative `entry` naming an existing
script inside them; file sources do not use `entry`. No Python package
requirement: bootstrap guarantees Python 3.9+.

| OS | Script tree | Shim |
|---|---|---|
| Windows | `%LOCALAPPDATA%\MachineConfigs\Scripts\<command>\` | `%LOCALAPPDATA%\MachineConfigs\bin\<command>.cmd` |
| Unix | `~/.config/machineconfigs/scripts/<command>/` | `~/.config/machineconfigs/bin/<command>` (0700) |

Runtime interpreter discovery avoids upgrade breakage. Windows probes
working Python 3.9+ in bootstrap order: `py -3`, `python3`, `python`.
macOS uses `/usr/bin/python3`; Linux uses PATH's `python3`. Shims pass
arguments and exit codes through.

All payload files/shims use hash records, backup-before-update, silent updates
for unedited files, consented replacement for edits/unknown origin, and
unconditional linked-path refusal. Verify checks every file/shim without
executing payloads. Consumers preflight all expected files before changes.
All OSes have `replace_on_drift` and `refresh_on_apply`. Deselection keeps
files; obsolete files in a script tree are not pruned.

## Three Unison configurations

* `package.unison`: WinGet `bcpierce00.unison`, Homebrew **formula** `unison`,
  apt `unison`. Verify with `unison -version`; no unobserved file paths.
  Linux APT is probe-only: missing packages require manual installation.
* `unison.unattended`: kind `unison-hub-login`, common `hub: golth`,
  profile-overridable. Requires the package and, on Windows/macOS,
  `ssh.config`. Linux uses the user's SSH config: `ssh.config` has no Linux
  implementation. Add that dependency if support is added later.
* `unison.wrapper`: `bin-script`, command `unisonw`, Python,
  `source: {type: external-file, root: scripts, path: unisonw/unisonw.py}`.
  Requires the package, unattended readiness and managed-bin PATH.

The opt-in `unison` group selects all three. `desktop-unison` is a test
profile bound to the existing Ethan-Desktop identity, not an amendment to the
main workstation profile. Test groups must expand to exactly their declared
subjects plus requirements.

Readiness uses one shared read-only probe:

```text
ssh -o BatchMode=yes -o ConnectTimeout=10 -o StrictHostKeyChecking=yes -o UpdateHostKeys=no storage unison -version
```

It runs on audit/apply, never dry-run. Success with >= 2.52.0 is CONVERGED;
unreachable host, rejected key, missing executable, unparsable/old version is
MISSING with manual remediation. Apply returns no fix. Existing account/key
only: no key generation, known-host enrollment or hub configuration. The
wrapper is BLOCKED until readiness converges.

## Standalone tool and hub boundary

`unisonw` lives independently at `Z:\Prog\Scripts\unisonw\`, with
`unisonw.py`, `VERSION`, `README.md`, and stdlib tests. **Its README is the
tool specification.** MachineConfigs only installs its script, never imports
it. Python 3.9+, stdlib only; copying the script by hand is sufficient.

The user hand-writes `%APPDATA%\unisonw\config.ini` on Windows or
`~/.config/unisonw/config.ini` elsewhere, containing the SSH hub and absolute
safe POSIX ledger path. On Windows `unison.settings` installs an exported
copy and `-Export` saves it ([Export](export.md)); MachineConfigs never
composes its content.

**Unison profiles (operator decision, 2026-12-16):** on Windows, `unison.profiles` (kind `unison-profiles`) installs the operator's profiles. The builder copies the `documents` source root's `UnisonProfiles` folder (`Z:\Documents\UnisonProfiles` on Ethan-Desktop) into the bundle as `external/documents/UnisonProfiles`, and the consumer copies every file into `%USERPROFILE%\.unison`, keeping subfolders. They are managed files (`managed-file-updates.md`): a `<file>.sha256` record beside each, untouched copies refreshed from a newer bundle, edited copies DRIFT and replaced only with consent after a backup in `.unison\backup\`. Nothing else in `.unison` is changed or deleted: Unison's archives (`ar*`, `fp*`), logs and other profiles stay. Unison only reads `*.prf` as profiles, so the `.sha256` records don't disturb it; Unison's optional central backups (`backuplocation = central`) also default to `.unison\backup`, where the managed backups have timestamped names. The profiles are a snapshot from the build; rebuild after changing them. It is Windows-only, so profiles include it directly instead of through the cross-platform `unison` group.
The wrapper adds no Unison flags/defaults and leaves sync attached to the
terminal. Both ends must be >= 2.52.0, not version-equal.

The hub needs working SSH login, Unison on its SSH PATH, a POSIX shell with
`cat`/`mkdir`, and permission to create/append a ledger outside synced data.
Optional `flock` serializes append; otherwise plain `cat >>` is used.
MachineConfigs configures none of the hub.

One JSON Lines ledger records finish time (UTC), hostname, hub, profile,
extra arguments, result, exit code, versions and tool version; no transfer
counts or enumerated replica paths. JSON is sent on stdin. Results follow
Unison exits 0 complete, 1 skipped, 2 failed, 3 fatal. Compatibility refusal
is recorded and exits 10. Failed delivery spools locally, replays in order
next run, and turns otherwise successful exit into 11. `status` reads without
replay, groups profile/hostname, reports spool count and flags machines whose
last successful sync predates another machine's. See the standalone README
for durability/concurrency details and manual setup.

## Provider evidence

Rechecked 2026-12-13: `winget show --id bcpierce00.unison --exact --source
winget` reports 2.54.0, portable zip; Homebrew's formula API reports 2.54.0,
executable `unison`, not disabled/deprecated; Canonical's Resolute index
reports 2.53+1build1 (Universe, depends on `unison-2.53`). Ubuntu 22.04's
2.51.5 is below the floor. No package installation/upgrade was performed.

## Test record

2026-12-13, Ethan-Desktop, Windows 11 build 26200, Python 3.13.13 build venv,
PowerShell 5.1:

* `distpy/tests/validate-data.py`: PASS, 90 configurations.
* `python -m unittest discover -s distpy/tests`: 326 tests, OK, 15 skipped
  (platform-specific cases). The initial 120-second full-suite attempt timed
  out; reruns with a sufficient timeout passed. Final focused tests below
  were rerun after the last source/path validation hardening.
* `python -m unittest discover -s distpy/tests -p test_script_sources.py`:
  17 passed. Includes file/reference source types, traversal/junction rejection,
  hostname/root errors and schema, manifest/provenance, all-platform plans,
  fake SSH readiness, real Windows script/shim update/drift/replace, redirected
  HKCU PATH preservation/idempotence, Git Bash script/shim and PATH loader
  deselection. Shared shell tests ran under Git Bash, not native Linux/macOS.
* Standalone `python -m unittest discover -s Z:\Prog\Scripts\unisonw\tests`:
  22 passed; Python 3.9 syntax also checked by the standalone test work.
* Built `desktop-unison` version 0.1.16 with `--delivery finish
  --non-interactive --output-root
  C:\Users\mulle\AppData\Local\Temp\opencode\unison-directive-final`.
  The manifest records hostname/root state and the actual external script hash.
* Native bundled `configuremachine.ps1 -Profile desktop-unison -DryRun -Json
  -NonInteractive`: exit 0, five PLANNED nodes, `converged: null`.
  OS/architecture/hostname and bootstrap checks passed; no adapter/SSH probe.
* `git diff --check`: passed.

Tests isolate homes, redirect HKCU to a temporary sandbox and fake processes.
No real sync, package install, user configuration or hub setup was performed.
An initial standalone fake-process test accidentally invoked real SSH, which
failed DNS resolution; guards were added before passing runs (see its README).
Native macOS/Linux execution and live hub readiness remain unverified. Manual
hub/key setup and `config.ini` remain user responsibilities; Windows `.prf` files come from `unison.profiles`.
