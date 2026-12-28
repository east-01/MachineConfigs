# Execution pool, audit and apply

## Why

The macOS runner used to have five mutually exclusive modes (`--dry-run`, `--verify`, `--verify-applications`, `--apply-configurations`, `--install-applications`). Apps and configurations ran as separate stages, and the operator had to sequence them by hand. A configuration whose app prerequisite was missing was blocked until a rerun in another mode. Verification output was unstructured echo lines spread across two modes.

The runner treats **all configurations, including package installs and
readiness checks, as one pool**. It orders the pool by declared prerequisites
and converges as much as they allow. A read-only audit reports machine state.
The [package-kind migration](package-kind-migration.md) supersedes the old
application track, prefixed node IDs and node `type`. Historical test records
below describe the versions actually tested, not the new schema retroactively.

## Architecture

```text
build time (distpy/build.py)                 target machine
────────────────────────────                 ───────────────────────────────────────
profile + catalogs                           configuremachine.{sh,ps1}  (native: bootstrap,
  │ resolve_machine_selections_with_sources    │                          identity checks only)
  │ build_execution_plan                       ▼
  ▼                                          python3 -I platforms/shared/configure.py
execution-plan.json  ───── bundle ─────────▶   runner.cli → runner.engine → runner.report
(one ordered node list,                          │ (platform-agnostic: ordering, gating,
 references only, no secrets)                    │  statuses, text/JSON, exit codes)
                                                 ▼
                                             platforms/<os>/adapter.py  (probe / apply)
                                                 ▼
                                             platforms/<os>/consumers/*  (existing scripts)
```

