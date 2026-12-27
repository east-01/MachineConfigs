# Linux system configuration consumers

Linux configurations may manage a root-owned single file (`managed-file`), a
directory (`managed-directory`), a declared set of systemd unit files
(`systemd-units`), or service-template drop-ins (`systemd-dropins`). Sources are included in
the distribution bundle; deployment and audit do not read the source checkout.

## Privilege boundary

Ordinary probes run as the operator. Verification of `managed-file`,
`managed-directory`, `systemd-units`, and `systemd-dropins` uses `sudo -n`;
verification never prompts or mutates. Mutations use `sudo` for that individual
consumer, never for the MachineConfigs runner as a whole. Interactive runs may
prompt through sudo; non-interactive runs use `sudo -n` and report unavailable
authorization. An already-root invocation runs the operation directly.
Ordinary Linux configurations remain unprivileged.
The [approved Linux release](extfd.md#linux-approval) supplies the privileged
consumer and pinned content. A missing release or a mismatched manifest blocks
the operation. Privileged app activation and item import use the same boundary.

The 1Password session belongs to the operator process. `read_item_json` fetches
a complete item in that context and keeps it in memory.
`run_privileged_with_op_item` authenticates sudo before resolving/supplying the
JSON, then passes it only on stdin. Consumer output is suppressed for
secret-bearing operations.

## Managed files

Linux `managed-file` requires an external-file source, an absolute destination,
root ownership, and a four-digit octal mode (default `0644`; group/other write
bits are refused). extfd manages snapshots, baselines and verified backups
in system scope. Conflicting writes need consent bound to the inspected
content and metadata. Audit checks bytes and metadata read-only.

## systemd units

`systemd-units` receives a bundled directory and explicit unit filename list.
It installs units under `/etc/systemd/system` and reloads systemd after file
changes. A signed activation receipt records the set of deployed generations
and revisions after successful reload. Missing receipts are pending during
audit; apply retries interrupted or failed reloads. A current receipt avoids
reloading unchanged units and drop-ins. File deployment does not change
enablement or running state.

`managed-directory` requires a safe absolute Linux path and root:root ownership.
It creates missing directories using the declared mode and never removes
contents. By default it reconciles ownership and permissions. With
`preserve_permissions: true`, existing ownership and mode are preserved; an
absent directory is created root:root with the declared mode.

`systemd-dropins` receives a bundled source directory and explicit service
template list. It installs `machineconfigs-metrics.conf` below each
`<template>.d/` directory and reloads systemd after changes. The configuration
graph should require base units and provisioned directories before drop-ins,
then reconcile unit state after drop-ins.

`systemd-unit-state` independently reconciles persistent `enabled` and
`disabled` lists and starts explicitly listed `active` units. Unlisted units
are untouched. Audit verifies only requested persistent enablement. Runtime
activity is transient and reported separately; it is not treated as persistent
enablement. Disabling a unit does not stop an already-running unit.

Never schedule destructive operations merely by deploying a unit. Unit
activation is explicit configuration data; operators remain responsible for
reviewing the unit's effects.
