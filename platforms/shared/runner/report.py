"""Render audit/apply results as text or JSON."""
from __future__ import annotations

import json
import os
import sys
from collections import Counter
from typing import Dict, List, Optional, Sequence

from .model import (
    BLOCKED, CONVERGED, DRIFT, FAILED, MANUAL, MISSING, PLANNED, SATISFIED,
    SKIPPED, STATUSES, UNSUPPORTED, WARNING, CONVERGED_STATES, NodeReport,
)

# 2: MANUAL items no longer block `converged`; they are listed in `manual_review`.
# 3: checks an audit left untested (`waived`) do not either; they are in `skipped`.
REPORT_SCHEMA_VERSION = 4
SECTIONS = (
    "Applications",
    "Readiness checks",
    "Configurations",
)
_COLORS = {
    CONVERGED: "32", WARNING: "33", MISSING: "33", DRIFT: "35", BLOCKED: "90",
    UNSUPPORTED: "90", MANUAL: "36", FAILED: "31", SKIPPED: "90", PLANNED: "36",
}


def is_converged(reports: Sequence[NodeReport]) -> bool:
    """Every automated node is in place; MANUAL items go to manual review.

    A MANUAL item that something depends on still prevents convergence: an
    absent manual install leaves its dependents BLOCKED. A check the audit
    left untested (waived) does not; a step skipped by --apply does.
    """
    return bool(reports) and all(
        report.status in CONVERGED_STATES or report.status == MANUAL or report.waived
        for report in reports)


def manual_review(reports: Sequence[NodeReport]) -> List[NodeReport]:
    """Items outside automation that an engineer checks or installs by hand."""
    return [report for report in reports if report.status == MANUAL]


def skipped(reports: Sequence[NodeReport]) -> List[NodeReport]:
    """Interactive checks this audit did not test."""
    return [report for report in reports if report.waived]


def warnings(reports: Sequence[NodeReport]) -> List[NodeReport]:
    return [report for report in reports if report.status == WARNING]


def root_causes(reports: Sequence[NodeReport]) -> List[NodeReport]:
    """Nodes that need an engineer, excluding those merely downstream of another.

    MANUAL and waived nodes are listed separately (see manual_review, skipped).
    """
    return [report for report in reports
            if report.status not in SATISFIED and not report.waived
            and report.status not in (BLOCKED, PLANNED, MANUAL)]


def build_document(mode: str, plan: dict, reports: Sequence[NodeReport],
                   facts: Dict[str, str], bundle: Dict[str, object],
                   unmanaged: Optional[List[str]], generated_at: str) -> dict:
    counts = Counter(report.status for report in reports)
    return {
        "schema_version": REPORT_SCHEMA_VERSION,
        "mode": mode,
        "profile": plan.get("profile"),
        "platform": plan.get("platform"),
        "generated_at_utc": generated_at,
        "bundle": bundle,
        "host": facts,
        "converged": is_converged(reports) if mode != "dry-run" else None,
        "summary": {status: counts[status] for status in STATUSES if counts[status]},
        "nodes": [report.as_dict() for report in reports],
        "root_causes": [report.id for report in root_causes(reports)],
        "warnings": [{"id": report.id, "detail": report.detail} for report in warnings(reports)],
        "manual_review": [{"id": report.id, "detail": report.detail, "present": report.present}
                          for report in manual_review(reports)],
        "skipped": [{"id": report.id, "detail": report.detail, "observed": report.observed}
                    for report in skipped(reports)],
        "unmanaged": unmanaged,
    }


def render_json(document: dict) -> str:
    return json.dumps(document, indent=2)


def _use_color(stream) -> bool:
    return hasattr(stream, "isatty") and stream.isatty() and not os.environ.get("NO_COLOR")


