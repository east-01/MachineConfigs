# OpenCode and AgentConfigs

**Normal use:** Keep `opencode.agentconfigs` in `configuration_includes`.
The `laptop` profile already selects it. Setup is complete after verification.
Skip the optional uninstall section unless you want to disable the integration.

The integration requires `package.opencode-cli` and
[`agents.configs`](external-files.md#agentconfigs) and respects the latter's
`destination` override. Neither `dev` nor `ai-assistants` enables it.
Excluding a prerequisite fails the build. On Linux/WSL supply the AgentConfigs
`runtime_source` for deployment. Run the client in the same OS as its server.

**Compatibility:** OpenCode CLI **v2.6.7**. Other versions report unsupported
until verified. Desktop has its own package and manual verification; a desktop
client using the same V2 server and home should see the same sources.

| Server platform | Default global config directory | Default local AgentConfigs |
|---|---|---|
| Windows | `%USERPROFILE%\.config\opencode` | `%USERPROFILE%\Documents\AgentConfigs` |
| macOS | `~/.config/opencode` | `~/Documents/AgentConfigs` |
| Linux / WSL | `~/.config/opencode` | `~/Documents/AgentConfigs` |

An absolute `XDG_CONFIG_HOME` selects `<XDG_CONFIG_HOME>/opencode` on all
three. MachineConfigs reads `opencode.json` and `opencode.jsonc` and changes
only marked entries in `opencode.jsonc`. With the defaults, the added values
are:

```json
{
  "instructions": ["~/Documents/AgentConfigs/AGENTS.md"],
  "skills": ["~/Documents/AgentConfigs/skills"]
}
```

The file includes JSONC ownership comments. Keep them attached to their
paths. Equivalent user entries are reused and remain yours. Existing global
and repository instructions still load. AgentConfigs maintains the content,
including the skill IDs; explicit skill sources can shadow matching IDs.

## Controlled laptop pilot

Use normal PowerShell on Ethan-Laptop, from the repository root. Check any
pending recovery first. Use a complete online build with the normal external
roots available. LOCAL retains the previous `~/mcfg` and installs the bundle
without running configuration. Use a fresh output directory to keep previous
builds. Protect the bundle like the other laptop distributions.

```powershell
opencode --version
extfd list --owner machineconfigs
$out = Join-Path "$PWD\dist" ("opencode-pilot-" + [guid]::NewGuid())
.\Build-Distribution.ps1 -Profile laptop -Version (Get-Content .\VERSION -Raw).Trim() -OutputRoot $out -Delivery local
$run = "$HOME\mcfg\configuremachine.ps1"
& $run -Profile laptop -Only opencode.agentconfigs -DryRun
& $run -Profile laptop -Only opencode.agentconfigs -Audit
```

**Stop for review.** The scoped plan also includes `path.machineconfigs-bin`,
`windows.clear-apps`, `extfd.command`, `agents.configs` and `package.opencode-cli`.
Check the active Documents path, source changes and any proposed OneDrive or
app removals. Proceed only with approval for all prerequisites. A missing
integration before first apply is expected. Resolve malformed files,
unsupported versions, unexpected relocation or other drift first.

```powershell
& $run -Profile laptop -Only opencode.agentconfigs -Apply -Full
& $run -Profile laptop -Only opencode.agentconfigs -Audit
extfd check machineconfigs.agentconfigs
opencode debug paths config
```

Require a clean audit. In a fresh project session check that `@repository-audit`
appears in the skill picker (or use a current upstream ID). Ask for just
the paths of the loaded instruction files; look for the external `AGENTS.md`
and the project file. Never paste config dumps, instruction text or credentials
into diagnostics. For repeatable client verification without a real provider,
see the [isolated discovery test](../specs/opencode-agentconfigs.md#verification).

## Updates and recovery

`extfd update machineconfigs.agentconfigs` refreshes the same local files.
Only deployment and refresh need the source. OpenCode watches config and
local instructions; use `/reload` to refresh skill discovery or start a fresh
session to clear old conversation context. No routine restart is needed.

If a source is missing, confirm the server user's config directory, check
`extfd list --owner machineconfigs`, both local paths and the audit. Check
skill IDs, `description`, permissions, `opencode/autoinvoke`, competing
skills and `OPENCODE_DISABLE_PROJECT_CONFIG`. Repair invalid JSONC, duplicate
keys or unsupported array shapes manually. For an edited marker, either
restore the original path with its marker, or remove just the marker to keep
the value as a user entry. Review remaining entries before retrying.

## Optional: uninstall the OpenCode integration

Use this only if you want OpenCode to stop using the AgentConfigs sources
added by MachineConfigs. **OpenCode and AgentConfigs stay installed.**
User-added sources and other settings remain intact.

In `configuration_includes`, **replace** `opencode.agentconfigs` with
`opencode.uninstall-agentconfigs`. Rebuild and deliver the bundle, then run:

```powershell
mcfg dry-run --only opencode.uninstall-agentconfigs
mcfg apply --only opencode.uninstall-agentconfigs --full
mcfg audit --only opencode.uninstall-agentconfigs
```

After verification, delete `opencode.uninstall-agentconfigs` from the profile.
Simply deselecting `opencode.agentconfigs` stops management and leaves existing
entries in place. To restore the integration, select `opencode.agentconfigs`
again and repeat the pilot.
