# Windows Terminal tab identity

**Status:** Implemented and unit-tested with fakes (2026-12-11). Applied to
Ethan-Desktop through the `desktop` test profile (2026-12-11): the profile
converged, but that run was started from the Claude desktop app, a packaged
app whose `%LOCALAPPDATA%` writes are redirected to a private copy: Terminal
tabs found the profile hook and no loader. It must be re-applied from a normal
terminal. Windows Terminal's source names index 264 `FRAME_BACKGROUND`, so
OSC 4;264 targets the tab color; whether it shows from Windows PowerShell 5.1
is still the spike below.

## Goal

When you SSH from a Windows Terminal tab, the tab is titled with the machine
name and colored by machine, so each remote tab can be identified at a glance.
Tabs in listed directories are titled and colored by directory. Elevated
shells get an `ADMIN` prefix. The feature is delivered by
MachineConfigs, and `mini` tests it along with `power.remote-shutdown`.

## Decisions (operator, 2026-12-11)

| Topic | Decision |
|---|---|
| Admin | Yes: an `ADMIN` title prefix and a warning color. |
| SSH | Yes, in the first pass: title and color by target machine. |
| Kubernetes context | Not in v1 (see below). |
| Directories | Added 2026-12-11: a `Directories` table section; the tab follows the current directory. |
| Rules | Logic in a rules snippet, plus a configurable table file next to it. |
| Groups | Every PowerShell group: `windows-powershell-workstation` and `windows-powershell-full-profile`. |
| Mini | Includes it directly. Mini tests both features at once: `test_profile_for` now also accepts a list. |

**Why not Kubernetes:** the shell never "enters" a context. `kubectl config
use-context` rewrites the shared kubeconfig, so every tab would change color
on its next prompt, and the color would describe the machine-wide setting,
not that tab. Doing it per tab would need a per-tab `KUBECONFIG`, which is the
complication we're avoiding. This can be revisited later.

## Behavior

| Situation | Title | Tab color |
|---|---|---|
| Local, not elevated, outside listed directories | Terminal's default | Terminal's default |
| Local, elevated, outside listed directories | `ADMIN` | `Admin.Color` |
| Inside a listed directory (e.g. `C:\Sync\PEAT\docs`) | the folder's name, `PEAT` | `Directories['C:\Sync\PEAT']` |
| Same, elevated | `ADMIN · PEAT` | the directory's color (directory wins) |
| Leaving a listed directory | Terminal's default again (or `ADMIN`) | reset (or `Admin.Color`) |
| `ssh talos` (not elevated) | `talos` | `Machines.talos` |
| `ssh talos` from an elevated tab | `ADMIN · talos` | `Machines.talos` (machine wins) |
| `ssh` to a host not in the table | the alias | `Default.Color`, or unchanged if unset |
| `ssh` from inside a listed directory | the machine | the machine's color (machine wins) |
| After ssh exits (including Ctrl+C) | whatever the current directory gives | same |

## Mechanism

### SSH: a local `ssh` wrapper

