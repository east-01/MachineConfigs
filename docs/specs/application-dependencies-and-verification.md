# Application dependencies and verification gates

## Goal

Applications and configuration consumers declare prerequisites rather than relying on profile-specific installer switches. A consumer must not run when a declared application, configuration, or runtime readiness dependency is missing, unsupported, or failed.

## Dependency schema

**Superseded:** the separate application dependency model, `depends_on`,
`requires_configurations`, and structured application/configuration/readiness
requirements are replaced by the [package-kind migration](package-kind-migration.md).
Every OS block declares one list of catalog IDs:

```yaml
configurations:
  onepassword.session:
    macos:
      kind: onepassword-session
      requires: [package.onepassword-cli]
  package.onepassword-cli:
    macos:
      kind: package
      provider: homebrew-cask
      package: 1password-cli
      requires: [package.onepassword]
```

Configuration requirements are platform-specific because consumer support and runtime checks differ by OS:

```yaml
configurations:
  smb.storage:
    macos:
      kind: smb-share-mount
      requires: [onepassword.session, package.wireguard-tools,
                 wireguard.talos-tunnel, wireguard.smb-path]
```

`requires` expands one transitive closure and reports selection reasons.
Unknown IDs, cycles, excluded requirements and missing same-OS definitions
are build errors. There are no implied requirements: secret readers must
directly require `onepassword.session`, and Chocolatey blocks must require
`package.chocolatey`; the validator enforces both. A session token is given
only to direct session dependents, never every member of a kind.

Readiness checks are named, typed catalog entries, not arbitrary shell commands embedded in profile data:

```yaml
configurations:
  wireguard.smb-path:
    macos:
      kind: wireguard-path
      tunnel: wireguard.talos-tunnel   # name comes from the tunnel entry
      requires: [package.wireguard-tools, wireguard.talos-tunnel, wireguard.endpoint-switch]
      target:
        host: 10.13.0.12
        tcp_port: 445
      handshake_max_age_seconds: 180
```

The readiness checker is implemented by the platform consumer. Unsupported checks fail closed and are reported unresolved; they are never considered passed based on app presence alone.

## Execution model

Superseded by [Execution pool, audit and apply](execution-pool-and-audit.md). The separate install/verify/apply stages are replaced by one dependency-ordered pool of application, configuration and readiness nodes:

1. **Dry run:** Display the pool in execution order with prerequisites, unsupported mappings and manual items. Do not install, probe the network, or retrieve secrets.
2. **Audit:** Read-only probe of every node, including live readiness (handshake, route, TCP 445, 1Password session) but never secret values.
3. **Apply:** Walk the pool in order. Each node is re-probed immediately before mutation, and a node whose prerequisites are not satisfied is BLOCKED (no secret retrieval or side effects). Install only missing selected apps; never upgrade all packages or remove unmanaged applications. Each node is re-verified after it is applied; earlier verification is never treated as permanent proof of live readiness.

The existing USB archive installer only verifies and extracts a bundle. It must not have special 1Password installation behavior. The old `install_1password_prerequisites` profile flag is removed. Secret-backed consumers declare 1Password app/CLI prerequisites so profiles without those consumers do not acquire them implicitly.

## WireGuard and SMB requirements

The `smb.storage` consumer targets Mack's actual share endpoint `10.13.0.12:445`; do not copy the unrelated `10.8.0.10:445` default from the legacy Windows diagnostic. Before reading SMB credentials or changing Keychain, LaunchAgent, or mount state, readiness must establish:

- The intended CLI-managed WireGuard tunnel is active and inspectable through `wg`.
- A peer has a handshake no older than the configured maximum (initial value: 180 seconds).
- The route to `10.13.0.12` uses the WireGuard interface.
- TCP 445 at `10.13.0.12` is reachable over that route.

The TCP probe does not authenticate to SMB or mount the share. Failure of any check blocks the SMB consumer and is reported unresolved.

`Test-WireGuardClient.ps1` in the legacy Windows scripts is a reference for service/adapter, handshake, route, and TCP checks. Endpoint switching (the origin of `Install-WireGuardEndpointTask.ps1` and `Set-WireGuardEndpoint.ps1`) is now implemented for macOS and Windows; see [WireGuard tunnel and endpoint switching](wireguard-endpoint-switching.md).

Before relying on the macOS handshake check, prove that the selected macOS WireGuard implementation exposes active peer state through a supported mechanism. The old PowerShell verifier is Windows-specific. If peer state, tunnel identity, or handshake freshness cannot be reliably determined on macOS, report the check unsupported and block SMB; `wg --version` alone is not readiness.

## Tunnel enrollment walkthrough

For macOS, use the command-line implementation (`wireguard-tools` / `wg-quick`) and do not require the GUI app. The walkthrough obtains the server public key by a 1Password reference, keeps the generated client private key local, displays only the client public key for server registration, and prompts for the assigned client address. The endpoint host and AllowedIPs are catalog data (AllowedIPs overridable per profile), no longer prompted; the tunnel lives root-owned in `/etc/wireguard` and comes up at boot. Activation follows explicit confirmation that the server peer was registered. Private keys must not be printed, logged, bundled, or committed. Details: [WireGuard tunnel and endpoint switching](wireguard-endpoint-switching.md).

The official GUI has no verified Homebrew cask mapping, but it is optional, explicitly excluded from Mack's profile, and outside the macOS SMB dependency chain. The targeted helper installs only the verified `wireguard-tools` formula. The CLI-based tunnel approach still requires a macOS verification spike against Mack before claiming active-tunnel/handshake support.

## Required tests

Tests must prove:

- Dependency closure, source/reason reporting, transitive application requirements, topological configuration order, cycle detection, unknown reference rejection, and exclusion conflicts.
- Dry run performs no installation, network probe, or secret access.
- SMB does not retrieve 1Password values or mutate Keychain/LaunchAgent/mount state when WireGuard is missing, inactive, stale, routed incorrectly, or TCP 445 is unreachable.
- Successful readiness permits the consumer to proceed; unsupported readiness blocks it with a clear unresolved result.
- Application verification is read-only and distinct from configuration verification.

## Current implementation status

The builder resolves all kinds into one `execution-plan.json` with bare
catalog IDs, explicit prerequisites and selection reasons. Apply attempts
eligible nodes, reports unresolved state and blocks transitive dependents;
the USB installer remains package-free. Secret readers require
`onepassword.session` → `package.onepassword-cli` → `package.onepassword`.
The macOS tunnel uses CLI tools; `package.wireguard` is excluded from Mack
and is not part of that chain. See the migration's integration test record.

Linux APT remains probe-only; the adapter also supports Homebrew formulae.
Windows installs through winget and Chocolatey; see [Windows target](windows-target.md).
Verification commands with shell operators are rejected at build time.
The macOS WireGuard mechanism still needs validation on Mack; off-target
tests do not establish live tunnel/handshake convergence.

## Migration test record

2026-12-13, Windows 11 build 26200, Python 3.13 build venv:
builder, runner and WireGuard unit suites and catalog/profile validation
passed. Exact commands, final totals and target-validation limitations are
in the [migration integration record](package-kind-migration.md#test-record).
