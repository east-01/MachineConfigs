# Configuration payloads and secret references

## Catalog organization

`catalog/configs/` contains YAML catalogs, each with a `configurations` mapping. Dotted IDs are globally unique and alphabetized within each file. Packages are `package.*` configurations, not a separate catalog. `catalog/groups/*.yaml` maps unique group names to explicit ID lists, which can mix kinds. Profiles select `configuration_groups`, individual `configuration_includes`, and optional `configuration_excludes`; exclusions win. See [Package-kind migration](package-kind-migration.md).

Repo payload files live under `config/` and are not applied merely because they exist. The builder copies only selected file sources and emits the profile-resolved JSON plan for the shared runner. macOS and Windows support their profiles' selected kinds and package installation. Linux supports Bash snippets/loaders, PATH items, script commands, Unison readiness, Homebrew formulae and read-only APT probes.

## Example configuration entry

```yaml
configurations:
  powershell.base64-tools:
    windows:
      source: {type: repo-file, path: windows/powershell/profile/base64-tools.ps1}
      kind: powershell-profile-snippet
      order: 50
      requires: [shell.powershell-loader]
```

Each snippet is its own node and installs/verifies only its managed file. Separate catalog configurations `shell.powershell-loader`, `shell.bash-loader` and `shell.zsh-loader` generate the loader and register the startup hook in the PowerShell all-hosts profile, `.bashrc`/`.bash_profile` or `.zshrc`. Every snippet explicitly requires its loader. The builder derives members from selected snippets, ordered by `order`, then ID; the loader can be selected alone to write an empty valid loader. There are no aggregate snippet nodes or member aliases.

`bash.example` and `zsh.example` are intentionally harmless examples: each defines a namespaced greeting function but emits no output and performs no action when the profile loads. Mack selects both examples. To deselect every snippet while emptying its loader, keep the loader selected. Previously installed snippet files are not deleted.

Each handler preserves existing profile content and loads only selected snippets. Verification checks files and registration without executing snippets. Hash records distinguish unedited outdated copies (backed up and updated on apply) from local edits (DRIFT; apply may offer consented replacement). Modified startup-hook blocks are never replaced. See [Managed-file updates](managed-file-updates.md).

## 1Password-backed configuration

Configuration `kind` selects an end-to-end consumer, dispatched by the validated target OS. Each OS block uses one `requires: [id, …]` list. Unknown/excluded prerequisites and cycles fail the build. Entries reading a `onepassword-*` source explicitly require `onepassword.session`, which requires `package.onepassword-cli`, which requires `package.onepassword`; the validator enforces the source-to-session edge. Only nodes directly requiring the session receive its run-scoped token, never kinds or transitive dependents merely by association. Only `repo-file` and `external-file` source mappings copy payloads; `onepassword-*` mappings are references. String/unknown sources are errors. `ssh-authorized-keys` installs public authorized keys, not known-host fingerprints; `ssh-config` installs a selected platform-specific alias fragment.

