# Windows package-manager mappings

**Research date:** 2026-12-09. Windows package targets were checked against live WinGet source metadata using `winget show --id <ID> --exact --source winget`; Microsoft Store source targets were checked with `winget search --query "NVIDIA Control Panel" --source msstore`. Chocolatey entries were checked against the package pages and their approval/version records.

Use the package identifier exactly as listed. `winget@` identifies the community WinGet source. `winget-msstore@` identifies the Microsoft Store source accessed through WinGet; it is kept separate because IDs and source behavior differ. Windows 10/11's App Installer supplies WinGet on supported systems; use Microsoft's [WinGet installation documentation](https://learn.microsoft.com/en-us/windows/package-manager/winget/) if the client is absent. WinGet install commands should use `--exact`; Microsoft Store installs should additionally name `--source msstore` and follow any Store authorization prompts.

| Application ID | Provider | Exact package ID |
|---|---|---|
| `arduino-ide` | `winget` | `ArduinoSA.IDE.stable` |
| `audacity` | `winget` | `Audacity.Audacity` |
| `aws-cli` | `winget` | `Amazon.AWSCLI` |
| `blender` | `winget` | `BlenderFoundation.Blender` |
| `chrome` | `winget` | `Google.Chrome.EXE` |
| `cmake` | `winget` | `Kitware.CMake` |
| `corsair-icue` | `winget` | `Corsair.iCUE.5` |
| `creality-print` | `winget` | `Creality.CrealityPrint` |
| `docker-desktop` | `winget` | `Docker.DockerDesktop` |
| `dotnet-sdk-8` | `winget` | `Microsoft.DotNet.SDK.8` |
| `elgato-4k-capture-utility` | `winget` | `Elgato.4KCaptureUtility` |
| `elgato-stream-deck` | `winget` | `Elgato.StreamDeck` |
| `epic-games-launcher` | `winget` | `EpicGames.EpicGamesLauncher` |
| `firefox` | `winget` | `Mozilla.Firefox` |
| `freecad` | `winget` | `FreeCAD.FreeCAD` |
| `git` | `winget` | `Git.Git` |
| `graphviz` | `winget` | `Graphviz.Graphviz` |
| `helm` | `winget` | `Helm.Helm` |
| `java-17` | `winget` | `Microsoft.OpenJDK.17` |
| `logitech-ghub` | `winget` | `Logitech.GHUB` |
| `logitech-options-plus` | `winget` | `Logitech.OptionsPlus` |
| `miktex` | `winget` | `MiKTeX.MiKTeX` |
| `minecraft-launcher` | `winget` | `Mojang.MinecraftLauncher` |
| `minikube` | `winget` | `Kubernetes.minikube` |
| `node-24` | `winget` | `OpenJS.NodeJS.24` |
| `nvidia-control-panel` | `winget-msstore` | `9NF8H0H7WMLT` |
| `nzxt-cam` | `winget` | `NZXT.CAM` |
| `obsidian` | `winget` | `Obsidian.Obsidian` |
| `onepassword` | `winget` | `AgileBits.1Password` |
| `onepassword-cli` | `winget` | `AgileBits.1Password.CLI` |
| `orcaslicer` | `winget` | `SoftFever.OrcaSlicer` |
| `prism-launcher` | `winget` | `PrismLauncher.PrismLauncher` |
| `python-3.13` | `winget` | `Python.Python.3.13` |
| `roblox` | `winget` | `Roblox.Roblox` |
| `signalrgb` | `winget` | `WhirlwindFX.SignalRgb` |
| `steam` | `winget` | `Valve.Steam` |
| `strawberry-perl` | `winget` | `StrawberryPerl.StrawberryPerl` |
| `streamlabs` | `winget` | `Streamlabs.Streamlabs` |
| `ubisoft-connect` | `winget` | `Ubisoft.Connect` |
| `unity-hub` | `winget` | `Unity.UnityHub` |
| `uv` | `winget` | `astral-sh.uv` |
| `visual-studio-build-tools` | `winget` | `Microsoft.VisualStudio.2022.BuildTools` |
| `vscode` | `winget` | `Microsoft.VisualStudioCode` |
| `wireguard` | `winget` | `WireGuard.WireGuard` |
| `wireshark` | `winget` | `WiresharkFoundation.Wireshark` |
| `wsl-ubuntu` | `winget` | `Canonical.Ubuntu.2404` |

## Chocolatey Community Repository

Chocolatey is an additional Windows package manager, installed only when a selected application needs it. It comes from winget as `Chocolatey.Chocolatey` (checked with `winget show` on 2026-12-10); the vendor's own route is in the [official installation instructions](https://chocolatey.org/install). Community packages are maintainer-authored scripts: inspect package source and installation behavior before using them. These two packages were checked for recent approved releases and evidence that installers come from the upstream vendor:

| Application ID | Provider | Exact package ID | Evidence |
|---|---|---|---|
| `anycubicslicernext` | `chocolatey` | `anycubic-slicer-next` | [Approved 1.4.1.2 package](https://community.chocolatey.org/packages/anycubic-slicer-next); package script downloads the official Anycubic CDN installer and validates SHA-256. |
| `rustdesk` | `chocolatey` | `rustdesk` | [Approved 1.5.4 package](https://community.chocolatey.org/packages/rustdesk); package delegates to `rustdesk.install`. A newer 1.5.5 was pending approval on the research date. |

A missing package-manager mapping does not imply an application is unsupported; the application catalog retains its vendor install page where no suitable package was confirmed. Package IDs are not copied from imported inventory unless separately verified against provider data. The WinGet repository and Chocolatey Community Repository are community maintained; review publisher, installer URL, package scripts, and source metadata before use. This research records package availability only. Installation is described in [Windows target](windows-target.md#applications): only applications selected by a profile are installed, and selecting one accepts its license.

The 1Password CLI WinGet identifier was checked against the [Microsoft WinGet package manifest](https://github.com/microsoft/winget-pkgs/tree/master/manifests/a/AgileBits/1Password/CLI). The official 1Password CLI setup guide documents the WinGet installation route and `op --version` verification.
