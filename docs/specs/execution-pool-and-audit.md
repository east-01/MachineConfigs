# Execution pool, audit and apply

## Why

The macOS runner used to have five mutually exclusive modes (`--dry-run`, `--verify`, `--verify-applications`, `--apply-configurations`, `--install-applications`). Apps and configurations ran as separate stages, and the operator had to sequence them by hand. A configuration whose app prerequisite was missing was blocked until a rerun in another mode. Verification output was unstructured echo lines spread across two modes.

The runner now treats **applications, configurations and readiness checks as one pool**. It orders the pool by declared prerequisites and converges as much of it as the prerequisites allow. A single read-only **audit** reports where the machine stands against the bundle.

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

Each node in `execution-plan.json` has `id`, `type` (`application` / `configuration` / `readiness`), `name`, `selected_via`, `depends_on`, plus type-specific fields:

| Type | IDs | Fields |
|---|---|---|
| application | `app:<logical id>` | `target` (provider mapping or `https://` manual URL or `null`), `verification` |
| configuration | `config:<logical id>` | `kind`, `args` (references only), `supported`, `interactive`, `elevation`, `refresh_on_apply` |
| snippet group | `config:<kind>s` (for example `config:zsh-profile-snippets`) | `members: [{id, source, order}]`. One node per shell, because the consumer regenerates one loader per shell |
| readiness | `check:<logical id>` | `check` (`wireguard-path`, `onepassword-session`), `args`, `supported`, `interactive` |

Edges come from the catalog: app `depends_on` and `requires_configurations`, and config/readiness `requires.applications`, `requires.configurations` and `requires.readiness_checks`. Readiness checks are now catalog entries with an explicit `check:` type, and they can have their own `requires`. For example, `wireguard.smb-path` requires `wireguard-tools` plus the `wireguard.talos-tunnel` and `wireguard.endpoint-switch` configurations. Their requirements join the selection closure during resolution.

**Ordering**: Kahn's algorithm with a deterministic tie-break (applications, then configurations and readiness checks, then by ID). Cycles across any mix of types fail the build. So do unknown references and conflicts with an explicit exclusion.

**Unsupported is visible, not fatal**: a selected configuration without a consumer for the target OS becomes an `UNSUPPORTED` node with a reason. Before, it aborted the whole build.

## Statuses

One vocabulary for audit and apply:

| Status | Meaning | Gates dependents open? |
|---|---|---|
| `CONVERGED` | Desired state present and verified | yes |
| `WARNING` | Advisory readiness check found something the operator should know about; never applied, never blocks | yes (counts as converged; listed under "Warnings") |
| `MISSING` | Not present; apply would act | no |
| `DRIFT` | Present but differs in a way apply refuses to overwrite (modified managed file, unmanaged file at a managed path, symlink) | no |
| `BLOCKED` | A prerequisite is not satisfied; names the blocking node(s) and the observed state | no |
| `UNSUPPORTED` | No mapping/consumer for this platform | no |
| `MANUAL` | An engineer has to act or check by hand. Either an `https://` manual-install target (not installed by scripts) that was not found on disk, or an item that is installed but has neither a cataloged program file nor a usable command ("verify manually"). Listed under **Manual review**, not "Needs attention", and does not hold back convergence (operator decision, 2026-12-10). An absent manual install that something depends on still prevents it, because its dependents are BLOCKED | only when installed (`present: true`); a manual-install target blocks |
| `FAILED` | Probe or apply errored, or installed-but-verification-failed | no |
| `SKIPPED` | `--apply --non-interactive`: an interactive node that was needed but not run; the run is not converged. `--audit`: an interactive readiness check that was not tested (`waived: true`); listed under **Skipped**, does not hold back convergence | apply: no; audit: yes |
| `PLANNED` | Dry run only | — |

## How an application is checked

Operator decision (2026-12-10): the audit checks that an app's program file exists on disk. The package manager's word alone isn't enough, and most desktop apps have no version command.

1. The package manager is asked first. Not installed → MISSING, and nothing else is checked.
2. If the catalog lists `files`, one of them must exist. None → FAILED, with the paths that were tried. Apply doesn't reinstall an app that the package manager lists, so reinstall it by hand. If the app is installed in another folder, add that path to the catalog.
3. If there is a `command`, it must succeed.
4. A file or a command is enough for CONVERGED. With neither, the app is MANUAL.

A manual-install target (Xcode) has no package manager to ask: a file that is found makes it CONVERGED, "installed by hand".

A found file proves that the file is there, **not that the app starts**. The check only looks for the path; it doesn't open or run the file. It is also not a search for apps installed outside the package manager. The code is `find_program_file()` and `probe_application()` in `runner/providers.py`; the field is described in [Catalog format](catalog-format.md).

## Consumer exit-code contract

