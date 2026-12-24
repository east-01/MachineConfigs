# Trusted SSH host keys

**Decision (operator, 2026-12-16):** the host keys of talos and golth come
from 1Password, so a reset machine doesn't ask anyone to trust them again.
Implemented for Windows; not yet run against the vault.

## The item

The operator creates it by hand; the runner only reads it.

- Vault `MachineConfigs`, item `ssh_known_hosts`, text field `content`.
- `known_hosts` lines: `host[,host] type public-key`. A fingerprint is not
  enough: ssh needs the whole public key.
- List every name and address a connection can use. ssh looks a key up by the
  effective `HostName`, which for golth is `192.168.8.12` on the LAN and
  `10.13.0.12` through the tunnel (Unison's `sshconfig` chooses), and for
  talos `192.168.8.10` or `10.13.0.10`.
- Take keys from a source that is already trusted, and compare fingerprints
  with the server's own
  (`ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub` there). A network scan
  alone proves nothing about who answered.

## Behavior

`ssh.known_hosts` (kind `ssh-known-hosts`) requires `onepassword.session`, so
it runs in stage 2. `unison.unattended` requires it on Windows.

| State | Apply | Verify (reads no vault) |
|---|---|---|
| Key absent | Appends it; existing lines are kept | MISSING if a recorded line is gone |
| Same key present, plain or hashed | Nothing | CONVERGED |
| Different key of that type for that host, or the key is revoked | DRIFT, changes nothing | DRIFT |
| Markers, wildcards, hashes, fingerprints or damaged keys in the item | Unresolved, changes nothing | - |

A changed key is never replaced automatically: it is also what an
impersonated server looks like. After rebuilding a server, update the item
and remove the old line with `ssh-keygen -R <host>` on each machine.

Removing a line from the item doesn't untrust it on machines that have it.

## Test record

| Date | OS | Ran | Not run |
|---|---|---|---|
| 2026-12-16 | Windows 11 build 26200 | `distpy/tests/test_known_hosts.py`: the real consumer with a fake `op` in a temporary profile, and real `ssh-keygen -F` on its output | The real vault; a reset machine |
