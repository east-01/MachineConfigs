# Application dependencies and verification gates

## Goal

Applications and configuration consumers declare prerequisites rather than relying on profile-specific installer switches. A consumer must not run when a declared application, configuration, or runtime readiness dependency is missing, unsupported, or failed.

## Dependency schema

Application dependencies are logical application IDs and may be transitive:

```yaml
applications:
  onepassword-cli:
    depends_on:
      - onepassword
    macos: homebrew-cask@1password-cli
```

Configuration requirements are platform-specific because consumer support and runtime checks differ by OS:

```yaml
configurations:
  smb.storage:
    macos:
      kind: smb-share-mount
      requires:
        applications:
          - onepassword
          - onepassword-cli
          - wireguard-tools
        configurations:
          - wireguard.talos-tunnel
        readiness_checks:
          - wireguard.smb-path
```

`applications` and `configurations` expand the selected dependency closure. The build plan reports why each dependency is included. Explicit profile exclusions conflict with a required dependency and must fail resolution rather than silently dropping the prerequisite. Unknown references and cycles are build errors. Configuration dependencies determine apply order; each consumer's live gates are checked again immediately before its mutation.

Readiness checks are named, typed catalog entries, not arbitrary shell commands embedded in profile data:

```yaml
configurations:
  wireguard.smb-path:
    macos:
      kind: readiness-check
      tunnel: wireguard.talos-tunnel   # name comes from the tunnel entry
      target:
        host: 10.13.0.10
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

The `smb.storage` consumer targets Mack's actual share endpoint `10.13.0.10:445`; do not copy the unrelated `10.8.0.10:445` default from the legacy Windows diagnostic. Before reading SMB credentials or changing Keychain, LaunchAgent, or mount state, readiness must establish:

- The intended CLI-managed WireGuard tunnel is active and inspectable through `wg`.
- A peer has a handshake no older than the configured maximum (initial value: 180 seconds).
- The route to `10.13.0.10` uses the WireGuard interface.
- TCP 445 at `10.13.0.10` is reachable over that route.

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

The current implementation resolves configuration, readiness and app dependencies into one `execution-plan.json` with selection reasons. macOS `--apply` installs Homebrew targets and applies configurations in one dependency-ordered pass. It attempts every node whose prerequisites are satisfied, reports unsupported/manual/failed nodes, and blocks only their transitive dependents. The USB installer remains package-free. Secret-backed macOS configurations require `onepassword-cli`, which depends on the `onepassword` app. The macOS tunnel flow uses CLI tools only; the GUI WireGuard app is excluded from Mack and is not a dependency.

Linux application installation is not implemented (apt is probe-only). Windows installs through winget and Chocolatey; see [Windows target](windows-target.md). Verification commands requiring shell operators are reported unsupported by the safe argv-based runner. The macOS WireGuard tunnel/handshake mechanism has not been validated on Mack; treat live readiness as an unproven verification spike, not convergence. Tests cover dependency closure, partial installation continuation, transitive prerequisite verification, catalog validity, and dispatcher gates; macOS failure injection for every tunnel/readiness edge case remains outstanding.
