# External files

Select `extfd.command` in `configuration_includes` for the standalone Python
command. `windows-base`, `mack`, `golth` and `talos` select it directly or
through a dependency. It requires `path.machineconfigs-bin`. Open a new shell
after installation. MachineConfigs itself uses its bundled runtime.

```text
extfd --version
extfd list --owner machineconfigs
extfd status --owner machineconfigs
extfd check machineconfigs.agentconfigs
extfd update machineconfigs.agentconfigs
extfd history machineconfigs.agentconfigs
```

`list` shows the registration count, resource IDs, kinds and destinations.
Files in the same folder share a heading. Long paths continue on the next
line in narrow terminals. For a full absolute path per record, use
`extfd list --owner machineconfigs --json`.

`status` reads local records; `check` compares actual content. User records
and backups are under Windows' Local AppData `extfd` folder, macOS
`~/Library/Application Support/extfd`, or Linux's XDG config and state
directories (`~/.config/extfd` and `~/.local/state/extfd` by default).
Keep them private and outside sync roots. `update` is
one-way and refuses unknown or edited files by default. Use `diff ID` for
non-secret content and `update ID --ask` only after review. Check the backup
version in the receipt before using `restore ID --version BACKUP --ask`.
Restore leaves the last deployment baseline intact. Check again afterward.
Use `mcfg apply` to change registrations, refresh bundled snapshots, or run
application hooks. A standalone update does not activate services.

`mcfg` shows permission changes by filename and summarizes large installs.
Use `--json` to see each extfd resource and member action. In those records,
`.` means the registered file or the root of a registered directory.
Directory scans allow 180 seconds by default; file reads allow 30 seconds.
Standalone `extfd check` and `extfd update` accept `--timeout SECONDS`.

## Updating the extfd command

After delivering a bundle with extfd 0.3.0 or later, run
`mcfg apply --only extfd.command --full` once. `--full` rechecks the
selected work even if an earlier run marked it complete. Installation uses
the reviewed bundle and registers any configured publisher without
contacting the share. Earlier versions can only restore their bundled snapshot.

```text
extfd check machineconfigs.scripts.extfd
extfd update machineconfigs.scripts.extfd
extfd --version
```

`extfd update` also checks the command as part of a bulk update. Look for
`(release 0.3.0)` or a newer version. `(live)` identifies ordinary live
files. `(snapshot)` uses the locally saved bytes, including generated
launchers. A missing publisher fails the release check and preserves the
installed command. `extfd apply machineconfigs.scripts.extfd` repairs the
last accepted version offline. If the command cannot start, use the
current bundle's `mcfg apply --only extfd.command --full`.

The default publisher is `Z:\Prog\Scripts\extfd` on Windows or
`/Volumes/storage/Prog/Scripts/extfd` on macOS, following the storage
mapping. Linux and WSL keep ordinary snapshots unless configured. For a
custom path, set `"extfd.command": {"release_source": "/mnt/storage/Prog/Scripts/extfd"}`
under `configuration_settings` before enrollment. Use a trusted absolute
path on the target. **Anyone able to replace the release files and manifest
can supply executable code.** A registered publisher cannot be silently
changed. MachineConfigs continues using its own reviewed runtime. See
[release publishing and recovery](../specs/extfd.md#standalone-command-updates).

## AgentConfigs

Select `agents.configs` (selected for `laptop`, `winvm` and `golth`). Point
other programs at `~/Documents/AgentConfigs`, for example
`%USERPROFILE%\Documents\AgentConfigs\AGENTS.md` on Windows. The initial
copy comes from `documents:AgentConfigs`. Updates use `extfd.command` and
the live source:

| Platform | Live source | Local cache |
|---|---|---|
| Windows | `Z:\Documents\AgentConfigs` with the standard storage mapping | `%USERPROFILE%\Documents\AgentConfigs` |
| macOS | `/Volumes/storage/Documents/AgentConfigs` | `~/Documents/AgentConfigs` |
| Linux / WSL | Set `runtime_source` explicitly; Golth uses `/srv/storage/Documents/AgentConfigs` | `~/Documents/AgentConfigs` |

Windows also requires [`windows.clear-apps`](desktop-and-system.md). Even a
scoped apply includes OneDrive cleanup and the profile's app removals.
If cleanup is unresolved, AgentConfigs stays blocked. Redirected Documents,
junctions and detected iCloud Documents are refused. Keep the local copy
outside all Unison and cloud sync roots.

Under `configuration_settings`, `runtime_source` takes an absolute path
visible to the target user. Optional `destination` can add local subfolders,
for example `"agents.configs": {"destination": "~/Documents/Tools/AgentConfigs"}`.
Use the literal `~/Documents/` prefix and `AgentConfigs` leaf on every OS.

**Existing cache:** After delivering a complete online bundle, preview with
`mcfg audit --only agents.configs`. Review prerequisites, then run
`mcfg apply --only agents.configs` interactively. Confirm the paths at the
relocation prompt. Enter declines. After verification, extfd updates the new
location and retains the old files and history. If you have local edits,
review them first. See [relocation safety and recovery](../specs/extfd.md#agentconfigs-relocation).

Edit the authoritative tree. Missing sources leave the cache
intact and return an error. Updates can prune previously managed, unedited
files removed upstream; unrelated files survive. Git metadata, common
editor temporaries and Python caches are excluded by the catalog.
`agents.configs` installs no background job, checkout or credential. The laptop
selects [OpenCode integration](opencode.md) separately.

## Existing Windows laptop

Review the [one-time migration and pilot procedure](../specs/extfd.md#laptop-pilot)
before the first apply. `migrate_extfd.py --dry-run` previews the legacy
sidecars. Add `--traceback` for sanitized code locations on errors. From a
matching MachineConfigs checkout, `--installed --dry-run` checks the existing
`~/mcfg` installation without replacing it. Missing optional Unison settings
are reported separately. Any existing local evidence needs review.

See [the deployment design](../specs/extfd.md) for privileged operation,
unsupported cases and the runtime refresh procedure.
