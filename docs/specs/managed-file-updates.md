# Managed-file updates and consented replacement

**Decision:** 2026-12-27. [extfd](extfd.md) supersedes D1's adjacent
records and backups. The earlier verification records below are historical.

Applies to managed shell snippets (including generated Unix `path-item`
snippets), SSH configuration fragments, `bin-script` payload files/shims,
Windows `managed-file` and `unison.profiles`.
On apply, extfd records verified file fingerprints in its protected registry state.
Verification and dry-run are read-only, including when no record exists.

| Installed vs recorded | Installed vs selected source | Verify | Apply |
|---|---|---|---|
| Same | Same | CONVERGED | Leave file and record untouched |
| Same | Different | MISSING (update pending) | Back up, update silently, record hash |
| Different | Same | MISSING (adoption pending) | Refresh the record and reconcile declared metadata |
| Different | Different | DRIFT, “edited on this machine” | Consent required |
| No record, file exists | Same | MISSING (adoption pending) | Adopt by recording hash |
| No record, file exists | Different | DRIFT, “unknown origin” | Consent required |
| File absent | — | MISSING | Install and record hash |

For ordinary files, extfd verifies a protected backup before replacing any
bytes. The receipt identifies the resource and backup versions. Unsafe
paths, hard links, reparse points and invalid state fail closed. Confidential
supplied resources have no content backups or snapshots; the router consumer
refuses to replace differing credentials.

## Matching local edits

An edit can also reach the authoritative source through [Unison sync](unison.md)
or [export](export.md). After path safety checks,
an exact match takes precedence over an older baseline. Apply
updates only the record, without a backup or a replacement prompt. The next
source update can then recognize the file as untouched. Verification never
repairs records.

Unison checks the whole folder before writing any records. An unresolved
edit prevents partial updates. Linux files and systemd units use the same
comparison in extfd system scope.

## Engine and prompt

Only `--apply`, for a DRIFT node with `replace_on_drift: true`, may ask on
stderr:

> `<id>` was edited on this machine. Replace it with the reviewed version? The current file is backed up first. [y/N]

Yes authorizes only the inspected extfd review token. No, Enter or end
of input leaves DRIFT, “kept local edits (declined)”. Non-interactive or
non-terminal runs never replace. Audit never prompts for replacement and
says apply will offer it. JSON stdout remains machine-readable.

The runner translates the prepared API's result into its own statuses.
Unchanged files may still need metadata repair. Modified prune candidates
are blocked and never prompt for destructive replacement.

## User-owned blocks are never replaced

Shell startup hooks in `.zshrc`, `.bashrc`, `.bash_profile` and the
PowerShell profile, and the managed Include block in `~/.ssh/config`, remain
DRIFT with “review manually” when edited, duplicated or incomplete.
Consent for a fragment does not authorize changing its Include block.
Preserve all unrelated user content and deselected snippet files.

## Verification requirements

Exercise real scripts in isolated homes/profiles: install/reapply, legacy
no-record adoption, unknown-origin conflict, source update with backup,
hand edit that matches a new bundle, conflicting hand edit, explicit replace,
symlink/reparse refusals and edited user-owned hook/Include blocks.
Engine tests cover yes/no/Enter/EOF, no terminal, non-interactive, audit
never prompting and clean JSON. See the migration's integration test record.

### Test record

2026-12-25: 144 targeted tests passed on Windows 11 x64 with PowerShell and
Git Bash, covering the runner, runtime, managed settings round trip, Unison
profiles, snippets, SSH fragments and scripts. Tests used temporary files.
The Unison tests cover stale and missing hashes, repeat apply, mixed drift,
unsafe records and a subsequent update with backup. Git Bash `bash -n`
passed for `managed-files.sh`. No native macOS or Linux run.

2026-12-13: real Windows snippet/SSH consumers ran under PowerShell 5.1 on
Windows 11 build 26200 with isolated paths. Shared Unix consumers ran under
WSL/Linux: 14 tests passed (6 Windows-only tests skipped), including backup
and hash failure injection, dangling symlink refusal and edited hook/Include
protection. Fake Darwin dispatch is not native macOS validation.
Runner tests cover consent, no-terminal/non-interactive paths, re-probing
and clean JSON with real harmless noisy subprocesses.
See the [complete integration record](package-kind-migration.md#test-record).

`bin-script` preflights expected files before updates. Unix shims are 0700;
payload/hash files use existing private-file protections. Deselection keeps
files; loaders stop sourcing deselected path items. Windows registry PATH
entries are not managed files and are never removed automatically.
See [script design and test record](unison.md).
