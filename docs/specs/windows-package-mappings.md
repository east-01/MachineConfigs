# Windows package-manager mappings

**2026-12-25, Windows 11:** `winget show --id Roblox.Roblox --exact --source winget` identified a portable installer, and this machine had just that installer. The `msstore` source did not resolve the game. Use the [Roblox - Windows Store listing](https://apps.microsoft.com/detail/9pmf91n3lz3m) and verify its current-user package family from [Microsoft's catalog](https://displaycatalog.mp.microsoft.com/v7.0/products?bigIds=9PMF91N3LZ3M&market=US&languages=en-us). The old Store app has a different family. For [Ubuntu](windows-target.md#wsl), `wsl --list --online` and [Microsoft's distribution catalog](https://github.com/microsoft/WSL/blob/master/distributions/DistributionInfo.json) identify `Ubuntu` as the standard image. The separate WinGet app alone did not register a distribution.

Unison added/rechecked 2026-12-13: `winget show --id bcpierce00.unison --exact
--source winget` reports 2.54.0, portable zip, publisher Benjamin Pierce.
No installation performed; see [Unison design/test record](unison.md).

**Research date:** 2026-12-09. Windows package targets were checked against live WinGet source metadata using `winget show --id <ID> --exact --source winget`; Microsoft Store source targets were checked with `winget search --query "NVIDIA Control Panel" --source msstore`. Chocolatey entries were checked against the package pages and their approval/version records.

Use the package identifier exactly as listed. Catalog entries now use
`package.<logical-id>` under `configurations`, with `windows: {kind: package,
provider: winget, package: Exact.ID}`. The historical IDs in the research
table below are the suffixes of those configuration IDs. `provider: winget`
identifies the community source; `winget-msstore` selects Microsoft Store
through WinGet. Verification lives in the same OS block's `verify` (no
status); launch IDs live in `launch`. Chocolatey blocks explicitly require
`package.chocolatey` and have interactive, per-operation UAC traits.

```yaml
configurations:
  package.rustdesk:
    windows:
      kind: package
      provider: chocolatey
      package: rustdesk
      requires: [package.chocolatey]
```

Windows 10/11's App Installer supplies WinGet on supported systems; use
Microsoft's [installation documentation](https://learn.microsoft.com/en-us/windows/package-manager/winget/)
if absent. Use exact package IDs and the correct source; follow Store
authorization prompts. This migration changes serialization, not the
research date or evidence below.

New on 2026-12-16 (`winget search`/`show` on Ethan-Desktop): `chatgpt-classic`, `claude`, `discord`, `opencode` (OpenCode's desktop app; the CLI is `Anomaly.OpenCode`) and `spotify` (the Store edition installed there, not winget's `Spotify.Spotify`).

| Application ID | Provider | Exact package ID |
|---|---|---|
| `audacity` | `winget` | `Audacity.Audacity` |
| `aws-cli` | `winget` | `Amazon.AWSCLI` |
| `blender` | `winget` | `BlenderFoundation.Blender` |
| `chatgpt-classic` | `winget-msstore` | `9NT1R1C2HH7J` |
| `claude` | `winget` | `Anthropic.Claude` |
| `cmake` | `winget` | `Kitware.CMake` |
| `creality-print` | `winget` | `Creality.CrealityPrint` |
| `discord` | `winget` | `Discord.Discord` |
| `docker-desktop` | `winget` | `Docker.DockerDesktop` |
| `dotnet-sdk-8` | `winget` | `Microsoft.DotNet.SDK.8` |
| `elgato-4k-capture-utility` | `winget` | `Elgato.4KCaptureUtility` |
| `elgato-stream-deck` | `winget` | `Elgato.StreamDeck` |
| `epic-games-launcher` | `winget` | `EpicGames.EpicGamesLauncher` |
| `firefox` | `winget` | `Mozilla.Firefox` |
| `freecad` | `winget` | `FreeCAD.FreeCAD` |
| `git` | `winget` | `Git.Git` |
| `helm` | `winget` | `Helm.Helm` |
| `java-17` | `winget` | `Microsoft.OpenJDK.17` |
| `logitech-ghub` | `winget` | `Logitech.GHUB` |
| `miktex` | `winget` | `MiKTeX.MiKTeX` |
| `minecraft-launcher` | `winget` | `Mojang.MinecraftLauncher` |
| `node-24` | `winget` | `OpenJS.NodeJS.24` |
| `nvidia-control-panel` | `winget-msstore` | `9NF8H0H7WMLT` |
| `obsidian` | `winget` | `Obsidian.Obsidian` |
| `onepassword` | `winget` | `AgileBits.1Password` |
| `onepassword-cli` | `winget` | `AgileBits.1Password.CLI` |
| `opencode` | `winget` | `Anomaly.OpenCode.Desktop` |
| `opencode-cli` | `winget` | `Anomaly.OpenCode` |
| `prism-launcher` | `winget` | `PrismLauncher.PrismLauncher` |
| `python-3.13` | `winget` | `Python.Python.3.13` |
| `roblox` | Manual Store install, automatic registration check | `9PMF91N3LZ3M` |
| `signalrgb` | `winget` | `WhirlwindFX.SignalRgb` |
| `spotify` | `winget-msstore` | `9NCBCSZSJRSB` |
| `steam` | `winget` | `Valve.Steam` |
| `strawberry-perl` | `winget` | `StrawberryPerl.StrawberryPerl` |
| `streamlabs` | `winget` | `Streamlabs.Streamlabs` |
| `ubisoft-connect` | `winget` | `Ubisoft.Connect` |
| `unison` | `winget` | `bcpierce00.unison` |
| `unity-hub` | `winget` | `Unity.UnityHub` |
| `uv` | `winget` | `astral-sh.uv` |
| `visual-studio-build-tools` | `winget` | `Microsoft.VisualStudio.2022.BuildTools` |
| `vscode` | `winget` | `Microsoft.VisualStudioCode` |
| `wireguard` | `winget` | `WireGuard.WireGuard` |
| `wireshark` | `winget` | `WiresharkFoundation.Wireshark` |
| `wsl-ubuntu` | `wsl-distribution` | `Ubuntu` |

