"""Dependency-gated audit/apply loop over the execution pool."""
from __future__ import annotations

from typing import Callable, Dict, List, Optional, Sequence

from .model import (
    BLOCKED, CONVERGED, DRIFT, FAILED, MANUAL, MISSING, PLANNED, SATISFIED,
    SKIPPED, UNSUPPORTED, WARNING, NodeReport, Result,
)

Log = Callable[[str], None]
# Ask the operator about an untested check: True = test it now, False = skip.
Ask = Callable[[dict, Result], bool]


def _safe_probe(adapter, node: dict) -> Result:
    try:
        result = adapter.probe(node)
    except Exception as error:  # an adapter bug must not abort the whole pool
        result = Result(FAILED, f"probe error: {error}")
    # An advisory node can only ever warn; it must never block its dependents.
    if node.get("advisory") and result.status not in (CONVERGED, WARNING):
        return Result(WARNING, f"could not be checked ({result.status}: {result.detail})")
    return result


def _blockers(node: dict, reports: Dict[str, NodeReport]) -> List[str]:
    return [dependency for dependency in node.get("depends_on", [])
            if dependency in reports and not reports[dependency].satisfied]


def plan_only(nodes: Sequence[dict]) -> List[NodeReport]:
    """Dry run: describe the pool without probing or changing anything."""
    reports = []
    for node in nodes:
        if node.get("supported") is False:
            reports.append(NodeReport(node, UNSUPPORTED, node.get("detail", "")))
            continue
        detail = node.get("detail", "")
        if node.get("export"):
            detail += f"; exports to {node['export']['root']}/{node['export']['path']}"
        flags = []
        if node.get("advisory"):
            flags.append("advisory")
        if node.get("stage") in (1, 2):
            flags.append(f"stage {node['stage']}")
        if node.get("export_only"):
            flags.append("export only")
        if node.get("interactive"):
            flags.append("interactive")
        if node.get("elevation") not in (None, "none"):
            flags.append(str(node["elevation"]))
        if flags:
            detail += f" ({', '.join(flags)})"
        reports.append(NodeReport(node, PLANNED, detail))
    return reports


def _test_or_skip(node: dict, adapter, probed: Result, ask: Optional[Ask]) -> NodeReport:
    """Settle an interactive readiness check that only the operator can satisfy.

    Such a check (for example a 1Password sign-in) is a live credential, not
    machine state, so leaving it untested is reported but is not a failure.
    Without `ask` nobody can be prompted, and the check is skipped.
    """
    if ask is None or not ask(node, probed):
        reason = "no prompt possible" if ask is None else "skipped by operator"
        return NodeReport(node, SKIPPED, f"not tested ({reason})",
                          observed=f"{probed.status}: {probed.detail}", waived=True)
    try:
        outcome = adapter.live_test(node)
    except Exception as error:
        return NodeReport(node, FAILED, f"test error: {error}")
    if outcome is None:
        result = probed
    elif outcome.status == CONVERGED:
        result = _safe_probe(adapter, node)
    else:
        result = outcome
    return NodeReport(node, result.status, result.detail, present=result.present)


def audit(nodes: Sequence[dict], adapter, log: Optional[Log] = None,
          ask: Optional[Ask] = None) -> List[NodeReport]:
    """Probe every node. Changes no machine state: never calls adapter.apply."""
    reports: Dict[str, NodeReport] = {}
    ordered: List[NodeReport] = []
    for node in nodes:
        if log:
            log(f"  probing {node['id']}")
        if node.get("supported") is False:
            report = NodeReport(node, UNSUPPORTED, node.get("detail", ""))
        else:
            result = _safe_probe(adapter, node)
            blockers = _blockers(node, reports)
            if (node.get("live_testable")
                    and result.status == MISSING and not blockers):
                report = _test_or_skip(node, adapter, result, ask)
            elif result.status in SATISFIED or not blockers or result.status in (UNSUPPORTED, MANUAL):
                if result.status == DRIFT and node.get("replace_on_drift"):
                    result = Result(DRIFT, result.detail + "; --apply will offer to replace")
                report = NodeReport(node, result.status, result.detail, present=result.present)
            else:
                report = NodeReport(
                    node, BLOCKED, f"blocked by {', '.join(blockers)}",
                    blocked_by=blockers, observed=f"{result.status}: {result.detail}",
                )
        reports[node["id"]] = report
        ordered.append(report)
    return ordered


def apply(nodes: Sequence[dict], adapter, interactive: bool = True,
          log: Optional[Log] = None, ask: Optional[Ask] = None) -> List[NodeReport]:
    """Converge as much of the pool as dependencies allow."""
    nodes = [node for node in nodes if not node.get("export_only")]
    staged = any("stage" in node for node in nodes)
    reports: Dict[str, NodeReport] = {}
    ordered: List[NodeReport] = []
    answers: Optional[Dict[str, bool]] = None
    left = False

    def collect() -> Dict[str, bool]:
        return _ask_about_edits(nodes, adapter, ask) if interactive and ask is not None else {}

    def leave() -> None:
        _hook(adapter, "leave_attended")
        if log and interactive:
            log("No more input needed; you can leave. An install that gets stuck is stopped at its time limit and reported." if getattr(adapter, "walk_away", False)
                else "Finished with 1Password; some later steps may still ask for your password.")

    for node in nodes:
        stage = node.get("stage", 3) if staged else None
        if staged and stage >= 2 and answers is None:
            answers = collect()
        if staged and stage >= 3 and not left:
            leave()
            left = True
        node_ask = ask
        if stage == 3 and ask is not None:
            # Asked at the end of stage 1; a file edited since then is kept.
            node_ask = lambda item, result: (answers or {}).get(item["id"], False)
        report = _apply_one(node, adapter, reports, interactive, log, node_ask)
        reports[node["id"]] = report
        ordered.append(report)
    if staged and not left:
        leave()
    return ordered


