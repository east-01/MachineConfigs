# Remote shutdown

Status: **implemented; shutdown confirmed on Ethan-Mini (2026-12-11)**. The
Windows consumer, its elevated step and the builder mapping are unit-tested with
fakes. On the Mini, apply converged, sshd offers the account only `publickey`,
and a key login from Talos shut the Mini down (manual steps 1 and 2). The
HomelabMCP `devices` service in the `mcp-devices` pod then shut it down with
`shutdown(confirm=true)` (2026-12-11): the key and pinned host key were
accepted from the pod's source address, the command was accepted and the Mini
stopped answering ICMP within 20 s. That run set `USER` for the exec because
the image's uid 10001 had no passwd entry, so asyncssh could not resolve a
local username; the image fix was pending at the time. A second cycle after
the pod moved to host networking (shutdown, then Wake-on-LAN from the pod)
brought the Mini down in 11 s and back in 40 s. Steps 3 to 5 are not
yet recorded. The `mini` test profile
(`profiles/mini.json`, whose `test_profile_for` lists `power.remote-shutdown`,
which exempts it from the `wireguard` and `windows-base` baseline in
`validate-data.py`) selects this configuration, plus the
[terminal tab identity](terminal-tab-identity.md) snippets that the same
machine tests; its prerequisites add OpenSSH Server, 1Password and the
1Password CLI, and the sign-in check.

## Purpose

Let a trusted automation shut a machine down over SSH and do nothing else. The
first caller is the HomelabMCP `devices` server (`device_shutdown`), which PEAT
reaches from the Talos cluster. That server connects as a fixed user with one
unencrypted private key and sends the fixed argv from its device registry.

The kind is `remote-shutdown`. It is Windows-only at first; macOS and Linux
stay UNSUPPORTED until they have consumers.

## Security model

The private key sits unencrypted in the cluster (a Kubernetes Secret mounted
into `mcp-devices`), so the design assumes it can leak and makes a leaked key
nearly useless:

- **One purpose.** sshd forces the shutdown command for the account
  (`ForceCommand`), whatever the client asks to run. No shell, terminal,
  port, agent or X11 forwarding, and no password login.
- **One account.** A dedicated local **standard** (non-administrator) user,
  `device-shutdown`. Administrators would read the machine-wide
  `administrators_authorized_keys` and could do anything; this account can
  only shut the machine down.
- **One place.** Its key line carries `from="..."` with the cluster's source
  addresses. Keys from elsewhere are refused.
- **No interactive use.** The account is denied local and Remote Desktop
  logon. Its password is random, set once, never stored or shown.
- **Secrets stay apart.** The private key lives only in the cluster's
  1Password vault, read by External Secrets. MachineConfigs reads only the
  **public** key, from vault `MachineConfigs`. A machine running MachineConfigs
  therefore never has access to the private key. Rotating the key means
  updating both items.
- **Key file not in the profile.** sshd reads the account's keys from
  `%ProgramData%\ssh\device-shutdown_authorized_keys` (SYSTEM and
  Administrators only, like `administrators_authorized_keys`), so the account
  needs no profile folder and cannot change its own keys.

## Catalog entry

```yaml
power.remote-shutdown:
  windows:
    kind: remote-shutdown
    account: device-shutdown
    allowed_from: ["10.13.0.0/24"]
    source:
      type: onepassword-field
      vault: MachineConfigs
      item: remote_shutdown
      field: public_key
    requires:
      applications: [onepassword-cli]
      configurations: [ssh.remote-login]
      readiness_checks: [onepassword.session]
```

- `account`: the local user to create. Must match the caller's
  `SSH_USERNAME` (HomelabMCP default `device-shutdown`). Catalog-owned.
- `allowed_from`: CIDRs or addresses for the key's `from=` option.
  Overridable per profile, because each network differs.
- `source`: a 1Password reference to **one** OpenSSH public key line. The
  value is fetched on the target, never bundled.
- The command is **not** a setting: the consumer always forces
  `%SystemRoot%\System32\shutdown.exe /s /t 0`. A different action is a new
  kind, not a catalog edit.
- `requires: ssh.remote-login` puts OpenSSH Server ahead of this node.

