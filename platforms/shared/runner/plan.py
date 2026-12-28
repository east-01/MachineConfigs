"""Load and slice the profile-resolved execution plan."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, List, Sequence

SCHEMA_VERSION = 3


class PlanError(ValueError):
    pass


def load_plan(path: Path) -> dict:
    try:
        plan = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise PlanError(f"Execution plan is missing: {path}. Build the distribution first.") from error
    except json.JSONDecodeError as error:
        raise PlanError(f"Execution plan is not valid JSON: {error}") from error
    if not isinstance(plan, dict) or plan.get("schema_version") != SCHEMA_VERSION:
        raise PlanError("Execution plan has an unsupported schema version.")
    nodes = plan.get("nodes")
    if not isinstance(nodes, list):
        raise PlanError("Execution plan has no node list.")
    seen: Dict[str, dict] = {}
    for node in nodes:
        if not isinstance(node, dict) or not isinstance(node.get("id"), str):
            raise PlanError("Execution plan contains a malformed node.")
        if (any(key in node for key in ("type", "check", "target", "verification"))
                or not isinstance(node.get("kind"), str)
                or not node["kind"] or not node["id"] or ":" in node["id"]
                or not isinstance(node.get("name"), str) or not node["name"]
                or not isinstance(node.get("depends_on", []), list)
                or not all(isinstance(value, str) for value in node.get("depends_on", []))):
            raise PlanError("Execution plan contains a malformed schema-2 node.")
        for field in ("args", "selected_via", "probe_requires"):
            if field in node and (not isinstance(node[field], list)
                                  or not all(isinstance(value, str) for value in node[field])):
                raise PlanError(f"Execution plan has an invalid {field} list on {node['id']}.")
        if not set(node.get("probe_requires", [])).issubset(node.get("depends_on", [])):
            raise PlanError(f"Probe prerequisites must be dependencies of {node['id']}.")
        if "section" in node and (not isinstance(node["section"], str) or not node["section"]):
            raise PlanError(f"Execution plan has an invalid section on {node['id']}.")
        for trait in ("interactive", "refresh_on_apply", "advisory", "live_testable",
                      "reapply_on_failed", "replace_on_drift", "supported",
                      "asks", "session", "export_only", "elevated_install", "make_default"):
            if trait in node and not isinstance(node[trait], bool):
                raise PlanError(f"Execution plan has an invalid {trait} trait on {node['id']}.")
        if "install_timeout_minutes" in node and (
                type(node["install_timeout_minutes"]) is not int or not 1 <= node["install_timeout_minutes"] <= 1440):
            raise PlanError(f"Execution plan has an invalid install_timeout_minutes on {node['id']}.")
        if "stage" in node and node["stage"] not in (1, 2, 3):
            raise PlanError(f"Execution plan has an invalid stage on {node['id']}.")
        if "export" in node and not _valid_export(node):
            raise PlanError(f"Execution plan has an invalid export on {node['id']}.")
        if node["id"] in seen:
            raise PlanError(f"Execution plan defines {node['id']} twice.")
        for dependency in node.get("depends_on", []):
            if dependency not in seen:
                raise PlanError(
                    f"Execution plan is not dependency-ordered: {node['id']} precedes {dependency}."
                )
        seen[node["id"]] = node
    for node in nodes:
        for dependency in node.get("export_depends_on", []):
            if not isinstance(seen.get(dependency, {}).get("roots"), dict):
                raise PlanError(f"Execution plan has no export store for {node['id']}.")
    return plan


def _valid_export(node: dict) -> bool:
    export, stores = node["export"], node.get("export_depends_on")
    return (isinstance(export, dict) and isinstance(stores, list) and len(stores) == 1
            and all(isinstance(export.get(key), str) and export[key] for key in ("root", "path", "from"))
            and isinstance(export.get("files"), list) and bool(export["files"])
            # Names only: they are joined to the store and to the local folder.
            and all(isinstance(name, str) and name not in ("", ".", "..") and not set(name) & set("/\\:")
                    for name in export["files"] + ([export["private_key"]] if "private_key" in export else [])))


def resolve_selector(selector: str, nodes: Sequence[dict]) -> str:
    """Accept only an exact catalog ID."""
    ids = [node["id"] for node in nodes]
    if selector in ids:
        return selector
    raise PlanError(f"--only {selector}: no such node in this bundle's plan.")


def closure(nodes: Sequence[dict], selectors: Sequence[str], exporting: bool = False) -> List[dict]:
    """Return the selected nodes plus every dependency, in plan order.

    `exporting` also follows the export side's own prerequisites.
    """
    by_id = {node["id"]: node for node in nodes}
    wanted: set = set()
    stack = [resolve_selector(selector, nodes) for selector in selectors]
    while stack:
        identifier = stack.pop()
        if identifier in wanted:
            continue
        wanted.add(identifier)
        stack.extend(by_id[identifier].get("depends_on", []))
        if exporting:
            stack.extend(by_id[identifier].get("export_depends_on", []))
    return [node for node in nodes if node["id"] in wanted]
