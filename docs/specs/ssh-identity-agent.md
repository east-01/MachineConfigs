# Windows SSH identity and agent

Windows Unison requires a locally installed keypair loaded into the current
user's OpenSSH Authentication Agent before `unison.unattended` probes its hub.

`ssh.identity` has profile options `mode` and `comment`. The comment is a
printable public-key label (up to 256 characters), such as `mulle@winvm`; it
does not affect authentication.

* `generate` creates an Ed25519 pair in the user's `.ssh` directory only if
  neither destination file exists. It prompts for the key passphrase, prints
  the public key for enrollment, and refuses partial or existing identities
  rather than replacing them.
* `existing` imports `<identity>` and `<identity>.pub` from the external
  `machine-secrets/<source_path>` directory. Identical installed files are
  retained; different files are never overwritten. The private key is
  sensitive deployment-bundle content in this mode; protect the bundle.

The `source_path` is profile-specific. For `winvm`, use
`sshkeys/winvm`; after first-time generation, register the public key on the
required devices, then place the pair in that directory and switch the profile
to `mode: existing` for redeploys. MachineConfigs copies a key into the external
secrets root only on `-Export` ([Export](export.md)).

`ssh.agent` enables/starts the Windows `ssh-agent` service using a focused UAC
operation where needed, then invokes `ssh-add` interactively. A passphrase is
prompted by OpenSSH and is never stored by MachineConfigs. If apply is
noninteractive or key unlocking fails, the check remains unresolved; downstream
Unison verification does not claim readiness.

Generating/importing installs a local identity only. It does not authorize the
public key on a hub or accept a host key. Those require explicit remote-side
authorization and host-key trust.