def render_text(document: dict, reports: Sequence[NodeReport], color: Optional[bool] = None) -> str:
    color = _use_color(sys.stdout) if color is None else color

    def paint(status: str) -> str:
        label = f"{status:<11}"
        return f"\033[{_COLORS.get(status, '0')}m{label}\033[0m" if color else label

    mode = document["mode"]
    title = {"dry-run": "Execution plan", "audit": "Audit", "apply": "Apply"}.get(mode, mode)
    bundle = document.get("bundle") or {}
    host = document.get("host") or {}
    lines = [
        f"MachineConfigs {title}: profile {document.get('profile')} ({document.get('platform')})",
        "Bundle: v{version}  revision {revision}{state}  built {built}".format(
            version=bundle.get("version") or "unknown",
            revision=(str(bundle.get("source_revision") or "unknown"))[:12],
            state=f" ({bundle['source_tree_state']})" if bundle.get("source_tree_state") else "",
            built=bundle.get("built_at_utc") or "unknown",
        ),
    ]
    if any(host.values()):
        lines.append("Host: " + "  ".join(f"{key} {value}" for key, value in host.items() if value))
    lines.extend([f"Generated: {document.get('generated_at_utc')}", ""])
    width = max((len(report.id) for report in reports), default=10) + 2
    show_action = mode == "apply"
    if mode == "dry-run":
        # Show the real execution order, with each node's prerequisites.
        lines.append("Execution order (each step runs only after its prerequisites are satisfied)")
        number_width = len(str(len(reports)))
        for index, item in enumerate(reports, 1):
            lines.append(f"  {index:>{number_width}}. {paint(item.status)} {item.id:<{width}} {item.detail}".rstrip())
            dependencies = item.node.get("depends_on", [])
            if dependencies:
                lines.append(f"  {'':>{number_width}}  {'':<11} {'':<{width}} after: {', '.join(dependencies)}")
        lines.append("")
    headings = list(dict.fromkeys([*SECTIONS, *(item.node.get("section", "Configurations") for item in reports)]))
    for heading in (() if mode == "dry-run" else headings):
        section = [report for report in reports if report.node.get("section", "Configurations") == heading]
        if not section:
            continue
        lines.append(heading)
        for report in section:
            detail = report.detail
            if report.observed and report.status == BLOCKED:
                detail += f"; observed {report.observed}"
            if show_action and report.action:
                detail += f"  [{report.action}]"
            lines.append(f"  {paint(report.status)} {report.id:<{width}} {detail}".rstrip())
        lines.append("")

    causes = root_causes(reports)
    if mode != "dry-run":
        lines.append("Needs attention (root causes; BLOCKED items clear when these do)")
        if causes:
            for report in causes:
                lines.append(f"  - {report.id} [{report.status}]: {report.detail}")
        else:
            lines.append("  (nothing)")
        lines.append("")
        review = manual_review(reports)
        if review:
            lines.append("Manual review (outside automation; check or install by hand)")
            lines.extend(f"  - {report.id}: {report.detail}" for report in review)
            lines.append("")
        untested = skipped(reports)
        if untested:
            lines.append("Skipped (not tested in this run)")
            lines.extend(f"  - {report.id}: {report.detail}; observed {report.observed}"
                         for report in untested)
            lines.append("")
        advisories = warnings(reports)
        if advisories:
            lines.append("Warnings (advisory; nothing is blocked)")
            lines.extend(f"  - {report.id}: {report.detail}" for report in advisories)
            lines.append("")
        unmanaged = document.get("unmanaged")
        lines.append("Unmanaged on this machine (informational; never changed)")
        if unmanaged is None:
            lines.append("  (inventory not available on this platform)")
        elif unmanaged:
            lines.extend(f"  - {item}" for item in unmanaged)
        else:
            lines.append("  (none)")
        lines.append("")

    summary = document.get("summary", {})
    lines.append("Summary: " + ", ".join(f"{count} {status}" for status, count in summary.items()))
    if mode == "dry-run":
        lines.append("Dry run only: nothing was probed, retrieved or changed.")
    elif document.get("converged"):
        notes = []
        untested_count = len(document.get("skipped") or [])
        if untested_count:
            notes.append(f"{untested_count} skipped check{'s' if untested_count != 1 else ''}")
        count = len(document.get("warnings") or [])
        if count:
            notes.append(f"{count} warning{'s' if count != 1 else ''}")
        count = len(document.get("manual_review") or [])
        if count:
            notes.append(f"{count} item{'s' if count != 1 else ''} for manual review")
        listed = " and ".join(filter(None, [", ".join(notes[:-1]), *notes[-1:]]))
        suffix = f", with {listed} above" if notes else ""
        every = "Every other automated node" if untested_count else "Every automated node"
        lines.append(f"Result: CONVERGED{suffix}. {every} is in place and verified.")
    else:
        lines.append("Result: NOT CONVERGED. See 'Needs attention' above.")
    return "\n".join(lines)
