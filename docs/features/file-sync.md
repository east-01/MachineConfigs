# File sync

Select the `unison` group for Unison and its wrapper. Those three features have definitions for Windows, macOS, and Linux.

| Configuration ID | Behavior and options |
|---|---|
| `package.unison` | Installs Unison via WinGet or Homebrew. On Linux, APT only checks for an existing install. No profile settings. |
| `unison.unattended` | Checks that the SSH hub accepts noninteractive login and has Unison 2.52.0 or newer. Profile option: `hub`, the SSH alias (default `golth`). On Windows and macOS, it includes `ssh.config`; Windows also loads the selected key through `ssh-agent` and trusts the host keys from 1Password (`ssh.known_hosts`). On Linux, set up the alias and agent yourself. |
| `unison.profiles` | Windows only. Copies your Unison profiles folder (on the build machine, the `documents` source root's `UnisonProfiles`, which is `Z:\Documents\UnisonProfiles`) into `%USERPROFILE%\.unison`. Copies you edited on the machine aren't replaced without your consent (with a backup first); Unison's own files in `.unison` are left alone. Not in the `unison` group: include it in the profile (`winvm` and `desktop` do). |
| `unison.settings` | Windows only. Installs an exported `%APPDATA%\unisonw\config.ini` as a managed file, and `-Export` saves it back. Profile option: `source_path` (this machine's file under `machine-secrets`). With no saved copy, the file on the machine is left alone. |
| `unison.reset-ready` | Windows only. Used by `-Audit` and `-Export`: fails while ledger records are spooled, warns when the last sync is older than `max_age_hours` (profile option, default 24) or can't be checked. `-Apply` ignores it. |
| `unison.wrapper` | Installs the `unisonw` Python command once the hub check passes, and includes the managed bin PATH. **Catalog:** the `external-file` source selects the script; [`distpy/source-roots.json`](../../distpy/source-roots.json) maps that source root on the build machine. |

Set up/authorize the SSH key and trusted host key, install Unison 2.52.0 or newer on both ends, and create your Unison `.prf` files (on Windows, `unison.profiles` installs them from the build machine). Windows key source and agent details are in the [SSH identity and agent spec](../specs/ssh-identity-agent.md). In the wrapper's `config.ini`, set the hub alias and the absolute POSIX path to its ledger on the hub. Use `%APPDATA%\unisonw\config.ini` on Windows or `~/.config/unisonw/config.ini` on macOS/Linux. Write `config.ini` by hand the first time; `unison.settings` restores an exported one on Windows. MachineConfigs doesn't configure the hub.

See the [Unison specification](../specs/unison.md) for build-host and hub requirements.
