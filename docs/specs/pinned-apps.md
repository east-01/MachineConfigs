# Pinned apps: Dock, taskbar and Start menu

## Intent

Kind `pinned-apps` (configuration `desktop.pinned-apps`) says which apps a machine pins, and in what order. The kind names the intent, so one configuration covers the macOS Dock and the Windows taskbar and Start menu.

| Surface (setting) | macOS | Windows |
|---|---|---|
| `taskbar` | Dock, app side | Taskbar |
| `start_menu` | none; a build error | Start menu pins |

**Status:** macOS is implemented, and the operator reports that it works on Mack. Windows is implemented and tested on the build PC, but its policies have not been applied on a real machine yet. Linux has no definition.

## Where each part lives

- **Order: the profile.** It is machine-specific intent. The catalog has no default list, so selecting the configuration without a `taskbar` or `start_menu` list fails the build.
- **What to pin for an ID: `launch:` in the configuration's OS block.** Packages use `package.*`; OS-provided apps use `os.*` and kind `os-app`. Profiles never contain paths or Windows identifiers. There is no separate launch-target catalog.

```json
"configuration_includes": ["desktop.pinned-apps"],
"configuration_settings": {
  "desktop.pinned-apps": {"taskbar": ["package.firefox", "package.vscode", "os.terminal"]}
}
```

A Windows profile uses the same IDs and can add `"start_menu": [...]`.

### Launch targets

Package and `os-app` OS blocks may contain `launch: <type>@<value>`.
For `os-app`, launch is required. An absent launch key means not pinnable
or not determined, not a null record. macOS launch and verify-file `.app`
paths must agree when both are present.

```yaml
configurations:
  os.terminal:
    macos:
      kind: os-app
      launch: app@/System/Applications/Utilities/Terminal.app
    windows:
      kind: os-app
      launch: aumid@Microsoft.WindowsTerminal_8wekyb3d8bbwe!App
  package.obsidian:
    macos:
      kind: package
      provider: homebrew-cask
      package: obsidian
      launch: app@/Applications/Obsidian.app
```

| Type | OS | Value |
|---|---|---|
| `app` | macOS | Absolute path of the `.app` bundle |
| `aumid` | Windows | AppUserModelID, as listed by `Get-StartApps` |
| `link` | Windows | Path of a `.lnk` shortcut; may start with an environment variable such as `%ALLUSERSPROFILE%` |

The Windows values were initially read with `Get-StartApps` on Windows 11
build 26200. On 2026-12-27, build 26300, the laptop used a desktop ID
for Steam, a packaged ID for Unity Hub and a versioned desktop ID for
Creality Print 7.3. After updating these catalog entries, all 27 selected
taskbar and Start entries resolved on the laptop. Other installations
and future Creality releases may require different IDs. Confirm with
`Get-StartApps` on the target before changing the catalog. No layout
policy was applied during this check.

## Build-time rules

- Lists are non-empty, without duplicates, and contain only catalog IDs with a launch target on the selected OS where a pinning consumer exists.
- A surface the OS doesn't have is an error.
- Pinning never installs packages. A pinned package must already be selected, otherwise the build fails. Pinned `os.*` apps join selection automatically: they are read-only checks, not installs.
- The pin configuration depends on every pinned OS app and non-manual pinned package. Manual packages such as Xcode are not prerequisites; the pin consumer checks the launch path itself.
- These edges derive from profile-specific pin order and are the sole exception to catalog-declared `requires`.
- The build review shows each list in order.

### OS-app probes

An `os-app` node is CONVERGED when its macOS bundle exists with
`Contents/Info.plist`, its Windows AUMID appears in `Get-StartApps`, or its
Windows shortcut exists. Otherwise it is FAILED with the absent target.
There is no apply remediation, interaction or elevation. Finder has no
macOS launch block because it cannot be moved. Terminal and System Settings
paths are checked rather than assumed from package presence.

## macOS consumer

`platforms/macos/consumers/pinned-apps.py` runs under the bootstrap's `/usr/bin/python3 -I` with the standard library only. A property list is not safe to edit from shell. It needs no sudo and no third-party tool such as `dockutil`.

- **Exact list (operator decision, 2026-12-10).** The app side of the Dock becomes exactly the profile's list. Unlisted app icons and spacers are unpinned. No app is uninstalled. Selecting the configuration in a profile authorizes this.
- **Not touched:** Finder and Trash (fixed by macOS), the folders side (`persistent-others`, for example Downloads), recent apps, and Dock size, position or auto-hide.
- **verify** (read-only) runs `defaults export com.apple.dock -` and compares the app paths in order. A difference is MISSING, because apply fixes it. The detail names the wanted order and anything that would be unpinned, so `--audit` shows removals before `--apply` makes them.
- **apply**:
  1. Refuses if a listed app's bundle is absent, so no "?" icon is created.
  2. Saves the whole Dock domain to `~/Library/Application Support/MachineConfigs/dock/` (mode 0600). If that fails, nothing changes.
  3. Writes only the `persistent-apps` key.
  4. Restarts the Dock with `killall Dock`. With no Dock running (SSH, nobody logged in), the order shows at the next login.
