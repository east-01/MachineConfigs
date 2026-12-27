# WireGuard tunnel and endpoint switching

Every installation joins the `TalosVPN` tunnel and keeps it on the best path. The Windows scripts in `Z:\Prog\Scripts\WindowsConfig\WireGuard` are a **read-only origin**. MachineConfigs maintains the installer and task definitions alongside the vendored switcher and notifier in `platforms/windows/wireguard/`.

## Catalog and profile data

`catalog/configs/wireguard.yaml` defines three entries:

- **`wireguard.talos-tunnel`** (kind `wireguard-client-tunnel`). Its `common:` block holds `tunnel_name: TalosVPN`, `endpoint_host: vpn.wg.emullen.net`, `endpoint_port: 51821`, `allowed_ips: [10.8.0.0/24, 10.13.0.0/24]` and `keepalive_seconds: 25`. macOS and Windows have consumers; the Windows one is described in [Windows target](windows-target.md#wireguard-tunnel). Linux is UNSUPPORTED.
- **`wireguard.endpoint-switch`** (kind `wireguard-endpoint-switch`). It refers to the tunnel through `tunnel: wireguard.talos-tunnel`, which supplies the name, host and port. It sets `lan_endpoint: 192.168.8.10` (Talos direct), `relay_endpoint: 149.28.74.138` (Iris), `probe_address: 10.8.0.10`, `cooldown_seconds: 20` and `verification_seconds: 12`. Consumers exist for macOS and Windows; Linux is UNSUPPORTED.
- **`wireguard.smb-path`**, the readiness check for SMB on macOS and Windows. It also refers to the tunnel. On macOS it depends on the switch, because without root it reads the switch daemon's peer-state snapshot (see macOS).

The `wireguard` configuration group contains the tunnel and the switch. Every profile includes it, and the validator enforces this.

### Settings layering

A configuration may carry a `common:` block of OS-independent settings. At build time the effective spec is computed with this precedence: `common` < the OS spec < the profile's `configuration_settings[<config id>]`.

- `common` may not set `kind`, `requires` or `source`.
- A common block never makes a configuration supported on an OS that has no spec.
- A profile may only override the keys allowed for the kind, listed in `OVERRIDABLE_SETTINGS` in `distpy/build.py`:
  - tunnel: `allowed_ips`, `endpoint_host`, `endpoint_port`, `keepalive_seconds`
  - switch: the endpoints, probe, cooldown and verification
  - power: `settings`

  1Password references, kinds and dependencies are never overridable.

Mack sets the AllowedIPs explicitly in `profiles/mack.json`.

The builder validates every effective value:
- hostnames are RFC-style labels
- IPv4 addresses and networks are parsed with `ipaddress`, so a network with host bits set is rejected
- ports are 1–65535
- tunnel names match `[A-Za-z0-9_=+.-]{1,15}`, the wg-quick limit; the old `MachineConfigs-SMB` (18 characters) would fail `wg-quick up`

Profile resolution walks only the profile's own OS's `requires`. Otherwise the Windows switch's requirement on the `wireguard` app would conflict with Mack's exclusion of it.

## Selection algorithm (all platforms)

This is the same algorithm as the Windows origin:

1. Wait about 3 s for the network to settle. Confirm the tunnel is running. Read the single peer: refuse if the tunnel has more than one peer.
2. Resolve the endpoint host's A records against the DNS servers of the **physical default-route uplink** only, with up to 3 attempts. Never use the system cache or a resolver reachable only through the tunnel. A default route over a utun is refused. No answer means **no change**.
3. The split-horizon LAN answer `192.168.8.10` selects direct; any other answer selects the relay. If the LAN answer comes back but the LAN ping fails, prefer the relay. ICMP is only a hint, never proof of WireGuard connectivity.
4. If the runtime endpoint already matches, do nothing; repeated runs never rewrite an unchanged endpoint. Inside the 20 s cooldown, do nothing.
5. Otherwise run `wg set <iface> peer <key> endpoint <ip>:<port>`, which is runtime only. The configuration file, keys, AllowedIPs and DNS are never touched. A tunnel restart reloads `Endpoint = vpn.wg.emullen.net:51821` from the stored config.
6. Verify within the verification window: either a newer handshake, or a successful probe to `10.8.0.10` together with increases in **both** transfer counters. If direct fails, try the relay. If every candidate fails, log an error and keep the last endpoint for a later retry.

A verified change from the starting endpoint is recorded with its path label ("direct LAN" or "relay"). Status records redact public keys.

## macOS implementation

| Item | Location | Owner / mode |
|---|---|---|
| Tunnel config (private key) | `/etc/wireguard/TalosVPN.conf` | root:wheel 0600 |
| Managed-settings sidecar (no secrets) | `/etc/wireguard/TalosVPN.mcfg.json` | root:wheel 0644 |
| Client public key recorded at install | `/etc/wireguard/TalosVPN.client-key` | root:wheel 0644 |
| Boot LaunchDaemon | `/Library/LaunchDaemons/com.machineconfigs.wireguard.TalosVPN.plist` | root:wheel 0644 |
| Switch LaunchDaemon | `/Library/LaunchDaemons/com.machineconfigs.wireguard-endpoint-switch.plist` | root:wheel 0644 |
| Daemon scripts | `/Library/Application Support/MachineConfigs/wireguard/{tunnel-up.sh,endpoint-switch.sh}` | root:wheel 0755 |
| Status, cooldown, peer snapshot | `…/wireguard/state/{last-status.json,last-verified-switch.json,last-switch,peer-state.json}` | root, world-readable |
| Log (rotated at 1 MB to `.1`) | `/Library/Logs/MachineConfigs/wireguard-endpoint-switch.log` | root |

**Why root-owned:** both daemons run as root. Their scripts and the plists are root-owned, so a user-writable file can never be executed as root.

**Client key guard (operator decision, 2026-12-10):** on Mack the server's peer entry once listed an old client key, so the tunnel came up but never completed a handshake. Apply now records the client's public key once (`TalosVPN.client-key`, derived from the config as root; never the private key), and the switch daemon adds the live interface public key to `peer-state.json` every minute. Verify compares the snapshot with the record; apply compares the config's key with it. A difference is DRIFT and is never "fixed": register the new key on the server, then accept it with `sudo rm /etc/wireguard/TalosVPN.client-key`. A missing config with a record present is DRIFT too, so a re-enrollment can't silently replace the key. The record is local, so wiping `/etc/wireguard` resets the baseline (accepted). A missing record is MISSING, and the next apply records it. Verify's detail says whether the live key matched or the daemon hasn't reported one yet.

**Readable by the non-root verify:** the support folders (`/Library/Application Support/MachineConfigs`, `…/wireguard`, `…/wireguard/state`) are root:wheel 0755. The tunnel consumer runs with `umask 077`, and `install -d` creates missing parents with the caller's umask, so `wg_install_dir` installs every missing parent explicitly and always resets `…/MachineConfigs` to 0755. A root-only folder (left by v0.1.10 on Mack: the tunnel came up, but verify reported the boot LaunchDaemon as not installed) is reported as "not readable by <user>", and `--apply` repairs it.

### Tunnel consumer: `consumers/wireguard-client-tunnel.sh`

**Verify** never uses sudo and never reads the key file. It checks four things:
- the config's owner and mode, plus the presence of the sidecar
- that the sidecar matches the cataloged settings
- that the boot plist and its wrapper are byte-identical to this bundle's
- that the job is loaded

Results:
- A config without a sidecar, a symlink, the wrong owner or mode, or a foreign plist is DRIFT and is never touched.
- Changed settings, for example new AllowedIPs, are MISSING. Apply then rewrites only the peer settings, keeping the key and address, and restarts the tunnel.

**Apply** covers three cases:
- **Fresh enrollment:**
  1. The server public key is read from 1Password.
  2. `wg genkey` runs, and only the client public key is shown.
  3. You are prompted for the client address (`10.8.0.x/32`).
  4. The endpoint comes from the catalog; it is no longer prompted.
- **Legacy migration:** if `~/.config/wireguard/MachineConfigs-SMB.conf` exists (written by earlier bundles), verify says so. Apply asks y/N. On yes it reuses that file's private key and address, so the server registration still holds. It writes the managed config with the cataloged endpoint and AllowedIPs, and renames the old file to `*.migrated-<timestamp>`. Nothing is deleted.
- **Activation:** before a tunnel that isn't up yet is activated, you confirm the server has registered the client key. Apply then installs the wrapper and plist with `sudo install` and loads the job.

Every write is one `sudo` operation.

**Boot persistence:**
- The plist sets `RunAtLoad`, `KeepAlive {SuccessfulExit: false}`, `ThrottleInterval 30`, and a PATH that includes `/opt/homebrew/bin`. wg-quick needs Homebrew's bash 4.
- `tunnel-up.sh` exits 0 if the tunnel is already up. Otherwise it waits up to 2 minutes for a default route, then runs `wg-quick up`. launchd retries until it succeeds.

**Non-root liveness:** wg-quick keeps `/var/run/wireguard` root-only, so the consumer checks whether the route to the first AllowedIPs network uses a utun.

### Switch consumer: `consumers/wireguard-endpoint-switch.sh`

The daemon's settings are its plist `ProgramArguments`, so verify compares exact bytes along with the script copy and the loaded state. The verify detail shows the last status line ("last run 42s ago: …").

The daemon runs at load, on changes under `/Library/Preferences/SystemConfiguration` (network changes), and every 60 s. Each run writes `peer-state.json`, a snapshot of the interface, endpoint, latest handshake and counters, with no keys.

For a manual check:

```
sudo "/Library/Application Support/MachineConfigs/wireguard/endpoint-switch.sh" --diagnostic TalosVPN vpn.wg.emullen.net 51821 192.168.8.10 149.28.74.138 10.8.0.10 20 12
```

`--diagnostic` writes nothing.

### SMB path readiness

`wg show` needs root on macOS, because the wireguard-go control socket is root-only. Without root, `wireguard-smb-readiness.sh` reads the daemon's snapshot instead. The check passes only if:
- the snapshot is at most 150 s old
- its interface is the utun that routes to `10.13.0.12`
- the handshake was within 180 s when the snapshot was written

The TCP 445 check is unchanged.

## Windows implementation

`Install-WireGuardEndpointTask.ps1` installs two scripts in `%ProgramData%\WireGuardEndpointSwitch`. A test compares both with the origin when Z: is mounted.

- The SYSTEM task runs `Set-WireGuardEndpoint.ps1` with catalog settings on NetworkProfile 10000/10001, resume and boot. Users have read access for unelevated verification.
- The limited interactive task runs `Show-WireGuardEndpointStatus.ps1 -Watch` directly with Windows PowerShell 25 seconds after the runner's user signs in. The tray icon shows the last status and watches for verified changes. The helper obtains the account SID from the runner process, including when UAC uses another account.

**Decision, 2026-12-25:** Defender quarantined `Start-WireGuardEndpointNotifier.js` in build and installation paths. Retire the Windows Script Host launcher and exclude leftover copies from staging. The installer and verifier share `EndpointNotifierTask.ps1` for the expected task action and account checks. The notifier honors the user's PowerShell execution policy. Leave quarantined files alone; no antivirus exception or policy change is part of this migration.

**Verify** (`consumers/wireguard-endpoint-switch.ps1`) is unelevated and read-only. Results:
- The `WireGuardTunnel$TalosVPN` service is missing → MISSING. The tunnel configuration is a prerequisite and creates it.
- Either task is missing → MISSING. A task that exists but is hidden from users (an older installer) is also MISSING, with its own message; apply reinstalls it.
- The switching task runs as a principal other than SYSTEM → DRIFT.
- The login task has the known legacy launcher action → MISSING, even if the launcher itself is gone. The check compares the task definition without opening the old file.
- An unexpected login action, user, logon trigger, privilege level or disabled task → DRIFT. Review manually. The installer repeats this check with elevated access before registering tasks.
- The task arguments differ from the catalog values, or an installed script differs from the bundle by hash → MISSING; apply reinstalls.

**Apply** runs the installer through the [approved helper](unattended-apply.md). After delivering the rebuilt bundle, use `mcfg apply -Only wireguard.endpoint-switch` to update the registration. The notifier starts at the next sign-in. Apply does not delete old files, start a watcher in the elevated session or change the active endpoint. Verification checks registration and installed scripts; confirm tray delivery at sign-in separately. If policy blocks the script, keep the policy in place and review the task result with the administrator.

## Unsupported or manual (reported, never claimed)

- **Windows:** a tunnel imported by hand is reported as drift and never adopted. The trusted-client firewall rule (`Set-WireGuardClientFirewall.ps1` in the origin) is not managed yet.
- **Linux:** both kinds report UNSUPPORTED. A NetworkManager dispatcher or a systemd path unit is the future implementation.
- **Server side:** registering the client public key on the WireGuard server is a manual step shown during enrollment.

## Tests

`distpy/tests/test_wireguard.py`:
- **Layering:** precedence and the override allowlist.
- **Argument validation:** for example, the 18-character name and a CIDR with host bits set are rejected.
- **Plan shape:**
  - Mack's order is tunnel → switch → SMB path → SMB.
  - Profile AllowedIPs reach the arguments.
  - Windows manages the tunnel and switches with UAC elevation; Linux is UNSUPPORTED.
  - Only the profile's own OS's requirements join the closure.
- **Bundle contents.**
- **The real `endpoint-switch.sh` under Git Bash with fake `wg`/`dig`/`route`/`scutil`/`ping`:**
  - LAN answer → direct, recorded
  - public answer already matching → no change
  - LAN answer without a ping → relay
  - DNS failure → no change
  - a utun default route is refused
  - cooldown
  - direct verification fails → relay
  - every candidate fails → error
  - multiple peers → refused
  - tunnel not running → exit 2
  - `--diagnostic` writes nothing
- **macOS consumer verify paths under a temp root** (`MCFG_TEST_ROOT`, used by tests only; a fake `stat` supplies modes because Git Bash ignores `chmod` on NTFS):
  - fresh machine
  - legacy migration offer
  - converged
  - settings changed → MISSING
  - unloaded → MISSING
  - unmanaged or loose permissions → DRIFT
  - foreign plist → DRIFT
  - switch daemon states
  - plist determinism
- **SMB readiness snapshot:** fresh, stale, handshake too old, wrong interface.
- **Windows wiring:** named parameters, and the installer and verify building the same task argument string.

### Test record

| Date | OS | Ran | Result |
|---|---|---|---|
| 2026-12-25 | Windows 11 x64, Windows PowerShell 5.1 and Git Bash | WireGuard, partial builds, builder, unattended, Windows adapter, eight guarded consumer tests including the in-memory login task and legacy migration; catalog validator. A temporary offline laptop build had four verified WireGuard PowerShell files and no JavaScript launcher. Its read-only check identified the installed legacy task. | 219 passed, one POSIX permissions test skipped; validator passed (131 configurations). No elevated install, sign-in or live tray notification tested. |
| 2026-12-10 | Windows 11 build 26200 (build PC, unelevated, PowerShell 5.1) | Windows tunnel consumer and task visibility: full suite; `verify` against this PC's hidden task (read-only) now says it is hidden instead of absent. The changed installer was not run | 197 tests OK (1 skipped); validator PASS |
| 2026-12-10 | macOS (Mack) | After the folder fix: tunnel, endpoint switch CONVERGED; no handshake (0 B received) until the operator corrected the client public key in the server's `wg1.conf` | Fixed on the server side |
| 2026-12-10 | Windows 11 (build venv, Git Bash) | Client-key record: verify match/drift, apply records the key, apply refuses a config key that differs from the record, missing config with a record refuses re-enrollment, snapshot carries `public_key`; full suite | 133 tests OK (1 skipped) |
| 2026-12-09 | Windows 11 (build venv, Git Bash) | Support-folder modes: migrate→apply→verify round trip in the fake root (asserts the explicit `install -d -m 755 …/MachineConfigs`); full suite; validator; `bash -n`. The root-only-folder message test needs POSIX permissions and was skipped on NTFS | 127 tests OK (1 skipped); validator PASS |
| 2026-12-09 | macOS (Mack), v0.1.10 over SSH | `--apply`: 1Password password sign-in worked; tunnel migrated and came up; verify then failed (root-only support folder), which led to the fix above | FAILED, fixed in the next bundle |
| 2026-12-09 | Windows 11 (Python 3.13, Git Bash, Windows PowerShell 5.1) | Full suite; `validate-data.py`; `bash -n` on every macOS script; PowerShell parser on the four Windows scripts; Python 3.9 syntax check; bundled Mack `--dry-run`; Windows switch consumer `verify` against this machine (read-only: MISSING, task not installed) | 112 tests OK; validator PASS |

**Needs validation on Mack:**
- real `launchctl bootstrap`/`print`
- wg-quick from `/etc/wireguard` at boot
- the `scutil --dns` parsing
- `wg set` on the utun
- a remote reboot coming back without a visit