Mack explicitly selects `ssh.authorized_keys`, referencing
`MachineConfigs/ssh_authorized_keys/content`. Create that vault item before
apply. The consumer preserves existing authorized keys and sets mode 0600.
`smb.storage` targets `\\10.13.0.12\storage` (golth; operator decision 2026-12-16, it was talos before) and references
`MachineConfigs/smb_storage` fields `username` and `password`.
On macOS its requirements include `package.wireguard-tools`, the CLI tunnel
and live path readiness, not the excluded GUI `package.wireguard`.
Tunnel enrollment reads the server public key, generates a local private
key, displays only the client public key and asks for the assigned address.
Endpoint settings come from the effective catalog/profile definition;
activation needs confirmation and per-operation sudo.
Before SMB secret reads, readiness checks handshake freshness, the route
through the tunnel and TCP 445. macOS uses login Keychain and a user
LaunchAgent; Windows uses Credential Manager and a drive mapping.
See [WireGuard](wireguard-endpoint-switching.md) and
[Windows SMB](windows-target.md#smb-share). Linux SMB remains unsupported.

These naming conventions do not imply the vault or items already exist. Consumers use the `op` CLI and authenticated 1Password integration, fail clearly when unavailable, and never fall back to embedded credentials. USB installation installs and verifies only the bundle; packages join the same configuration graph when applied, with no special 1Password bootstrap. Attachment/field bytes go only to protected temporary files and are cleaned up. The authorized-keys consumer rejects known-hosts input and symlink destinations.

For other consumers, a source can use `type: onepassword-attachment` with `vault`, `item`, and `attachment` instead of `type: onepassword-field` with `vault`, `item`, and `field`. Both source forms may include an optional `section` when the field or attachment is inside a 1Password section. The consumer handles either source kind itself; source values are references only and are never serialized as retrieved content.

The `ssh.config` example is sourced from the explicitly selected `config/ssh/extended.conf` payload. The macOS consumer installs it as a managed fragment and prepends a managed `Include` block (so alias-specific settings are considered before later defaults) while preserving existing user SSH configuration. It refuses symlink destinations and unmanaged fragment collisions. The source is user-specific configuration and should be reviewed before distribution.

Dispatch uses validated `(OS, kind)` pairs, never fallback implementations.
Native entrypoints validate OS, architecture and machine identity before
mutation; Mack also checks model family. Dry-run neither probes nor
retrieves data, audit is read-only, and apply is the explicit mutating path.
`power.always-on` manages OS power settings. `ssh.remote-login` enables
Remote Login/OpenSSH Server without a blocking 1Password dependency;
its macOS FileVault prerequisite is advisory. It never changes the firewall.
See [Execution pool](execution-pool-and-audit.md). Linux SMB and APT
installation remain unsupported.

`windows.disable-settings-sync` (kind `disable-settings-sync`), and `windows.powershell-execution-policy` (kind `set-execution-policy`) have no payload file or settings. See [Windows target](windows-target.md): its settings synchronization and execution policy sections. `desktop.explorer-pins` (kind `explorer-pins`) has no payload file; its ordered `folders` come from the profile (see [Windows target](windows-target.md), "File Explorer pins"). `desktop.wallpaper` (kind `desktop-wallpaper`) bundles the one image the profile names from the `wallpapers` source root (see [Windows target](windows-target.md), "Desktop wallpaper"). `desktop.setup-launcher` (kind `setup-launcher`) has no payload file or settings; the consumer generates the launcher from the profile ID. `windows.clear-apps` (kind `clear-apps`) has no payload file; its settings are in [Clearing apps](clear-apps.md). `windows.wsl` (kind `wsl`) has none either, and joins the selection through the applications that need it.

`desktop.pinned-apps` (kind `pinned-apps`) has no payload file. Its order comes from the profile and IDs resolve through package/`os-app` catalog blocks' `launch:` fields. See [Pinned apps](pinned-apps.md).

## Example groups

- `windows-powershell-workstation` selects the Base64 encode/decode helpers and kubectl helpers.
- `windows-powershell-full-profile` selects all currently cataloged snippets from the existing PowerShell profile.

The full group is explicit: newly added snippets are not automatically enabled until intentionally added to the group. Base64 is encoding, not encryption. The `bpexec` snippet retains the source profile's per-process `ExecutionPolicy Bypass` behavior and requires administrator review before selection.

## Source migration notes

Explicit file sources stay relative to `config/` (`repo-file`) or a named
build-host root (`external-file`). Files/directories are supported, links and
traversal refused, caches skipped. External roots come only from committed
`distpy/source-roots.json`. `path-item` generates managed Unix snippets;
`bin-script` installs a managed script and command shim. See
[source/root design and test record](unison.md).

The snippets were split from the read-only source `Z:\Prog\Scripts\Profiles\powershell_profile.ps1`. The source was not modified. Functionality was separated into kubectl, history, child-process execution, watch, Base64, file editing, and Windows PATH/symlink helpers. These snippets define functions/aliases when loaded; they do not run the functions' actions during profile loading.

## Shared settings and profile overrides

A configuration entry may carry a `common:` block of OS-independent settings, shallowly merged under each existing OS spec (OS values win). An OS `verify:` replaces common verification entirely, not field-by-field. A profile may override selected settings with `configuration_settings: {<config id>: {<key>: <value>}}`, which wins over both. Only keys in `OVERRIDABLE_SETTINGS` are accepted; `kind`, `requires` and `source` stay catalog-owned and may not be set by `common`. Effective values are validated by the argument builders. Example (Mack):

```json
"configuration_settings": {
  "wireguard.talos-tunnel": {"allowed_ips": ["10.8.0.0/24", "10.13.0.0/24"]}
}
```

See [WireGuard tunnel and endpoint switching](wireguard-endpoint-switching.md).

## Migration test record

2026-12-13: builder/runner and real Windows consumer tests ran on Windows 11
build 26200 (Python 3.13, PowerShell 5.1), with isolated homes/profiles.
Shared Unix snippet and SSH fragment tests ran under WSL/Linux, including
fake macOS dispatch where needed; these are not native macOS validation.
See the [integration record](package-kind-migration.md#test-record) and
[managed-file update contract](managed-file-updates.md).