- It refuses to run as root, which would edit the wrong user's Dock.
- **Undo:** `defaults import com.apple.dock "<backup file>" && killall Dock`.

## Windows consumer

`platforms/windows/consumers/pinned-apps.ps1` uses Microsoft's two layout policies, for the current user only. The shared layout code is in `pins-lib.ps1`.

| Surface | Policy | Layout file |
|---|---|---|
| `taskbar` | Start Layout (`StartLayoutFile`, `LockedStartLayout`, `ReapplyStartLayoutEveryLogon`) | taskbar XML with `PinListPlacement="Replace"` |
| `start_menu` | Configure Start Pins | JSON with `pinnedList` |

- **The policies hold file paths.** The Group Policy form of "Configure Start Pins" takes a path to the JSON, unlike the MDM setting, which takes the JSON itself. The files are in `%ProgramData%\MachineConfigs\pins\<user SID>`, writable by administrators only.
- **Not as exact as the Dock.** `Replace` removes Windows' default pins. Taskbar pins the user made stay and come before the policy's. Windows has no supported way to remove those, so unpin them by hand.
- **verify** (read-only) compares the policy values and the layout files. It can't read what the taskbar currently shows.
- **apply**:
  1. Refuses if an app is absent from `Get-StartApps` or its shortcut doesn't exist.
  2. For Start pins, refuses on builds older than Windows 11 24H2 with KB5062660 (26100.4770).
  3. Saves the current Start layout and taskbar shortcuts to `%LOCALAPPDATA%\MachineConfigs\pins`. If Windows cannot export the current Start layout in the current session, apply reports that explicitly and makes no pin-policy changes; run it from the user's interactive desktop.
  4. Writes the files and policies in one elevated step. It addresses the user's registry by SID, because UAC may be answered by another administrator.
- Windows applies the layout at sign-in: **sign out and back in** to see it.
- A layout policy set by someone else is DRIFT and is not replaced.
- **Undo:** delete the policy values named above from `HKCU\Software\Policies\Microsoft\Windows\Explorer` as administrator, then sign out and in. The backup shows what was pinned before.

## Tests

`distpy/tests/test_pinned_apps.py` covers the build rules, Mack's plan, Windows visibility, dispatch wiring, and the real macOS consumer with fake `defaults` and `killall`.

### Test record

| Date | OS | Ran | Result |
|---|---|---|---|
| 2026-12-13 | Windows 11 build 26200, Python 3.13 build venv | `test_pinned_apps.py`, `test_build.py`, validator, all-profile archive builds and isolated JSON dry-runs | Passed; schema-2 IDs/inline launch/OS-app selection and pin dependencies covered. Full integration totals are in [the migration record](package-kind-migration.md#test-record). No real Dock or Windows policy apply |
| 2026-12-10 | Windows 11 build 26200 (build PC, unelevated, PowerShell 5.1) | Windows consumer: layout generation and order, verify's wanted-order message, and drift on another layout policy; full suite. The apply path (refusals, backup, elevated step) has not been run | 197 tests OK (1 skipped); validator PASS |
| 2026-12-10 | Windows 11 (build venv, Git Bash) | Full suite (real consumer with fake `defaults`/`killall`), validator, `bash -n dispatch.sh`, Python 3.9 `ast` check, Mack bundle build in a temp folder plus bundled `--dry-run --only desktop.pinned-apps`. | 163 tests OK (1 skipped); validator PASS |
| 2026-12-10 | macOS (Mack) | Reported by the operator ("works well"); no output was recorded | Works |

**Needs validation on the VM:**
- both policies on an existing user after signing out and in, including the listed order
- File Explorer and Edge, which Windows pins by itself
- whether a pin the user removes or moves comes back at the next sign-in
- the Start policy on the installed edition and build, and the key casing in its JSON (Microsoft's page shows two spellings; a real export uses `packagedAppId` and `desktopAppLink`)
- that RustDesk's shortcut is at the cataloged path

**Not individually confirmed on Mack:**
- `defaults write … -array` accepting the generated tiles
- the Dock picking up the order after `killall Dock`, and over SSH
- the `os.terminal` and `os.system-settings` paths on the installed macOS version (now checked by read-only `os-app` probes)
- `--audit` reporting CONVERGED after the Dock rewrites its own preferences
