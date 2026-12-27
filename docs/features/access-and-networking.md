# Access and networking

## 1Password and SSH

On Windows, the [runner](../specs/mcfg-runtime.md) requests the fields needed by each consumer in the same process that signs in. One desktop approval normally covers one account during the attended phase. App locking, expiration, switching accounts or starting another run can require approval again.

| Configuration ID | Platform | Behavior and options |
|---|---|---|
| `onepassword.session` | macOS, Windows, Linux | Checks CLI authentication and supplies a session to dependent configurations. Sign in to the desktop app and enable CLI integration; over SSH, interactive apply prompts for address/email and asks for the Secret Key with hidden input when no CLI account is configured. The key is passed only to the `op account add` process; `op` handles the password prompt. |
| `package.onepassword-cli` | Windows, macOS, Linux | Installs the CLI. Linux configures 1Password's fingerprint-verified APT signing key and repository, refreshes APT indexes, then installs only `1password-cli`; it does not upgrade other packages. |
| `ssh.config` | macOS, Windows | Installs the managed alias fragment from `config/ssh/extended.conf`. On Windows, interactive apply can offer a [one-time ownership repair](../specs/extfd.md#legacy-windows-ssh-owner) for an unchanged migrated fragment owned by Administrators. Declining leaves the file untouched. |
| `ssh.known_hosts` | Windows | Trusts the server host keys in the 1Password item `ssh_known_hosts` (field `content`), appending only. A different key already trusted for a host is reported, never replaced. Joins automatically with `unison.unattended`. See [the spec](../specs/ssh-known-hosts.md). |
| `ssh.identity` | Windows | Profile options: `mode` (`generate` or `existing`), `source_path` (keypair directory under `machine-secrets`), and `comment` (public-key label). Generate creates one local Ed25519 pair and shows its public key; existing installs the staged pair into `.ssh`. Existing destination keys are never overwritten. |
| `ssh.agent` | Windows | Enables/starts the OpenSSH Authentication Agent (through the run's one UAC approval if required), then interactively loads the configured identity with `ssh-add`. A protected key prompts for its passphrase; it is not saved. |
| `ssh.authorized_keys` | macOS, Windows | Installs public login keys from the catalog's 1Password field or attachment. Windows administrators use the shared administrators key file. |
| `ssh.remote-login` | macOS, Windows | Enables the OS SSH server. Review firewall access separately. Linux reports `UNSUPPORTED`. |
| `filevault.unattended-boot` | macOS | Warns if FileVault could require a local unlock before SSH is available after reboot. Advisory only. |
| `power.remote-shutdown` | Windows | Enables key-only SSH shutdown through a dedicated account. Profile option: `allowed_from`, a nonempty list of IP addresses or networks. **Catalog:** `account` and the 1Password `source` for the public key. |

For first-time enrollment, select `mode: generate`; register the displayed public key on the hub/devices, then run `-Export` (or store the pair under the profile's `source_path` in `Z:\Documents\MachineSecrets`) and switch to `mode: existing` for redeploys. The private key enters deployment bundles only in `existing` mode; protect those bundles. On Windows `ssh.known_hosts` trusts the hub's host key; elsewhere trust it by hand. Create any referenced 1Password items before applying. See the [SSH identity and agent spec](../specs/ssh-identity-agent.md), [1Password-backed configuration](../specs/configuration-payloads.md#1password-backed-configuration), and [remote shutdown](../specs/remote-shutdown.md).

The `ssh` configuration group selects `ssh.authorized_keys`, `ssh.config`, and `ssh.remote-login`. All Windows workstation profiles select it; Mack selects the same configurations directly. It does not select `smb.storage`. Windows enables and starts OpenSSH Server and installs the selected public keys, but does not apply custom `sshd_config` hardening.

## WireGuard and SMB

The `wireguard` group selects the tunnel and endpoint switch. The `remote-access` group selects [packages](applications.md#package-groups).

| Configuration ID | Platform | Behavior and options |
|---|---|---|
| `wireguard.talos-tunnel` | macOS, Windows | Sets up the TalosVPN client. Profile options: `allowed_ips` (IPv4 networks), `endpoint_host`, `endpoint_port` (1–65535), `keepalive_seconds` (default 25) and, on Windows, `export_path` (this machine's folder under `machine-secrets` for its exported key and address, which a reinstall restores). **Catalog:** `tunnel_name` and the server public key `source`. First apply needs an assigned client address and server-side registration of the client public key. Linux reports `UNSUPPORTED`. |
| `wireguard.endpoint-switch` | macOS, Windows | Switches between direct LAN and relay endpoints. Profile options: `lan_endpoint`, `relay_endpoint`, and `probe_address` (IPv4 addresses), `cooldown_seconds` (0–3600, default 20), and `verification_seconds` (1–120, default 12). **Catalog:** `tunnel`. Linux reports `UNSUPPORTED`. |
| `wireguard.smb-path` | macOS, Windows | Checks that SMB is reachable through the tunnel. **Catalog:** `tunnel`, `target.host`, `target.tcp_port`, and `handshake_max_age_seconds` (default 180 on macOS). |
| `smb.storage` | macOS, Windows | Mounts the storage share using 1Password credentials once the tunnel path is ready. **Catalog:** `server`, `share`, credential `source`, and Windows `drive_letter` (`D`–`Z`, default `Z`). |

On Windows, `wireguard.endpoint-switch` also shows the latest status at sign-in and a tray notification after each verified switch. If Defender quarantined the old JavaScript launcher, leave it quarantined. Rebuild and deliver the Windows bundle, then run `mcfg apply -Only wireguard.endpoint-switch`. The login task starts the PowerShell notifier directly on your next sign-in. No Defender exclusion is needed.

See [WireGuard setup](../specs/wireguard-endpoint-switching.md) and [Windows SMB setup](../specs/windows-target.md#smb-share).