## OpenCode CLI

2026-12-25: `dev` selects `package.opencode-cli` on Desktop, Laptop, Mini, WinVM and Mack. OpenCode Desktop keeps its own ID, pins and manual confirmation. The CLI requires both package registration and a successful `opencode --version`. Account setup is outside the installer.

[OpenCode's installation guide](https://opencode.ai/docs/) lists standalone Windows binaries and says Windows package managers are unsupported. We use the community WinGet mapping for unattended installation. `winget show --id Anomaly.OpenCode --exact --source winget` and the [2.6.7 manifest](https://github.com/microsoft/winget-pkgs/blob/master/manifests/a/Anomaly/OpenCode/2.6.7/Anomaly.OpenCode.installer.yaml) identify the upstream release archive, its checksum, the portable `opencode.exe` and the `opencode` command. No elevation is requested.

The [Homebrew core formula](https://formulae.brew.sh/api/formula/opencode.json) provides the `opencode` executable and bottles for Apple silicon and Linux (2.5.1 at review). This keeps `dev` available on Linux without adding it to either server profile.

Validation on Windows 11 x64: 139 builder, Windows, unattended catalog, migration and partial-build tests passed. The validator accepted 132 configurations. All seven profile plans matched the intended selections. A live read-only laptop probe reported the CLI missing alongside an installed desktop app. No live installations or macOS/Linux runs were performed.

## Chocolatey Community Repository

Chocolatey is an additional Windows package manager, installed only when a selected application needs it. It comes from winget as `Chocolatey.Chocolatey` (checked with `winget show` on 2026-12-10); the vendor's own route is in the [official installation instructions](https://chocolatey.org/install). Community packages are maintainer-authored scripts: inspect package source and installation behavior before using them. These two packages were checked for recent approved releases and evidence that installers come from the upstream vendor:

| Application ID | Provider | Exact package ID | Evidence |
|---|---|---|---|
| `anycubicslicernext` | `chocolatey` | `anycubic-slicer-next` | [Approved 1.4.1.2 package](https://community.chocolatey.org/packages/anycubic-slicer-next); package script downloads the official Anycubic CDN installer and validates SHA-256. |
| `rustdesk` | `chocolatey` | `rustdesk` | [Approved 1.5.4 package](https://community.chocolatey.org/packages/rustdesk); package delegates to `rustdesk.install`. A newer 1.5.5 was pending approval on the research date. |

A missing package-manager mapping does not imply an application is unsupported; the application catalog retains its vendor install page where no suitable package was confirmed. Package IDs are not copied from imported inventory unless separately verified against provider data. The WinGet repository and Chocolatey Community Repository are community maintained; review publisher, installer URL, package scripts, and source metadata before use. This research records package availability only. Installation is described in [Windows target](windows-target.md#applications): only applications selected by a profile are installed, and selecting one accepts its license.

The 1Password CLI WinGet identifier was checked against the [Microsoft WinGet package manifest](https://github.com/microsoft/winget-pkgs/tree/master/manifests/a/AgileBits/1Password/CLI). The official 1Password CLI setup guide documents the WinGet installation route and `op --version` verification.

## Migration test record

2026-12-13, Windows 11 build 26200, Python 3.13 build venv:
catalog/profile validation and builder/Windows provider unit suites passed,
including explicit Chocolatey requirements and non-interactive skipping.
See the [integration record](package-kind-migration.md#test-record).
Provider calls are stubbed in unit tests; no packages were installed and
these tests do not refresh the research evidence above.
