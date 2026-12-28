# OpenCode and the local AgentConfigs deployment

## Scope and dependency order

`opencode.agentconfigs` is an opt-in user configuration. `laptop` is the
pilot. The existing CLI package is independently verified; Desktop and
servers receive no new package selections. The builder emits both
`agents.configs` and `package.opencode-cli` as direct dependencies and
probe prerequisites. The consumer runs without elevation after both
converge, including Windows' existing local Documents checks. Dry-run
only describes the plan. The full selection and `--only` share these gates.

The builder passes the resolved AgentConfigs `destination` as the sole
argument. The consumer uses `agentconfigs.destination_parts`, checks the
active `machineconfigs.agentconfigs` registration, baseline and both local
paths and refuses interrupted or restored state. The old Local AppData,
Library/Caches and XDG cache destinations are migration history. The active
path now defaults to `~/Documents/AgentConfigs` on every target. See
[relocation](extfd.md#agentconfigs-relocation). No second client tree,
link, environment variable, scheduled sync or network lookup is needed
by OpenCode. Deployment and audit of the live prerequisite can require
the source.

`opencode.uninstall-agentconfigs` is an optional, standalone action. It
uninstalls only the integration and leaves OpenCode and AgentConfigs installed.
It has no prerequisites so it also works if the client or source is already
gone. The builder rejects selecting it alongside `opencode.agentconfigs`.
Omitting a configuration from a profile or partial bundle never authorizes
deleting settings.

## Client contract

Reviewed the official V2 [config](https://opencode.ai/docs/config),
[instructions](https://opencode.ai/docs/instructions) and
[skills](https://opencode.ai/docs/skills) guides. Gate writes for enablement
on the tested CLI version, `opencode v2.6.7`. Test additional releases with
the isolated client before extending the gate. There is no automatic
upgrade or downgrade. Verify the server version separately when using a
remote or independently updated service.

* The per-user global directory is `$XDG_CONFIG_HOME/opencode`, falling
  back to `~/.config/opencode`, including Windows. V2.6.7 read both
  `opencode.json` and `opencode.jsonc`, in that order. Both contributed
  instruction files and skills. In a disposable home `config.json` and
  `opencode.other.json` were ignored. The system-wide directory would
  affect other users and have higher precedence.
* Use the later JSONC document as a companion to JSON. A fresh `.json`
  would precede existing JSONC entries and cannot carry ownership comments
  in strict JSON. If `.jsonc` is occupied, edit only its two arrays. No
  changes to a user's global `AGENTS.md`, project files, `cli.json`, service
  settings, providers, plugins, permissions, authentication or MCP settings.
* `instructions` and `skills` are arrays of strings. Use `~/` and forward
  slashes derived from the deployment path. Absolute local paths also work.
  Relative instruction paths normally search from the workspace up to the
  project root. Relative skill directories start at the working directory.
  `{env:NAME}` is expanded inside config strings; an unset variable becomes
  empty. `{file:path}` substitutes contents relative to the config location
  and is unsuitable for passing an instruction filename.
* OpenCode combines ambient global and repository `AGENTS.md` files, then
  configured instructions. The model receives `Instructions from: <absolute
  path>` before each local document. Markdown `@...` and `{env:...}` stayed
  literal. **AgentConfigs contract:** identify the local root as the parent
  of the path on the external entry point's own source line. Resolve
  relevant sibling documents explicitly under that root, never relative
  to the project, and respect external-read prompts. No client bootstrap
  is necessary for this version. AgentConfigs owns this guidance. Markdown
  links alone do not trigger additional reads.
* Use unique `skills/<id>/SKILL.md` with a description. The path determines
  the ID. Skill references have their own skill directory as base. A later
  skill with the same ID wins. Permissions and policies can restrict loading.

## Merge, verification and recovery

Validation tokenizes UTF-8 JSONC, preserves offsets, and uses the standard
JSON decoder to reject malformed syntax, duplicate keys and unsupported
source shapes. There is no general OpenCode schema validator in the runner.
Only top-level source arrays are inspected for entries. Compare normalized
paths across both documents, expanding home and simple environment tokens
in memory, folding Windows case and separators and collapsing dot segments.
No user paths, URLs or `{file:...}` contents are opened for comparison.
Symlink aliases, globs, project-level sources, system policy and different
service environments cannot be deduplicated reliably here.

Append missing values with an adjacent JSONC marker containing a short
checksum of the key and literal path. This detects edits; it is not an
authentication mechanism. A `field` marker records an introduced key.
An equivalent unmarked entry satisfies the requirement and remains unowned.
The consumer can retarget a marked path after a verified relocation. A
missing entry reports `MISSING`; duplicate user matches or ambiguous
markers report `DRIFT` for manual review. Invalid input fails without
logging contents, diffs or parser diagnostics. Removing a marker transfers
the entry to the user. Uninstall drops only marked values, unchanged generated
fields and an untouched generated document. Reformatted fields may leave
empty arrays.

Reuse extfd's local filesystem checks and private atomic writer with
existing access controls, rechecking both inputs just before publication.
Reject links, foreign owners and Windows alternate streams. A post-write
probe verifies the result. Concurrent editors should be closed during
apply; rechecking is not a lock on other programs. No copy of a potentially
credential-bearing document is put in extfd, a backup, the plan or journal.
After an interruption, audit, repair any conflicts and repeat apply. See
[pilot and troubleshooting](../features/opencode.md).

## Verification

The opt-in test redirects home, XDG, temporary directories and extfd state,
uses synthetic files and runs `opencode run --standalone` against a loopback
OpenAI-compatible fixture. It checks the actual model request, including
the external path, ambient and project guidance, existing sources and
advertised skill. A scripted skill call must return its body on the next
request. No live credentials, hosted inference or shared service are needed.

```powershell
$env:MCFG_TEST_OPENCODE = '1'
.\distpy\.venv-build\Scripts\python.exe -B -m unittest discover -s distpy/tests -p test_opencode.py -v
Remove-Item Env:MCFG_TEST_OPENCODE
```

### 2026-12-27 · Windows 11 x64 build 26300

CPython 3.13.17, OpenCode CLI v2.6.7:

* `distpy/.venv-build/Scripts/python.exe -B distpy/tests/validate-data.py`:
  136 configurations passed.
* From `distpy/tests` with `MCFG_TEST_OPENCODE=1`, the build venv ran
  `python -B -m unittest test_opencode test_migration_integration test_build test_runner test_partial_build test_windows test_unattended.EngineTests test_unattended.StageTests test_serverbackups_integration test_extfd_integration`:
  294 passed, including real instruction discovery and skill invocation.
* A separately built disposable `laptop` bundle with synthetic external
  payloads passed `configuremachine.ps1 -Profile laptop -Only opencode.agentconfigs -DryRun -Json`
  under the Windows guard. All six steps were `PLANNED`, integration last.
* The active laptop registration and local paths passed read-only checks.
  No live OpenCode configuration, package installation, elevation or
  distribution delivery was exercised. Native macOS, Linux/WSL and desktop
  client behavior remain unverified.
* After renaming the optional integration uninstall action, catalog validation
  passed again on Windows. With `MCFG_TEST_OPENCODE=1`, `python -B -m unittest
  test_opencode test_migration_integration` passed all 17 tests, including
  the uninstall preview and isolated CLI discovery.
