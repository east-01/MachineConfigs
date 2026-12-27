# MachineConfigs runtime and recovery

Decision, 2026-12-24. See [operator commands and profile selection](../features/mcfg.md).
This supersedes the desktop launcher and manual-only restart workflow in the original Windows design.

## Command and scope

`mcfg.command` is a repository-sourced `bin-script` on the existing managed user PATH.
It reads `~/mcfg/BUILD-MANIFEST.json` each invocation and passes the bundled profile
and allowlisted arguments to the native entry point. Native OS, architecture and
identity checks remain in force. The native entry point is still needed for a new machine.
The command, login hook and their prerequisites are scheduled in stage 1.
`windows-base` and Mack select the hook. Linux can opt in through the catalog;
the two partial server profiles have no new selections.

## Storage and lifecycle

Each user has one working journal for this installation. Replacing `~/mcfg` leaves it intact:

| OS | Directory |
|---|---|
| Windows | `%LOCALAPPDATA%\MachineConfigs\state` |
| macOS | `~/Library/Application Support/MachineConfigs/state` |
| Linux | `$XDG_STATE_HOME/machineconfigs` (default `~/.local/state/machineconfigs`) |

`apply.json` (schema 1) holds run metadata, outcomes by ID, pending manual checks
and automated verification receipts. `manual-verifications.json` holds the
human checks separately. Each file uses a flushed temporary file and atomic
replace. `apply.lock` covers writes to both files with an exclusive OS
file lock, released on exit. Readers can inspect progress while apply runs.
An invalid journal blocks recovery and writes. To recover, with no apply running,
retain a copy of the damaged file, move it aside and run a fresh full apply.
The separate Windows install record remains the sole source of package ownership.

The installation binding hashes the OS, hostname, architecture, home and local
installation evidence (Windows MachineGuid, Linux machine-id, or macOS root
creation time). No hardware ID is provisioned. Changing identity prevents reuse.
The journal retains no process output, vault values, CLI tokens, approval answers
or elevated helper sessions. Status reports the last apply scope; a partial run
does not certify the whole profile.

Apply writes its scope before approval, marks each live operation running before
the probe, then saves the outcome after verification. A crash leaves an interrupted
run when the lock is released. Restart requests (including WSL and package restart
results) withhold the affected receipt and leave recovery pending. Independent
steps can finish. Ordinary failed or blocked runs finish with unresolved items
and can be retried by applying again. Audit, list, dry-run and status do not
write receipts. Export has its own independent records.

## Reuse

A receipt requires `CONVERGED`. It records verification time, run ID and a
fingerprint of the resolved node, dependency fingerprints, referenced bundle
payload hashes and bundled runtime code. A runtime change invalidates automated
receipts conservatively. Build timestamps alone do not invalidate checks on a
fresh apply. A distribution version change invalidates every automated receipt, including
outside a limited apply. There is no TTL. `--full` bypasses earlier runs' checks
within its scope. Resuming it can reuse work verified during that same run.

Eligible kinds are packages, OS app targets, power, theme, taskbar, wallpaper,
Explorer pins, app pins and disabling settings sync. The runner removes eligible
hits from Windows approval preflight. Blocked dependencies prevent reuse.
Unsupported, advisory, refresh-on-apply, replace-on-drift, live readiness,
credential, login and removal checks stay live. Cached reports show `action:
cached` and the prior verification time. External drift requires `audit` or a
full apply to detect. Audit is deliberately read-only.

## Manual package verification

`mcfg verify` (`-VerifyManual` / `--verify-manual`) reviews pending packages
under the apply lock. A later interactive apply offers the same review before
approval preflight. Full applies, non-interactive runs and recovery skip this
offer. Stage 3 never waits for a human to test a newly installed application.

Only supported `MANUAL` packages with no catalog check qualify. Before asking,
probe the package again. A managed provider must still report it installed;
for a manual installer the operator supplies the installation and runtime
evidence. Failed, missing, unsupported and automatically checked items cannot
be approved. The review starts no installer, elevation helper or sign-in.

`manual_pending` maps IDs to installation source fingerprints, retained across
limited applies. Older journals can supply the previous full fingerprints or,
for a matching bundle, reconstruct the list from their last results. Each
explicit yes immediately saves the history entry before updating the result
and queue in the journal. Pending checks exclude existing valid confirmations,
so interruption between the two writes does not repeat an accepted question.
Skips, EOF and quitting preserve outstanding items.
Verification never records package ownership or executes blocked dependents.
`--only` targets the exact named packages for this command. Exit 4 means items
remain in the selected review; exit 0 means none remain. Prompts use stderr.

**Persistent history (2026-12-25).** Schema 1 binds the history to the same
installation identity as the journal and groups entries by profile and logical
package ID. Each entry stores the provider, original verification time,
distribution version for reference, and a digest of the logical ID, provider,
package identifier, installer URL and minimum version. Changes in group,
runtime, unrelated settings or distribution version preserve it. Applying a
changed target or an automated verification rule retires the old confirmation.
`--full` clears confirmations within its dependency closure before starting work.

