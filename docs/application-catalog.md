# Package catalog

Applications installed by package managers are configurations of kind
`package`, with stable `package.*` IDs. Package collections live in
`catalog/configs/packages/`; feature-specific packages can live with their
related configurations. See the [user-facing package list](features/applications.md).
Profiles never contain provider-specific package IDs.

Each OS block states `kind: package`, `provider` and `package`; a manual
install instead uses `provider: manual` and an HTTPS `url`.
Optional `verify:` contains read-only command/files plus evidence/note.
Optional `launch:` supplies a Dock/taskbar/Start target.
See [Catalog format](specs/catalog-format.md).

An absent OS block means no install route is known. Selecting it fails the
build and suggests `configuration_excludes`. This does not assert universal
unavailability. Mappings still need authoritative provider/vendor evidence.
An installed package without an automated check remains MANUAL for review.

Groups in `catalog/groups/*.yaml` can mix packages and other configurations.
Profiles select `configuration_groups`, add `configuration_includes` and
remove `configuration_excludes`; exclusions win. Every prerequisite is
explicit in the OS block's `requires` list. Chocolatey packages require
`package.chocolatey`, which is installed through winget.

Linux `provider: apt` mappings were checked against Ubuntu 26.04 LTS
(Resolute); [Ubuntu mapping caveats](specs/ubuntu-apt-mappings.md) still apply,
including archive-component availability and probe-only APT support.
[Windows mappings](specs/windows-package-mappings.md) document exact IDs
and source checks. Migration does not revalidate upstream availability.
Imported inventory is evidence, not automatic selection for any machine.
