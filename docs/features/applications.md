# Applications

Select individual `package.*` IDs or a group below. Packages have no profile overrides. The catalog owns the provider, package identifier or manual installer URL, verification, and optional launch target.

**Manual** means follow the installer link in the catalog. **APT** installs only the explicitly selected missing package with sudo; it does not update package indexes or upgrade installed packages. If the package is unavailable in the configured apt sources, it is reported unresolved. **Store** uses WinGet's Microsoft Store source. **—** means there is no catalog route for that OS. See [app pinning](desktop-and-system.md#app-pins) for launch targets.

For packages without an automated runtime check, use [mcfg verify](mcfg.md#verify-packages-by-hand) after installation. Confirmations survive bundle updates. Apply rechecks package-manager registrations and trusts your confirmation for manual installers without an automated check, such as Wizard101.

On Linux, `package.onepassword-cli` configures 1Password's official signed APT
repository and installs only `1password-cli`. It requires network access and
sudo; it does not upgrade other packages.

`package.python3` requires Python 3.8 or newer. `package.restic` requires
Restic 0.14 or newer. The version constraints are verified during audit/apply;
Ubuntu 24.04 amd64 publishes Restic 0.16.4. If a selected apt source offers an
older Restic, MachineConfigs reports it unresolved and does not upgrade it
automatically.

`windows-base` manages `package.windows-terminal` on every Windows profile.
Apply installs Terminal if missing and upgrades versions below **1.22.11141.0**
for [tab color and reset support](../specs/terminal-tab-identity.md#escape-sequences).
Reopen Terminal after an update. Existing settings and pins stay in place.

## Chat, music and AI assistants

| Configuration ID | Windows | macOS | Linux |
|---|---|---|---|
| `package.chatgpt-classic` | Store | — | — |
| `package.discord` | WinGet | — | — |
| `package.opencode` | WinGet (desktop app; manual verification) | — | — |
| `package.spotify` | Store | — | — |

## Productivity and networking

| Configuration ID | Windows | macOS | Linux |
|---|---|---|---|
| `package.firefox` | WinGet | Homebrew | Manual |
| `package.localsend` | WinGet | Homebrew | — |
| `package.obsidian` | WinGet | Homebrew | Manual |
| `package.onepassword` | WinGet | Homebrew | Manual |
| `package.onepassword-cli` | WinGet | Homebrew | APT |
| `package.gnupg` | — | — | APT |
| `package.python3` | — | — | APT |
| `package.restic` | — | — | APT |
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
| `package.helm` | WinGet | Homebrew | Homebrew |
| `package.java-17` | WinGet | Manual | APT |
| `package.node-24` | WinGet | Homebrew | Homebrew |
| `package.opencode-cli` | WinGet (community package) | Homebrew | Homebrew |
| `package.python-3.13` | WinGet | Homebrew | Homebrew |
| `package.strawberry-perl` | WinGet | — | — |
| `package.uv` | WinGet | Homebrew | Homebrew |
| `package.visual-studio-build-tools` | WinGet | — | — |
| `package.vscode` | WinGet | Homebrew | Manual |
| `package.windows-terminal` | WinGet | — | — |
| `package.wsl-ubuntu` | Installs `Ubuntu` on [WSL 2](../specs/windows-target.md#wsl) and keeps it as the current user's default distribution. Run `wsl` once to create your Linux account. | — | — |
| `package.xcode` | — | Manual | — |

Select `dev` or `package.opencode-cli` for the OpenCode terminal client. MachineConfigs checks the package registration and runs `opencode --version`. Run `opencode` in a project to get started. Provider sign-in stays manual. The [Windows package mapping](../specs/windows-package-mappings.md#opencode-cli) uses the upstream binary.

Select [`opencode.agentconfigs`](opencode.md) separately for global instructions and skill discovery from the local extfd deployment.

## Creative and engineering

| Configuration ID | Windows | macOS | Linux |
|---|---|---|---|
| `package.anycubicslicernext` | Chocolatey | Manual | Manual |
| `package.audacity` | WinGet | Homebrew | APT |
| `package.blender` | WinGet | Homebrew | APT |
| `package.creality-print` | WinGet | Manual | — |
| `package.freecad` | WinGet | Homebrew | Manual |
| `package.miktex` | WinGet | Manual | Manual |
| `package.paintdotnet` | WinGet (Paint.NET; manual verification) | — | — |
| `package.unity-hub` | WinGet | Manual | Manual |

## Gaming

| Configuration ID | Windows | macOS | Linux |
|---|---|---|---|
| `package.epic-games-launcher` | WinGet | Manual | Manual |
| `package.minecraft-launcher` | WinGet | Manual | Manual |
| `package.prism-launcher` | WinGet | Homebrew | APT |
| `package.roblox` | Click Install in [Roblox - Windows](https://apps.microsoft.com/detail/9pmf91n3lz3m). MachineConfigs checks the Store app registration automatically. | Manual | — |
| `package.steam` | WinGet | Homebrew | APT |
| `package.ubisoft-connect` | WinGet | — | — |
| `package.wizard101` | Manual | Manual | — |

## Hardware and streaming

| Configuration ID | Windows | macOS | Linux |
|---|---|---|---|
| `package.amd-software` | Manual | — | Manual |
| `package.elgato-4k-capture-utility` | WinGet | — | — |
| `package.elgato-stream-deck` | WinGet | Manual | — |
| `package.logitech-ghub` | WinGet | Manual | — |
| `package.nvidia-control-panel` | Store | — | — |
| `package.signalrgb` | WinGet | — | Manual |
| `package.streamlabs` | WinGet | Manual | — |

## Package groups

Expanded groups are separate selections; select the base group too if you want both. See the [group catalog](../../catalog/groups/packages.yaml) for exact membership.

| Group | Includes |
|---|---|
| `ai-assistants` | ChatGPT Classic and OpenCode Desktop |
| `chat-media` | Discord and Spotify |
| `core` | 1Password, its CLI, Firefox, and LocalSend |
| `core-expanded` | Obsidian |
| `dev` | Git, VS Code, Node.js 24, OpenCode CLI, Python 3.13, and uv |
| `dev-expanded` | AWS CLI, Docker Desktop, Helm, CMake, Java 17, and .NET SDK 8 |
| `win-dev` | Visual Studio Build Tools, WSL Ubuntu, Unity Hub, MiKTeX, and Strawberry Perl |
| `win-essentials` | Chocolatey |
| `win-utils` | Logitech G HUB, SignalRGB, AMD Software, and NVIDIA Control Panel |
| `3d-printing` | Creality Print and Anycubic Slicer Next |
| `engineering-cad` | FreeCAD, Blender, and Audacity |
| `gaming` | Steam and Epic Games Launcher |
| `gaming-expanded` | Prism Launcher, Roblox, and Wizard101 |
| `game-clients` | Steam, Epic Games Launcher, Minecraft Launcher, Ubisoft Connect, Prism Launcher, Roblox, and Wizard101 |
| `homelab-administration` | AWS CLI, Helm, WireGuard, and Wireshark |
| `kubernetes-infrastructure` | Helm and AWS CLI |
| `remote-access` | RustDesk and WireGuard |
| `streaming-recording` | Streamlabs, Elgato Stream Deck, and Elgato 4K Capture Utility |