The color is set by the **local** tab, not the remote shell. That works for
every remote OS (Talos and Golth aren't Windows) and needs nothing installed
on the remote machine.

- The snippet defines a `ssh` function that calls `ssh.exe` with the
  original arguments, inside `try/finally`, and preserves `$LASTEXITCODE`.
- To find the target it runs `ssh.exe -G @args` and reads the `host` line
  (the alias, e.g. `talos`) and the `hostname` line. Both keys are looked up
  in the table, alias first. This uses the same alias resolution as the
  managed `ssh.config`, so options and `user@host` forms need no parser of
  our own. Checked on this PC: Windows OpenSSH 9.5p2 prints both lines for
  `ssh -G talos`.
- It only decorates the tab when `$env:WT_SESSION` is set and output is not
  redirected. Otherwise it is a plain pass-through. Scripts that call
  `ssh.exe` directly, such as git, are unaffected.

### Inside an inbound SSH session: no effect

When `$env:SSH_CONNECTION` is set, the snippet does nothing. A Windows
machine with the snippet, such as mini, must not reset the title or color
that the client's wrapper set: its escape sequences travel back over SSH to
the client's tab.

### Directories and admin: a prompt hook

The directory changes with every `cd`, so the identity is recomputed at each
prompt. `Initialize-TabIdentity` runs at load and, inside Windows Terminal,
wraps the existing `prompt` function once. The original prompt runs first, so
prompts that show `$?` still see the last command's result. Then
`Sync-TabIdentity` works out the identity for the current directory and
elevation (`WindowsPrincipal` / `Administrator` role).

- **Matching:** a directory entry matches the path itself or anything below
  it, case-insensitively and on whole folder names (`C:\Sync\PEAT` doesn't
  match `C:\Sync\PEATX`). The longest match wins. Trailing backslashes are
  ignored. Only FileSystem locations count, so a `cd` into `HKCU:` matches
  nothing.
- **Precedence:** an SSH machine, then a directory, then the admin color. An
  elevated shell keeps the title prefix in every case. An invalid color falls
  back to the next color in that order.
- **Only changes are sent.** The last identity shown is kept, and the title
  or color is only written when it differs, so a prompt in the same folder
  writes nothing. Leaving every listed directory restores the title the tab
  had before the first change and resets the color.
- **Paths are compared as written.** `Z:\Prog\Web` doesn't match
  `\\10.13.0.10\storage\Prog\Web`. If you also work in the UNC form, add it
  as its own entry.

### Escape sequences

- **Title:** `OSC 0 ; <title> ST`. This is ignored if the Terminal profile
  sets `suppressApplicationTitle: true`. This PC doesn't set it.
- **Tab color:** `OSC 4 ; 264 ; rgb:RR/GG/BB ST`. Reset with
  `OSC 104 ; 264 ST`. Index 264 is the tab background, documented only in a
  Console-Docs GitHub issue, so the spike must confirm it.
- **Known limit:** a tab opened with an explicit `--tabColor` or a profile
  `tabColor` reportedly ignores these sequences.
- PowerShell 5.1 has no `` `e `` escape, so use `[char]27`.

## Files

| File | Role |
|---|---|
| `config/windows/powershell/profile/terminal-tab-identity.table.ps1` | **The table you edit.** Defines `$global:TerminalTabIdentity` (data only). |
| `config/windows/powershell/profile/terminal-tab-identity.ps1` | Rules: the `ssh` wrapper, the prompt hook, and a pure `Get-TabIdentity` function. Title, color, location and terminal checks are separate small functions (`Set-TabTitle`, `Set-TabColor`, `Get-TabIdentityLocation`, `Test-TabIdentityTerminal`, `Test-TabIdentityElevated`) so tests can replace them. |

The table is a `.ps1` holding a hashtable instead of JSON or YAML, because the
existing snippet consumer delivers and verifies `.ps1` snippets only. Making
the table its own snippet means no consumer changes. Starting table
(colors to taste):

```powershell
$global:TerminalTabIdentity = @{
    Admin    = @{ Prefix = 'ADMIN'; Color = '#8B1A1A' }
    Default  = @{ Color = $null }          # unlisted hosts: leave the color alone
    Machines = @{
        talos = '#1F6FB2'; golth = '#2E8B57'; iris = '#B8860B'; desktop = '#6A4C93'
        laptop = '#C0607A'; mini = '#2A9D8F'; mack = '#7A7A7A'
    }
    Directories = @{
        'C:\Sync\HomelabMCP' = '#5B8C2A'; 'C:\Sync\MachineConfigs' = '#3B5BA5'
        'C:\Sync\ManifestsTalos' = '#C2571A'; 'C:\Sync\PEAT' = '#7B3FA0'
        'Z:\Prog\Scripts' = '#4A6670'; 'Z:\Prog\Bukkit' = '#9C6B30'; 'Z:\Prog\Unity' = '#5A5A8C'
        'Z:\Prog\Python' = '#2F7F9F'; 'Z:\Prog\Web' = '#A8434F'
    }
}
```

A directory value is a color, or `@{ Color = '#RRGGBB'; Title = 'name' }` to
show something other than the folder's name (e.g. `Prog/Web`).

Keys are SSH aliases or hostnames from `config/ssh/extended.conf`, matched
case-insensitively.

## Catalog changes

- `catalog/configs/profiles/powershell.yaml`:
  - `powershell.terminal-tab-identity-table`: `order: 80`.
  - `powershell.terminal-tab-identity`: `order: 81`. It doesn't declare a
    dependency on the table: both are always selected together, and the
    rules treat a missing table as empty (ADMIN prefix only).
  - Both have kind `powershell-profile-snippet` and the
    `powershell.execution-policy` readiness check, like their siblings.
- `catalog/groups/configurations.yaml`: both belong to
  `windows-powershell-workstation` and `windows-powershell-full-profile`.
  Each snippet also requires `shell.powershell-loader`; the loader's member
  list is derived from selected snippets, not an aggregate snippet node.
- `profiles/mini.json`: both snippets in `configuration_includes` and in
  `test_profile_for`, which is now a list. `validate-data.py` and
  `schemas/profile.schema.json` accept a string or a list, and the includes
  must equal it.
- The Windows Terminal `settings.json` is not touched.

## Points to know before testing on mini

- **Editing the table after the first apply:** `profile-snippets.ps1`
  refuses to overwrite an installed snippet that differs (exit 5). Delete
  `%LOCALAPPDATA%\MachineConfigs\PowerShell\Snippets\powershell.terminal-tab-identity-table.snippet.ps1`
  (or the rules file) before re-applying. This affects every snippet. A
  managed-update path is a separate, possible follow-up.
- **The colors show on the machine you SSH from.** Testing on mini means
  opening Terminal **on mini** and running `ssh talos` there. SSHing **into**
  mini tests the inert-when-inbound rule instead. Both are worth doing.
- **This PC isn't covered.** Its profile still dot-sources
  `\\10.13.0.10\storage\Prog\Scripts\Profiles\powershell_profile.ps1`, not the
  MachineConfigs loader.
- **WSL and bash** are out of scope. A `bash-profile-snippet` version could
  reuse the same table format later.

## Spike (before implementing, in a Windows Terminal 1.25 tab)

```powershell
$e = [char]27; [Console]::Write("$e]4;264;rgb:1f/6f/b2$e\"); [Console]::Write("$e]0;spike-title$e\")
```

The tab should turn blue and be titled `spike-title`. Reset the color with:

```powershell
$e = [char]27; [Console]::Write("$e]104;264$e\")
```

If the color doesn't change, ship titles only and record that here.

## Tests

- `distpy/tests/test_terminal_tab_identity.py` (22 tests, Windows only) runs
  the real snippets in Windows PowerShell, with a fake `ssh.exe` and logged
  title/color calls. It covers parsing both files, valid table colors, alias
  and hostname lookup, the unlisted-host fallback, admin combined with SSH,
  invalid colors, the exit code and restore after a failing `ssh`,
  pass-through for arguments `-G` can't resolve, inert-when-inbound and
  outside Terminal, and marking an elevated tab at load.
  Directory tests cover matching (case, nesting, whole folder names, title
  override, invalid colors), precedence over admin and under SSH, the prompt
  hook sending only changes and restoring on the way out, and `ssh` from a
  directory returning to it.
- `test_build.py` and `test_windows.py` expect the new group members and
  mini's plan.
- Results are in the `windows-target.md` test record.
- Manual acceptance on mini: open a local tab, an elevated tab, run
  `ssh talos` and `ssh <unlisted>`, Ctrl+C out of ssh, and SSH into mini.
  Record the results in the `windows-target.md` test table.

## Sources

- Console-Docs issue on indices 263/264 and DECAC:
  https://github.com/MicrosoftDocs/Console-Docs/issues/267
- Terminal discussion on setting the tab color programmatically:
  https://github.com/microsoft/terminal/discussions/16490
