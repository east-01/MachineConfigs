# Configuration payloads and secret references

## Catalog organization

`catalog/configs/` contains one or more YAML catalogs. Each `*.yaml` file has a `configurations` mapping; IDs are globally unique across files. `catalog/configuration-groups.yaml` stays a single file and groups those IDs. Machine profiles select `configuration_groups`, individual `configuration_includes`, and optional `configuration_excludes`; exclusions win.

Payload files live under `config/` and are not applied just because they are in the repository. The distribution builder resolves profile selections and packages only selected payloads. macOS, Windows, and Linux bundles carry a profile-resolved `execution-plan.json` consumed by the shared runner. macOS and Windows support every configuration their profiles select, plus package installation. Linux supports Bash profile snippets only.

## Example configuration entry

```yaml
configurations:
  powershell.base64-tools:
    windows:
      source: windows/powershell/profile/base64-tools.ps1
      kind: powershell-profile-snippet
      order: 50
```

The PowerShell consumer places snippets in a MachineConfigs-managed directory, generates a selected-snippet loader, registers it in the current user's all-hosts profile, and verifies the wiring. Bash and Zsh consumers use the same selection/order model, with per-shell managed snippet directories and startup hooks (`.bashrc`/`.bash_profile` and `.zshrc`). `order` determines load order. Per-snippet entries do not duplicate loader paths or generic verification/conflict behavior.

`bash.example` and `zsh.example` are intentionally harmless examples: each defines a namespaced greeting function but emits no output and performs no action when the profile loads. Mack selects both examples. Shell hooks are added only for shells with selected or previously managed snippets, and deselection empties the generated loader without deleting installed snippet files.

Each handler preserves existing profile content, loads only the selected snippets, and reports collisions instead of silently overwriting user files. Deselecting a snippet removes it from the generated loader but does not silently delete its previously installed snippet file. Verification checks files and loader registration without executing snippets.

## 1Password-backed configuration

Configuration `kind` selects an end-to-end consumer, dispatched by the validated target OS. Configurations may declare `requires.applications`, `requires.configurations`, and `requires.readiness_checks`; the builder currently resolves declared application/configuration dependencies, rejects unknown/excluded dependencies and cycles, and orders prerequisite configurations before dependents. This is dependency resolution, not yet the complete generic app install/verify stage; see [Application dependencies and verification gates](application-dependencies-and-verification.md) for the target contract and remaining gaps. `ssh-authorized-keys` retrieves authorized public keys and installs them in the user's `~/.ssh/authorized_keys`; it does not populate `known_hosts`, which is for server host fingerprints. `ssh-config` installs the selected SSH alias configuration using that platform's SSH conventions. `powershell-profile-snippet`, `bash-profile-snippet`, and `zsh-profile-snippet` assemble selected snippets into the corresponding managed shell profile.

