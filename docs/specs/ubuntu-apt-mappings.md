# Ubuntu Desktop APT mappings

**Target:** Ubuntu Desktop 26.04 LTS (Resolute Raccoon), the current Ubuntu LTS release as of 2026-12-09. These mappings are for Ubuntu's own APT archive, not a generic claim that the package works on every Debian-based distribution. Package existence was checked against Canonical's Resolute package index.

The [package-kind migration](package-kind-migration.md) represents these as
configuration IDs `package.<logical-id>` with
`linux: {kind: package, provider: apt, package: <archive-name>}`.
The historical IDs below are the suffixes of those configuration IDs.
Optional verification belongs inline under `verify:` without a status.
Absent OS blocks mean no known install route, not a research-state record.
This representation change does not revalidate provider availability.

```yaml
configurations:
  package.git:
    linux:
      kind: package
      provider: apt
      package: git
```

| Application ID | APT package | Ubuntu section | Canonical package record |
|---|---|---|---|
| `audacity` | `audacity` | Universe | [audacity](https://packages.ubuntu.com/resolute/audacity) |
| `aws-cli` | `awscli` | Universe | [awscli](https://packages.ubuntu.com/resolute/awscli) |
| `blender` | `blender` | Universe | [blender](https://packages.ubuntu.com/resolute/blender) |
| `cmake` | `cmake` | Main | [cmake](https://packages.ubuntu.com/resolute/cmake) |
| `git` | `git` | Main | [git](https://packages.ubuntu.com/resolute/git) |
| `graphviz` | `graphviz` | Universe | [graphviz](https://packages.ubuntu.com/resolute/graphviz) |
| `java-17` | `openjdk-17-jdk` | Universe | [openjdk-17-jdk](https://packages.ubuntu.com/resolute/openjdk-17-jdk) |
| `prism-launcher` | `prismlauncher` | Multiverse | [prismlauncher](https://packages.ubuntu.com/resolute/prismlauncher) |
| `steam` | `steam-installer` | Multiverse | [steam-installer](https://packages.ubuntu.com/resolute/steam-installer) |
| `unison` | `unison` | Universe | [unison](https://packages.ubuntu.com/resolute/unison) |
| `wireguard` | `wireguard` | Universe | [wireguard](https://packages.ubuntu.com/resolute/wireguard) |
| `wireshark` | `wireshark` | Universe | [wireshark](https://packages.ubuntu.com/resolute/wireshark) |

Ubuntu Desktop installations normally provide the Ubuntu archive and enable Universe; Multiverse availability should be checked in Software & Updates or the configured APT sources. Installing from APT uses Ubuntu-maintained builds and release cadence, which can differ from upstream downloads.

APT mappings are deliberately not used when the archive package is an unsuitable substitute or needs repository setup that the catalog cannot currently describe. For example, Resolute's `nodejs` is version 22, not the catalog's Node.js 24 target; Resolute's `python3` is 3.14, not the Python 3.13 target; and the Ubuntu `arduino` package is the older 1.8.19 IDE, not Arduino IDE 2. These keep their official manual-install routes. Ubuntu's `chromium-browser` is a transitional package that installs the Snap, so it is not treated as an APT-native package target. Apps needing third-party repositories or non-APT formats retain their vendor installation page until repository setup can be represented and verified explicitly.

This is catalog research only. It does not enable archive components, add repositories, run `apt update`, or install packages. A future package executor must validate OS/release/architecture, check component availability, and report missing prerequisites rather than assume resolution.

## Migration test record

Unison rechecked 2026-12-13 against Canonical's Resolute index:
2.53+1build1 (depends on `unison-2.53`), above the 2.52.0 floor. Ubuntu 22.04's
2.51.5 is too old. APT remains probe-only. No Linux installation was run.
See [Unison evidence/test record](unison.md).

2026-12-13, Windows 11 build 26200, Python 3.13 build venv:
catalog/profile validation and builder/runner unit tests passed for the new
package representation. See the [integration record](package-kind-migration.md#test-record).
No Ubuntu archive lookup or APT installation was run; APT remains probe-only.
