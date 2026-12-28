"""Status vocabulary and result records shared by every platform."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional

CONVERGED = "CONVERGED"
MISSING = "MISSING"
DRIFT = "DRIFT"
BLOCKED = "BLOCKED"
UNSUPPORTED = "UNSUPPORTED"
MANUAL = "MANUAL"
FAILED = "FAILED"
SKIPPED = "SKIPPED"
PLANNED = "PLANNED"
# Advisory only: worth the operator's attention, but it never blocks
# dependents and does not prevent convergence.
WARNING = "WARNING"

STATUSES = (
    CONVERGED, WARNING, MISSING, DRIFT, BLOCKED,
    UNSUPPORTED, MANUAL, FAILED, SKIPPED, PLANNED,
)
# A dependency in one of these states lets dependents proceed. A MANUAL node
# that is known to be present (installed, but with no cataloged check, so an
# engineer must verify it) also lets dependents proceed; see `present`.
SATISFIED = frozenset({CONVERGED, WARNING})
# States that count toward convergence of the whole run.
CONVERGED_STATES = frozenset({CONVERGED, WARNING})

# Consumer exit-code contract (see docs/specs/execution-pool-and-audit.md).
EXIT_CONVERGED = 0
EXIT_USAGE = 2
EXIT_UNSUPPORTED = 3
EXIT_MISSING = 4
EXIT_DRIFT = 5
EXIT_SKIPPED = 6  # it needed approval or input that this run did not have


@dataclass
class Result:
    status: str
    detail: str = ""
    # True when the item is installed/present but cannot be verified by a
    # script (status MANUAL). Dependents may proceed; it never counts as
    # converged.
    present: bool = False
    # Transient approval evidence is never serialized to the apply journal.
    review: Optional[str] = None
    verified: bool = False
    replaceable: bool = True
    operations: List[dict] = field(default_factory=list)
    ownership_repair: bool = False
    relocation: bool = False

    def __post_init__(self) -> None:
        if self.status not in STATUSES:
            raise ValueError(f"Unknown status {self.status!r}")


@dataclass
class NodeReport:
    node: dict
    status: str
    detail: str = ""
    action: str = ""
    blocked_by: List[str] = field(default_factory=list)
    observed: Optional[str] = None
    present: bool = False
    # Audit only: an interactive readiness check that was not tested in this
    # run. It neither holds back convergence nor blocks its dependents.
    waived: bool = False
    manually_verified: bool = False
    operations: List[dict] = field(default_factory=list)

    @property
    def id(self) -> str:
        return self.node["id"]

    @property
    def satisfied(self) -> bool:
        """May dependents of this node proceed?"""
        return (self.status in SATISFIED or self.waived
                or (self.status == MANUAL and self.present))

    def as_dict(self) -> dict:
        return {
            "id": self.node["id"],
            "kind": self.node["kind"],
            "status": self.status,
            "detail": self.detail,
            "action": self.action,
            "blocked_by": list(self.blocked_by),
            "observed": self.observed,
            "present": self.present,
            "waived": self.waived,
            **({"manually_verified": True} if self.manually_verified else {}),
            **({"extfd": self.operations} if self.operations else {}),
            "selected_via": list(self.node.get("selected_via", [])),
            "depends_on": list(self.node.get("depends_on", [])),
        }


def status_for_exit_code(code: int) -> str:
    if code == EXIT_CONVERGED:
        return CONVERGED
    if code == EXIT_MISSING:
        return MISSING
    if code == EXIT_DRIFT:
        return DRIFT
    if code == EXIT_UNSUPPORTED:
        return UNSUPPORTED
    if code == EXIT_SKIPPED:
        return SKIPPED
    return FAILED
