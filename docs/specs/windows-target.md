# Windows target

## Intent

Windows is the operator's primary platform, so a Windows profile supports everything Mack's does, plus Windows-only items (PowerShell profile, Start menu pins). The first target is the `winvm` virtual machine (x64, Windows 11).

Operator decisions (2026-12-10):

- **Parity.** Every configuration Mack uses has a Windows consumer, or a documented reason why it needs none.
- **Delivery.** SCP is a delivery method for every target OS (see `distribution-pipeline.md`).
- **Licenses.** Selecting an application in a profile accepts that package's license and its source's terms. Installs run unattended.

**Status:** implemented and tested on the build PC with fakes and read-only checks. Nothing has run on the VM yet; see "Needs validation on the VM".

## Parity with Mack

| Intent | macOS | Windows |
|---|---|---|
| Applications | Homebrew | winget (also `winget-msstore`) and Chocolatey |
| Shell profile | Bash/Zsh snippets | PowerShell snippets |
| `onepassword.session` | app integration, password over SSH | same code (`runner/onepassword.py`) |
| `ssh.config` | managed fragment + `Include` | same layout in `%USERPROFILE%\.ssh` |
| `ssh.authorized_keys` | `~/.ssh/authorized_keys` | `%ProgramData%\ssh\administrators_authorized_keys` for administrators, `~/.ssh/authorized_keys` otherwise |
| `ssh.remote-login` | launchd sshd | OpenSSH Server capability and `sshd` service |
| `power.always-on` | `pmset` | `powercfg`, plugged-in values |
| `wireguard.talos-tunnel` | wg-quick + LaunchDaemon | WireGuard for Windows tunnel service |
| `wireguard.endpoint-switch` | LaunchDaemon | scheduled task (vendored) |
| `wireguard.smb-path` | route, handshake, TCP 445 | tunnel service, route, TCP 445 |
| `smb.storage` | Keychain + login agent | Credential Manager + persistent drive mapping |
| `desktop.pinned-apps` | Dock | taskbar and Start layout policy |
| `mcfg.auto-resume` | `mcfg.command` | [Installed command and login recovery](mcfg-runtime.md) |
| `desktop.explorer-pins` | none (Finder sidebar not managed) | File Explorer Quick access pins (below) |
| `desktop.wallpaper` | none | desktop wallpaper (below) |
| `filevault.unattended-boot` | advisory check | none: BitLocker with a TPM unlocks without a person |
| `windows.clear-apps` | none | OneDrive uninstall plus policy, then listed and dropped apps ([Clearing apps](clear-apps.md)) |
| `windows.disable-settings-sync` | none | machine policy |
| `windows.wsl` | none | WSL 2, for the apps that need it |
| `windows.powershell-execution-policy` | none | current-user `RemoteSigned` policy |

## Elevation

