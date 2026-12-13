# Inventory reconciliation

Source export: `inventory/imports/apps.json` (WinGet schema 2.0; created 2026-12-09; 84 WinGet identifiers and one Store identifier, 85 total). It contains no credentials in inspected fields. The warning output was provided in the project request, not as an attached file; it is represented here as a warning-source summary and must not be treated as a second complete export.

## Rules and dispositions

| Disposition | Treatment |
|---|---|
| Managed package | User-facing app candidate; `package.<logical-id>` in configuration catalog; not automatically selected for Mack |
| Managed capability | WSL / Ubuntu is a Windows capability, not a cross-platform app |
| Hardware-specific requirement | Drivers, peripheral services and GPU utilities are host/hardware-specific |
| Dependency managed by another application | Runtime/framework packages remain dependent records, not standalone requests |
| Operating system component | Store, built-in apps, codecs and Windows shell components are not desired applications |
| Duplicate or alternate package representation | Duplicate display-name records reconcile to one logical item |
| Manual installation requirement | Requires verified vendor path or interactive installation |
| Pending administrator review | Ambiguous, machine-specific, or unresolved identity |

## Export-level normalization

The source inventory documentation lists 84 WinGet IDs and one Microsoft Store ID, with these historical dispositions: 44 managed-application candidates, 4 managed capabilities, 10 hardware-specific requirements, 21 dependencies, and 6 pending administrator review. The referenced `inventory/imports/` artifacts are not present in this checkout; their per-item rows and counts cannot be revalidated here. Candidate user apps now use `package.<logical-id>` IDs in `catalog/configs/packages-*.yaml`, not the old application catalog. For example `git` → `package.git`, `onepassword-cli` → `package.onepassword-cli`, `wireguard` → `package.wireguard`. Existing reconciliation dispositions remain evidence, not desired state, and no row implies machine selection. Retain capability, hardware, dependency, duplicate, manual and review dispositions rather than converting every imported item to a requested package.

## Warning reconciliation

The warning names are not all equivalent to a failed app install: many are OS components, dependencies, drivers, or services. Duplicates such as Photos and repeated .NET Native / handwriting / VC++ records represent one identity where clear. Preserve ambiguous names (for example `Remote for Windows version 2026.34`, `GLKVM`, `LocalSend MSIX Helper`) for administrator review. Discord requires license acceptance. RustDesk is a confirmed Mack requirement but was not available in the source at export time; this does not confirm its current Homebrew package mapping.

Warnings indicate absent source resolution, not universal platform unavailability. Unsupported Windows-only items should not be requested manually on macOS. Browser, Microsoft, Xbox, hardware driver, Windows utility and codec entries are not selected for Mack unless explicitly reviewed.

## Counts

The supplied warning text contains repeated entries and many packages absent from the export. It includes one license agreement case (Discord), not an installation failure. Exact warning count was not machine-counted from a standalone source file; the text needs preserving as a separate source artifact if byte-exact provenance is required.
