# Configuration features

| Area | What you can configure |
|---|---|
| [Applications](applications.md) | Packages and app groups by platform |
| [Desktop and system](desktop-and-system.md) | App pins, power settings, app removal (including OneDrive), and WSL |
| [Shells and scripts](shells-and-scripts.md) | Shell profiles, PATH, and managed commands |
| [Access and networking](access-and-networking.md) | 1Password, SSH, SMB, WireGuard, and remote shutdown |
| [File sync](file-sync.md) | Unison and its command wrapper |

## Select features in a machine profile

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

See the [runbooks](../runbooks.md) for build, dry-run, audit, and apply commands, and the [catalog specification](../specs/catalog-format.md) for authoring new entries.

### Machine profiles

[`winvm`](../../profiles/winvm.json), the testing VM, selects every configuration with a Windows catalog entry except the hardware apps it lists in `configuration_excludes` (kept in the catalog for physical machines). Select `--profile winvm` when building and `-Profile winvm` when running the bundle. Building requires the [external sources](file-sync.md) on the build machine (`Z:` mapped). It includes hardware-specific packages and configurations with manual prerequisites.

[`desktop`](../../profiles/desktop.json) is Ethan-Desktop: `winvm`'s setup plus the hardware apps installed there, with app removal turned off until its first run has been reviewed.
