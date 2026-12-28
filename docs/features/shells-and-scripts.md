# Shells and scripts

Shell loaders preserve existing profiles and load selected snippets. These configurations have no profile overrides; select the group or individual IDs.

When managed snippets, scripts and shims match the selected source, apply
[updates the extfd baseline](../specs/managed-file-updates.md#matching-local-edits)
without rewriting or backing up their contents. User-edited startup hooks still require manual review.

## Shell groups

| Group | Platform | Contents |
|---|---|---|
| `bash-full-profile` | macOS, Linux | Bash loader and example snippet |
| `zsh-full-profile` | macOS | Zsh loader and example snippet |
| `windows-powershell-workstation` | Windows | PowerShell loader, Base64 and kubectl helpers, and terminal tab identity with its lookup table |
| `windows-powershell-full-profile` | Windows | PowerShell loader and all snippets below |

## Loaders and snippets

| Configuration ID | Platform | What it does |
|---|---|---|
| `shell.bash-loader` | macOS, Linux | Loads selected Bash snippets. |
| `bash.example` | macOS, Linux | Adds the example Bash snippet. |
| `shell.zsh-loader` | macOS | Loads selected Zsh snippets. |
| `zsh.example` | macOS | Adds the example Zsh snippet. |
| `shell.powershell-loader` | Windows | Loads selected PowerShell snippets. Requires `windows.powershell-execution-policy` and `windows.clear-apps` (OneDrive removal). |
| `windows.powershell-execution-policy` | Windows | Sets the current user's policy to `RemoteSigned` so the managed profile loads; selected by `windows-base` and required by the PowerShell loader and snippets. Group Policy may prevent this. |
| `powershell.base64-tools` | Windows | Encodes and decodes Base64. |
| `powershell.bpexec` | Windows | Runs a child PowerShell process with a per-process execution-policy bypass. |
| `powershell.file-editing` | Windows | Adds file-editing helpers. |
| `powershell.history-tools` | Windows | Adds command-history helpers. |
| `powershell.kubectl-tools` | Windows | Adds kubectl helpers; requires a working kubectl to use them. |
| `powershell.terminal-tab-identity` | Windows | Colors tabs by machine. Shows the local folder (`LAP · ~`, `LAP · docs`) or SSH target (`↗ TAL`), restoring the local tab on return. |
| `powershell.terminal-tab-identity-table` | Windows | Set `Machines` colors (e.g. laptop rose, Talos blue), `Aliases` for computer names and `Default.Color` for unknown hosts in `terminal-tab-identity.table.ps1`. |
| `powershell.watch` | Windows | Adds a helper to rerun a command periodically. |
| `powershell.windows-path-tools` | Windows | Adds PATH and symlink helpers. |

For new snippets, set the catalog's `source`, `order`, and loader prerequisite. See [configuration payloads](../specs/configuration-payloads.md) and [terminal tab identity](../specs/terminal-tab-identity.md).

## PATH and commands

- `path.machineconfigs-bin` appends the managed bin folder to the user PATH on Windows, macOS, and Linux. The `path-item` catalog setting is `directory`; Unix entries require the relevant shell loader.
- [`extfd.command`](external-files.md#updating-the-extfd-command) installs the standalone deployment command. Its runtime can update from a trusted publisher; the generated shim stays pinned. Shell snippets and Unix PATH snippets also use extfd; the loaders still own startup hooks.
- `bin-script` installs a Python payload and a command shim on all three OSes. Catalog options are `command`, `interpreter: python`, `source`, and `entry` for directory sources. It requires `path.machineconfigs-bin`. See [`unison.wrapper`](file-sync.md) and [`mcfg.command` and login recovery](mcfg.md).

See [script and PATH settings](../specs/unison.md#path-item).