- **Builder** (`distpy/build.py`): `build_execution_plan()` emits `execution-plan.json` for every platform. The old generated dispatchers (`apply-configurations.sh` / `.ps1`) and `application-plan.json` are gone. Per-kind argument validation (`consumer_args`, `readiness_args`) stays at build time, so a malformed catalog entry fails the build, not the target.
- **Core** (`platforms/shared/runner/`): Python 3.9+ standard library only. On macOS it runs under the Command Line Tools' `/usr/bin/python3`, which bootstrap already requires. It is started with `python3 -I`, so neither `PYTHONPATH` nor user site-packages can inject modules.
- **Adapters** (`platforms/{macos,linux,windows}/adapter.py`): implement `probe(node)` (read-only), `apply(node)` (returns `None` when there's no automatic remediation), `live_test(node)` (audit's consented test of an interactive readiness check; `None` when there is none), `unmanaged_inventory()` and `host_facts()`. They call the existing consumer scripts.
- **Providers** (`runner/providers.py`): `HomebrewProvider` (probe + install), `WingetProvider` and `ChocolateyProvider` (probe + install, see [Windows target](windows-target.md#applications)), and `AptProvider` (read-only probe).

## Kinds are intents; consumers are `(OS, kind)` implementations

A configuration `kind` names *what* is wanted (`remote-login`, `power-settings`, `ssh-config`), never *where*. Each OS that can realize a kind provides a consumer for that `(OS, kind)` pair, registered in `CONSUMERS` in `distpy/build.py` and dispatched by that OS's adapter and `consumers/dispatch.*`. Per-OS catalog blocks may carry different parameters for the same kind (for example pmset setting names under `macos:`), but the kind is the same. A configuration may list an OS before that OS has a consumer: the plan then shows it as `UNSUPPORTED: configuration kind 'X' has no <os> consumer`, which keeps the gap visible. Traits that depend on the implementation (`interactive`, `elevation`, `refresh_on_apply`) are attached to the `(OS, kind)` pair, not the kind. `distpy/tests/validate-data.py` enforces one kind per configuration across OSes, and that no kind is named after a platform.

## Node model

Execution-plan schema **3** (which added `stage`, `asks`, `session`, `export_only` and `export`) nodes carry `id`, `kind`, `name`,
`selected_via`, `depends_on`, `supported`, `detail`, kind-specific data and
behavior traits. IDs are catalog IDs such as `package.git`, `ssh.config`,
`onepassword.session`; there is no `type` or edge-prefix translation.

| Kind/model | Data |
|---|---|
| `package` | `provider`, `package` or manual `url`, optional `verify` (command/files only) |
| Ordinary configurations | Consumer `args`, references only |
| Snippet | One node per file, requiring its catalog shell loader |
| Shell loader | Derived ordered `members: [{id, source, order}]`; may be empty |
| Readiness | Own kind (`onepassword-session`, `wireguard-path`, etc.) and args |
| `os-app` | Launch target, read-only presence probe, no apply |

`CONSUMERS[(OS, kind)]` and package `PROVIDER_TRAITS[(OS, provider)]`
supply behavior: `interactive`, `elevation`, `refresh_on_apply`, `advisory`,
`live_testable`, `reapply_on_failed`, `replace_on_drift`, `probe_requires`, `section`.
The engine uses traits rather than type/kind tests. Plan-only uses node
detail, while reports group by section.

Edges come from one `requires: [id, …]` in each OS block. Checks are
directly selectable configurations with their own requirements.
Profile pin lists derive the sole extra edges; see [Pinned apps](pinned-apps.md).

`probe_requires` lists a subset of direct dependencies that must have
`CONVERGED` in this run before even a read-only probe is safe. The engine
reports `BLOCKED` without probing, collecting early consent or reusing a
receipt while any listed result is absent or unresolved. Windows uses this
for AgentConfigs until `windows.clear-apps` has restored local Documents.

**Ordering:** dependency-first Kahn ordering. Among available nodes, the [stage](unattended-apply.md#how-a-stage-is-derived) comes first, then configurations precede applications, with IDs breaking ties. An application still runs before a configuration that explicitly depends on it.
Unknown references, cycles and excluded requirements fail builds.
**Missing OS block:** selecting any such entry fails the build with sources
and a `configuration_excludes` hint. **Missing consumer:** an existing OS
block with no implementation remains a visible UNSUPPORTED node.

## Statuses

One vocabulary for audit and apply:

| Status | Meaning | Gates dependents open? |
|---|---|---|
| `CONVERGED` | Desired state present and verified | yes |
| `WARNING` | Advisory readiness check found something the operator should know about; never applied, never blocks | yes (counts as converged; listed under "Warnings") |
| `MISSING` | Not present; apply would act | no |
| `DRIFT` | Local edit, unknown-origin managed file, or unsafe path/block. Eligible managed files may be replaced only with consent and backup; unsafe paths/user-owned blocks never are | no |
| `BLOCKED` | A prerequisite is not satisfied; names the blocking node(s) and the observed state | no |
| `UNSUPPORTED` | An existing OS definition has no consumer for this platform | no |
| `MANUAL` | An engineer has to act or check by hand. Either an `https://` manual-install target (not installed by scripts) that was not found on disk, or an item that is installed but has neither a cataloged program file nor a usable command ("verify manually"). Listed under **Manual review**, not "Needs attention", and does not hold back convergence (operator decision, 2026-12-10). An absent manual install that something depends on still prevents it, because its dependents are BLOCKED | only when installed (`present: true`); a manual-install target blocks |
| `FAILED` | Probe or apply errored, or installed-but-verification-failed | no |
| `SKIPPED` | `--apply --non-interactive`: an interactive node that was needed but not run; the run is not converged. `--audit`: an interactive readiness check that was not tested (`waived: true`); listed under **Skipped**, does not hold back convergence | apply: no; audit: yes |
| `PLANNED` | Dry run only | — |

## How an application is checked

Operator decision (2026-12-10): the audit checks that an app's program file exists on disk. The package manager's word alone isn't enough, and most desktop apps have no version command.

Windows manual Store installs can declare `verify.appx_family` instead of a file or command. The Windows adapter checks the exact main package for the current user with `Get-AppxPackage`. A healthy, fully staged registration passes. An absent registration shows the Store link as MANUAL; incomplete installation or a probe error is FAILED. [WSL distributions](windows-target.md#wsl) have a separate registration and first-run check. Neither check can be overridden with `mcfg verify`.

1. The package manager is asked first. Not installed → MISSING, and nothing else is checked.
2. If the catalog lists `files`, one of them must exist. None → FAILED, with the paths that were tried. Apply doesn't reinstall an app that the package manager lists, so reinstall it by hand. If the app is installed in another folder, add that path to the catalog.
3. If there is a `command`, it must succeed.
4. A file or a command is enough for CONVERGED. With neither, the app is MANUAL.

A manual-install target (Xcode) has no package manager to ask: a file that is found makes it CONVERGED, "installed by hand".

A found file proves that the file is there, **not that the app starts**. The check only looks for the path; it doesn't open or run the file. It is also not a search for apps installed outside the package manager. The code is `find_program_file()` and `probe_application()` in `runner/providers.py`; the field is described in [Catalog format](catalog-format.md).

## Consumer exit-code contract

Every consumer's `verify` and `apply` modes use: **0** converged · **2** usage error · **3** unsupported · **4** missing (apply would fix) · **5** drift/conflict (apply refuses; review manually) · **6** skipped (needed approval this run did not have). Anything else is FAILED. The last line of output becomes the report detail. Verify modes now detect drift explicitly, so audit can tell "absent" from "present but modified". Before, both exited 4.

Changes to consumers made with this contract:
- `profile-snippets.sh`: fixed a guard that compared `bash:Darwin` with `bash-profile-snippet:Darwin`, so it never matched and every Bash/Zsh snippet run exited 2 on macOS and Linux. Verify now classifies drift (unmanaged loader, edited snippet, modified hook block).
- `ssh-config.sh`: verify detects an unmanaged or edited fragment and a modified Include block.
- `smb-share-mount.sh`: verify no longer runs the readiness probe (that's its own node now). It reports Keychain + LaunchAgent state and whether the share is currently mounted. Apply still re-runs the live readiness gate immediately before reading credentials.
- `wireguard-client-tunnel.sh`: verify checks the root-owned config's owner/mode, its non-secret settings sidecar and the boot LaunchDaemon, never the key. Handshake, route and TCP 445 are the `wireguard.smb-path` node. `wireguard-endpoint-switch.sh` installs the switch daemon. See [WireGuard tunnel and endpoint switching](wireguard-endpoint-switching.md).
- `ssh-authorized-keys.sh`: verify checks the file and its permissions. It never reads 1Password, so it can't prove the file contains every vault key. That's why the node is `refresh_on_apply`: every `--apply` re-runs the idempotent merge.
- Windows `profile-snippets.ps1` / `dispatch.ps1`: same contract. The snippet list is passed base64-encoded so Windows command-line quoting can't mangle it. The other Windows consumers follow the same contract; see [Windows target](windows-target.md).

## Modes

```text
configuremachine.sh --profile mack (--dry-run | --audit | --apply [--full] | --verify-manual | --export | --list | --status | --resume | --cancel) [--only ID ...] [-v | --verbose] [--json] [--non-interactive]
configuremachine.ps1 -Profile ID (-DryRun | -Audit | -Apply [-Full] | -VerifyManual | -Export | -List | -Status | -Resume | -Cancel) [-Only ID,...] [-v | -Verbose] [-Json] [-NonInteractive]
```

- **[Runtime state](mcfg-runtime.md)**: apply can reuse saved checks; `--full` bypasses them. `--status` reads the last checkpoint; `--resume` and `--cancel` act on an interrupted run with its own scope. Status and cancellation return 0 on success independently of the saved run's outcome.
- **`--verify-manual`**: [confirm pending manual packages](mcfg-runtime.md#manual-package-verification) interactively. Audit still probes packages and uses a valid confirmation only to supply the missing human check.
- **`--dry-run`**: prints the pool in execution order with each node's prerequisites. It probes nothing, retrieves nothing and changes nothing.
- **`--audit`**: probes nodes with satisfied `probe_requires` and changes no machine state (the engine never calls `apply`). If 1Password is signed out it offers to test or skip that check; see below. It runs live, non-mutating WireGuard handshake, route, TCP 445 and `op whoami` checks, never vault reads. Ordinary blockers still allow observations, for example `BLOCKED by wireguard.smb-path; observed MISSING: no Keychain credential`. Already-present state may be CONVERGED even when upstream readiness is down. Eligible file DRIFT says apply will offer replacement; audit never offers it.
- **`--apply`**: walks the pool in order. Satisfied nodes are left alone except `refresh_on_apply`. MANUAL and UNSUPPORTED are never forced; FAILED packages are not reinstalled (`reapply_on_failed: false`). Eligible DRIFT files may offer backup-and-replace, never without consent. Blockers prevent mutations and secret access. Applied nodes are probed again; independent nodes continue after failures. Homebrew uses `HOMEBREW_NO_INSTALL_UPGRADE=1` and `HOMEBREW_NO_AUTO_UPDATE=1`.
- **`--export`**: before a reset, writes the exports and probes only what they wait for; see [Export](export.md).
- **`--only ID`**: limits to an exact catalog ID (`package.git`, `ssh.config`, `zsh.example`) plus its dependency closure. There are no prefix shortcuts or snippet-group aliases.
- **`-v` / `--verbose`** (PowerShell `-v` / `-Verbose`): include **Unmanaged on this machine** in audit, apply and resume text reports. Ordinary text runs skip the provider inventory calls. JSON retains `unmanaged` regardless of verbosity. Inventory compares against the entire plan even for `--only`. This flag changes no removal, verification or recovery policy.
- **`--json`**: report schema **5** adds `exports` and `left_for_you`. Schema 4 replaced `nodes[].type` with `kind`; IDs and all dependency/blocker references use bare catalog IDs. It retains mode, bundle/host facts, convergence, summary, nodes, root causes, warnings, manual review, skipped and unmanaged lists. Historical schema 2 moved MANUAL items to review; schema 3 exempted audit-waived checks from convergence failures. Prompts go to stderr, never JSON stdout.
- **Exit codes**: 0 = converged (or dry run/list), also when MANUAL items remain for manual review or an audit skipped the 1Password check. 4 = not converged. 2 = usage error.

Removed flags fail with a pointer to their replacement: `--verify`/`--verify-applications` → `--audit`, `--apply-configurations`/`--install-applications` → `--apply`, `--module` → `--only`, `--list-apps`/`--list-modules` → `--list`.

The text report contains: a header (profile, bundle version, revision and build time from `BUILD-MANIFEST.json`, host facts), sections for applications, readiness checks and configurations, then **Needs attention**. That section lists root causes only (unsatisfied nodes that aren't merely BLOCKED), so fixing those clears the BLOCKED items. **Manual review** lists the MANUAL items (installed but not checkable, or installed by hand), which never make the run NOT CONVERGED on their own; the result line counts them (`Result: CONVERGED, with 3 items for manual review above`). Verbose reports also list unmanaged packages for information. Last are the summary counts and the result.

## Interactive and elevated nodes

`wireguard.talos-tunnel` (enrollment walkthrough, per-operation sudo/UAC),
`wireguard.endpoint-switch` (daemon installation), `onepassword.session`
(`op signin`) and Windows Chocolatey packages have `interactive` traits.
When needed, `--non-interactive` reports them SKIPPED, never prompts.
The runner never runs wholesale as root/administrator. Elevation remains
inside individual operations.

### 1Password over SSH

The `op` CLI's desktop-app integration only reaches the app in the logged-in GUI session, so it never works from an SSH login. The adapter therefore picks a sign-in mode per run:

- **`app`** (local runs): the probe runs `op whoami`; `--apply` runs `op signin`, which shows the app's prompt.

In both modes `--apply` runs `op signin` the way `eval $(op signin)` does: prompts on the terminal, stdout captured. `op` refuses to print a session to a terminal ("meant to be executed by your terminal"), which is what failed on Mack with v0.1.10. Blank and `#` comment lines are ignored, as the shell would; a lone `export OP_SESSION_…` line is kept (in app mode too, if the app integration is off); empty output in app mode means the app holds the session.
- **`manual`** (`SSH_CONNECTION` or `SSH_TTY` is set): password sign-in. `MCFG_OP_SIGNIN=app|manual` overrides the detection; any other value makes the check FAILED with the reason.

In manual mode:

- Every `op` call the runner starts gets `OP_BIOMETRIC_UNLOCK_ENABLED=false` (child processes only, never the operator's shell), so `op` doesn't try the unreachable app.
- The probe (read-only, audit-safe) runs `op account list --format json`, then `op whoami`. Neither reads vault items. With no account configured it reports MISSING; audit remains read-only and gives the `op account add` command as manual guidance.
- During interactive `--apply`, if no account is configured, the runner prompts for the sign-in address and email, then uses a hidden terminal prompt for the Secret Key. It passes the key only through `OP_SECRET_KEY` in the `op account add` subprocess environment—not argv, logs, reports, or persistent MachineConfigs settings. The CLI prompts directly for the password; account configuration is stored by the 1Password CLI. After account setup, apply continues to `op signin` and then resumes configurations that depend on the session. If setup is canceled or no terminal is available, only dependent configurations remain blocked and the report explains the next step.
- `--apply` runs `op signin` with stdin and stderr on the terminal (the password prompt) and only stdout captured. Apart from comments it accepts exactly one `export OP_SESSION_<id>="<token>"` line; anything else is MISSING "1Password sign-in did not return a session", and the output is discarded, never echoed.
- When `op signin` fails, for example after a mistyped password or code, and stdin and stderr are a terminal, the runner asks "Try again? [Y/n]" and runs it again, up to three attempts per run (added 2026-12-16). Without a terminal it doesn't retry.
- The token lives **in adapter memory only**, never argv, disk, logs or reports. The runner's own `op` checks receive it. Unix consumers can receive the session only on a direct `onepassword.session` edge. On Windows the [runner reads fields](mcfg-runtime.md#windows-1password) for consumers through a private channel.
- At the end of every `--audit`/`--apply` (in a `finally`, so also on Ctrl-C) the CLI calls `Adapter.finish()`. The adapter runs `op signout` with the session and forgets it, so the token is useless after the run instead of living for its ~30-minute idle timeout.

Accepted risks: a password session can reach every vault in the account, not only `MachineConfigs`; same-user processes can read the token from the three consumers' environments while they run; the master password is typed over SSH. A read-only MachineConfigs service account would remove the first risk and is tracked as a separate decision. If the account requires a hardware security key, CLI password sign-in may not work: use Screen Sharing and the app mode instead.

### Testing or skipping the 1Password check in an audit

**Decision (operator, 2026-12-10):** `--audit` asks whether to test 1Password or skip it, and skipping does not make the run NOT CONVERGED.

**Why:** a 1Password session is a live credential, not machine state. `--apply` over SSH signs out when it ends, so a later SSH audit has no session from it to find and always reported MISSING.

| Situation in `--audit` | Result | Converged? |
|---|---|---|
| Already signed in | CONVERGED, no prompt | yes |
| Skip, Enter or end of input | SKIPPED, "not tested (skipped by operator)" | yes |
| Test, sign-in works | CONVERGED | yes |
| Test, sign-in fails or no account is set up | MISSING with the reason | no |
| `--non-interactive`, or stdin/stderr is not a terminal | SKIPPED, "not tested (no prompt possible)" | yes |
| `op` is missing, or `MCFG_OP_SIGNIN` is invalid | BLOCKED / FAILED, no prompt | no |

- The rule uses `live_testable` for a MISSING node without blockers, not a readiness-type test. `onepassword-session` is the only such kind today.
- The test is the same sign-in `--apply` uses, followed by a new probe. It reads no vault items. A password session is signed out by `finish()`; in app mode the 1Password app keeps its own authorization.
- Skipping never hides a dependent. A missing `ssh.authorized_keys` is reported as MISSING, and the run is not converged.
- The prompt is written to stderr, so it adds nothing to `--json` output.
- `--apply` may set up a missing CLI account interactively; audit remains read-only.

### Managed-file updates and local edits

Snippet files and SSH fragments record hashes of installed bytes. Unedited
but outdated files are MISSING and apply backs them up and updates silently.
Locally edited or different unknown-origin files are DRIFT. Only
`replace_on_drift` nodes may offer the default-no stderr prompt during apply:

> `<id>` was edited on this machine. Replace it with the bundle's version? The current file is backed up first. [y/N]

Yes invokes consumer `replace`, then probes again and reports the backup.
No, Enter or EOF keeps DRIFT (“kept local edits (declined)”).
Audit never offers replacement; non-interactive/non-terminal runs never
replace. Startup-hook and SSH Include blocks in user-owned files, symlinks
and unsafe destinations remain manual-review DRIFT even with consent.
See [Managed-file updates](managed-file-updates.md) for adoption and backups.

## Remote Login (`ssh.remote-login`)

`catalog/configs/remote-access.yaml` defines `ssh.remote-login` (kind `remote-login`, consumer `platforms/macos/consumers/remote-login.sh`). It turns on the built-in OpenSSH server for the user running the configurator. Mack selects it.

- **No blocking prerequisites, on purpose.** Password SSH has to keep working even when the 1Password-backed `ssh.authorized_keys` node is blocked, so a 1Password problem never locks the operator out of remote access. Its only prerequisite is the advisory `filevault.unattended-boot` check, which can never block it.
- **verify** (read-only, no sudo): is TCP 22 on 127.0.0.1 accepting connections (launchd holds sshd's socket)? If not, `launchctl print-disabled system` says whether the service is turned off. If the `com.apple.access_ssh` group exists, SSH is restricted to its members, so verify checks that the current user is one. If the application firewall reports "block all incoming connections", that is DRIFT, because SSH is unreachable from the network.
- **apply** (interactive, sudo per operation): `sudo launchctl enable system/com.openssh.sshd`, then `sudo launchctl bootstrap system /System/Library/LaunchDaemons/ssh.plist` (ignored if already loaded). It then waits for port 22. If the access group restricts SSH and excludes the user, it adds the user with `dseditgroup`. It refuses to run as root, so it never targets the wrong account.
- **Not changed automatically:** the application firewall. "Block all incoming connections" is reported with instructions, because loosening a firewall is an operator decision. Apple-signed `sshd` is otherwise allowed by default. `sshd_config` hardening (for example disabling password authentication) is also not managed yet.
- **Fallback:** if launchd still doesn't accept connections, the report says to turn on System Settings > General > Sharing > Remote Login. `systemsetup -setremotelogin on` is not used, because on current macOS it requires granting Terminal Full Disk Access.
- **FileVault (advisory check `filevault.unattended-boot`):** with FileVault on, an unplanned reboot (power cut, crash) stops at the pre-boot unlock screen, so SSH is unavailable until someone unlocks the disk locally. The macOS adapter runs `/usr/bin/fdesetup status` (read-only, no sudo). "FileVault is Off" → CONVERGED. On or encrypting → WARNING, with the advice to use `sudo fdesetup authrestart` for planned remote reboots. Unparseable output or an error → WARNING "could not determine". The node is `advisory: true`: apply never changes it, and any probe failure degrades to WARNING rather than FAILED, so it never blocks remote login or affects the exit code. Changing FileVault is a security decision and is not managed.
- Windows uses the OpenSSH Server capability; see [Windows target](windows-target.md#remote-login). Linux has no consumer yet and reports UNSUPPORTED.
- **Needs validation on Mack:** the `launchctl enable`/`bootstrap` path and the `socketfilterfw --getblockall` output parsing on the installed macOS version.

## Power settings (`power.always-on`)

Kind `power-settings`; the macOS consumer is `platforms/macos/consumers/power-settings.sh`. Mack selects it so the machine stays reachable:

| pmset setting | Value | Why |
|---|---|---|
| `sleep` | 0 | Never put the system to sleep (display sleep is untouched) |
| `womp` | 1 | Wake for network access (works best over Ethernet) |
| `autorestart` | 1 | Boot again after a power failure |

- The settings live in the catalog's `macos:` block. The builder rejects names outside an allowlist (`sleep`, `womp`, `autorestart`, `displaysleep`, `disksleep`, `powernap`, `tcpkeepalive`) and anything but whole numbers; the consumer checks the allowlist again.
- **verify** (read-only, no sudo) parses `pmset -g`. Any value that differs is MISSING, with each `name have -> want` listed. A setting this Mac doesn't report (for example `womp` on hardware without it) is UNSUPPORTED.
- **apply** runs one `sudo pmset -a` with only the differing settings and prints each old -> new value, so no existing setting changes silently. It has no prerequisites.
- Windows uses `powercfg`; see [Windows target](windows-target.md#power). Linux has no settings or consumer yet and reports UNSUPPORTED.
- **Needs validation on Mack:** `pmset -g` output parsing on the installed macOS version.

## Pinned apps (`desktop.pinned-apps`)

Kind `pinned-apps` sets the exact, ordered app list of the macOS Dock, and the taskbar and Start menu layout policies on Windows (elevated, applied at sign-in, with user-made taskbar pins kept). A different list is MISSING, not DRIFT, because the operator chose an exact list and apply may replace it. On macOS it is neither interactive nor elevated. See [Pinned apps](pinned-apps.md).

## Unsupported / manual / not yet verified

- Linux APT is probe-only and has no unmanaged inventory. Homebrew formula
  support uses the existing Homebrew provider when available.
- Windows: nothing has been applied on a real target yet. The list is in [Windows target](windows-target.md#needs-validation-on-the-vm).
- `package.xcode` is never installed by scripts (App Store / developer download). It is CONVERGED when `/Applications/Xcode.app` with Info.plist is found and MANUAL otherwise.
- **Needs validation on Mack**: the audit's 1Password test-or-skip prompt over SSH and locally, whether `op whoami` reports a session reliably under desktop-app integration, and the WireGuard handshake/route readiness path (still the verification spike noted in `application-dependencies-and-verification.md`).
- The Mack identity gate in `platforms/macos/configuremachine.sh` is still specific to the Mack profile.

## Tests

`distpy/tests/test_runner.py` covers:
- Engine: audit never applies; BLOCKED propagates while independent nodes continue; DRIFT replacement requires both a trait and consent; converged nodes are skipped unless `refresh_on_apply`; `--non-interactive`; installed-but-unchecked MANUAL gates open while absent manual prerequisites block; probe exceptions become FAILED.
- Audit test-or-skip: every row of its table, the prompt, clean JSON, sign-out after a test, and no token in argv or reports.
- Plan slicing and ordering validation; the CLI (removed flags, one mode only, profile match, exit codes, JSON document, report sections).
- Homebrew install never upgrades and checks availability first; the verification allowlist; unmanaged inventory.
- macOS adapter argv construction, and that the `op` session probe runs `op whoami` only.
- The real shared Bash snippet consumer under Git Bash (missing → apply → converged → hand-edit → DRIFT, which apply refuses).
- The real Windows PowerShell snippet consumer with a redirected `LOCALAPPDATA`/`$PROFILE`.

`distpy/tests/test_build.py` covers mixed-graph ordering on the Mack profile, determinism, secret-free plans, cross-type cycle rejection, unsupported-kind visibility, bundle contents for all three platforms, and the repeat-build command echoing `-Bump`.

### Test record

| Date | OS | Ran | Result |
|---|---|---|---|
| 2026-12-25 | Windows 11 x64, PowerShell and Git Bash | Runner, runtime, export and migration suites plus the resume verbosity test. Checked default, verbose and JSON inventory behavior, native flag forwarding, both Unix entry points with `bash -n` and the catalog validator. | 171 tests passed; shell syntax passed; 131 configurations validated. No live macOS or Linux runs. |
| 2026-12-13 | Windows 11 build 26200, Python 3.13 build venv, PowerShell 5.1; WSL/Linux for shared Unix consumers | Runner/build/provider/consumer suites, validator, all-profile archive builds and isolated JSON dry-runs; Python 3.9 syntax, Bash syntax and PowerShell parser checks | See [migration integration record](package-kind-migration.md#test-record). Native target deployment was not run |
| 2026-12-10 | Windows 11 build 26200 (build PC, unelevated) | Program-file check: full suite, validator, Python 3.9 syntax; read-only `winvm` audit of this PC from a trial bundle in a temporary folder | 209 tests OK (1 skipped); validator PASS; the 8 installed apps that now have only a file check were found (Arduino IDE, Docker, .NET 8, Firefox, MiKTeX, Strawberry Perl, Unity Hub, VS Build Tools). The audit showed that Wireshark's old `tshark` command fails because it isn't on PATH, so it uses a file too. Not yet run on Mack or the VM |
| 2026-12-10 | Windows 11 build 26200 (build PC, unelevated, PowerShell 5.1) | Windows providers, adapter and consumers; 1Password session code shared with macOS: see [Windows target](windows-target.md#test-record) | 197 tests OK (1 skipped); validator PASS |
| 2026-12-10 | macOS (Mack) | `--apply` and `--audit` run by the operator: 19 CONVERGED, 3 MANUAL, with only the signed-out 1Password check open. After the test-or-skip change the operator reports it "works well"; no output was recorded | Works (operator report) |
| 2026-12-10 | Windows 11 (build venv, Git Bash) | Audit test-or-skip for `check:onepassword.session` (JSON schema 3): full suite, validator, `bash -n configuremachine.sh`, Python 3.9 `ast` check | 147 tests OK (1 skipped); validator PASS |
| 2026-12-10 | Windows 11 (build venv, Git Bash) | MANUAL items moved to a **Manual review** section and no longer block `converged` (JSON schema 2); WireGuard client-key record and drift check: full suite, validator, `bash -n` | 133 tests OK (1 skipped); validator PASS |
| 2026-12-09 | Windows 11 (build venv, Python 3.13) | `op signin` stdout captured in every mode (eval semantics, `#` comments ignored) after Mack's v0.1.10 run hit op's "run eval $(op signin)" refusal: full suite | 125 tests OK |
| 2026-12-09 | Windows 11 (build venv, Python 3.13) | 1Password over SSH: sign-in mode detection, in-memory session token scoped to `OP_KINDS`, `op signout` via `Adapter.finish()`, `process.interactive_capture_stdout`: full suite, validator, Python 3.9 `ast` check. Not yet run against a real `op` on Mack | 124 tests OK; validator PASS |
| 2026-12-09 | Windows 11 | WireGuard endpoint switching (macOS + Windows), tunnel moved to `/etc/wireguard` with boot persistence, `common:`/`configuration_settings` layering: full suite, validator, `bash -n`, PowerShell parser, bundled `--dry-run` | 112 tests OK; validator PASS |
| 2026-12-09 | Windows 11 | SCP delivery prints `ssh -t … --apply/--audit` commands; macOS entry script falls back to the standard Homebrew prefix and shows the `/usr/bin/python3` shim's own error: full suite, validator, `bash -n configuremachine.sh` | 75 tests OK; validator PASS |
| 2026-12-09 | Windows 11 | `UNVERIFIED` folded into `MANUAL` (with `present` so installed items still gate dependents open); interactive applies forward stderr live and report its last line as the failure reason; `op read --force` in `ssh-authorized-keys.sh`: full suite, `bash -n` | 73 tests OK |
| 2026-12-09 | Windows 11 | Build review now prints a "Readiness checks" table (checks pulled in through `requires` were previously invisible before the build prompt): full suite | 70 tests OK |
| 2026-12-09 | Windows 11 | Added the `WARNING` status and the advisory `filevault.unattended-boot` check: full suite, validator | 69 tests OK; validator PASS |
| 2026-12-09 | Windows 11 | Added `ssh.remote-login` and `power.always-on`, kinds rekeyed as intents with `(OS, kind)` consumers: full suite, validator, `bash -n` on `remote-login.sh`, `power-settings.sh`, `dispatch.sh` | 65 tests OK; validator PASS |
| 2026-12-09 | Windows 11 (Python 3.13, Git Bash, Windows PowerShell 5.1) | `python -m unittest discover -s distpy/tests -p "test_*.py"`; `python distpy/tests/validate-data.py`; Python 3.9 syntax check (`ast.parse(feature_version=(3, 9))`) of the runner and adapters; Mack bundle build + bundled `--dry-run`; Windows test bundle `--audit` against the live user profile (read-only) | 59 tests OK; validator PASS |
| 2026-12-09 | macOS (Mack), bundle v0.1.10 over SSH | `--apply`: password sign-in prompt, CONVERGED "password session for this run"; `ssh.authorized_keys` applied from the vault in the same run | 1Password over SSH works |
| — | macOS (Mack) | **Not yet run:** a reboot test of the tunnel, SSH and the share | — |

Native macOS tooling and authorization still require validation on Mack.
Off-target testing is no longer limited to syntax checks: the migration ran
the real SSH fragment and shared snippet consumers under WSL/Linux with
isolated homes, and exercised Darwin dispatch with fake OS tools. Existing
WireGuard tests likewise use fake macOS tools. Those executions do not
establish native macOS, live vault, tunnel or mount behavior; historical
rows above retain their original scope.
