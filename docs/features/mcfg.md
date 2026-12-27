# mcfg commands and recovery

Deliver a bundle to `~/mcfg`, review it, then run the native `configuremachine` entry point with `-Apply` or `--apply`. Open a new terminal. The installed `mcfg` command uses that bundle's profile and the same native identity checks.

| Command | Purpose |
|---|---|
| `mcfg` or `mcfg status` | Last apply scope, checkpoint time, counts, outstanding IDs and next action. No live probes. |
| `mcfg apply` | Start a new apply, reusing eligible successful checks. |
| `mcfg verify` | Check off pending manual packages after testing them. No installation or elevation. |
| `mcfg apply -Full` or `mcfg apply --full` | Run all validations in scope. A setting already in place still needs no change. |
| `mcfg resume` | Continue an interrupted or restart-pending apply with its original scope and options. |
| `mcfg cancel` | Cancel pending recovery, retaining successful checks. To stop an active apply, use Ctrl+C in that terminal. |
| `mcfg audit` | Live, read-only checks; does not update saved state. |
| `mcfg dry-run`, `mcfg list` | Preview the plan or show its IDs. |
| `mcfg export` | Run the selected pre-reset exports where available. |
| `mcfg version`, `mcfg help` | Show the bundled profile/version or usage. |

Use `-Only package.git` / `--only package.git` to select an ID and its prerequisites. Repeat the flag for more IDs. `-Json` / `--json` gives machine-readable status and reports. `-NonInteractive` / `--non-interactive` suppresses interactive work. Status, cancel and resume use the saved scope.

Use `mcfg audit -v`, `mcfg apply -v` or `mcfg resume -v` to include **Unmanaged on this machine**. `--verbose` and `-Verbose` also work. Default text reports skip this inventory. JSON reports still include it. Warnings and removal reviews remain visible without `-v`.

The cache has no age limit. Input changes invalidate affected checks and their dependents. Changing the distribution version invalidates cached automated checks. Software removed by hand can go undetected until a live audit or full apply. After an audit shows drift, use a full apply, optionally scoped with `--only`. Readiness checks, credentials, destructive operations, local edits and external refreshes still receive live checks.

## Verify packages by hand

After `mcfg apply`, run `mcfg verify` or accept the review offered at the start of your next interactive apply. To check one app, run `mcfg verify --only package.spotify`. Test the app, then answer **y** to save, **Enter** to skip or **q** to finish. Each confirmation is saved immediately. Skipped items stay on the checklist. New installs never interrupt the unattended stage for verification.

Only packages without an automated runtime check qualify. The runner checks package-manager registration again before asking. For a manual installer with no automated check, confirm that you installed and tested the app yourself. A missing registration or failed check cannot be approved this way.

Your confirmations carry over to new releases, rebuilds and group changes on the same OS installation, user and profile. `mcfg apply` checks package-manager registrations each time. If an app is missing, apply forgets the confirmation before attempting installation and asks you to verify the replacement afterward. For an app such as Wizard101 with no registration check, your confirmation stands until you reopen it or the package definition changes.

New packages enter the checklist after apply. A changed installation source needs a fresh check; a new automated check takes over from manual verification. If a confirmed package leaves the profile, the next profile-wide apply lists it under **Removal review**. Check whether you still need it. Confirming an app never authorizes an uninstall. `mcfg status` keeps that notice until the following profile-wide apply.

Confirmed apps drop out of the normal text report. `mcfg status --json` shows `manual_pending`, `manually_verified` timestamps and `removal_review`. To reopen one check, run `mcfg apply --full --only package.spotify` and then `mcfg verify`. An unrestricted `--full` reopens all manual checks. After confirming a manual prerequisite, run `mcfg apply` to retry any blocked work.

Native entry points accept `-VerifyManual` on Windows and `--verify-manual` on Unix. Finish or cancel interrupted recovery before starting a review.

## Profile selection

- `mcfg.command` installs the command and `path.machineconfigs-bin` for PowerShell on Windows, Bash and Zsh on macOS, or Bash on Linux.
- `mcfg.auto-resume` requires the command. Windows uses a per-user sign-in entry, macOS a GUI LaunchAgent, Linux an interactive Bash login snippet. There are no profile overrides.
- `windows-base` and Mack include both. Golth and Talos retain their existing scopes. All profiles save state. Native options are `-Status`, `-Apply -Full`, `-Resume`, `-Cancel`, or `--status`, `--apply --full`, `--resume`, `--cancel` with the usual profile.

After a crash or required restart, sign in as the same user. Recovery opens a terminal when needed. Approve UAC, sudo or 1Password again if requested. An automatic attempt that is interrupted or still needs a restart leaves `mcfg resume` available. Ctrl+C and non-interactive runs require manual resume. A finished run with ordinary failures can be retried with `mcfg apply`. If the bundle changed, review it and start a fresh apply.

If the hook was never installed, the OS disabled it or the run stopped before installation, use the native entry point. To inspect state locations or recover an unreadable journal, see [runtime design](../specs/mcfg-runtime.md).
