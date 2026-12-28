# Configuration features

| Area | What you can configure |
|---|---|
| [mcfg](mcfg.md) | Installed command, saved progress, full validation and login recovery |
| [External files](external-files.md) | extfd standalone updates, AgentConfigs cache, laptop migration |
| [OpenCode](opencode.md) | Global AgentConfigs instructions and skill discovery, laptop pilot and optional integration uninstall |
| [Applications](applications.md) | Packages and app groups by platform |
| [Desktop and system](desktop-and-system.md) | App pins, power settings, app removal (including OneDrive), and WSL |
| [Shells and scripts](shells-and-scripts.md) | Shell profiles, PATH, and managed commands |
| [Access and networking](access-and-networking.md) | 1Password, SSH, SMB, WireGuard, and remote shutdown |
| [File sync](file-sync.md) | Unison and its command wrapper |
| [ServerBackups](serverbackups.md) | Golth's independently selectable Linux personal backup framework and optional timers |

## Select features in a machine profile

For [bundle delivery](../specs/distribution-pipeline.md#post-build-delivery-prompt), choose USB, SCP, or LOCAL. LOCAL (`l` or `-Delivery local`) installs the matching profile's bundle under the current user's `~/mcfg` without applying it.

The builder shows which configurations it is reviewing or copying from external folders. It updates progress every five seconds during longer waits. If a configuration takes over a minute in either phase, check the share and retry. If files change after approval, review them again in a new build. [External file checks](../specs/distribution-pipeline.md#external-payloads)

Use `-Offline` (`--offline`) to skip all external payloads without checking mapped drives. To include reachable sources, choose `partial` at the prompt or use `-AllowPartial` (`--allow-partial`). Independent configurations can still run. Reconnect and rebuild to supply [missing payloads](../specs/distribution-pipeline.md#partial-builds) before reinstalling a machine.

Edit the profile in [`profiles/`](../../profiles/). These fields control its configuration:

| Field | Purpose |
|---|---|
| `configuration_groups` | Include named sets of configurations. |
| `configuration_includes` | Include individual IDs. |
| `configuration_excludes` | Exclude IDs even if a group or direct include selects them. Excluding a required prerequisite fails the build. |
| `configuration_settings` | Override the settings explicitly listed for a feature, keyed by configuration ID. Overrides do not select features. |

For example, these profile fields select the Windows PowerShell workstation group and keep the machine awake while plugged in:

```json
"configuration_groups": ["windows-powershell-workstation"],
"configuration_includes": ["power.always-on"],
"configuration_excludes": [],
"configuration_settings": {
  "power.always-on": {"settings": {"sleep": 0, "hibernate": 0}}
}
```

Prerequisites are selected automatically. If a group includes an ID with no definition for the profile OS, exclude that ID or select individual features instead. An OS definition without a consumer reports `UNSUPPORTED`. Options marked **catalog** are configured in [`catalog/configs/`](../../catalog/configs/); they cannot be changed through the profile.

## Export before a reset

On Windows, a profile that selects `export.store` can save what a reinstall can't recreate. `-Export` writes it to the share and `-Audit` says whether the machine is safe to reset. Exported today: `ssh.identity`, `wireguard.talos-tunnel` and `unison.settings`, plus the `unison.reset-ready` check. Each profile sets its own paths (`source_path`, or `export_path` for the tunnel). A new one-file item needs only a `managed-file` entry with `export: {unique: true}`. See the [export spec](../specs/export.md).

## Unattended apply

Windows `-Apply` asks for UAC once and asks its questions first; after the 1Password work, nothing waits for input. Stages are derived from each entry's `requires`; nothing is set in the profile. Machine-wide WinGet installers are marked `elevated_install: true` (**catalog**); mark any new one that asks for UAC. Every install has a time limit, 45 minutes unless `install_timeout_minutes` (**catalog**) says otherwise. See the [unattended apply spec](../specs/unattended-apply.md).

See the [Windows](../runbook-windows.md) and [Mac](../runbook-mac.md) runbooks for build, dry-run, audit, and apply commands, and the [catalog specification](../specs/catalog-format.md) for authoring new entries.

### Machine profiles

[`winvm`](../../profiles/winvm.json), the testing VM, explicitly selects or excludes every configuration with a Windows catalog entry. Exclusions include hardware apps and both actions for the laptop OpenCode pilot. Select `--profile winvm` when building and `-Profile winvm` when running the bundle. Building requires the [external sources](file-sync.md) on the build machine (`Z:` mapped). It includes hardware-specific packages and configurations with manual prerequisites.

[`desktop`](../../profiles/desktop.json) is Ethan-Desktop: `winvm`'s setup plus the hardware apps installed there, with app removal turned off until its first run has been reviewed.

[`laptop`](../../profiles/laptop.json) (Ethan-Laptop) and
[`mini`](../../profiles/mini.json) (Ethan-Mini) share the desktop experience
without its hardware-specific packages. They use separate SSH, WireGuard and
Unison paths so each machine's saved state remains distinct. See the [Windows
runbook](../runbook-windows.md) before exporting keys or applying either profile.
