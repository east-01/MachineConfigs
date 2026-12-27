# ServerBackups integration

ServerBackups remains authoritative for runner behavior, policy schemas, and
systemd unit contents. MachineConfigs bundles declared runtime files from the
configured `scripts` external root:

- `ServerBackups/serverbackups.py` and `import_repository.py`
- Golth and Talos policy JSON
- all 21 declared service/timer files in `ServerBackups/deploy/`

The target does not read a source checkout, SMB share, or local build path.
External payload file hashes are recorded in the distribution manifest.

## Canonical profiles and timers

The partial Linux x64 profiles `golth` and `talos` each represent the desired
ServerBackups state for one host. They include backup packages, credentials,
policy, units, runtime directories, metrics, and timer intent, without
introducing unrelated machine configuration.

Golth retains the existing personal policy/credentials and reconciles its
personal timers. It imports only the new `ResticGolth` item, so personal
credential files are not rewritten. Talos imports only `ResticTalos`.

All intended backup, check, full-check, and retention-plan timers are reconciled
using the standard `systemd-unit-state` configuration. MachineConfigs
convergence depends on declared configuration state, not historical backup
success or repository integrity-check results. Timer health is monitored
operationally by ServerBackups, Prometheus, and Alertmanager. MachineConfigs
never runs repository `init`; operators initialize only a repository confirmed
absent.

Checks are scheduled once per repository: personal via `personal-core`, Golth
via `golth-system`, and Talos via `talos-system`. `router-config` shares the
Golth repository. Retention timers invoke only `retention-plan`; no expire or
prune operation is scheduled.

## Configuration graph

| Configuration | Effect |
|---|---|
| `package.python3`, `package.restic` | Install only the explicitly selected APT packages; Restic must be at least 0.14. |
| `package.openssh-client`, `package.samba-common-bin` | Golth-only prerequisites for router collection and Samba account inventory. |
| `serverbackups.runner`, `serverbackups.importer` | Install root-owned runner/importer as `0755`. |
| `serverbackups.golth-policy`, `serverbackups.talos-policy` | Install the matching source policy as `/etc/serverbackups/policy.json` on the corresponding host. |
| `serverbackups.*-credentials` | Import the selected dedicated repository item through the existing importer; never put repository secrets in the plan or bundle. |
| `serverbackups.router-credentials` | Retrieve the `ServerBackupsRouter` item as the operator and pass it only over stdin after sudo authorization. Install `private_key` and `known_hosts` root-only. Equivalent CRLF/LF, terminal-newline, and private-key line-wrapping differences are accepted without rewriting a matching existing key. Different existing private-key contents are refused. |
| `serverbackups.*-directory` | Provision state, cache, lock, system inventory, router staging, and textfile metrics directories. State/staging directories are root-only `0700`; collector metadata is preserved. |
| `serverbackups.units` | Reconcile the complete source unit inventory; changed definitions trigger systemd reload. Unit deployment does not enable timers. |
| `serverbackups.metrics-dropins` | Install MachineConfigs-owned metrics drop-ins for backup, check, full-check, maintenance, host-system, and router services. Upstream units stay host-neutral. Reload systemd after changes. |
| `serverbackups.timers` | Reconcile the existing personal timer set on Golth. |
| `serverbackups.*-timers` | Reconcile the host's intended backup, check, full-check, and retention-plan timers using standard systemd unit state, after credentials, policy, directories, runner, units, and metrics drop-ins. |

Dry-run only renders the plan. Audit uses read-only probes. The
[approved Linux release](extfd.md#linux-approval) supplies privileged code
and payloads. Mutations elevate only the individual consumer operation. Credential audit
checks directory/file metadata and readability without reading or printing
secret contents.

## Router secret provisioning

The router item is a Secure Note or equivalent in the `MachineConfigs` vault
with text fields `private_key` and `known_hosts`. The known-hosts entry must be
verified against an out-of-band fingerprint before import. The private key must
not require an interactive passphrase. The consumer creates
`/etc/serverbackups/router` root:root `0700` and files `id_ed25519` and
`known_hosts` root:root `0600`. Before the confidential extfd write, the
consumer checks field uniqueness, key armor, base64 and host-line structure.
These checks cannot confirm the host fingerprint or prove the key works
unattended. Existing files with different contents are refused. The profile defaults the router address
to `192.168.8.1`; confirm it before activation.

The repository items `ResticGolth` and `ResticTalos` each need the importer's
six fields: `endpoint`, `region`, `bucket`, `access_key_id`,
`secret_access_key`, and `repository_password`. Golth additionally retains
existing `ResticPersonal` files unchanged.

The Samba package is installed as APT package `samba-common-bin`. Its provider
checks installed package state, while the catalog additionally probes
`pdbedit --help` and `/usr/bin/pdbedit`; these are non-destructive availability
checks.

## Systemd and runtime directories

The system backup template and router backup service use `ProtectSystem=strict`
and `PrivateTmp=true`; they do not require `/srv/storage`. Their source unit
`ReadWritePaths` allow only lock/cache/state plus the appropriate
`/var/lib/serverbackups/system-inventory` or
`/var/lib/serverbackups/router-config` staging directory. MachineConfigs adds
the metrics directory to each applicable service using a drop-in, preserving
the base sandbox settings and writable paths. It does not restart services;
it reloads systemd after unit/drop-in file changes.

Persistent operation state remains `/var/lib/serverbackups/state` root:root
`0700`; contents are never removed. Cache is `/var/cache/serverbackups`, and
the lock directory is provisioned at `/run/lock/serverbackups` (the standard
runtime location corresponding to the runner's `/var/lock/serverbackups`
path). Collection directories are root:root `0700`. The metrics collector is
created root:root `0755` if absent; existing trusted ownership and mode are preserved.
extfd refuses foreign-owned or group/other-writable system paths and ancestors.
Inspect the collector and `/run/lock` beforehand. Unsupported permissions
need administrator review and leave dependent timers blocked.

## Operational health boundary

MachineConfigs does not run repository `init`, `expire`, or `prune`, and does
not gate convergence on backup history or repository checks. ServerBackups,
Prometheus, and Alertmanager own operational backup-health verification.
ServerBackups' integration tests use temporary local repositories; they do not
validate production repository access or deploy to a host.