The runner is never started as administrator for a local run. Consumers verify without elevation and can't show UAC themselves. `Invoke-Elevated` (`consumers/lib.ps1`) sends a node and an operation to the run's [elevated helper](unattended-apply.md#elevated-helper), which takes every fixed argument from the approved plan:

- **At the desktop:** one UAC prompt at the start of the run.
- **In an administrator's SSH session:** that session is already elevated and cannot show UAC, so operations run directly.
- **Otherwise:** exit 6, reported SKIPPED. No prompt.
- Secrets may cross the helper's pipe; they are never in argv, logs or temporary files.
- UAC can be answered with a different administrator account. Per-user settings therefore name the target user's SID and never rely on `HKCU` in the elevated process.

**Execution policy.** Windows clients default to `Restricted`, which blocks every script. The printed commands start PowerShell with `-ExecutionPolicy RemoteSigned` for that process only, and elevated children get the policy of the process that started them. The machine's policy is never changed.

`windows.powershell-execution-policy` is selected by `windows-base`, and `shell.powershell-loader` and every PowerShell snippet require it, so the managed profile is never written where the policy would refuse to load it. (An earlier warning-only check, `powershell.execution-policy`, was removed on 2026-12-15 because this configuration replaces it.) Apply sets `CurrentUser` to `RemoteSigned` without elevation and verify checks both the stored scope and effective policy. Machine or user Group Policy takes precedence; if it prevents `RemoteSigned`, the configuration reports unresolved state. The setup launcher uses a process-scoped `RemoteSigned` policy so it can run before this persistent setting is applied.

## Applications

`WingetProvider` and `ChocolateyProvider` are in `runner/providers.py`.

- Probe: `winget list --id <id> --exact --source <source>`; `choco list --exact --limit-output` on version 2 or newer (version 1 searches the internet with that command, so `--local-only` is added there).
- Install: `winget install … --no-upgrade`. Without that flag winget upgrades an installed package. Only missing packages are ever installed.
- Upgrade: only an explicit [minimum_version](catalog-format.md#export-and-elevated-installs) permits `winget upgrade --id … --exact --source winget` for a detected older version. `windows-base` uses this for [Terminal tab resets](terminal-tab-identity.md#escape-sequences).
- winget runs unelevated; an installer that needs administrator rights asks by itself. Chocolatey needs elevation, so each install is one elevated operation.
- Exit codes are translated to a reason (licence not accepted, cancelled, restart needed). "Restart needed to finish" counts as installed, and the report says so.
- Installers change `PATH` in the registry, which a running process doesn't see. The adapter re-reads it before each application probe, including the one that follows an install, so `git --version` works in the same run that installed Git.
- A `chocolatey@` target makes the `chocolatey` application a prerequisite automatically (`PROVIDER_APPLICATIONS` in the builder). Chocolatey itself comes from winget (`Chocolatey.Chocolatey`, checked with `winget show` on 2026-12-10). RustDesk is not in winget, which is why Chocolatey is needed.
- Apps can also be checked by program file or Store registration (see [How an application is checked](execution-pool-and-audit.md#how-an-application-is-checked)). WSL distributions have their own registration check.
- Unmanaged inventory comes from `winget export`, and is only reported.

## Consumers

All follow the shared exit-code contract.

### WireGuard tunnel

`wireguard-client-tunnel.ps1`. Managed state in `%ProgramData%\MachineConfigs\wireguard` (writable by administrators only, readable by users) holds non-secret values: `<tunnel>.mcfg.json` (endpoint, AllowedIPs, keepalive) and `<tunnel>.client.json` (client public key and address).

- **Enrollment** happens in the elevated step: generate the key, show the public key, ask for the assigned address, hand the configuration to WireGuard. It asks whether the server knows the key before activating. Answering no keeps the key, so a later `-Apply` continues with the same one.
- **Storage** is WireGuard's own: a `.conf` dropped in `%ProgramFiles%\WireGuard\Data\Configurations` is encrypted by the manager service to `.conf.dpapi`, readable only by Local System. If that doesn't happen within 20 seconds, the plain file is deleted and the step fails. The tunnel also shows up in the WireGuard app.
- **Boot:** `wireguard.exe /installtunnelservice` creates the automatic service `WireGuardTunnel$<name>`.
- **Changed settings:** the private key is read from the running tunnel (`wg show`), compared with the recorded public key, and written into a new configuration. The old configuration is put back if that fails.
- **A tunnel imported by hand** has no managed state and is reported as drift. It is never replaced.
- **Key material** goes to `wg` through a raw process stream. Windows PowerShell's pipe adds a carriage return that `wg pubkey` rejects.

### WireGuard endpoint switching

The [endpoint switch](wireguard-endpoint-switching.md#windows-implementation) runs as SYSTEM. By default Windows hides a SYSTEM task from users who are not elevated, so the installer grants users read access only. Verify reports a hidden task, left by an older installer, separately from an absent one. The companion login task runs the PowerShell tray notifier directly with the interactive user's limited rights. Apply migrates the recognized legacy Windows Script Host action without needing the old launcher.

### WireGuard path check

Needs no elevation: the tunnel service runs, the route to the server uses the tunnel's interface, and TCP 445 answers. Handshake times are only readable by administrators, but a TCP connection through the tunnel is stronger proof than a recent handshake.

### SMB share

`smb-share-mount.ps1` runs the path check, then reads the 1Password item, stores a domain credential for the server with `CredWrite` and maps the cataloged `drive_letter` persistently. The password is never on a command line (`cmdkey` and `net use` would put it there). A drive letter already used for something else is drift.

An SSH session that signed in with a key has no credential store. There, apply stops with an explanation, and verify relies on a marker written when the credential was stored.

### Authorized keys

Windows OpenSSH ignores `~/.ssh/authorized_keys` for administrators. The consumer reads `sshd_config` and the user's groups to choose the file. The administrators' file applies to **every** administrator on the machine. Existing keys are kept.

The administrators' file isn't readable without elevation. A marker records the hash of the 1Password data and the file's size and time. `-Apply` therefore asks for elevation only when something changed.

### Remote login

Adds `OpenSSH.Server~~~~0.0.1.0` when it is missing, makes `sshd` automatic and starts it. The firewall is reported and never changed. A firewall that allows no connected network is drift; a network it leaves out (for example the tunnel, which Windows treats as Public) is named in the detail.

### Power

`sleep`, `hibernate` and `displaysleep`, in minutes, 0 for never. Only plugged-in values are set; battery behaviour stays the user's. Wake-on-LAN and restart after a power failure are firmware settings on a PC and stay manual.

### Pinned apps

See `pinned-apps.md`.

### File Explorer pins

Configuration `desktop.explorer-pins`, kind `explorer-pins`; added 2026-12-16. The profile's `folders` (absolute paths; `%VARIABLES%` are expanded on the target) are Quick access's pinned folders, in that order. The list is exact, like `desktop.pinned-apps`.

- **How Windows exposes them** (read-only check on the build PC, Windows 11 build 26200): `Shell.Application`'s Quick access namespace (`shell:::{679f85cb-0220-4080-b29b-5540cc05aab6}`) lists the pinned folders first, in pin order, with `System.Home.IsPinned` true, followed by frequently used folders. The shell actions `pintohome` and `unpinfromhome` change pins only. A new pin always goes to the end.
- **verify** (read-only) compares the pinned paths with the list, ignoring case and a trailing backslash.
- **apply** keeps the longest correct start of the current list, unpins everything after it, then pins the rest in order. It waits up to five seconds for Explorer to record the pins, then checks again.
- **Missing folders are created** by apply (operator decision, 2026-12-16), for example `C:\Sync` on a new machine; verify only reports that apply will create them. A folder that can't be created (an unmapped drive, or a path under a file) is skipped and the item stays unresolved; the others are still pinned in order, and a later apply slots it in once it exists. Folders are never moved or deleted.
- **Shares:** a pinned drive letter that a selected `smb-share-mount` maps (its `drive_letter`) makes the pins depend on that mapping, so `Z:\` is pinned only after `smb.storage` has mapped it. If the mapping fails, the pins wait.
- **Not covered:** frequently used folders, the Home page's other sections, and the Finder sidebar on macOS. Pinning may need a desktop session; over SSH, apply reports it if Windows doesn't keep the pins.

### Desktop wallpaper

Configuration `desktop.wallpaper`, kind `desktop-wallpaper`; added 2026-12-16. The lock screen is out of scope (operator decision): on Windows 11 Pro it can only be set reliably through policy or the Settings app.

- **Source:** the profile names `image`, a path under the catalog's source root `wallpapers` (`Z:\Pictures\Wallpapers` on Ethan-Desktop, in `distpy/source-roots.json`). Only that file is bundled, as `external/wallpapers/<image>`. Allowed types are `.jpg`, `.jpeg`, `.png` and `.bmp`. `fit` is `fill` (default), `fit`, `stretch`, `center`, `tile` or `span`.
- **verify** (read-only) checks the installed copy's hash, `HKCU\Control Panel\Desktop` `Wallpaper`, and the `WallpaperStyle` and `TileWallpaper` values the Settings app uses for that fit (fill 10/0, fit 6/0, stretch 2/0, center 0/0, tile 0/1, span 22/0).
- **apply** copies the image to `%LOCALAPPDATA%\MachineConfigs\Wallpaper`, which survives the next delivery replacing the bundle, writes the fit values, then calls `SystemParametersInfo(SPI_SETDESKWALLPAPER)` with `SPIF_UPDATEINIFILE | SPIF_SENDCHANGE`. Without a desktop session it takes effect at sign-in.
- **Activation:** like `desktop.taskbar-settings` and `desktop.system-theme`, apply refuses on unactivated Windows and reports it; it never works around the gate.
- **Not covered:** slideshow, Spotlight and per-monitor wallpapers. A picture set this way replaces a slideshow or Spotlight.

### Setup launcher

Configuration `desktop.setup-launcher`, kind `setup-launcher`, is retained as a legacy opt-in. `windows-base` now installs [mcfg](mcfg-runtime.md). After a completed SSH run, sign in and run `mcfg apply` to finish work requiring a desktop session.

- `setup-launcher.ps1` writes `Finish MachineConfigs setup.bat` (ASCII, CRLF) to the desktop folder named in the current user's User Shell Folders, so it follows a redirected Desktop, including the move under `OneDriveOld`. The plan gives it the profile ID. The launcher changes to `%USERPROFILE%`, runs `powershell -NoProfile -ExecutionPolicy RemoteSigned -File mcfg\configuremachine.ps1 -Profile <profile> -Apply`, and pauses so the report stays readable. If the bundle is missing, it says so.
- **verify** (read-only) is CONVERGED when the file matches exactly and MISSING when it's absent or written for another profile or version. A file of that name without the launcher's marker line is DRIFT and is never replaced. If the desktop folder doesn't exist yet (the user has never signed in), the item is unresolved.
- The launcher is left in place after convergence. Running it again is harmless, because apply is idempotent; delete it by hand when it's no longer wanted.
- It's a configuration, not part of the bundle installer, so it follows the same verify/apply contract as everything else. The first `-Apply` creates it; it has no prerequisites, so even a run that stops early leaves it behind.

### OneDrive removal

The first part of `windows.clear-apps` (kind `clear-apps`, group `windows-base`), which replaced `windows.strip-onedrive` on 2026-12-16. Its script is still `strip-onedrive.ps1`. The other apps it removes are described in [Clearing apps](clear-apps.md).

**Operator decision (2026-12-10):** OneDrive is removed from every Windows machine. The validator requires `windows-base` in every Windows profile. `windows.clear-apps` is the only configuration that removes software. Selecting it is the authorization that `AGENTS.md` asks for; unmanaged software is otherwise never removed.

**Operator decision (2026-12-16):** user folders go back to their standard places under `%USERPROFILE%`, and `OneDriveOld` is only an archive. This replaced the December 10 design, which moved redirected folders to `OneDriveOld\<name>` and pointed Windows there. On winvm that left Desktop, Documents and Pictures inside `OneDriveOld`.

- **verify** (read-only) is MISSING while:
  - OneDrive is installed for this user or for all users;
  - the policy is not set;
  - a user folder points into a OneDrive folder or into `OneDriveOld`;
  - a OneDrive folder (`OneDrive`, `OneDrive - <name>`, or an account's registered folder) still exists.
- **apply**, in this order:
  1. Runs the uninstall command that OneDrive registered with Windows, the one Settings > Apps uses. Microsoft's public pages don't document the switches, so none are made up; an unrecognized command is reported and not run. The per-user install is removed unelevated, the all-users install in the elevated step.
  2. Sets `HKLM\SOFTWARE\Policies\Microsoft\Windows\OneDrive`, `DisableFileSyncNGSC` = 1 ("Prevent the usage of OneDrive for file storage"). It also hides OneDrive in File Explorer, and keeps sync blocked if an update or a new user account brings the app back. A failed uninstall stops before this. **No file moves before sync has stopped:** moving files out of a folder OneDrive still syncs would delete the cloud copies.
  3. **Restores user folders.** Each user folder that points into a OneDrive folder or `OneDriveOld` goes back to its standard place: Desktop, Documents, Pictures, Music, Videos, Downloads, Favorites, and `Pictures\Camera Roll` and `Pictures\Screenshots`. Its contents move into `%USERPROFILE%\<folder>`, which is created if missing.
     - Subfolders present on both sides are merged.
     - `desktop.ini` only sets a folder's icon: the standard folder keeps its own, and the OneDrive copy is dropped.
     - **Any other name conflict is the operator's call.** The run names both paths and waits. You resolve it by hand (rename, move or delete one), then press Enter to check again, or press `m` to keep the OneDrive copy in `OneDriveOld` (a copy that is already there stays where it is). Nothing is overwritten. A name already taken in the archive gets a number, as in `notes (2).txt`.
     - Without a terminal (`-NonInteractive`) a conflict can't be asked about. That folder is left pointing at its old place with its conflicts in place, the item stays unresolved, and the next run at a terminal asks again.
     - Then both registry copies point to the standard place: User Shell Folders as `%USERPROFILE%\<folder>` (`REG_EXPAND_SZ`), including the alternate ID entries, and the older Shell Folders copy as the full path. Explorer uses the new places after a sign-out and sign-in.
  4. **Archives what's left.** Everything still in a OneDrive folder moves to `OneDriveOld` (a business folder's contents under `OneDriveOld\OneDrive - <name>`), and the emptied folder is removed. `OneDriveOld` is removed only when it is empty. This step waits until no conflict is open.
- **Files are never deleted** apart from a duplicate `desktop.ini`. They're moved home or into the archive, never overwritten. Cloud files are not touched. Files that were online-only can be opened only at onedrive.com afterwards.
- **The archive:** verify and apply mention `OneDriveOld` while it holds files. Delete what you don't need by hand.
- **Not covered:** per-user installs of other accounts on the PC (the policy still blocks their sync), OneDrive folders outside the user profile, and the installer Windows keeps in `System32`.
- **Undo:** delete the policy value as administrator, then install OneDrive again.
- **Order:** it has no prerequisites, so it never waits for another item, but applications are installed first.
- **PowerShell profile:** `shell.powershell-loader` requires it. While OneDrive redirects Documents, PowerShell's `$PROFILE` lies inside the OneDrive folder, so the loader would be written there and synced. Restoring Documents first puts `$PROFILE` back under `%USERPROFILE%\Documents`. Any profile that selects a PowerShell snippet therefore also selects OneDrive removal, test profiles included.
- **AgentConfigs:** `agents.configs` waits for `windows.clear-apps` to converge before inspecting Documents. It also checks the sync policy and Documents paths independently. See [AgentConfigs relocation](extfd.md#agentconfigs-relocation).

### Settings synchronization

Configuration `windows.disable-settings-sync`, kind `disable-settings-sync`, is included in `windows-base` and therefore selected on every Windows profile.

- **verify** is read-only and reports MISSING unless all six `DWORD` policy values match.
- **apply** creates `HKLM\SOFTWARE\Policies\Microsoft\Windows\SettingSync` and sets `DisableSettingSync`, `DisableApplicationSettingSync`, and `DisableAppSyncSettingSync` to `2`, with each corresponding `...UserOverride` value set to `1`. It requests elevation for this operation only and verifies the values afterward.
- This disables Remember my preferences, application settings synchronization, and application list synchronization. It does not disable unrelated account or cloud services.
- **Undo:** remove the six values (and the key if empty) as administrator.

### WSL

Configuration `windows.wsl`, kind `wsl`: WSL 2 itself, without a Linux distribution. `package.docker-desktop` and `package.wsl-ubuntu` name it in `requires`, so it joins the profile with them, comes before them, and blocks installation until it is ready.

- **verify** (read-only, unelevated) needs all of:
  - `%ProgramFiles%\WSL\wsl.exe` exists
  - the Windows feature Virtual Machine Platform is on (`Win32_OptionalFeature`)
  - the service `vmcompute` exists; WSL's own source uses it as the sign that the feature is active, which takes a restart
  - Windows reports hardware virtualization: the processor's `VirtualizationFirmwareEnabled`, or a running hypervisor (`Win32_ComputerSystem.HypervisorPresent`). Once Virtual Machine Platform is active, Windows itself runs on the hypervisor and the processor flag reads false; on winvm that wrongly reported WSL as missing after the restart (fixed 2026-12-16).

  It never calls `wsl.exe`, which offers to install WSL where it is absent.
- **apply** runs `wsl --install --no-distribution` in one elevated step. That turns on the feature and installs WSL. Its exit code doesn't say whether a restart is needed, so the state above is checked again.
- **Restart:** Windows is never restarted automatically. Until it has been, the item is MISSING, "Restart Windows, then run apply again", Docker and Ubuntu are BLOCKED, and everything else continues.
- **Virtual machines:** WSL 2 needs nested virtualization, which is set on the VM's host. Without it, nothing is installed and the item says so.
- **Limit:** the check doesn't start Linux, because verification must not start anything. A converged item means that WSL is installed and active. Opening Ubuntu or Docker once is the real proof.
- **Manual:** Ubuntu's first start asks for a Linux user name and password. Docker asks to accept its terms.
- **Undo:** `wsl --uninstall`, then turn off Virtual Machine Platform in Windows Features. MachineConfigs doesn't do this.

**Ubuntu distribution (2026-12-25).** `package.wsl-ubuntu` uses the Windows `wsl-distribution` consumer. The standard `Ubuntu` name follows the release currently offered by WSL for fresh installs. A separately installed `Ubuntu-24.04`, the Ubuntu Store launcher and Docker's distribution do not satisfy it. Existing distributions are never upgraded, converted, unregistered or reset by apply.

The catalog sets `make_default: true` for Ubuntu. This boolean defaults to false for other distributions; the builder rejects multiple defaults. Audit compares the current user's `Lxss\DefaultDistribution` with the registration ID and reports a mismatch as MISSING. After confirming the WSL 2 registration, apply runs `wsl --set-default Ubuntu` only when needed, before first-run account setup. This also repairs a later change of default without reinstalling. The runner verifies the result by reading the registration again. The choice of distribution is separate from the WSL version and the Linux login account.

The adapter reads the current user's `Lxss` registration and confirms the exact distribution name using the installed WSL client's `--list --quiet`. Checks never launch Linux. A WSL 1 registration is DRIFT. An inconsistent registration or failed list is FAILED. For a missing registration, stage 3 runs `wsl --install Ubuntu --version 2 --no-launch` unelevated and rechecks registration. `RunOOBE` or a missing/nonpositive default user ID means MANUAL: run `wsl -d Ubuntu`, finish Linux account setup, then rerun apply. A deliberately root-only setup needs manual review. `mcfg verify` cannot waive these checks. This verifies registration and account metadata; it does not test a running shell.

## First-time setup of a target

Needed before the first delivery; see the [Windows runbook](../runbook-windows.md). A computer name equal to the profile's `hostname` and OpenSSH Server (for SCP). The native PowerShell preflight installs Python 3.13 with winget when Python 3.9+ is missing; dry-run and audit report the missing prerequisite without installing it. This applies to every Windows profile because the shared runner is Python-based.

`-Export` is the exception to the hostname check: it can run on the existing
machine before a rebuild that will adopt a different profile hostname. The OS
and architecture are still checked. Apply, audit, dry-run and other modes
continue to require the profile hostname.

## Needs validation on the VM

Everything below follows documentation or was seen on the build PC, but has not run end to end.

1. SCP delivery and the printed commands against Windows OpenSSH (cmd as the remote shell).
2. winget in an SSH session, and which installers refuse to run elevated.
3. PATH refresh: first-run verification of Git, Node, VS Code and `op`.
4. The text `op signin` prints on Windows. **Seen on Ethan-Mini (2026-12-11, op 2.43, over SSH):** one line, `$env:OP_SESSION_<id>="<token>"; # This command is meant to be used with PowerShell's Invoke-Expression cmdlet. …`, with the help comment on the same line. The first parser rejected that trailing comment (MISSING "did not return a session"); it now accepts a trailing `# comment`, still rejects any other text after the assignment, and still accepts the cmd and POSIX forms.
5. The WireGuard manager encrypting a dropped `.conf` right after a silent install, and the settings update path.
6. `CredWrite` and the drive mapping from a desktop session, and the reconnect at sign-in.
7. The taskbar and Start policies on an existing user (details in `pinned-apps.md`).
8. `powercfg` inside a VM, which may hide sleep settings.
9. Reboot: tunnel, SSH and share come back without help.
10. The elevated steps themselves (UAC at the desktop, direct over SSH), including the read permission on the endpoint-switch task.
11. OneDrive removal: whether the registered uninstall command runs without a window, also over SSH; that it is gone after the next sign-in; that the policy hides it in File Explorer.
12. Program-file paths: fresh winget and Chocolatey installs must land in the cataloged folders. An app in another folder is FAILED, and the report lists the paths tried.
13. WSL: the first apply ends with the restart message; after the restart WSL, Docker and Ubuntu converge. Check that Windows reports virtualization correctly inside a VM, with nested virtualization on and off, and that Ubuntu and Docker really start.

## Not supported yet

- Adopting a tunnel that was imported by hand. It stays drift until the operator removes it or leaves the configuration out.
- The trusted-client firewall rule, `sshd_config` hardening, Wake-on-LAN and other firmware settings.

## Test record

| Date | OS | Ran | Result |
|---|---|---|---|
| 2026-12-25 | Ethan-Laptop, Windows 11 build 26300 | Default distribution: Windows, builder, runner and migration suites, catalog validator and read-only live audit compared with `wsl --status`. | 220 tests passed; 131 configurations validated. Both live checks reported Ubuntu as default. Fresh installation, default repair, failure and repeat apply used simulated WSL state. |
| 2026-12-25 | Ethan-Laptop, Windows 11 build 26300, WSL 3.0.5 | Builder, Windows, partial builds, runner, runtime, profile migration and four guarded WSL consumer tests. Separate authorized live reset of Ubuntu only: ran the scoped installer from a temporary laptop build, observed first-run MANUAL, then audited after account setup. Checked Store registration and Start entry for Roblox. | 255 tests passed; validator PASS (131 configurations). Ubuntu 26.04.1 LTS ran as a non-root user on WSL 2; Ubuntu restored as default, Docker registration preserved. Store registration healthy; gameplay and a clean WSL feature installation with reboot were not tested. |
| 2026-12-16 | Ethan-Desktop (Windows 11 build 26200), read-only | `winget search`/`show`, `Get-StartApps`, `winget export` and file checks for the new packages (OpenCode, Discord, Spotify Store, ChatGPT Classic, Claude) and the pinned apps' Start menu IDs and paths. Renamed `winvm-full` to `winvm`, archived the old `winvm`, `winvm-lean` and `winvm-smb`, added the `desktop` profile and the screenshot's pins. Validator; full suite | Validator PASS (98 configurations); 383 tests OK (15 skipped). Neither profile run yet |
| 2026-12-16 | Build PC (Windows 11 build 26200, PowerShell 5.1) | Added `desktop.wallpaper` (new `wallpapers` source root; MountainWorld.jpg, fit, in `winvm-full`). Consumer tests with a fake registry and a recording stand-in for `SystemParametersInfo` (install, fit values, refresh, activation gate); builder tests (only the named file bundled; refused settings); validator; full suite | Validator PASS (91 configurations); 383 tests OK (15 skipped). Not yet run on winvm |
| 2026-12-16 | Build PC (Windows 11 build 26200, PowerShell 5.1) | Added `unison.profiles` (managed copy of `Z:\Documents\UnisonProfiles` into `%USERPROFILE%\.unison`, through the new `documents` source root) and made `desktop.explorer-pins` create missing folders. Consumer tests (install, refresh, drift and consented replace, Unison's own files kept; folder creation and an uncreatable path); validator; full suite | Validator PASS (90 configurations); 379 tests OK (15 skipped). Not yet run on winvm |
| 2026-12-16 | Build PC (Windows 11 build 26200, PowerShell 5.1); winvm results reported by the operator | winvm: `private-connection` stayed Public because `@(ConvertFrom-Json ...)` nested the list and the elevated step got `{"value": [...]}`, matched nothing and still returned 0 (reproduced the request on the build PC; fixed, and the elevated step now fails when nothing matches); WSL reported "no hardware virtualization" once the hypervisor ran (now accepts `HypervisorPresent`); `op signin` now offers two more tries at a terminal; Unity Hub is verified by hand. Consumer and runner tests; validator; full suite | Validator PASS (88 configurations); 370 tests OK (15 skipped) after allowing Unity Hub in the app-check test; the timing-based WireGuard fallback test failed once in the full run and passed three times alone. Not yet run on winvm |
| 2026-12-16 | Build PC (Windows 11 build 26200, PowerShell 5.1); state read on winvm | winvm showed Desktop, Documents and Pictures pointing into `OneDriveOld`, and the elevated trusted-network step refusing its request (`[hashtable]` parameter; `ssh-agent-service` had the same). Fixed both; rewrote the OneDrive folder step to restore standard folders, prompt on conflicts and archive the rest; added `desktop.setup-launcher`. Consumer tests with fake registry and prompts; validator; full suite | Validator PASS (88 configurations); 365 tests OK (15 skipped). Not yet run on winvm |
| 2026-12-16 | winvm, Windows 11 build 26300 (first `winvm-full` apply, over SSH) and the build PC (Windows 11 build 26200, PowerShell 5.1) | Apply on winvm found: `private-connection` failed with "Argument types do not match" (PowerShell 5.1 `@()` over a `List[object]`; reproduced and fixed on the build PC); `taskbar-settings` failed because UCPD blocks `TaskbarDa` (now reported for a manual switch); Blender and Graphviz checks needed program files (paths read on winvm); Unity Hub reported installed by winget but has no files; iCUE's installer crashed over SSH. Added `windows.clear-apps` with the install record and adopt step. Validator; full suite | Validator PASS (95 configurations); 356 tests OK (15 skipped). `clear-apps` not yet run on winvm |
| 2026-12-15 | Windows 11 build 26200 (build PC, unelevated, PowerShell 5.1) | Removed the `powershell.execution-policy` advisory check; the loader and snippets now require `windows.powershell-execution-policy`. Archived `mack`, `mini`, `desktop` and `desktop-unison` to `profiles/.archive/`, with test copies in `distpy/tests/fixtures/profiles/`. Validator; full suite | Validator PASS (96 configurations); 341 tests OK (15 skipped) |
| 2026-12-11 | Ethan-Mini, Windows 11 build 26300 | `remote-shutdown` after re-apply with Talos's addresses allowed: a key login as `device-shutdown` from Talos shut the Mini down | PASS (manual steps 1-2); steps 3-5 and the HomelabMCP call not yet recorded |
| 2026-12-11 | Ethan-Mini, Windows 11 build 26300 | `remote-shutdown` after apply converged: sshd offers only `publickey` to `device-shutdown`. A key login from Talos was refused because mini saw it from `192.168.8.10` (outside `10.13.0.0/24`), as designed. `mini.json` now allows `192.168.8.10` and `10.8.0.10` too; full suite and validator on the build PC. Shutdown itself not yet tested | 247 tests OK (1 skipped); validator PASS |
| 2026-12-11 | Windows 11 build 26200 (build PC, unelevated, PowerShell 5.1) | `remote-shutdown` key only: mini's converged sshd still offered `keyboard-interactive` to `device-shutdown`. Added `AuthenticationMethods publickey` to the block; the real sshd 9.5p2 on this PC accepts it (`sshd -t`) and `sshd -T` for the account reports `authenticationmethods publickey`. New test: an earlier block is reported MISSING and replaced by apply; full suite; validator. Not re-run on mini | 247 tests OK (1 skipped); validator PASS |
| 2026-12-11 | Windows 11 build 26200 (build PC, unelevated, PowerShell 5.1) | `remote-shutdown` elevated step after mini's apply failed with "Cannot bind parameter 'Member'": it passed a `SecurityIdentifier` to `Add-LocalGroupMember`, and only added the Users membership when it created the account. Now a SID string, on every run, tolerating MemberExists. Fakes now type `-Member` and return a real `SecurityIdentifier`; the old script fails 4 tests, the fix passes; new test for an account left by a failed run; full suite; validator. Not re-run on mini | 246 tests OK (1 skipped); validator PASS |
| 2026-12-11 | Windows 11 build 26200 (build PC, unelevated, PowerShell 5.1) | 1Password session line: mini's `--apply` over SSH reported "sign-in did not return a session"; a token-masked capture on mini showed op 2.43's same-line help comment. Parser fixed, session-line test extended with that exact line; full suite; validator. Not re-run on mini | 245 tests OK (1 skipped); validator PASS |
| 2026-12-11 | Windows 11 build 26200 (build PC, unelevated, PowerShell 5.1) | `terminal-tab-identity` directories: matching (case, nesting, whole names, title override, invalid colors), precedence, the prompt hook sending only changes, `ssh` from a directory returning to it; full suite; validator. Not run in a real Windows Terminal tab | 245 tests OK (1 skipped); validator PASS |
| 2026-12-11 | Windows 11 build 26200 (Ethan-Desktop, unelevated, PowerShell 5.1) | New `desktop` test profile (the two tab-identity snippets). Dry run planned 2 nodes; the first `-Apply` failed with "The security identifier is not allowed to be the owner of this object": Administrators owned `profile.ps1`, and `profile-snippets` copied the whole descriptor, owner included, to the replacement. It now copies only the access list. New consumer test (profile owned by Administrators) fails on the old script and passes now; second `-Apply` converged, and the existing dot-source line was kept. Both applies ran from the Claude desktop app, which is packaged: its writes under `%LOCALAPPDATA%` went to the app's private copy, so a real Windows Terminal tab found the profile hook but no loader, and nothing loaded. Run `-Apply` from your own terminal, not from a packaged app. Full suite: the two WireGuard enrollment tests fail with and without this change and are not explained yet | desktop: 2 CONVERGED; 249 tests, 2 failures (WireGuard, not caused by this change), 1 skipped; validator PASS |
| 2026-12-11 | Windows 11 build 26200 (build PC, unelevated, PowerShell 5.1) | `profile-snippets` fix after mini's apply failed with "The path is not of a legal form" over an existing profile: `File.Replace` got `''` as its backup path, and the loader file stayed open after its first line was read. New consumer test (existing profile, apply, re-apply, change of selection) fails on the old script and passes now; full suite; validator. Not re-run on mini | 238 tests OK (1 skipped); validator PASS |
| 2026-12-11 | Windows 11 build 26200 (build PC, unelevated, PowerShell 5.1) | `terminal-tab-identity`: both snippets through the parser, `Get-TabIdentity` rules, the `ssh` wrapper with a fake `ssh.exe` and logged title/color calls; full suite; validator. Not run in a real Windows Terminal tab, not applied anywhere | 237 tests OK (1 skipped); validator PASS |
| 2026-12-10 | Windows 11 build 26200 (build PC, unelevated, PowerShell 5.1) | `wsl`: the real consumer and elevated step with a fake Windows state; app-to-configuration dependencies; full suite; validator; read-only `winvm` audit of this PC from a trial bundle. WSL was not installed anywhere | 214 tests OK (1 skipped); validator PASS; this PC: CONVERGED (WSL 2.7.3.0) |
| 2026-12-10 | Windows 11 build 26200 (build PC, unelevated, PowerShell 5.1) | `strip-onedrive`: the real consumer and elevated step against a fake registry and uninstaller; full suite; validator; `verify` against this PC (read-only). OneDrive was not uninstalled anywhere | 204 tests OK (1 skipped); validator PASS; this PC: MISSING (installed for all users) |
| 2026-12-10 | Windows 11 build 26200 (build PC, unelevated, PowerShell 5.1) | Full suite: plan, providers, adapter, delivery, and the real consumers with fakes in temporary folders; every Windows script through the PowerShell parser; validator (builds a plan for every profile) | 197 tests OK (1 skipped); validator PASS |
| 2026-12-10 | same | Trial `winvm` bundle in a temporary folder: the entry script refused this PC because its name isn't `winvm`; the bundled runner's `--audit --non-interactive`, started directly, read every node without changing anything | 12 CONVERGED, 4 MISSING, 6 BLOCKED, 1 MANUAL, exit 4: expected, this PC isn't managed |
| — | Windows VM | **Not yet run:** any `-Apply`, elevated step or SCP delivery | — |

## Managed command PATH and scripts

`path-item` appends to user `HKCU\Environment\Path` without elevation, preserving
order and `%VAR%` references as `REG_EXPAND_SZ`. Comparison ignores case/trailing
backslashes and expands variables; apply broadcasts `WM_SETTINGCHANGE`.
It neither creates directories nor removes deselected entries. Package probes
refresh process PATH from the registry.

`bin-script` installs under `%LOCALAPPDATA%\MachineConfigs\Scripts\<command>`
and creates `%LOCALAPPDATA%\MachineConfigs\bin\<command>.cmd`. Runtime discovery
uses Python 3.9+: `py -3`, then `python3`, then `python`. Arguments/exit codes
pass through; files/shims use hash records and consented replacement.
No machine-wide PATH or Python package dependency.
See [design, manual setup and test record](unison.md).

## Full VM profile verification

On Windows 11 build 26300 with Python 3.12.6, catalog validation and all three
`test_migration_integration.py` tests passed. They checked that `winvm-full`
selects every Windows configuration, built its bundle with a test-owned
Unison source, and ran a JSON dry-run. No configuration was applied to the VM.
