# External deployment with extfd

Decision, 2026-12-27. MachineConfigs resolves intent, prerequisites, source
selection and application operations. extfd owns registration, comparison,
backups, metadata, deployment verification, interrupted operations and restore.
The protocol lives in `Z:\Prog\Scripts\extfd\docs\specs\deployment.md`.

## Release and bootstrap

`Z:\Prog\Scripts\extfd` is authoritative. Change and test it there. Never
patch `config/shared/extfd` locally. For a reviewed release:

1. Check upstream `VERSION`, CLI, API and schema compatibility. Run
   `python -B -m unittest discover -s tests` there. Review the allowlist in
   `distpy/vendor_extfd.py`, runtime checks in `runner/resources.py` and
   Linux's `approved.py` before changing their version requirements.
2. From the reviewed upstream directory, run `python -I -S -B publish_release.py --write`
   after the tests pass. Verify with `python -I -S -B publish_release.py`.
   This makes the release available to enrolled clients on their next update.
3. From MachineConfigs, run `python -B distpy/vendor_extfd.py Z:\Prog\Scripts\extfd`.
   Review **both** the verbatim runtime diff and `distpy/extfd.lock.json`.
   The lock detects changes; its trust comes from reviewing the release.
4. Validate catalogs, run distribution tests and inspect the archive and
   manifest. Version 0.3.0 supplies API 1 and reads earlier registrations.
   Versions before 0.2.0 cannot interpret source-less pins, file-only ACLs or exclusions.

The builder always stages the locked allowlist, even without external roots.
`configure.py` uses the existing isolated Python 3.9+ runtime. Before importing
extfd, it checks the plan and the complete runtime directory against the manifest.
Extra modules, caches, reparse points and incompatible versions stop the run.
Manifest checks detect damage; independently verifying the delivered archive
and reviewing the publisher remain necessary.
It never runs a PATH copy of extfd. `extfd.command` uses the ordinary
`bin-script` policy and managed PATH. The installed command has its own
modules, independent of the location or continued existence of `~/mcfg`.
Windows discovers Python in bootstrap order; Unix follows the existing shim
conventions. New distributions update the reviewed runtime independently.

## Standalone command updates

`extfd.command` always builds from the locked repository files. A separate
`release_source` declares the publisher for the standalone command. The
Windows and macOS catalog entries derive its path from the target scripts
root. Linux/WSL profiles may provide an explicit path. This setting is
restricted to the bundled extfd entry point. It has no build-time network
dependency. The shim remains a conventional snapshot.

An installer using extfd 0.3.0 or later can convert a source-less snapshot
to a published release in the same generation. A private authenticated pin
stores all eight runtime files and the `extfd-v1` release marker. The
registration records the publisher root. Installation and repair use the
newer of the reviewed bundle and an existing accepted release. Older 0.2.x
installers reject a source change (`use --refresh-snapshot`); use a current
bundle instead of overriding it.

Standalone `update`, `check` and `diff` resolve only the allowlisted files
and `extfd-release.json`. They reject mismatched hashes, incompatible API,
changed files under the same version and older versions. A missing or
inconsistent publisher leaves the existing command intact. A retirement
that requires checking retained mappings also stops if a release is
unreachable or pending. The canonical manifest verifies consistency;
storage access and integrity of the share are the publisher trust boundary.
The local pin authenticates accepted bytes independently of the publisher.

The command writes its recovery pin after conflict approval and before
changing runtime files. An interruption can leave a mixed installation.
Repair the complete pin with `extfd apply machineconfigs.scripts.extfd`
or the independent `mcfg apply --only extfd.command --full`. Keep deployment
records, backups and old pins. Updates take effect on the next invocation.

## Mapping and ownership

IDs are `machineconfigs.<catalog ID>` with the following specializations.
The scope, logical ID and destination determine continuity across releases.