## Windows consumer

`platforms/windows/consumers/remote-shutdown.ps1`, with the elevated operation
`elevated/remote-shutdown.ps1` and shared helpers in `remote-shutdown-lib.ps1`. It follows the other consumers: `verify` never
reads 1Password or elevates, and `apply` elevates once, only when something
needs changing.

Apply, in order:

1. Check OpenSSH Server is installed (`ssh.remote-login` does that) and look
   for drift (below) before reading anything from 1Password.
2. Read the public key from 1Password; refuse anything but a single valid
   public-key line without options (reuse `Test-AuthorizedKeysText`).
3. If the account, block, key file and marker already match, stop: no
   elevation.
4. Elevated (the step re-checks everything and rebuilds the key line itself,
   refusing a request whose line it would not have built):
   1. Create the local user if missing: random 32-character password,
      password never expires, user cannot change it, member of `Users` only.
      An existing user of that name that is an administrator is **drift**:
      stop and report, never demote or reuse it.
   2. Grant the rights the forced command needs: `SeShutdownPrivilege` and
      `SeRemoteShutdownPrivilege` (see open questions). Grant
      `SeDenyInteractiveLogonRight` and `SeDenyRemoteInteractiveLogonRight`.
      Use the LSA API (`LsaAddAccountRights`), not a `secedit` round-trip that
      rewrites the whole policy.
   3. Write `device-shutdown_authorized_keys` with one line:
      `from="<allowed_from>",no-port-forwarding,no-agent-forwarding,no-X11-forwarding,no-pty <key>`,
      and protect it like the administrators key file (`Protect-ServerKeyFile`).
   4. Add a managed block at the **end** of `sshd_config` (Match blocks run to
      the end of the file), between `# BEGIN MachineConfigs remote-shutdown`
      and `# END ...` markers:
      ```
      Match User device-shutdown
          AuthorizedKeysFile __PROGRAMDATA__/ssh/device-shutdown_authorized_keys
          ForceCommand C:\Windows\System32\shutdown.exe /s /t 0
          PasswordAuthentication no
          AuthenticationMethods publickey
          PermitTTY no
          AllowTcpForwarding no
          AllowAgentForwarding no
          X11Forwarding no
      ```
      The new file is first written beside the old one and tested with
      `sshd -t -f`; if sshd rejects it, nothing is changed (this runs before
      the account or key file are touched). Then it is written in place (so
      it keeps its permissions) with a backup at
      `sshd_config.machineconfigs-backup`, and `sshd` restarts. If the
      restart fails, the old file is restored and `sshd` started again. An
      unchanged file does not restart `sshd`.
   5. Hide the account from the sign-in screen
      (`Winlogon\SpecialAccounts\UserList`, value 0).
   6. Record a marker (hash of the key line and `sshd_config` block, file sizes
      and times) for unelevated verification.

Verify (read-only, unelevated):

- the user exists, is enabled and is not an administrator;
- `sshd_config` contains the managed block unchanged (the file is readable
  by users);
- the key file and `sshd_config` match the marker (the key file itself is not
  readable without elevation, as for `ssh-authorized-keys`);
- the rights cannot be listed without elevation, so verify reports them as
  "set at last apply" from the marker.

Exit codes follow the consumer contract: 0 converged, 2 bad arguments, 4
missing or unresolved, 5 drift. Drift, which apply never repairs:

- the managed block was edited by hand (an earlier MachineConfigs version,
  recognised by the hash in the marker, is replaced instead);
- settings follow the block, so they would apply to this account only;
- the markers are missing, repeated or out of order;
- a link in place of the ssh folder, `sshd_config` or the key file;
- an administrator account with the configured name;
- the account is disabled (disabling it is a way to revoke; apply does not
  undo it).

Builder traits: `("windows", "remote-shutdown"): {"interactive": True,
"elevation": "uac-per-operation", "refresh_on_apply": True}` (the key lives in
1Password, so apply re-reads it). Its OS block directly requires
`onepassword.session`, granting run-scoped token access without a kind list.
The session requires `package.onepassword-cli`, which requires
`package.onepassword`. The only profile-overridable setting is `allowed_from`.

