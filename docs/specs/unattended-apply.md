# Unattended apply

**Status:** implemented 2026-12-16; see [Test record](#test-record). Not yet run elevated or on a target.

## Goal

Start `-Apply` on a freshly reset Windows machine, answer everything in the
first few minutes, and walk away. After that the run never waits for input.
What it can't do alone is listed at the end of the report.

Three changes get there:

1. An [elevated helper](#elevated-helper): one UAC prompt for the whole run.
2. A [question phase](#question-phase): every question is asked, and every
   1Password read is done, at the start.
3. [Export](export.md) restores the WireGuard key and address, so the tunnel
   asks nothing.

## Elevated helper

**Decision (operator, 2026-12-16):** one UAC prompt per run starts a helper
that performs the run's elevated operations. This amends the rule "elevate
only individual operations": each operation is still separate and
allowlisted, and the runner itself is never elevated. Only the UAC prompt is
shared. `AGENTS.md` and [Windows target](windows-target.md#elevation) record the change.

**Before this change,** `Invoke-Elevated` started one UAC prompt per
operation. Now only `helper-start.ps1` can show UAC. Without a helper, or an
already elevated session, `Invoke-Elevated` returns exit 6 (SKIPPED) and never
prompts.

**With the helper:**

- At the start of an `-Apply` or `-Export` that has elevated operations, the
  runner starts `elevated-helper.ps1` with one UAC prompt.
- `Invoke-Elevated` sends its request to the helper instead of starting a new
  process, and gets the same result back.
- Two consumers change to fit:
  - `wireguard-endpoint-switch` starts its installer with its own `RunAs`. It
    becomes an allowlisted operation, or it would show a second UAC prompt in
    stage 3.
  - `wireguard-client-tunnel` asks with `Read-Host` inside the elevated step.
    Its questions move to the unelevated consumer, because the helper never
    prompts.
- **Channel:** a named pipe with a random name, created by the helper. Its
  access list allows only the user who started the run. The pipe name and a
  random per-run token are passed in a temporary file only that user can
  read. Every request must carry the token. The token doesn't keep out other
  programs of the same user; the hardening below is what limits them.
- **Secrets may pass through the channel**, both ways. They never appear in
  argv, logs, reports or files on disk. This replaces today's rule that
  elevated requests never hold a secret.
- **Lifetime:** the helper exits when the runner process exits (end of run,
  Ctrl-C, crash). It has no idle timeout, because an hour-long transfer in
  stage 3 may come before the next elevated operation.
- **Declined UAC:** the run continues without elevation, and every elevated
  operation is SKIPPED with "administrator approval was declined".
- **Already elevated** (an administrator's SSH session): no helper. Operations
  run directly, as today.

### Hardening (required)

**Decision (operator, 2026-12-16):** the helper ships only with 1-5. Requirements 6
and 7 were added the same day, after an adversarial review.

1. **Fixed at approval.** The runner puts the manifest's SHA-256 on the
   helper's elevation command line. Once elevated, the helper copies the plan,
   the elevated scripts and the libraries and files they use into a new folder
   that only Administrators and SYSTEM can write. It checks the copies against
   that manifest, then runs only from them. It never rereads the bundle, and
   it deletes the folder on exit.
2. **Allowlist from the plan.** A request names a node and an operation. The
   operation must belong to that node in the copied plan, and the helper takes
   every fixed argument (packages, power settings, networks, pins, endpoints)
   from that plan, not from the request.
3. **No paths from requests.** Today's `Destination`, `Marker`, `KeyFile` and
   `ServerConfig` arguments are removed; the helper derives those paths
   itself. It also derives the user's SID from the pipe client.
4. **Run-time values only while the operator is present.** A few values can't
   be in the plan: authorized keys, the remote-shutdown key, WireGuard keys and
   address, and recorded packages to uninstall. Each is format-checked and
   accepted only in stages 1 and 2. At the end of stage 2 the runner closes
   that window, and the helper can't reopen it. In stage 3 the helper does
   only what the plan fixes.
5. **Clean environment.** It is started through System32's `cmd.exe /d`,
   which clears the .NET profiler and startup variables before PowerShell
   loads. The helper then keeps only an allowlist of variables and sets `PATH` and `PSModulePath` to
   machine-wide, administrator-writable folders only, loads no PowerShell
   profile, and starts `winget`, `choco` and `wg` by full path.

6. **Trusted paths.** Before it uses anything under `%ProgramData%`, where
   every user may create folders, an operation checks that it is owned by
   administrators and not writable by others, and refuses it otherwise. It
   starts programs with CreateProcess, not through the user's registry.
7. **Deadlines.** A client that connects and leaves at any moment is
   disconnected through Windows itself, because .NET can't always do it. A client has 10 seconds for its request and 5 to read the
   response, so none can hold the helper.

**Remaining accepted risk:**

- During stages 1 and 2, a program running as the same user could supply a
  run-time value, such as its own authorized key.
- A bundle or runner altered before UAC is approved is trusted, as it is today.
- winget and the installers it and Chocolatey start can consult the user's
  registry themselves.
- UAC is not a hard boundary between programs of the same administrator
  account, so hardening reduces this risk and doesn't remove it.

### Installers that need administrator rights

**Decision (operator, 2026-12-16):** make walking away reliable, by installing
machine-wide apps through the helper and stopping installs that get stuck.

winget runs unelevated, and an installer that needs administrator rights asks
for UAC by itself.

- **`elevated_install: true`** marks such a package. The helper installs it
  with winget by full path, so it shows no prompt. Chocolatey packages always
  go through the helper.
- **How packages were classified (2026-12-16):** from each winget manifest's
  `Scope` and `ElevationRequirement`, plus the scope installed on Ethan-Desktop.
  Machine-only installers, and those winget installed machine-wide there, are
  marked. Per-user, portable and MSIX installers are not: some refuse to run
  elevated. A test requires the known machine-wide set to stay marked.
- **Dependencies count:** winget installs a package's dependencies itself.
  `uv` needs the VC++ runtime, so it requires `package.vcredist-x64`, which is
  marked.
- **A new package** needs the same check: `winget show --id <id>` and its
  manifest's `Scope`.
- **Unity Hub** has an MSIX and a machine installer, and is installed
  machine-wide here. It is marked: both install elevated.
- **Uncertain until the VM run:** Roblox (listed machine-wide, shipped portable), SignalRGB (no declared
  scope), and whether each marked installer works elevated. An unmarked one
  that asks fails when UAC times out, after about 2 minutes.
- **`--non-interactive`** now skips marked packages outside an elevated
  session, because installing them needs approval.

### Time limits

Every Windows install and uninstall has a limit: 45 minutes, or the catalog's
`install_timeout_minutes` (1 to 1440; Docker 90, VS Build Tools 180). At the
limit the installer and what it started are stopped, the step is FAILED, and
the run continues.

- An elevated install is stopped by the helper, because the runner can't stop
  an elevated process. The runner waits 2 minutes longer for that answer.
- The runner waits for the installer, not for its output to close: an app
  that starts itself after installing would otherwise hold the run.
- A stopped MSI can keep Windows Installer busy, so the next MSI may fail
  until a rerun.

## Question phase

`-Apply` asks every question it can before doing the long work. After the
phase, the run behaves as if `--non-interactive` were set: a step that would
need input is SKIPPED, never waited for.

### How it works

**Decision (operator, 2026-12-16):** everything that needs 1Password is done
first, then the rest. A long step, such as an hour-long game transfer, must
never run between the sign-in and the last 1Password read.

The builder orders the plan in three stages, dependency-first within each:

| Stage | Contains | Operator |
|---|---|---|
| 1. Prepare | Steps with the `asks` trait that don't need 1Password, and every prerequisite of those steps and of the 1Password steps that can run before sign-in | Present |
| 2. 1Password | The session step, every step that requires it directly, steps with `asks` that need it, and any step that must run between those | Present |
| 3. Everything else | All remaining steps: other packages, long transfers, WSL | Can leave |

- **The catalog has no stage field.** See
  [How a stage is derived](#how-a-stage-is-derived).
- Sign-in is as late as it can be, so installing its prerequisites doesn't use
  up the session.
- A long step lands in stages 1 or 2 only if a 1Password step or a question
  depends on it. The build review lists both stages so that is visible.
- When stage 2 ends, the runner releases the session, prints "No more input
  needed; you can leave", and makes no further `op` calls.
- In stage 3 on Windows nothing prompts. A step that would ask is SKIPPED with
  "needs input; run -Apply again at the machine".
- `--non-interactive` keeps the same order and asks nothing: every interactive
  step is SKIPPED, as today.

#### How a stage is derived

The catalog already says what needs 1Password:

```yaml
smb.storage:
  windows:
    kind: smb-share-mount
    requires: [onepassword.session, package.wireguard, wireguard.talos-tunnel, wireguard.smb-path, network.private-connection]
```

Two consumer traits in `CONSUMERS` (`distpy/build.py`) supply the rest, next
to `interactive` and `elevation`:

```python
("windows", "onepassword-session"): {"asks": True, "session": True},
("windows", "clear-apps"): {"asks": True, "elevation": "uac-per-operation"},
("windows", "ssh-identity"): {"asks": True},
("windows", "ssh-agent"): {"asks": True, "elevation": "uac-per-operation"},
("windows", "wireguard-client-tunnel"): {"asks": True, "elevation": "uac-per-operation"},
```

- `session` marks the step that signs in, so neither the builder nor the
  engine tests its ID or kind.
- `asks` means the step may ask a question. It is separate from elevation:
  today `interactive` covers both, and a step that only needs UAC no longer
  needs the operator once the helper runs.

The builder then:

1. Starts with the session step, the steps that require it directly and the
   steps with `asks`.
2. Adds all of their prerequisites, transitively.
3. Puts those that depend on the session, and the session itself, in stage 2,
   and the others of that set in stage 1.
4. Puts everything else in stage 3.
5. Writes `stage: 1|2|3` on each plan node. It is never authored.

A new secret reader only needs `requires: [onepassword.session]`, which the
validator already enforces for 1Password sources. A new long step needs
nothing: it is stage 3 unless an early step requires it.

#### Edited files

Replacing an edited managed file is also a question, but moving every such
step early would drag unrelated work forward. Instead, at the end of stage 1
the runner probes every `replace_on_drift` step, asks about those that are
DRIFT, and uses the answer when the step's turn comes. A file first edited
after that is kept and reported. One edited again after a yes is replaced,
after the usual backup.

#### macOS

macOS gets the stage order, but not "no prompts in stage 3": there is no
helper there, and steps such as `power.always-on` and `ssh.remote-login` still
ask for a sudo password in stage 3.

#### Simulation

Simulated on the profiles of 2026-12-16 (ordering only, nothing was run):

| Profile | Packages installed between sign-in and last read, today | With stages | Packages before sign-in, today | With stages |
|---|---|---|---|---|
| `winvm` | 15 | 0 | 23 | 3 |
| `desktop` | 17 | 0 | 27 | 3 |
| `mack` | 5 | 0 | 5 | 3 |

### First run on a reset machine

| Question | When | Notes |
|---|---|---|
| UAC for the elevated helper | Very start | Once |
| 1Password app sign-in and CLI integration | After `package.onepassword` and `package.onepassword-cli` install | Manual in the app, the first time only. The run waits here because many steps depend on it. |
| `op signin` | Right after | As today |
| SSH key passphrase (`ssh-add`) | After `ssh.identity` imports the key | |
| WireGuard enrollment | After `package.wireguard` | Asks nothing when the export restored the key and address |
| OneDrive conflicts | `windows.clear-apps`, in stage 1 | Asked (operator decision, 2026-12-16): resolve by hand and press Enter, or `m` to move the OneDrive copy to `OneDriveOld`, as today. No default. |

### 1Password session length

From 1Password's documentation ([app integration](https://www.1password.dev/cli/app-integration-security/),
[manual sign-in](https://www.1password.dev/cli/sign-in-manually/)), read 2026-12-16:

| Sign-in | Ends after |
|---|---|
| Desktop app (a run at the desktop) | 10 minutes without use, 12 hours at most, or when the app locks |
| Password (a run over SSH) | 30 minutes without use |

- The stages make a keep-alive unnecessary: nothing in stage 3 uses the
  session, so it may expire and the PC may lock.
- If the session ends during stage 2, for example while the operator registers
  a WireGuard key, the runner asks to sign in again. The operator is still
  there.
- **Needs validation:** on Windows, app authorization is tied to the process
  that starts `op`, and 1Password says sub-shells need their own. Each consumer
  starts `op` from its own PowerShell process, so each reader may show its own
  approval. All of those fall in stage 2. If they do appear and one approval is
  wanted, the runner would have to do the reads for the consumers.

### No install record question

**Decision (operator, 2026-12-16):** `windows.clear-apps` no longer asks to
adopt packages that were already installed. Only packages the runner installs
are recorded. Other software is removed only when the profile lists it in
`remove`. See [Clearing apps](clear-apps.md#no-adoption).

## Restarts

**Decision (operator, 2026-12-16):** a run that needs a restart (WSL) stops
there. The report ends with "Restart Windows, then run the **Finish
MachineConfigs setup** launcher". The launcher already exists. There is no
automatic sign-in or resume.

## End of the report

The report already lists **Needs attention** and **Manual review**. An
unattended run adds what it skipped and why, grouped by what to do:

- **Restart and run again:** WSL.
- **At the machine:** first launch of Ubuntu and Docker, app licences, and
  anything SKIPPED for needing input.
- **On another machine:** registering a new SSH key on the hub (after
  `generate`), or a new WireGuard key when nothing was exported.

## What changes for `--non-interactive`

Nothing. It stays the "never ask" switch: interactive steps are SKIPPED, the
audit's 1Password test is skipped, and edited files are never replaced. With
the helper, elevated steps are no longer interactive by themselves once the
helper is running. A `--non-interactive` run started from an elevated SSH
session can therefore do the elevated work too.

## Implementation

| Part | Where |
|---|---|
| Stages | `distpy/staging.py` |
| Stage boundaries, early questions | `platforms/shared/runner/engine.py` |
| Helper start and control | `platforms/windows/helper.py`, `helper-start.ps1` |
| Helper, allowlist | `consumers/elevated-helper.ps1`, `consumers/elevated-lib.ps1` |

Machine-wide installers are marked `elevated_install` (see
[Installers](#installers-that-need-administrator-rights)).

## Needs validation on the VM

- The UAC start, the helper's process ID and the pipe between a normal and an
  elevated process.
- The admin-owned snapshot folder and the cleaned environment with each real
  elevated operation, winget and Chocolatey by full path included.
- Whether each 1Password reader shows its own app approval.
- Which installers still prompt.

## Test record

| Date | OS | Ran | Not run |
|---|---|---|---|
| 2026-12-16 | Windows 11 build 26200 (build PC, unelevated) | `distpy/tests/test_unattended.py`: stages on three profiles; engine order; the real helper and bootstrap, unelevated, with stub operations and a temporary snapshot folder | Anything elevated, a real UAC prompt, a real apply |
| 2026-12-16 | Same PC, unelevated | After an adversarial review (2 critical, 10 high): planted-folder refusals, the cleaned environment through the real `cmd.exe` bootstrap, clients that stall or trickle | The trust checks' passing side on Chocolatey's real folders, `winget` elevated by full path |
| 2026-12-16 | Same PC, unelevated | `distpy/tests/test_walk_away.py`: marked installers, limits that stop process trees, an app left holding the pipes; the helper with the connect-before-wait race forced; winget `--version` by full path | Any real install |