When a profile has no history yet, import `manual: true` journal receipts
only on the same machine and profile, with the original full fingerprint.
After bundle replacement the runner can also read the matching manifest and
plan from a sibling `mcfg.previous-*` directory, checking both against the
journal hashes. Previous code never runs. Without a matching fingerprint,
require fresh verification. Status and audit can read these entries in memory;
apply or an accepted verification saves them. Corrupt files block writes;
audit warns and continues without confirmations.

Apply probes provider-backed packages even when previously confirmed. A
positive installation observation can reuse the human check. A review
accepted earlier in that invocation already performed this probe. A missing
registration revokes the check on disk before any new install. WinGet's
no-match result is distinct from a query error, which fails the probe and
retains the check for a later run. An installed package awaiting only human
verification needs no Windows elevation. A URL-only confirmation such as
Wizard101 is trusted until invalidated. Live audit probes every selected
package and uses the saved human check only for an eligible `MANUAL` result.
It preserves the live observation in JSON and never changes receipts. Text
reports count confirmed packages without listing them individually. JSON
nodes carry `manually_verified: true`; status shows the confirmation times.
An app installed entirely by hand without a catalog probe can only be
rechecked by the operator.

Compare previously confirmed IDs against the entire profile. `removal_review`
reports dropped IDs as an advisory in profile-wide apply, audit and status.
This describes selection changes; the apps may already have been removed.
After a completed profile-wide apply, retire dropped entries and retain the
notice in the journal until the next profile-wide apply. A limited run never
consumes it. Only the separate [clear-apps policy](clear-apps.md) controls
removal. No confirmation grants ownership.

## Interactive recovery

The Windows per-user `Run` entry starts a silent Python check. The macOS
`local.machineconfigs.resume` LaunchAgent runs at Aqua login. Only pending
interactive recovery opens a console or Terminal. The Linux implementation uses
the managed Bash loader and requires an interactive login TTY. No unattended
SSH command, automatic sign-in, forced reboot or privileged startup service is needed.
Unknown local hook content is left for manual review. A disabled startup entry,
missing Python or interruption before hook installation requires manual recovery.

The login check verifies the bootstrap against the recorded manifest before
executing bundle code. Resume under lock requires the same root, machine, profile,
plan, manifest and file hashes, including for a rebuild at the same version.
A replacement requires a new explicit apply. The runner reconstructs the
original dependency closure and rechecks unfinished operations. All ordinary
authorization and managed-file consent rules still apply. A resumed Windows
process gets its own allowlisted helper if needed. Automatic execution disarms
itself on entry to avoid recurring failed logins; further recovery is manual.
Ctrl+C disables the automatic attempt. Cancel records cancellation and preserves
prior successful checks.

## Windows 1Password

[1Password documents](https://developer.1password.com/docs/cli/app-integration-security/)
that authorization on Windows belongs to the launching PID and start time.
The Python runner starts sign-in, session checks and `op read --no-newline`.
PowerShell requests a field only after its own checks pass. This preserves the
SMB network and credential-store gates and the WireGuard interactive terminal.
Two anonymous pipes inherited only by the consumer carry base64-framed UTF-8
requests and replies. The runner permits only the current node's exact references,
once in order. Only handle numbers are added to the child environment.
SSH manual sign-in remains run-scoped. Stage 3 has no secret channel.
Account changes, app locking and session expiry can require fresh approval.

## Verification

Windows 11 x64 build 26300, Python 3.13.17: catalog validator passed (131
configurations); 18 runtime tests passed, including real PowerShell anonymous
pipes with dummy fields, native read-only status, mocked login registration,
cache invalidation, interrupted runs, locking and changed-bundle refusal.
Individual suites passed: runner (96), Windows (53), builder (58) and Windows
WSL consumer cases (4). Offline temporary builds and the bundled Python
runner's JSON dry-run passed for all seven profiles. Only the four Windows
profiles and Mack selected the command and login hook.
The final Windows run covered all 22 `test_*.py` modules in two batches:
60 Windows consumer cases and 481 other cases (541 total, 512 passed,
29 skipped, zero failures or errors). Linux system consumers require Linux.
Git Bash `bash -n` passed for the macOS and Linux entry points and Linux login
snippet. No live vault, UAC, login, reboot, macOS or Linux target validation.

Manual verification update (2026-12-25, Windows 11 x64): 267 tests passed
across runtime, runner, migration, partial builds, unattended apply, Windows
and export. Tests used simulated terminals and package results, plus guarded
native PowerShell argument forwarding. The catalog validator passed for 131
configurations and Git Bash syntax checks passed for both Unix entry points.
No real packages were confirmed or installed.

Persistent history (2026-12-25, Windows 11 x64): 288 tests passed across
runtime, runner, Windows, migration, partial build, unattended apply and
export suites. Catalog validation passed for 131 configurations. The laptop's eight existing
v0.3.3 confirmations migrated with unchanged timestamps and an unchanged
`apply.json`. A temporary offline laptop build reported eight confirmations,
zero pending checks and zero removals for review. A simulated release change
using a private copy of the history and disabled installation and elevation
reused all eight checks. Seven WinGet registrations were checked live;
Wizard101 relied on the original confirmation.