| Consumer | extfd responsibility | Retained MachineConfigs behavior |
|---|---|---|
| `bin-script` including `mcfg`, `extfd`, `unisonw` | `machineconfigs.scripts.<command>` and `.shim`, preflight together; live unisonw, optional release updates for extfd, otherwise pinned | entry validation, publisher selection, platform shim generation and PATH |
| PowerShell, Bash and Zsh snippets; Unix PATH items | snapshot per snippet or `machineconfigs.path.machineconfigs-bin.<shell>` | generated loader, order, startup hooks, Windows registry PATH |
| SSH config | reviewed, header-prefixed `machineconfigs.ssh.config` snapshot | validate existing Include block before writing; install/verify hook separately |
| Unison profiles and Windows settings | live overlay and live file respectively | profile-specific export, readiness and authentication |
| `agents.configs` | live `machineconfigs.agentconfigs`, managed pruning | resolve cache, source and exclusions; no client configuration |
| ServerBackups scripts, importer, policy | system snapshots; policy ID `machineconfigs.serverbackups.policy` on either server | content review, importer validation and lifecycle |
| Linux directories | metadata only; preserve existing trusted metadata when requested | owner/mode policy and prerequisites |
| systemd units and metrics drop-ins | one system snapshot per declared file; append hex-encoded UTF-8 unit name | preflight the set, reload after verified apply, separate enable/start nodes |
| Router private key and known_hosts | confidential supplied file per field, `<configuration ID>.<field>` under the owner namespace | operator session, item validation, equivalent wrapping, refuse changed credentials |
| Shared authorized_keys/known_hosts, SSH identities, WireGuard, SMB/native credentials, repository credentials | no generic resource | specialized merges, trust checks, enrollment, protected transport or repository importer |

Live mappings use the reviewed bundle for the first deployment and the
authoritative source thereafter. Build-host roots never determine the target
mount. Catalog `delivery: live` selects that policy; `runtime_source` overrides
the default Windows drive or macOS mount. Linux/WSL needs an absolute path.
Snapshots contain durable verified bytes including generated content; they
never refer to transient extraction paths. Supplied input is in memory only.
1Password remains in the operator process. Secret retrieval failure, missing
fields or a differing existing key stop deployment. Verification of restricted
credentials without the vault is limited to presence, access and metadata.
Secret fingerprints use extfd's keyed digest; no persisted secret payload,
content diff or backup. Keep Windows export bundles containing existing SSH
or WireGuard keys private under the existing [export policy](export.md).

Each prepared group is inspected under a scope lock. Conflicts stop the
whole group before deployment. Commits are atomic per file; there is no
multi-file rollback guarantee. For Windows trees, the `file_acl` policy
protects managed files without propagating ACL changes into existing
directories or unrelated children. A review token binds current observations,
desired content, state and policy. A changed inspection invalidates consent,
including between attended and unattended stages. Tokens are transient.
Check `extfd status`, `extfd history ID` and `extfd check ID` after a failure.
Inspect interrupted operations and backups before retrying. New consent
is required for any remaining conflict. Retain previous distributions for
rollback; privileged changes need a separately approved matching release.

Dry-run does no probing. Audit only compares. The runner reports pending
work as `MISSING`, conflicts/modified prune candidates as `DRIFT`, and
unavailable sources, unsafe objects or invalid state as `FAILED`. First
deployment verifies initial bytes locally; it does not certify connectivity.
Unavailable live sources never trigger fallback or prune. A missing exported
settings copy is reported and the installed file survives. A never-exported
optional file with no deployment evidence produces `WARNING`. This permits
unrelated work and prevents retirement. Local evidence without the saved
copy is `MISSING`. A damaged or inconsistent bundle is `FAILED`.

Live directory reads have a 180-second deadline for both observations
combined. File reads retain the 30-second deadline. A verified current
probe satisfies refresh-on-apply directly. Changes and replacements still
require a fresh locked preflight. The early consent inspection and later
execution inspection are separate. The console reports permissions and
destination names, summarizing groups of routine operations. JSON nodes
include `extfd` records with IDs, member actions and backup versions. Review
tokens, file contents and diffs are excluded.

Only full, supported, completely verified selections may retire obsolete
registrations. `--only`, offline, partial/test profiles, missing payloads,
before-export bundles and failed or incomplete runs retain them. Audit can
list obsolete entries. Before removal extfd rechecks retained mappings under
lock. Retirement archives the generation with history and leaves deployed
files alone. Other owners are untouched. Linux checks the user registry before
protected reconciliation and then commits user retirements. The two scopes
are independently locked; re-audit both after interruption. Overlap, relocation,
changing kind or changing confidentiality requires explicit manual investigation.

## Linux approval

Windows extfd runs unelevated. Existing Windows privileged application actions
remain inside the plan-checked helper. macOS uses user mappings only. Linux
system operations require a separately provisioned, reviewed copy at
`/opt/machineconfigs/approved` on a trusted local filesystem. An administrator
must verify the archive hash against the reviewed artifact, inspect the
manifest, plan, code and privileged payloads, and install into a fresh,
root-owned private directory (0700) with root-owned, non-group/other-writable
files and ancestors. No links, extra executables or bytecode caches. Retain
the previous release outside that tree. Never grant wildcard sudo rights to
an interpreter. The operator's `~/mcfg` must carry the identical manifest.
No automatic privileged bootstrap is attempted.