Mack selects `ssh.authorized_keys` explicitly. Its current reference is vault `MachineConfigs`, item `ssh_authorized_keys`, field `content`; create that item and put the public keys allowed to log into Mack in that field. The consumer merges valid authorized-key lines into `~/.ssh/authorized_keys`, preserving existing entries and setting mode `0600`. The SMB `smb.storage` entry targets `\\10.13.0.10\storage` and refers to vault `MachineConfigs`, item `smb_storage`, fields `username` and `password`; create the item and fields before applying it. On macOS it depends on the WireGuard CLI tools, the CLI tunnel setup, and a live readiness check; the GUI app is optional and not part of this dependency chain. The targeted installer installs/verifies only `wireguard-tools`. The tunnel walkthrough retrieves the server public key from `MachineConfigs/wireguard_server/public_key`, generates a client key, displays only the client public key, immediately prompts for the client CIDR address, then prompts for the endpoint host. The private key is stored only in a mode-0600 local config. Activation requires explicit confirmation and `sudo`; SMB credentials are not read unless the active CLI-managed tunnel has a handshake no older than 180 seconds, its route to `10.13.0.10` uses a `utun` interface, and TCP 445 is reachable. The macOS SMB consumer stores the retrieved password in the login Keychain, installs a user LaunchAgent to reconnect through Finder at login, and attempts the connection immediately. Dry-run does not probe or retrieve credentials. On Windows the same item is stored in Credential Manager and the share is mapped to a drive letter; see [Windows target](windows-target.md#smb-share). Linux SMB mounting is not implemented yet.

These naming conventions do not imply the vault or items already exist. Consumers use the `op` CLI and the user's authenticated 1Password integration, fail clearly if CLI/sign-in/item/field access is unavailable, and never fall back to embedded credentials. USB installation only installs and verifies the bundle; applications remain a separate selected dependency/install concern and the bundle installer does not install 1Password specially. For document and file attachments, 1Password CLI secret references support attachment names as well as fields; consumers write retrieved bytes only to protected temporary files and clean them up. The authorized-keys consumer rejects known-hosts-formatted input and refuses symlink destinations.

For other consumers, a source can use `type: onepassword-attachment` with `vault`, `item`, and `attachment` instead of `type: onepassword-field` with `vault`, `item`, and `field`. Both source forms may include an optional `section` when the field or attachment is inside a 1Password section. The consumer handles either source kind itself; source values are references only and are never serialized as retrieved content.

The `ssh.config` example is sourced from the explicitly selected `config/ssh/extended.conf` payload. The macOS consumer installs it as a managed fragment and prepends a managed `Include` block (so alias-specific settings are considered before later defaults) while preserving existing user SSH configuration. It refuses symlink destinations and unmanaged fragment collisions. The source is user-specific configuration and should be reviewed before distribution.

The dispatcher selects handlers only from `(validated OS, kind)` pairs. Missing handlers are unresolved/unsupported; there is no fallback to another OS implementation. Each runner validates its target OS and architecture; Mack also validates its model. `--dry-run` reports the ordered pool without installing, probing, or retrieving data; `--audit` checks every node read-only without retrieving secrets; `--apply` is the single explicit mutating path for apps and configurations (see [Execution pool, audit and apply](execution-pool-and-audit.md)). `power.always-on` (kind `power-settings`) keeps the machine awake, wakes it for network access and restarts it after a power failure. `ssh.remote-login` (kind `remote-login`) turns on the OS's SSH server (macOS Remote Login, Windows OpenSSH Server). It has no prerequisites, so SSH stays reachable even when 1Password-backed items are blocked. It never changes the firewall (see [Execution pool, audit and apply](execution-pool-and-audit.md#remote-login-sshremote-login)). Mack selects Bash/Zsh examples, SSH consumers, Remote Login, always-on power settings, and the SMB storage share. Linux SMB and application installation remain unsupported.

`windows.strip-onedrive` (kind `strip-onedrive`, Windows only) has no payload file or settings. See [Windows target](windows-target.md#onedrive-removal). `windows.wsl` (kind `wsl`) has none either, and joins the selection through the applications that need it.

`desktop.pinned-apps` (kind `pinned-apps`) has no payload file. Its app order comes from the profile, and the IDs resolve through `catalog/launch-targets.yaml`. See [Pinned apps](pinned-apps.md).

## Example groups

- `windows-powershell-workstation` selects the Base64 encode/decode helpers and kubectl helpers.
- `windows-powershell-full-profile` selects all currently cataloged snippets from the existing PowerShell profile.

The full group is explicit: newly added snippets are not automatically enabled until intentionally added to the group. Base64 is encoding, not encryption. The `bpexec` snippet retains the source profile's per-process `ExecutionPolicy Bypass` behavior and requires administrator review before selection.

## Source migration notes

The snippets were split from the read-only source `Z:\Prog\Scripts\Profiles\powershell_profile.ps1`. The source was not modified. Functionality was separated into kubectl, history, child-process execution, watch, Base64, file editing, and Windows PATH/symlink helpers. These snippets define functions/aliases when loaded; they do not run the functions' actions during profile loading.

## Shared settings and profile overrides

A configuration entry may carry a `common:` block of OS-independent settings, merged under each OS spec at build time (OS values win). A profile may override selected settings with `configuration_settings: {<config id>: {<key>: <value>}}`, which wins over both. Only keys in the builder's per-kind allowlist (`OVERRIDABLE_SETTINGS` in `distpy/build.py`) are accepted; `kind`, `requires` and 1Password `source` references stay catalog-owned, and `common` may not set them. Effective values are validated by the same argument builders as catalog values. Example (Mack):

```json
"configuration_settings": {
  "wireguard.talos-tunnel": {"allowed_ips": ["10.8.0.0/24", "10.13.0.0/24"]}
}
```

See [WireGuard tunnel and endpoint switching](wireguard-endpoint-switching.md).
