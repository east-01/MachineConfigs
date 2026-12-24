# Pre-reset export

**Status:** implemented 2026-12-16; see [Test record](#test-record). Not yet run on a target.

## Why

Before a machine is reset, the operator saves by hand what a reinstall can't
recreate (step 1 of the [Windows runbook](../runbook-windows.md)). It is easy
to miss a step, and nothing checks the result.

Export is `external-file` sources run in reverse. A configuration that
installs files from `root/path` can also copy the machine's current files back
to that same `root/path`. Because export and install use **the same folder**,
nothing is moved between them:

1. Deliver the bundle to the machine **before** the reset, as usual.
2. `-Audit` reports whether the machine is safe to reset.
3. `-Export` writes every selected export to the share.
4. Build the reinstall bundle. The build picks up the exported files like any
   other `external-file` source.
5. Reset, deliver, `-Apply`.

## The `export:` block

An `export:` block on a configuration's OS block makes it exportable. The
block says which local files the configuration's source becomes on the
machine.

### Configuration whose source is an external file

The export writes to the source's own `root/path`:

```yaml
ssh.identity:
  windows:
    kind: ssh-identity
    mode: existing
    identity: id_ed25519
    comment: mulle@winvm
    source: {type: external-file, root: machine-secrets, path: sshkeys/default}
    export:
      unique: true
      from: '%USERPROFILE%\.ssh'
      files: [id_ed25519, id_ed25519.pub]
```

With winvm's `"source_path": "sshkeys/winvm"`, export copies
`%USERPROFILE%\.ssh\id_ed25519*` to `Z:\Documents\MachineSecrets\sshkeys\winvm\`,
which is where the next build reads it from.

### Configuration whose source is something else

A configuration's `source` may already be used for something else, such as a
1Password reference. Then the export block names its own `root` and `path`.
The builder bundles that location as well, so the install side reads from the
folder export wrote to:

```yaml
wireguard.talos-tunnel:
  windows:
    kind: wireguard-client-tunnel
    source: {type: onepassword-field, vault: MachineConfigs, item: wireguard_server, field: public_key}
    requires: [onepassword.session, package.wireguard]
    export:
      unique: true
      root: machine-secrets
      path: wireguard/default
      from: '%ProgramData%\MachineConfigs\wireguard'
      files: [TalosVPN.client.json]
      private_key: TalosVPN.key
```

Nothing retrieved from 1Password is ever exported; 1Password already holds it.

### Fields

| Field | Meaning |
|---|---|
| `from` | Local folder the files are read from. Same path rules as `verify.files`: allowed environment roots or drive letters, no `..`, no wildcards. |
| `files` | File names inside `from`. Plain copies. No folders or wildcards in the first version. |
| `root`, `path` | Only when `source` is not an `external-file`: the export location. Same rules as an `external-file` source. |
| `unique` | The exported data belongs to one machine. The effective path must be machine-specific (see [Per-machine paths](#per-machine-paths)). |
| `private_key` | Kind-specific: the WireGuard consumer reads the key from the running tunnel and writes it under this name. Only allowed on `wireguard-client-tunnel`. |

A `managed-file` configuration needs no `from` or `files`: its `destination`
and `source` already name both ends, so `export: {unique: true}` is enough.

Profiles override the export location through `configuration_settings`, like
other settings. The overridable keys are `source_path` (where the source is an
`external-file`) and `export_path` (where it is not).

### Validation

- `export:` is allowed only on kinds that have an export implementation. The
  builder keeps them in a list like `CONSUMERS`. Anything else fails the
  build.
- `root` must be a root in `distpy/source-roots.json`.
- Export and install always use the same effective `root/path`. The builder
  computes it once and puts it in the plan node.

## Building before anything was exported

The bundle that does the exporting has to be built before its files exist.

- `-BeforeExport` (`--before-export`) lets `ssh.identity` in `existing` mode
  build with no saved pair. Without it that build still fails, so a reinstall
  bundle can't silently lack the key.
- The tunnel and managed files are optional: the review lists them as "Not
  exported yet".
- A partly saved set always fails the build.
- Only the named files are bundled, never an export folder's `backup/`, which
  holds earlier private keys.
- Exporting is on when the profile selects `export.store`.

## Per-machine paths

A `unique: true` export must resolve to a path that is used by no other
profile. The validator compares the effective paths of every profile and
fails the build when two profiles share one, or when the path still ends in
the catalog's `default`. Secret items (SSH keys, the WireGuard key) are always
`unique`.

Non-unique exports, such as a shared settings file, may use a shared path.

**Decision (operator, 2026-12-16):** a path is never derived from the profile
ID. Each profile sets every unique path itself:

```json
"configuration_settings": {
  "ssh.identity": {"source_path": "sshkeys/winvm"},
  "wireguard.talos-tunnel": {"export_path": "wireguard/winvm"},
  "unison.settings": {"source_path": "unison/winvm/config.ini"}
}
```

## Where exports go

**Store:** the `external-file` roots, on the SMB share. The build workstation's
`Z:` and the share that `smb.storage` maps on targets are the same
(`\\10.13.0.12\storage`, on golth), so a root such as `machine-secrets` is the same
folder on both:

- `distpy/source-roots.json` gains an entry for each target hostname, so the
  builder can resolve the target's root paths and write them into the plan.
  For Windows targets these are the same `Z:\…` paths as on the build
  workstation.
- `export.store` is a readiness check (kind `export-store`). It requires
  `smb.storage`, then checks that each root folder the plan uses exists and is
  writable. It fails if a root resolves to the machine's own system drive,
  because the reset would erase it.
- The **export side** of every exporting node waits for `export.store`, through
  a separate `export_depends_on` list that the builder emits. It is never added
  to `requires` or `depends_on`: the tunnel is itself a prerequisite of
  `smb.storage`, so that would be a cycle. `--apply` ignores both the list and
  `export.store`.

**Secrets at rest.** Private keys are stored as files on the share, as SSH
keys already are for `mode: existing`. The runner never writes to 1Password.
After the reinstall bundle is built, the operator may archive the exported
secrets in 1Password by hand and remove them from the share. They have to be
on the share again for any later build that needs them.

**Bundles hold secrets.** A bundle built from exported keys contains private
keys. The build review says so, and the operator deletes the bundle once the
machine is installed.

## Run mode

```text
configuremachine.sh --profile ID --export [--only ID ...] [--json] [--non-interactive]
configuremachine.ps1 -Profile ID -Export [-Only ID,...] [-Json] [-NonInteractive]
```

`--export` is a fifth mode, exclusive with the others. Export nodes are plan
nodes whose builder-emitted `export` data is present. The engine acts on
that data, never on kinds or IDs.

| Mode | Export side of a node | Rest of the pool |
|---|---|---|
| `--dry-run` | listed with its export location | listed |
| `--audit` | probed: is a current copy in the store? Shown in the **Exports** section | probed, as today |
| `--apply` | ignored | as today |
| `--export` | written, then read back | **probed only, never applied** |

- **Two passes.** `export.store`, the reset check and their prerequisites are
  probed first (not the whole pool, which would mean a package query per app).
  Exports are written afterwards, gated only on their `export_depends_on`.
  This is needed because exporting nodes come before the share in plan order.
- **Export never changes machine configuration.** Prerequisites such as
  `smb.storage` or the tunnel are probed. If one is not satisfied, the export
  is BLOCKED with the usual root cause.
- **Exit codes:** 0 when every selected export and `unison.reset-ready` is
  CONVERGED or WARNING, 4 otherwise, 2 for usage errors.
- `--non-interactive`: a collision is never resolved, so the export stays
  DRIFT. The WireGuard key read needs elevation; without the
  [elevated helper](unattended-apply.md#elevated-helper) or an elevated SSH
  session it is SKIPPED.

### "Safe to reset" in `--audit`

The **Exports** section lists each export and the reset readiness check. It
ends with one line: `Safe to reset: yes`, or `no` with the items that need
attention.

The section never counts toward the audit's convergence or exit code.
After a reinstall the operator may have removed the exported files from the
share, so "not exported" is normal on an installed machine.

## Consumer contract

One shared implementation, `platforms/shared/runner/exporting.py`, does the
file work for every kind. Only the WireGuard key read is a consumer
(`wireguard-export.ps1`). States map to the
[exit-code contract](execution-pool-and-audit.md#consumer-exit-code-contract):

| Mode | Exit | Meaning |
|---|---|---|
| `export-verify` | 0 | The store holds a copy identical to the machine's files |
| | 4 | No copy, or an older one |
| | 5 | The store holds different files this machine did not write |
| | 3 | Nothing to export: the machine has no such files |
| `export` | 0 | Written and read back with matching SHA-256 |

- **Nothing to export** is CONVERGED, detail "nothing to export". A machine
  that never had the item isn't unsafe to reset. A WireGuard tunnel that
  MachineConfigs did not create is the exception: it is MISSING, "save its
  key and address by hand". So is WireGuard with no record and no running
  service, because a deactivated tunnel keeps its key where only SYSTEM can see it.
- **The key is read from the running tunnel on every `--export`**, also when
  the saved copy matches the record. Audit, unelevated, can only compare the
  saved key with the record and the live address with the recorded one.
- **Collision (exit 5).** The store holds different files, which may be
  another machine's or an older install's. In an interactive `--export`
  the runner asks:

  > `<id>`: `<path>` already holds different files. Back them up and replace
  > them with this machine's? [y/N]

  Yes moves the old files to `<path>/backup/<UTC time>/` and writes the new
  ones. No, Enter or end of input leaves them and reports DRIFT.
- "This machine" means this Windows installation: the record holds its
  `MachineGuid`, so a copy from an earlier installation is a collision.
- A `.json` file compares by content, because a restore writes the same record
  with other spacing.
- **Older copy (exit 4).** If the store's copy matches the previous export
  record for this machine, it is this machine's own older copy and is
  replaced after the same backup, without asking.

### Export record

Each `--export` writes `<machine-secrets>/exports/<profile>.json`: bundle
version, host facts, time, and for every export its ID, root, path, file
names and SHA-256. No secret values. The record is what makes an older copy
recognizable as this machine's own.

## First items (Windows)

| Configuration | Exports | Install side |
|---|---|---|
| `ssh.identity` | `id_ed25519`, `id_ed25519.pub` | Existing `mode: existing` |
| `wireguard.talos-tunnel` | `TalosVPN.client.json` (address, public key) and the private key | Enrollment reuses key and address (below) |
| `unison.settings` (new, `managed-file`) | `%APPDATA%\unisonw\config.ini` | `managed-file` install |

Plus the readiness check `unison.reset-ready`.

### SSH identity

`from` is `%USERPROFILE%\.ssh` and the files are `<identity>` and
`<identity>.pub`, taken from the effective `identity`. No elevation. After
the first export of a `generate` profile, the report prints the profile
change to make (`"mode": "existing"`). Export never edits profiles.

### WireGuard

**Export.** `TalosVPN.client.json` is readable without elevation. The
private key is read with `wg show <tunnel> private-key` from the running
tunnel, by an elevated operation. The consumer checks that the key matches
the recorded public key before writing anything. The key file keeps the
share's permissions. With the tunnel down, the key can't be
read: MISSING, "bring the tunnel up to export its key".

**Install.** The bundle carries the exported folder. When it holds a client
record and a key:

1. Enrollment checks that the key's public key matches the record.
2. It skips key generation and the address question.
3. It passes the key and address to the elevated step, which writes the
   WireGuard configuration and brings the tunnel up.

The server already knows that key, so nothing changes there. A record
without a matching key is FAILED and changes nothing. With no exported
folder, enrollment works as today.

The restored files are an input to enrollment. They are never copied into
`%ProgramData%\MachineConfigs\wireguard` as they are; enrollment writes its
own `client.json`. Copying the old file into place would look like a
deleted tunnel, which the consumer reports as drift.

### `managed-file` kind

A new general kind: install one file from an `external-file` source to a local
`destination`, following [managed-file updates](managed-file-updates.md).
An outdated unedited copy is backed up and updated; a local edit is DRIFT and
is replaced only with consent (`replace_on_drift`).

```yaml
unison.settings:
  windows:
    kind: managed-file
    source: {type: external-file, root: machine-secrets, path: unison/default/config.ini}
    destination: '%APPDATA%\unisonw\config.ini'
    export: {unique: true}
    requires: [package.unison]
```

- `destination` follows the `verify.files` path rules and must be a file,
  not a folder.
- Export copies `destination` back to the source. Exporting a local edit
  makes the store match the machine. The next install then treats that copy
  as the new version, so the edit survives the reset.
- `unison.settings` replaces the runbook's "save `config.ini`" step, and
  [Unison](unison.md) should say MachineConfigs now installs it.

### `unison.reset-ready`

Kind `unison-reset-ready`, section "Readiness checks", probe only. It runs in
`--audit` and `--export`, and `--apply` ignores it.

- It reads `unisonw status`, which reports without replaying the spool.
- **MISSING** if the local spool holds ledger records: "run `unisonw` to
  deliver N spooled ledger records".
- **WARNING** if this machine's last successful sync is older than
  `max_age_hours` (default 24): "last sync was 3 days ago; run a final sync
  before resetting".
- It can't see file changes the hub doesn't have yet. That's why it warns
  about the age of the last sync instead of claiming everything is synced.
- Export never runs a sync: a sync writes to the hub and can stop for
  conflicts.

## Not in the first version

- **WSL** (`wsl --export`, several GB): later, as its own opt-in item.
- **User files** (Desktop, Documents and so on): left to a backup tool. The
  runbook keeps them as a manual step.
- **VM snapshots:** host-side and manual.
- **Hand-made tunnels:** not adopted (operator decision, 2026-12-16). `desktop`
  enrolls a new key after its reset, so its WireGuard export stays MISSING
  until then.
- **`known_hosts`:** not exported; [trusted host keys](ssh-known-hosts.md)
  come from 1Password.
- **macOS (Mack):** the same `export:` blocks with macOS consumers. The
  WireGuard key is in the root-owned config under `/etc/wireguard`.

## Safety

- Machine identity is validated before export, as for every mode.
- Private keys never appear in argv, logs, reports or the export record. They
  move file to file, or through the elevated helper's channel, which may
  carry secrets (see [Unattended apply](unattended-apply.md)).
- Files written to the share keep the share's permissions, which are the
  boundary, as they are today for `machine-secrets`. Export sets no per-file
  ACL: that could lock out the build workstation, which has to read them.
- Export reads local files and writes only to the store and the export
  record. It never deletes anything in the store; replaced files are moved
  to `backup/`.

## Implementation

| Part | Where |
|---|---|
| Validation, paths, bundle files, plan data | `distpy/exports.py` |
| Export and audit passes, collisions, record | `platforms/shared/runner/exporting.py` |
| Store and Unison checks | `platforms/windows/readiness.py` |
| Key read, restore | `platforms/windows/adapter.py`, WireGuard consumers |

Plan schema 3 and report schema 5 carry the new data.

## Test record

| Date | OS | Ran | Not run |
|---|---|---|---|
| 2026-12-16 | Windows 11 build 26200 (build PC, unelevated) | `distpy/tests/test_export.py` on temporary folders; WireGuard restore against real `wg.exe` with a fake service and store; trial bundles | `-Export` against the real share, an elevated key read, a restore after a real reset |
