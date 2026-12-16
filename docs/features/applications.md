# Applications

Select individual `package.*` IDs or a group below. Packages have no profile overrides. The catalog owns the provider, package identifier or manual installer URL, verification, and optional launch target.

**Manual** means follow the installer link in the catalog. **APT** checks for an installed package; install it manually if missing. **Store** uses WinGet's Microsoft Store source. **—** means there is no catalog route for that OS. See [app pinning](desktop-and-system.md#app-pins) for launch targets.

## Productivity and networking

| Configuration ID | Windows | macOS | Linux |
|---|---|---|---|
| `package.chrome` | WinGet | Homebrew | Manual |
| `package.firefox` | WinGet | Homebrew | Manual |
| `package.obsidian` | WinGet | Homebrew | Manual |
| `package.onepassword` | WinGet | Homebrew | Manual |
| `package.onepassword-cli` | WinGet | Homebrew | Manual |
| `package.rustdesk` | Chocolatey | Homebrew | Manual |
| `package.wireguard` | WinGet | Manual | APT |
| `package.wireguard-tools` | — | Homebrew | APT |
| `package.wireshark` | WinGet | Homebrew | APT |
| `package.unison` | WinGet | Homebrew | APT |

See [access and networking](access-and-networking.md) and [file sync](file-sync.md) to configure the installed tools.

## Development tools

| Configuration ID | Windows | macOS | Linux |
|---|---|---|---|
| `package.aws-cli` | WinGet | Homebrew | APT |
| `package.chocolatey` | WinGet | — | — |
| `package.cmake` | WinGet | Homebrew | APT |
| `package.docker-desktop` | WinGet | Homebrew | Manual |
| `package.dotnet-sdk-8` | WinGet | Manual | Manual |
| `package.git` | WinGet | Homebrew | APT |
| `package.graphviz` | WinGet | Homebrew | APT |
| `package.helm` | WinGet | Homebrew | Homebrew |
| `package.java-17` | WinGet | Manual | APT |
| `package.minikube` | WinGet | Homebrew | Homebrew |
| `package.node-24` | WinGet | Homebrew | Homebrew |
| `package.python-3.13` | WinGet | Homebrew | Homebrew |
| `package.strawberry-perl` | WinGet | — | — |
| `package.uv` | WinGet | Homebrew | Homebrew |
| `package.visual-studio-build-tools` | WinGet | — | — |
| `package.vscode` | WinGet | Homebrew | Manual |
| `package.wsl-ubuntu` | WinGet | — | — |
| `package.xcode` | — | Manual | — |

## Creative and engineering

| Configuration ID | Windows | macOS | Linux |
|---|---|---|---|
| `package.anycubicslicernext` | Chocolatey | Manual | Manual |
| `package.arduino-ide` | WinGet | Manual | Manual |
| `package.audacity` | WinGet | Homebrew | APT |
| `package.blender` | WinGet | Homebrew | APT |
| `package.creality-print` | WinGet | Manual | — |
| `package.freecad` | WinGet | Homebrew | Manual |
| `package.miktex` | WinGet | Manual | Manual |
| `package.orcaslicer` | WinGet | Manual | Manual |
| `package.unity-hub` | WinGet | Manual | Manual |

## Gaming

| Configuration ID | Windows | macOS | Linux |
|---|---|---|---|
| `package.epic-games-launcher` | WinGet | Manual | Manual |
| `package.minecraft-launcher` | WinGet | Manual | Manual |
| `package.prism-launcher` | WinGet | Homebrew | APT |
| `package.roblox` | WinGet | Manual | — |
| `package.steam` | WinGet | Homebrew | APT |
| `package.ubisoft-connect` | WinGet | — | — |
| `package.wizard101` | Manual | Manual | — |

## Hardware and streaming

| Configuration ID | Windows | macOS | Linux |
|---|---|---|---|
| `package.amd-software` | Manual | — | Manual |
| `package.armoury-crate` | Manual | — | — |
| `package.corsair-icue` | WinGet | Manual | — |
| `package.elgato-4k-capture-utility` | WinGet | — | — |
| `package.elgato-stream-deck` | WinGet | Manual | — |
| `package.logitech-ghub` | WinGet | Manual | — |
| `package.logitech-options-plus` | WinGet | Manual | — |
| `package.nvidia-control-panel` | Store | — | — |
| `package.nzxt-cam` | WinGet | — | — |
| `package.signalrgb` | WinGet | — | Manual |
| `package.streamlabs` | WinGet | Manual | — |

## Package groups

Expanded groups are separate selections; select the base group too if you want both. See the [group catalog](../../catalog/groups/packages.yaml) for exact membership.

| Group | Includes |
|---|---|
| `core` | 1Password, its CLI, and Firefox |
| `core-expanded` | Obsidian |
| `dev` | Git, VS Code, Node.js 24, Python 3.13, and uv |
| `dev-expanded` | AWS CLI, Docker Desktop, Helm, CMake, Graphviz, Java 17, and .NET SDK 8 |
| `win-dev` | Visual Studio Build Tools, WSL Ubuntu, Arduino IDE, Unity Hub, MiKTeX, and Strawberry Perl |
| `win-essentials` | Chocolatey |
| `win-utils` | Logitech G HUB, SignalRGB, AMD Software, and NVIDIA Control Panel |
| `3d-printing` | Creality Print, OrcaSlicer, and Anycubic Slicer Next |
| `engineering-cad` | FreeCAD, Blender, and Audacity |
| `gaming` | Steam and Epic Games Launcher |
| `gaming-expanded` | Prism Launcher, Roblox, and Wizard101 |
| `homelab-administration` | AWS CLI, Helm, Minikube, WireGuard, and Wireshark |
| `kubernetes-infrastructure` | Helm, Minikube, and AWS CLI |
| `remote-access` | RustDesk and WireGuard |
| `streaming-recording` | Streamlabs, Elgato Stream Deck, and Elgato 4K Capture Utility |