Every consumer's `verify` and `apply` modes use: **0** converged · **2** usage error · **3** unsupported · **4** missing (apply would fix) · **5** drift/conflict (apply refuses; review manually). Anything else is FAILED. The last line of output becomes the report detail. Verify modes now detect drift explicitly, so audit can tell "absent" from "present but modified". Before, both exited 4.

Changes to consumers made with this contract:
- `profile-snippets.sh`: fixed a guard that compared `bash:Darwin` with `bash-profile-snippet:Darwin`, so it never matched and every Bash/Zsh snippet run exited 2 on macOS and Linux. Verify now classifies drift (unmanaged loader, edited snippet, modified hook block).
- `ssh-config.sh`: verify detects an unmanaged or edited fragment and a modified Include block.
- `smb-share-mount.sh`: verify no longer runs the readiness probe (that's its own node now). It reports Keychain + LaunchAgent state and whether the share is currently mounted. Apply still re-runs the live readiness gate immediately before reading credentials.
- `wireguard-client-tunnel.sh`: verify checks the root-owned config's owner/mode, its non-secret settings sidecar and the boot LaunchDaemon, never the key. Handshake, route and TCP 445 are the `check:wireguard.smb-path` node. `wireguard-endpoint-switch.sh` installs the switch daemon. See [WireGuard tunnel and endpoint switching](wireguard-endpoint-switching.md).
- `ssh-authorized-keys.sh`: verify checks the file and its permissions. It never reads 1Password, so it can't prove the file contains every vault key. That's why the node is `refresh_on_apply`: every `--apply` re-runs the idempotent merge.
- Windows `profile-snippets.ps1` / `dispatch.ps1`: same contract. The snippet list is passed base64-encoded so Windows command-line quoting can't mangle it. The other Windows consumers follow the same contract; see [Windows target](windows-target.md).

## Modes

```text
configuremachine.sh --profile mack (--dry-run | --audit | --apply | --list) [--only ID ...] [--json] [--non-interactive]
configuremachine.ps1 -Profile ID (-DryRun | -Audit | -Apply | -List) [-Only ID,...] [-Json] [-NonInteractive]
```

- **`--dry-run`**: prints the pool in execution order with each node's prerequisites. It probes nothing, retrieves nothing and changes nothing.
- **`--audit`**: probes every node and changes no machine state (the engine never calls `apply`). If 1Password is signed out it offers to test or skip that check; see below. It runs the live, non-mutating checks: WireGuard handshake, route and TCP 445, plus `op whoami` for the 1Password session. It never reads vault items or secrets. A node whose prerequisite isn't satisfied is still probed, so the report shows its real state, for example `BLOCKED by check:wireguard.smb-path; observed MISSING: no Keychain credential`. A node that is already in place reports CONVERGED even when an upstream readiness check is down.
- **`--apply`**: walks the pool in order. Satisfied nodes are left alone, except `refresh_on_apply`. DRIFT, MANUAL and UNSUPPORTED nodes are reported, never forced. A node with an unsatisfied prerequisite is BLOCKED, so no mutation or secret retrieval happens. Otherwise the node is applied and then re-probed. One failure blocks only its transitive dependents; independent nodes still converge. Homebrew installs use `HOMEBREW_NO_INSTALL_UPGRADE=1` and `HOMEBREW_NO_AUTO_UPDATE=1`, so installing a missing package never upgrades anything else.
- **`--only ID`**: limits the run to a node plus its dependency closure. Accepts `app:git`, `config:ssh.config`, a bare logical ID (`git`), or a snippet member ID (`zsh.example`).
- **`--json`**: the same report as a document (`schema_version`, `mode`, `bundle`, `host`, `converged`, `summary`, `nodes[]` (each with `present`), `root_causes[]`, `warnings[]`, `manual_review[]` (each `id`, `detail`, `present`), `skipped[]` (each `id`, `detail`, `observed`), `unmanaged`). Schema version 2: `converged` no longer counts MANUAL items as failures. Schema version 3: nor checks an audit left untested (`nodes[].waived`, listed in `skipped[]`).
- **Exit codes**: 0 = converged (or dry run/list), also when MANUAL items remain for manual review or an audit skipped the 1Password check. 4 = not converged. 2 = usage error.

Removed flags fail with a pointer to their replacement: `--verify`/`--verify-applications` → `--audit`, `--apply-configurations`/`--install-applications` → `--apply`, `--module` → `--only`, `--list-apps`/`--list-modules` → `--list`.

The text report contains: a header (profile, bundle version, revision and build time from `BUILD-MANIFEST.json`, host facts), sections for applications, readiness checks and configurations, then **Needs attention**. That section lists root causes only (unsatisfied nodes that aren't merely BLOCKED), so fixing those clears the BLOCKED items. **Manual review** lists the MANUAL items (installed but not checkable, or installed by hand), which never make the run NOT CONVERGED on their own; the result line counts them (`Result: CONVERGED, with 3 items for manual review above`). After that comes **Unmanaged on this machine**: Homebrew formulae installed on request and casks that the plan doesn't name. It is informational and never acted on. Last are the summary counts and the result.

## Interactive and elevated nodes

`config:wireguard.talos-tunnel` (enrollment or migration walkthrough, one `sudo` per install/launchctl operation), `config:wireguard.endpoint-switch` (`sudo` to install the daemon; UAC on Windows) and `check:onepassword.session` (`op signin`: the desktop app's approval prompt locally, the account password over SSH; see below) are marked `interactive`. `--non-interactive` reports them SKIPPED. On Windows, every item that needs administrator rights prompts through UAC at the desktop. The runner never runs as root. Elevation stays inside the single operation that needs it.

### 1Password over SSH

The `op` CLI's desktop-app integration only reaches the app in the logged-in GUI session, so it never works from an SSH login. The macOS adapter therefore picks a sign-in mode per run:

- **`app`** (local runs): the probe runs `op whoami`; `--apply` runs `op signin`, which shows the app's prompt.

In both modes `--apply` runs `op signin` the way `eval $(op signin)` does: prompts on the terminal, stdout captured. `op` refuses to print a session to a terminal ("meant to be executed by your terminal"), which is what failed on Mack with v0.1.10. Blank and `#` comment lines are ignored, as the shell would; a lone `export OP_SESSION_…` line is kept (in app mode too, if the app integration is off); empty output in app mode means the app holds the session.
- **`manual`** (`SSH_CONNECTION` or `SSH_TTY` is set): password sign-in. `MCFG_OP_SIGNIN=app|manual` overrides the detection; any other value makes the check FAILED with the reason.

In manual mode:

- Every `op` call the runner starts gets `OP_BIOMETRIC_UNLOCK_ENABLED=false` (child processes only, never the operator's shell), so `op` doesn't try the unreachable app.
- The probe (read-only, audit-safe) runs `op account list --format json`, then `op whoami`. Neither reads vault items. With no account configured it reports MISSING and prints the `op account add …` command to run **once by hand**; the runner never adds an account, because that is a lasting change to `~/.config/op`.
- `--apply` runs `op signin` with stdin and stderr on the terminal (the password prompt) and only stdout captured. Apart from comments it accepts exactly one `export OP_SESSION_<id>="<token>"` line; anything else is MISSING "1Password sign-in did not return a session", and the output is discarded, never echoed.
- The token lives **in adapter memory only**. It is never put in argv, written to disk, logged, or placed in a detail or the report. It is passed through the environment to the `op` checks and to consumers of the 1Password-backed kinds (`OP_KINDS` in the macOS adapter, kept equal to the builder's `SECRET_BACKED_KINDS` by a test); other consumers get nothing.
- At the end of every `--audit`/`--apply` (in a `finally`, so also on Ctrl-C) the CLI calls `Adapter.finish()`. The macOS adapter runs `op signout` with the session and forgets it, so the token is useless after the run instead of living for its ~30-minute idle timeout.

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

- The rule applies to `interactive` readiness checks that probe MISSING with no blockers. `onepassword-session` is the only one today.
- The test is the same sign-in `--apply` uses, followed by a new probe. It reads no vault items. A password session is signed out by `finish()`; in app mode the 1Password app keeps its own authorization.
- Skipping never hides a dependent. A missing `ssh.authorized_keys` is reported as MISSING, and the run is not converged.
- The prompt is written to stderr, so it adds nothing to `--json` output.
- `--apply` is unchanged.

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

- Linux package provider: apt is probe-only, and there's no unmanaged inventory.
- Windows: nothing has been applied on a real target yet. The list is in [Windows target](windows-target.md#needs-validation-on-the-vm).
- `app:xcode` is never installed by scripts (App Store / developer download). It is CONVERGED when `/Applications/Xcode.app` is found and MANUAL otherwise.
- **Needs validation on Mack**: the audit's 1Password test-or-skip prompt over SSH and locally, whether `op whoami` reports a session reliably under desktop-app integration, and the WireGuard handshake/route readiness path (still the verification spike noted in `application-dependencies-and-verification.md`).
- The Mack identity gate in `platforms/macos/configuremachine.sh` is still specific to the Mack profile.

## Tests

`distpy/tests/test_runner.py` covers:
- Engine: audit never applies; BLOCKED propagates transitively while independent nodes converge; DRIFT is never applied; converged nodes are skipped unless `refresh_on_apply`; `--non-interactive`; an installed-but-unchecked MANUAL item gates open and leaves the run converged with a manual-review entry, while an absent manual install blocks its dependents (so the run is not converged); probe exceptions become FAILED.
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

The macOS-only consumers (`ssh-config.sh`, `ssh-authorized-keys.sh`, `smb-share-mount.sh`, `wireguard-*.sh`) use BSD `stat` and macOS tooling, so they were only syntax-checked (`bash -n`) on Windows.