## Deselection and removal

Deselecting the configuration does not remove anything, as for other
consumers. Removal is a documented manual step:

1. Delete the managed block from `sshd_config` and restart `sshd`.
2. Delete `%ProgramData%\ssh\device-shutdown_authorized_keys`.
3. Remove the `device-shutdown` user (`Remove-LocalUser device-shutdown`).

Revoking only the key (step 2) is enough to stop remote shutdown at once.

## Callers outside this repository

- **ManifestsTalos** `manifests/mcp-devices`: an ExternalSecret reads the
  private key (and only it) into `/run/credentials/ssh_key` (mode 0400), a
  ConfigMap holds the pinned host key at `/etc/mcp-devices/known_hosts`, and
  the device's `actions.shutdown.enabled` turns true only after the manual
  test below.
- The host key is read on the Mini itself
  (`%ProgramData%\ssh\ssh_host_ed25519_key.pub`), not with `ssh-keyscan`.
- HomelabMCP uses one key for every device today (`credential_ref` is not
  read). Enable only the Mini until per-device keys exist.

## Test plan

Automated (`distpy/tests/test_windows_consumers.py`, faking `op`, the
local account cmdlets, LSA, the registry and `sshd`; `test_windows.py` for the
plan): verify states, install then idempotent re-apply without a second
restart, apply without elevation when nothing changed, key and settings
changes detected, hand-edit/trailing-settings/marker drift (no 1Password read),
`sshd -t` rejection and restart failure leaving the old `sshd_config`, one
plain key only, and the elevated step refusing a key line it did not build.
Not covered: link refusal and the real LSA call (compiled, never run).

Manual, on the Mini, before enabling the action in ManifestsTalos:

1. `--apply` the `mini` bundle; `--audit` reports converged.
2. From an allowed address, `ssh -i <key> device-shutdown@Ethan-Mini whoami`
   shuts the Mini down instead of running `whoami`.
3. From another address, the same key is refused.
4. A request for a terminal, port forward or agent forward is refused.
5. `device-shutdown` cannot sign in at the console or over Remote Desktop.

**Key only (2026-12-11).** The first block had only `PasswordAuthentication no`.
On Ethan-Mini, sshd still offered `keyboard-interactive`, which asks for the
Windows password. `AuthenticationMethods publickey` closes that: `sshd -T` for
this account on OpenSSH for Windows 9.5p2 reports it alongside
`kbdinteractiveauthentication yes`, which it then never allows. A machine with
the earlier block is upgraded by the next apply (state `stale`); verify reports
it as MISSING, not drift.

## Open questions

- **Which shutdown right a forced command needs.** An SSH key logon is a
  network logon; `shutdown.exe` from that session may need
  `SeRemoteShutdownPrivilege` ("Force shutdown from a remote system") rather
  than, or as well as, `SeShutdownPrivilege`. The consumer grants both; the
  manual test should confirm which is needed so the other can be dropped.
- **Source address seen by the Mini.** Cluster nodes are `10.13.0.10` and
  `10.13.0.12`. Pod traffic to the LAN may arrive from a node address or a
  router address. `allowed_from` starts at `10.13.0.0/24`; if the manual test
  is refused, read the source address from the sshd log and adjust the profile.
  A wrong value fails closed. **Seen 2026-12-11:** an SSH login from Talos
  reached Ethan-Mini from Talos's LAN address `192.168.8.10` and was refused, as
  designed. `mini.json` now sets `allowed_from` to `10.13.0.0/24` plus
  `192.168.8.10`, and Talos's VPN address `10.8.0.10` for logins over the
  tunnel. Still open: the address a pod (rather than the Talos host)
  arrives from, and Golth's LAN address if `mcp-devices` can run there.
- **Windows OpenSSH version.** Settled without a version check: `sshd -t`
  rejects a block the installed sshd does not understand, and nothing changes.
- **Deny-logon rights and key logon.** Win32-OpenSSH logs key users on as a
  network logon, which the deny-interactive and deny-Remote-Desktop rights
  should not affect. Manual test step 2 confirms it; if the key is accepted
  but the session fails, these rights are the first suspect.
