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

## AgentConfigs

Select `agents.configs` (selected for `laptop`, `winvm` and `golth`). It
requires `extfd.command`. The initial copy comes from `documents:AgentConfigs`.
Later updates use these target paths:

| Platform | Live source | Local cache |
|---|---|---|
| Windows | `Z:\Documents\AgentConfigs` with the standard storage mapping | `%LOCALAPPDATA%\MachineConfigs\AgentConfigs` |
| macOS | `/Volumes/storage/Documents/AgentConfigs` | `~/Library/Caches/MachineConfigs/AgentConfigs` |
| Linux / WSL | Set `runtime_source` explicitly; Golth uses `/srv/storage/Documents/AgentConfigs` | `$XDG_CACHE_HOME/machineconfigs/AgentConfigs` (default `~/.cache/machineconfigs/AgentConfigs`) |

Example profile setting: `"agents.configs": {"runtime_source": "/mnt/storage/Documents/AgentConfigs"}`.
Use an absolute path visible to the target user. Keep the cache outside all
Unison roots. Edit the authoritative tree. Missing sources leave the cache
intact and return an error. Updates can prune previously managed, unedited
files removed upstream; unrelated files survive. Git metadata, common
editor temporaries and Python caches are excluded by the catalog.
No background job, checkout, OpenCode configuration or credential is installed.

## Existing Windows laptop

Review the [one-time migration and pilot procedure](../specs/extfd.md#laptop-pilot)
before the first apply. `migrate_extfd.py --dry-run` previews the legacy
sidecars. Add `--traceback` for sanitized code locations on errors. From a
matching MachineConfigs checkout, `--installed --dry-run` checks the existing
`~/mcfg` installation without replacing it. Missing optional Unison settings
are reported separately. Any existing local evidence needs review.

See [the deployment design](../specs/extfd.md) for privileged operation,
unsupported cases and the runtime refresh procedure.