Only a fixed isolated `/usr/bin/python3 -I -S -B` entry point receives the
manifest digest, mode, node ID and optional approval. It checks machine
identity, architecture, plan membership and release files. Privileged paths
and payloads come from that protected plan. Verification uses `sudo -n`.
For secrets, sudo authorization precedes retrieval; the noninteractive child
reads JSON on stdin and both output streams are suppressed. The importer
must match the approved snapshot. No mutable privileged live mapping is
accepted. Writable ancestors (potentially `/run/lock`), foreign-owned
collector directories and unrecognized mounts can block extfd. Investigate
and review a safe target policy; do not weaken permissions to pass the check.
Partial server profiles deliberately never retire either scope.

## Laptop pilot

1. Build a complete reviewed `laptop` distribution with
   `.\Build-Distribution.ps1 -Profile laptop -Version (Get-Content .\VERSION) -Delivery finish`.
   Check its SHA-256, external review, profile and runtime version, then use
   the existing authorized delivery process. Keep a protected backup of
   the old installation, state and destination files. No simultaneous
   MachineConfigs, extfd, Unison or manual editing during migration.
2. On the matching laptop, from a normal PowerShell session after delivery,
   inspect `~/mcfg` and run:

   ```powershell
   py -3 -I -S -B "$HOME\mcfg\platforms\windows\migrate_extfd.py" --dry-run
   ```

   The separate tool uses the installed manifest and laptop plan, excludes
   new AgentConfigs/extfd mappings and reads only expected sidecar names.
   It accepts a 64-digit hex hash with optional newline. Missing, malformed,
   linked or incompatible evidence is never used to establish ownership.
   No recursive scan of Unison or old backups is performed.

   For a read-only preview with corrected tooling before redelivery, run
   from the matching MachineConfigs checkout:

   ```powershell
   py -3 -I -S -B .\platforms\windows\migrate_extfd.py --installed --dry-run --traceback
   ```

   `--installed` reads the laptop's `~/mcfg` bundle and requires the checkout's
   mapping modules and extfd runtime to match its manifest. It cannot apply.
   The optional `--traceback` flag prints code locations to stderr without
   source lines, locals, or raw exception messages. JSON reports stay on stdout.

   The builder permits a complete bundle before the first optional
   `unison.settings` export. Migration checks the export mapping, manifest
   and bundle contents independently of deployment. When the saved copy is
   absent from both the manifest and disk, the tool reports `not deployed`
   only if the destination, sidecar and active registration are all absent.
   Otherwise it reports `unresolved; retained` and leaves the evidence alone.
   A listed but missing file or an unlisted file on disk stops discovery.
   Normal deployment still requires reviewed bytes for any write.
3. After reviewing the report and authorizing migration, repeat with
   `--apply`. Valid historical hashes become the signed baseline, even for
   locally edited files. The tool verifies registry, baseline and any pin,
   verifies a private signed archive of the sidecar and rechecks the original
   before removing it. It never writes the destination. Existing differing
   baselines are left alone. Rerun dry-run after interruption. Exit 1 means
   review drift or unresolved evidence; exit 2 means the tool stopped.
4. Review `& "$HOME\mcfg\configuremachine.ps1" -Profile laptop -DryRun`,
   then repeat with `-Audit`. Once approved, use `-Apply -Only extfd.command`
   and `-Apply -Only agents.configs` with the same script and profile
   to pilot the command and cache. Open a new terminal and check `extfd --version`, `extfd list
   --owner machineconfigs` and `extfd check machineconfigs.agentconfigs`.
   Inspect remaining drift before any full apply. A limited run never retires
    mappings. See [standalone usage](../features/external-files.md).

### Legacy Windows SSH owner

On some migrated laptops, the Administrators group owns the SSH fragment
while only the current account has full control. extfd refuses writes to
foreign-owned objects. `runner/ssh_owner.py` offers a separate, default-no
ownership repair for `ssh.config` during interactive apply. The fixed
`~/.ssh/config.d/machineconfigs-extended.conf` must be a local, single-link
regular file, with no alternate streams, a protected current-user-only
full-control ACL, and an intact signed migration archive. The registration
must match, have revision one and have no pending transaction. The current
bytes must match the archived hash, baseline, pin and reviewed bundle.

Consent binds the file identity, metadata, registration and baseline.
Under the registry writer lock the runner opens the existing file with
`WRITE_OWNER` and read access, denying concurrent writes and deletion,
then rechecks the evidence and sets just the owner on that handle. It uses
the operator's existing rights and never starts UAC. extfd enforces the
private ACL and verifies the result. No content replacement or history
rewrite is authorized. If interrupted after the transfer, rerun audit;
normal metadata enforcement can finish on a user-owned file. Any other
foreign owner, extra permissions or differing contents require manual review.

