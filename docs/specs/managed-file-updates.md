# Managed-file updates and consented replacement (D1)

**Decision:** 2026-12-13, part of the [package-kind migration](package-kind-migration.md).

Applies to managed shell snippets (including generated Unix `path-item`
snippets), SSH configuration fragments and `bin-script` payload files/shims.
On apply/replace, record SHA-256 of installed bytes beside the file.
Verification and dry-run are read-only, including when no record exists.

| Installed vs recorded | Installed vs bundle | Verify | Apply |
|---|---|---|---|
| Same | Same | CONVERGED | No content change |
| Same | Different | MISSING, “out of date with the bundle” | Back up, update silently, record hash |
| Different | Any | DRIFT, “edited on this machine” | Consent required |
| No record, file exists | Same | CONVERGED | Adopt by recording hash |
| No record, file exists | Different | DRIFT, “unknown origin” | Consent required |
| File absent | — | MISSING | Install and record hash |

Backup before overwriting; never delete the old contents without a successful
backup. Backups use unique timestamped names in a managed `backup/` directory,
mode 0600 on Unix and private user access on Windows. The replacement result
names its backup path. Sidecars and managed paths must not follow symlinks or
Windows reparse points; unsafe/non-regular destinations remain DRIFT even
with consent.

## Exception: `managed-file`

That kind's file is also what [export](export.md) saves. A local edit that
equals the bundle's copy is therefore CONVERGED, and apply records it as the
managed version: the edit was exported and came back.

## Engine and prompt

Only `--apply`, for a DRIFT node with `replace_on_drift: true`, may ask on
stderr:

> `<id>` was edited on this machine. Replace it with the bundle's version? The current file is backed up first. [y/N]

Yes calls the consumer's `replace` mode and probes again. No, Enter or end
of input leaves DRIFT, “kept local edits (declined)”. Non-interactive or
non-terminal runs never replace. Audit never prompts for replacement and
says apply will offer it. JSON stdout remains machine-readable.

Consumers keep exit codes 0 (converged), 2 (usage), 3 (unsupported),
4 (missing), 5 (drift/refused); replace does not bypass unsafe-path refusals.

## User-owned blocks are never replaced

Shell startup hooks in `.zshrc`, `.bashrc`, `.bash_profile` and the
PowerShell profile, and the managed Include block in `~/.ssh/config`, remain
DRIFT with “review manually” when edited, duplicated or incomplete.
Consent for a fragment does not authorize changing its Include block.
Preserve all unrelated user content and deselected snippet files.

## Verification requirements

Exercise real scripts in isolated homes/profiles: install/reapply, legacy
no-record adoption, unknown-origin conflict, source update with backup,
hand edit (even when it happens to match a new bundle), explicit replace,
symlink/reparse refusals and edited user-owned hook/Include blocks.
Engine tests cover yes/no/Enter/EOF, no terminal, non-interactive, audit
never prompting and clean JSON. See the migration's integration test record.

### Test record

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
