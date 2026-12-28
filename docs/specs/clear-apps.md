# Clearing apps on Windows (`windows.clear-apps`)

Decided with the operator on 2026-12-16. It replaces `windows.strip-onedrive`.

## Intent

A Windows profile can name the apps it doesn't want, and the next `-Apply` removes them. It also removes packages that MachineConfigs installed and the profile no longer selects. Normal runs still never remove software on their own: selecting this configuration and listing apps in the profile is the operator's authorization, as `AGENTS.md` requires for destructive operations.

## Configuration

`windows.clear-apps`, kind `clear-apps`, Windows only, in the `windows-base` group. `shell.powershell-loader` requires it, because PowerShell's profile lies inside OneDrive while OneDrive redirects Documents (see `windows-target.md`, "OneDrive removal").
[`agents.configs`](extfd.md#agentconfigs-relocation) requires it before even
probing the local Documents destination or offering relocation.

Profile settings (`configuration_settings`), both optional:

```json
"windows.clear-apps": {
  "remove": ["winget:Microsoft.Outlook", "winget:Microsoft.Teams", "winget:Microsoft.365Copilot"],
  "remove_dropped_packages": true
}
```

- `remove`: exact `provider:package` IDs, with provider `winget`, `winget-msstore` or `chocolatey`. Use the IDs `mcfg audit -v` lists under "Unmanaged on this machine".
- `remove_dropped_packages` (default `false`): also remove packages in the install record (below) that the profile no longer selects. This includes packages whose catalog entry was deleted.

OneDrive is always removed: it isn't an option, because the PowerShell loader depends on it.

## Build-time checks

The builder refuses a profile when a `remove` entry:

- isn't `provider:` followed by an exact package ID, or appears twice;
- matches the protected list (`PROTECTED_REMOVALS` in `distpy/build.py`): winget itself (`Microsoft.AppInstaller`), the shared runtimes (`Microsoft.VCLibs*`, `Microsoft.VCRedist*`, `Microsoft.UI.Xaml*`, `Microsoft.WindowsAppRuntime*`, `Microsoft.DotNet.*Runtime*`, `Microsoft.EdgeWebView2Runtime`), `Microsoft.WSL`, `Microsoft.WindowsTerminal`, `Microsoft.GameInput`, `Python.Launcher`, `Python.Python.*`, and Chocolatey itself;
- is a package the same profile installs;
- is a Chocolatey `<name>.install` or `<name>.portable` package whose `<name>` the profile selects (for example `rustdesk.install` behind `rustdesk`).

The plan node carries the validated `remove` list, the flag, every `provider:package` the plan installs (`keep`), the selected logical application IDs (`selected`) and the protected patterns. Dropped-package cleanup also preserves recorded packages whose logical ID is still selected. Changing how Roblox or Ubuntu is installed must not silently remove an earlier package or its data. Explicit removals still follow the checks above.

Edge stays off the protected list, by operator decision, but isn't removed unless a profile lists it. Microsoft doesn't support removing it in most regions, and many apps use its WebView2 runtime.

## Install record

`%LOCALAPPDATA%\MachineConfigs\installed-packages.json` (per user):

```json
{"schema_version": 1,
 "packages": [{"provider": "winget", "package": "Git.Git", "config_id": "package.git",
               "how": "installed", "recorded_at": "2026-12-16T10:00:00+00:00"}]}
```

- A package joins it when the runner installs it and the provider reports a fresh install (`installed`, or `installed; restart Windows to finish`). "Already installed" never adds it.
- Removing a package, or finding a recorded package already gone, takes it out.
- An unreadable record stops `clear-apps` with FAILED; nothing is removed.
- Only packages in the record are ever removed as dropped. Software that was already present, or that someone else installed, is never removed this way.
- [Manual verification history](mcfg-runtime.md#manual-package-verification) can flag a dropped app for removal review. It never adds an app to the install record or authorizes removal.

### No adoption

Decided 2026-12-16: nothing asks to adopt packages that were already
installed, and only packages the runner installs join the record. To remove
other software, list it in `remove`. `winvm` does this for apps dropped before
the record existed. A record written earlier may hold an `adopted` flag and
`how: adopted` entries; the flag is ignored and the entries stay valid. See
[Unattended apply](unattended-apply.md#no-install-record-question).

## Verify and apply

- **Verify** (read-only) runs the OneDrive check, then lists each listed app that is installed and each recorded package that the profile dropped and is still installed. It reports MISSING while any remain.
- **Apply**, in order:
  1. OneDrive, as in `windows-target.md`: uninstall, block sync, then restore user folders to `%USERPROFILE%` (asking about conflicts) and archive the rest in `OneDriveOld`. Files move only after sync stops, so the moves don't delete cloud copies. If OneDrive isn't resolved, the other apps wait.
  2. Remove each pending app. winget: `winget uninstall --id <id> --exact --silent`, without `--source`, so it matches what `winget list` shows. Chocolatey: `choco uninstall <name>` in its own elevated step, never with `--remove-dependencies`. "Not installed" counts as done.
- Store apps are removed for the current user only. Their staged copies for new accounts stay, by operator decision. An app that comes back, for example after a Windows update, is reported and removed again.
- Packages on the protected list are never removed as dropped either.

## Not covered

- Removing provisioned (all-users) Store packages.
- macOS and Linux.
- Software the providers don't know, such as manual installs.

## Tests

`distpy/tests/test_windows.py`: `ClearAppsTests` cover build refusals, listed and dropped removals, the record, no adoption, OneDrive gating and recording only fresh installs. `ProviderTests` cover the winget and Chocolatey uninstall commands.