## AgentConfigs relocation

The local reference path is `~/Documents/AgentConfigs`. Profiles can insert
portable folder names below `Documents` via `destination`. The builder and
runner validate the same syntax. The live source, exclusions, managed pruning
and `machineconfigs.agentconfigs` ID stay unchanged.

Windows requires `extfd.command` and `windows.clear-apps`. The latter is
also a [probe prerequisite](execution-pool-and-audit.md): audit, advance
consent and apply all wait for successful cleanup. The runner checks the
OneDrive sync policy, effective shell paths, Documents registry values and
OneDrive environment roots. It uses the literal local profile path and
refuses redirection, remote drives and reparse points. On macOS, an iCloud
Documents directory, cloud provider attributes or a device change under
home stops deployment. Inaccessible locations need manual review. Check
custom sync roots separately. Standalone updates use the stored absolute
path and extfd's filesystem checks; they do not run MachineConfigs policy
checks or follow shell folder settings.

Interactive apply offers a default-no relocation from the old Windows
Local AppData, macOS Library/Caches or Linux XDG cache path, or another
approved Documents path. The bundle must have a complete supported
selection, with no omissions, offline or pre-export flags. A partial
profile such as Golth can seed a new deployment but cannot switch an
existing registration. Resolve any pending operations or local changes
first. Changing source or policy at the same time requires separate review.

The old generation stays active while extfd stages a nonempty live source.
Consent binds the registration, baseline, destination observations and
source manifest. The writer repeats preflight under the registry lock.
Only new files, directories and matching members can be deployed. After
extfd verifies the copy, the runner checks the complete tree, old managed
files and destination again. A single registry commit publishes the new
generation and archives the old entry. The previous files and generation
history remain intact. No cleanup of old files is automatic.

After an interruption, inspect `extfd status --owner machineconfigs` and
run `mcfg audit --only agents.configs`. If the old path is active, a matching
partial copy can be adopted with fresh consent. Unrelated files or different
bytes at the new location require manual review. An interrupted attempt can
leave unreferenced generation data; never delete registry files to retry.

## AgentConfigs and OpenCode

Verify custom Unison roots before enabling the local deployment. Build and
runtime use case-insensitive basename filters at all depths; unrelated or
excluded files are preserved. The separately selectable [OpenCode consumer](opencode-agentconfigs.md)
checks the active registration and points directly at this same destination.
User-owned OpenCode settings stay outside the extfd registry.

## Verification record

2026-12-27, Windows 11 x64 build 26300, CPython 3.13.17. All target files,
registries and credential examples in the deployment tests were disposable.

- `distpy\.venv-build\Scripts\python.exe -B distpy/tests/validate-data.py`:
  134 configurations passed. The eight pinned runtime files matched the
  authoritative source and lock byte for byte.
- `distpy\.venv-build\Scripts\python.exe -B -m unittest discover -s distpy/tests`:
  584 discovered, 568 passed, 16 skipped. This run preceded the last
  release, activation receipt and ACL refinements. Focused reruns covered
  the changed builder, platform adapters, migration, credentials, scripts,
  runner, Unison, approval and bootstrap paths.
- Synthetic laptop, Mack, Golth and Talos distributions: verified runtime
  and plan hashes. Checked the laptop archive and every manifest file.
  Exercised the delivered CLI with isolated state, a stubbed Windows PATH
  prerequisite and an empty process PATH. Verified the installed command
  from PowerShell and cmd. Checked every active profile's JSON dry-run.
- Git Bash syntax and PowerShell parser checks passed. Python 3.9 syntax
  was parsed on 3.13. No native macOS, Linux, WSL, Python 3.9, UAC, sudo,
  real 1Password access, service activation or laptop migration was tested.
  Linux authorization, identity and systemd operations were simulated.
- Upstream `python -B -m unittest discover -s tests`: 63 passed, one
  Unix-only skip. See the standalone `docs/specs/verification.md`.

### Laptop migration preview, 2026-12-27

On Windows 11 x64 with CPython 3.13.17, the installed 0.3.6 preview failed
while preparing the absent optional Unison export, before opening the registry.
The corrected checkout preview against that installation found 18 matching
sidecars, one undeployed optional file and no drift. Before/after checks of
the destinations, sidecars, journal and installation found no changes;
the extfd storage directory remained absent. A Python audit hook detected
no attempted filesystem writes during either preview. No migration was applied.

From `distpy/tests`, 13 tests passed with:

