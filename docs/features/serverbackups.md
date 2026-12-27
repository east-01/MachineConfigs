# ServerBackups

The partial Linux x64 profiles `golth` and `talos` describe the currently
managed ServerBackups state for each machine. Both include the [extfd command](external-files.md);
Golth also selects the AgentConfigs cache. These partial selections never
retire existing registrations.

## Desired state

- `golth` retains the existing personal backup setup and timer state, adds the
  `golth` repository and `golth-system` / `router-config` profiles, and
  provisions the router SSH files.
- `talos` adds the `talos` repository and `talos-system` profile.
- Both profiles include and enable their intended backup, check, full-check,
  and retention-plan timers as ordinary systemd unit state. MachineConfigs
  convergence does not depend on backup history or repository integrity-check
  results. Backup health is monitored operationally by ServerBackups,
  Prometheus, and Alertmanager.

Integrity checks are scheduled once per repository: `personal-core`,
`golth-system`, and `talos-system`. The router profile shares the Golth
repository. Retention timers only run non-destructive `retention-plan`; no
expire or prune timer is enabled.

## 1Password credentials

In the `MachineConfigs` vault:

- `ResticGolth` and `ResticTalos`: fields `endpoint`, `region`, `bucket`,
  `access_key_id`, `secret_access_key`, `repository_password`.
- `ServerBackupsRouter`: fields `private_key` and `known_hosts`. Verify the
  router host-key fingerprint out of band. The private key must work
  unattended.

Golth repository credentials are imported into
`/etc/serverbackups/repositories/golth`; Talos credentials into
`/etc/serverbackups/repositories/talos`. Existing personal repository files
and the `ResticPersonal` item are not re-imported or rewritten.

Router files are `/etc/serverbackups/router/id_ed25519` and
`/etc/serverbackups/router/known_hosts`, root:root `0600` under a root:root
`0700` directory. Existing files are retained when their contents are
equivalent after harmless line-ending/key-wrapping normalization. A genuinely
different existing private key is refused, never silently replaced. The item
is delivered over stdin after sudo authorization; secret values and consumer
output are suppressed.

## Build and deploy

From the MachineConfigs PowerShell checkout:

```powershell
.\Build-Distribution.ps1 -Profile golth -Version 0.2.13 -Delivery scp -SshTarget golth -NonInteractive
.\Build-Distribution.ps1 -Profile talos -Version 0.2.13 -Delivery scp -SshTarget talos -NonInteractive
```

Before applying on the host, arrange the [approved Linux release](../specs/extfd.md#linux-approval)
for this exact manifest. A delivery to `~/mcfg` alone cannot authorize root code.
Then inspect and apply the canonical profile:

```sh
bash ~/mcfg/configuremachine.sh --profile golth --dry-run
bash ~/mcfg/configuremachine.sh --profile golth --audit
bash ~/mcfg/configuremachine.sh --profile golth --apply

bash ~/mcfg/configuremachine.sh --profile talos --dry-run
bash ~/mcfg/configuremachine.sh --profile talos --audit
bash ~/mcfg/configuremachine.sh --profile talos --apply
```

On first deployment, if the corresponding repository does not already exist,
initialize it manually:

```sh
sudo /usr/local/lib/serverbackups/serverbackups.py init --profile golth-system
sudo /usr/local/lib/serverbackups/serverbackups.py init --profile talos-system
```

Do not initialize an already initialized repository. `router-config` shares
the Golth repository and does not need a separate `init`. Timer reconciliation
does not initialize repositories; backup health is handled by ServerBackups,
Prometheus, and Alertmanager.

See [ServerBackups integration design](../specs/serverbackups-integration.md)
for dependency and safety details.
