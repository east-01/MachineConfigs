"""Derive the attended stages of an apply from the dependency graph.

1 prepare      questions, and what they and the secret readers need first
2 1Password    the sign-in and everything that must follow it early
3 unattended   everything else

Stages are never authored: they come from `requires` and the consumer traits
`asks` and `session`. See docs/specs/unattended-apply.md.
"""

PREPARE, SESSION, UNATTENDED = 1, 2, 3


def _walk(start, edges):
    found, pending = set(), list(start)
    while pending:
        for item in edges.get(pending.pop(), ()):
            if item not in found:
                found.add(item)
                pending.append(item)
    return found


def assign_stages(nodes: dict) -> dict:
    """Return {id: stage}. A dependency's stage is never later than its dependent's."""
    requires = {key: node.get("depends_on", []) for key, node in nodes.items()}
    dependents: dict = {}
    for key, dependencies in requires.items():
        for dependency in dependencies:
            dependents.setdefault(dependency, []).append(key)
    sessions = {key for key, node in nodes.items() if node.get("session")}
    readers = {key for key, dependencies in requires.items() if sessions & set(dependencies)}
    early = sessions | readers | {key for key, node in nodes.items() if node.get("asks")}
    early |= {key for key in nodes if key in ("mcfg.command", "mcfg.auto-resume")}
    early |= _walk(early, requires)
    after_sign_in = sessions | _walk(sessions, dependents)
    return {key: UNATTENDED if key not in early else SESSION if key in after_sign_in else PREPARE
            for key in nodes}