```powershell
..\.venv-build\Scripts\python.exe -B -m unittest test_partial_build `
  test_extfd_integration.MigrationTests.test_diagnostic_trace_shows_operation_without_raw_errors_or_content `
  test_extfd_integration.MigrationTests.test_preview_malformed_sidecar_reports_safe_reason
```

### Windows pilot follow-up, 2026-12-27

Windows 11 x64 build 26300, CPython 3.13.17. The following overlapping
`python -B -m unittest` selections ran from `distpy/tests` in the build venv:

- `test_build test_runner test_runtime test_partial_build test_linux_privileged_probes
  test_linux_system_consumers test_script_sources test_managed_files test_export`:
  269 passed, 15 skipped.
- `test_extfd_integration test_runner test_windows test_partial_build
  test_unattended.EngineTests test_unattended.StageTests
  test_unattended.ConsumerTests.test_managed_file_round_trip test_migration_integration`:
  206 passed.
- `test_windows_consumers -k pin -k unison -k ssh_config`: 13 passed.
- After extending the SSH file handle lifetime, `test_extfd_integration.SSHOwnerTests
  test_extfd_integration.IntegrationTests
  test_partial_build.PartialBuildTests.test_complete_laptop_archive_and_installed_migration_discovery`:
  13 passed. A disposable file exercised native handle checks, same-user
  owner assignment and ACL enforcement. The initial Administrators owner
  was simulated. No UAC or live ownership change was attempted.

Standalone 0.2.1: 65 passed, one Unix-only skip. All eight bundled files
matched the upstream release and lock. Catalog validation passed for 134
configurations. Read-only inspection with the new code and the installed
0.3.7 laptop mappings found AgentConfigs current and four Unison profile
permission changes pending. Live directory reads completed within the
new deadline. All 27 selected pins resolved. No production apply or
redelivery was performed.

### AgentConfigs destination checks, 2026-12-27

On Windows 11 x64 build 26300 with CPython 3.13.17, catalog validation
passed for 134 configurations. From `distpy/tests`, the build venv ran:

- `python -B -m unittest test_build test_runner test_partial_build test_windows
  test_unattended.EngineTests test_unattended.StageTests test_migration_integration
  test_serverbackups_integration test_extfd_integration`: 276 passed.
- `python -B -m unittest test_windows_consumers -k onedrive`: 10 passed.
- Final overlapping rerun of `test_extfd_integration test_runner
  test_partial_build.PartialBuildTests.test_complete_laptop_archive_and_installed_migration_discovery`:
  124 passed, including redirection after approval and bundled runner checks.

The laptop's shell and registry paths passed the read-only destination
checks. The current AppData registration matched the proposed mapping
apart from its destination. Relocation, refusal, interrupted publication,
retry, history retention and standalone updates were exercised in
disposable storage. OneDrive cleanup and macOS cloud indicators were
simulated. No native macOS or Linux run or live relocation was performed.

### extfd 0.2.2 listing, 2026-12-27

The standalone CLI formats registered destinations for the terminal.
MachineConfigs vendors that implementation unchanged. `list --json`
retains absolute destinations and ID order. No registration migration is
needed for this display change.

On Windows 11 x64 with CPython 3.13.17, standalone discovery passed 69 tests
with one Unix-only skip. From `distpy/tests`, the build venv ran `python -B
-m unittest test_build test_extfd_integration test_partial_build
test_linux_privileged_probes test_script_sources`: 119 passed. Catalog
validation passed for 134 configurations. All eight runtime files matched
the upstream release and lock. Tests used disposable registrations.

### extfd 0.3.0 standalone updates, 2026-12-27

On Windows 11 x64 build 26300 with CPython 3.13.17, standalone discovery
passed 77 tests with one Unix-only skip. From `distpy/tests`, the build
venv ran `python -B -m unittest test_build test_extfd_integration
test_partial_build test_linux_privileged_probes test_script_sources
test_runner test_windows test_unattended.EngineTests test_unattended.StageTests
test_migration_integration test_serverbackups_integration`: 304 passed.
Catalog validation passed for 134 configurations. Both the vendor importer
and standalone reader verified the published release over the mapped
drive. All eight files matched the repository copy and lock.

Disposable upgrades using the actual locked 0.2.1 and 0.2.2 runtimes kept
the same registration generation and advanced the revision from one to
two. Retrying either old installer preserved 0.3.0. A separate test ran an
installed command against a synthetic newer release and verified offline
repair without changing the bundled runtime. No production deployment or
elevation was performed. Native Linux, WSL, macOS and Python 3.9 execution
remain unverified.
