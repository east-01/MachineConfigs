# Pinned apps: Dock, taskbar and Start menu

## Intent

Kind `pinned-apps` (configuration `desktop.pinned-apps`) says which apps a machine pins, and in what order. The kind names the intent, so one configuration covers the macOS Dock and the Windows taskbar and Start menu.

| Surface (setting) | macOS | Windows |
|---|---|---|
| `taskbar` | Dock, app side | Taskbar |
| `start_menu` | none; a build error | Start menu pins |

**Status:** macOS is implemented but not yet run on Mack. Windows is cataloged and validated at build time, and reports UNSUPPORTED until its consumer is written. Linux has no definition.

## Where each part lives

- **Order: the profile.** It is machine-specific intent. The catalog has no default list, so selecting the configuration without a `taskbar` or `start_menu` list fails the build.
- **What to pin for an ID: `catalog/launch-targets.yaml`.** Profiles never contain paths or Windows identifiers.

```json
"configuration_includes": ["desktop.pinned-apps"],
"configuration_settings": {
  "desktop.pinned-apps": {"taskbar": ["firefox", "vscode", "terminal"]}
}
```

A Windows profile uses the same IDs and can add `"start_menu": [...]`.

### Launch targets

An entry is keyed by an application ID, or by an ID for an app that ships with the OS (`os_provided: true`, for example `terminal`). Each has a `macos` and a `windows` value: `<type>@<value>`, or `null` when the target has not been determined.

| Type | OS | Value |
|---|---|---|
| `app` | macOS | Absolute path of the `.app` bundle |
| `aumid` | Windows | AppUserModelID, as listed by `Get-StartApps` |
| `link` | Windows | Path of a `.lnk` shortcut; may start with an environment variable such as `%ALLUSERSPROFILE%` |

Every Windows value is `null` today. Capture them from the real VM; don't guess them.

## Build-time rules

- Lists are non-empty, without duplicates, and contain only IDs from `launch-targets.yaml`.
- A surface the OS doesn't have is an error.
- Pinning never installs anything. A pinned application must already be selected by the profile, otherwise the build fails.
- A pinned app with a package target becomes a prerequisite: if it is not installed, the node is BLOCKED. Manual-install apps such as Xcode are not prerequisites, because the runner can't prove they are installed. The consumer checks the bundle path for every app instead.
- On an OS with a consumer, a `null` launch target is an error. On one without, it is allowed, so a Windows profile can record its order now.
- The build review shows each list in order.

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

## Adding Windows

1. Fill in the `windows` launch targets from the VM.
2. Write the consumer with the shared exit-code contract, register `("windows", "pinned-apps")` in `CONSUMERS`, and add it to the Windows adapter and `dispatch.ps1`.
3. Add the Windows argument format in `pinned_apps_args`. It raises an error until then. The surface names, validation and prerequisites already work.
4. Remove the `unsupported_note` in `catalog/configs/desktop.yaml`.

Mechanism to verify on the VM first: Microsoft's documented layout files, which are taskbar layout XML and the Start pins JSON (`pinnedList`). Open questions are which Windows editions and builds honor them, whether they need elevation, whether they apply to an existing user, and whether pins the user removes come back.

## Tests

`distpy/tests/test_pinned_apps.py` covers the build rules, Mack's plan, Windows visibility, dispatch wiring, and the real macOS consumer with fake `defaults` and `killall`.

### Test record

| Date | OS | Ran | Result |
|---|---|---|---|
| 2026-12-10 | Windows 11 (build venv, Git Bash) | Full suite (real consumer with fake `defaults`/`killall`), validator, `bash -n dispatch.sh`, Python 3.9 `ast` check, Mack bundle build in a temp folder plus bundled `--dry-run --only desktop.pinned-apps`. Not yet run on Mack | 163 tests OK (1 skipped); validator PASS |

**Needs validation on Mack:**
- `defaults write … -array` accepting the generated tiles
- the Dock picking up the order after `killall Dock`, and over SSH
- the `terminal` and `system-settings` paths on the installed macOS version
- `--audit` reporting CONVERGED after the Dock rewrites its own preferences
