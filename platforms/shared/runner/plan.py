"""Load and slice the profile-resolved execution plan."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, List, Sequence

SCHEMA_VERSION = 1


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
        if node["id"] in seen:
            raise PlanError(f"Execution plan defines {node['id']} twice.")
        for dependency in node.get("depends_on", []):
            if dependency not in seen:
                raise PlanError(
                    f"Execution plan is not dependency-ordered: {node['id']} precedes {dependency}."
                )
        seen[node["id"]] = node
    return plan


def resolve_selector(selector: str, nodes: Sequence[dict]) -> str:
    """Accept a full node ID (app:git) or a bare logical ID (git)."""
    ids = [node["id"] for node in nodes]
    if selector in ids:
        return selector
    matches = [node["id"] for node in nodes
               if node.get("name") == selector
               or any(member.get("id") == selector for member in node.get("members", []))]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise PlanError(f"--only {selector}: no such node in this bundle's plan.")
    raise PlanError(f"--only {selector} is ambiguous: {', '.join(matches)}.")


def closure(nodes: Sequence[dict], selectors: Sequence[str]) -> List[dict]:
    """Return the selected nodes plus every dependency, in plan order."""
    by_id = {node["id"]: node for node in nodes}
    wanted: set = set()
    stack = [resolve_selector(selector, nodes) for selector in selectors]
    while stack:
        identifier = stack.pop()
        if identifier in wanted:
            continue
        wanted.add(identifier)
        stack.extend(by_id[identifier].get("depends_on", []))
    return [node for node in nodes if node["id"] in wanted]