def _hook(adapter, name: str, *args):
    method = getattr(adapter, name, None)
    return method(*args) if method else None


def _ask_about_edits(nodes: Sequence[dict], adapter, ask: Ask) -> Dict[str, bool]:
    """Questions about edited managed files, before the operator leaves."""
    answers: Dict[str, bool] = {}
    for node in nodes:
        if node.get("stage") != 3 or not node.get("replace_on_drift") or node.get("supported") is False:
            continue
        before = _safe_probe(adapter, node)
        if before.status == DRIFT:
            answers[node["id"]] = ask(node, before)
    return answers


def interactive_ok(node: dict, interactive: bool, adapter=None) -> bool:
    if interactive or not node.get("interactive"):
        return True
    # An already elevated session needs nobody for a step that only elevates.
    return "asks" in node and not node["asks"] and bool(_hook(adapter, "already_elevated"))


def _apply_one(node: dict, adapter, reports: Dict[str, NodeReport],
               interactive: bool, log: Optional[Log], ask: Optional[Ask] = None) -> NodeReport:
    if node.get("supported") is False:
        return NodeReport(node, UNSUPPORTED, node.get("detail", ""), action="none")
    before = _safe_probe(adapter, node)
    blockers = _blockers(node, reports)
    # Nodes whose source of truth lives outside the bundle (for example keys in
    # a vault item) cannot be proven current by a read-only probe; re-run their
    # idempotent apply whenever prerequisites allow.
    refresh = bool(node.get("refresh_on_apply")) and not blockers and interactive_ok(node, interactive, adapter)
    if node.get("advisory"):
        return NodeReport(node, before.status, before.detail, action="advisory; never changed")
    if before.status in SATISFIED and not refresh:
        return NodeReport(node, before.status, before.detail, action="already in place")
    if (before.status == DRIFT and node.get("replace_on_drift") and not blockers):
        if not interactive or ask is None:
            return NodeReport(node, DRIFT, before.detail, action="kept local edits (no prompt possible)")
        if not ask(node, before):
            return NodeReport(node, DRIFT, "kept local edits (declined)", action="kept local edits (declined)")
        try:
            outcome = adapter.replace(node)
        except Exception as error:
            return NodeReport(node, FAILED, f"replace error: {error}", action="attempted")
        if outcome is None:
            return NodeReport(node, DRIFT, before.detail, action="refused: review manually")
        if outcome.status != CONVERGED:
            return NodeReport(node, outcome.status, outcome.detail, action="replacement refused")
        after = _safe_probe(adapter, node)
        return NodeReport(node, after.status if after.status != MISSING else FAILED,
                          "; ".join(filter(None, [after.detail, outcome.detail])),
                          action="backed up and replaced", present=after.present)
    if before.status in (UNSUPPORTED, MANUAL, DRIFT) or (
        before.status == FAILED and node.get("reapply_on_failed") is False and not blockers
    ):
        if before.status == DRIFT:
            action = "refused: review manually"
        elif before.present:
            action = "already in place; verify manually"
        else:
            action = "none"
        return NodeReport(node, before.status, before.detail, action=action, present=before.present)
    if blockers:
        return NodeReport(
            node, BLOCKED, f"blocked by {', '.join(blockers)}", action="not attempted",
            blocked_by=blockers, observed=f"{before.status}: {before.detail}",
        )
    if not interactive_ok(node, interactive, adapter):
        return NodeReport(node, SKIPPED, f"interactive step skipped; {before.detail}",
                          action="skipped (--non-interactive)", observed=before.status)
    if log:
        log(f"==> {node['id']}: {before.detail}")
    sessions = [key for key in node.get("depends_on", []) if key in reports and reports[key].node.get("session")]
    if interactive and sessions:
        # It can expire while the operator is still answering questions.
        try:
            renewed = _hook(adapter, "ensure_session")
        except Exception as error:
            renewed = Result(FAILED, f"sign-in error: {error}")
        if renewed is not None and renewed.status != CONVERGED:
            return NodeReport(node, BLOCKED, f"blocked by {', '.join(sessions)}", action="not attempted",
                              blocked_by=sessions, observed=f"{renewed.status}: {renewed.detail}")
    try:
        outcome = adapter.apply(node)
    except Exception as error:
        return NodeReport(node, FAILED, f"apply error: {error}", action="attempted")
    if outcome is None:
        return NodeReport(node, before.status, before.detail, action="no automatic remediation")
    if outcome.status == SKIPPED:
        return NodeReport(node, SKIPPED, outcome.detail, action="skipped", observed=before.status)
    if outcome.status not in (CONVERGED,):
        status = outcome.status if outcome.status in (DRIFT, MISSING, UNSUPPORTED) else FAILED
        action = "refused: review manually" if status == DRIFT else "attempted"
        return NodeReport(node, status, outcome.detail, action=action)
    after = _safe_probe(adapter, node)
    if after.status in SATISFIED or (after.status == MANUAL and after.present):
        return NodeReport(node, after.status, after.detail,
                          action=outcome.detail or "applied", present=after.present)
    return NodeReport(
        node, after.status if after.status != MISSING else FAILED,
        f"applied, but verification still reports {after.status}: {after.detail}",
        action="attempted",
    )
