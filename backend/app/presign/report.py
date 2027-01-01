"""What a pre-sign check returns, and the explanation written without a model."""

from typing import Any, Literal

from app.agents.catalog import Catalog
from app.models.base import FrozenModel
from app.models.blockchain import Evidence
from app.models.interpretation import CitedClaim
from app.presign.expectation import Expectation
from app.presign.intents import Intent
from app.presign.rules import Reason, Severity
from app.presign.simulation import Simulation


class BlockRef(FrozenModel):
    number: int
    hash: str
    timestamp: int


class CheckStep(FrozenModel):
    name: str
    permission_id: str
    status: Literal["ok", "error"]
    duration_ms: int


class Explanation(FrozenModel):
    author: Literal["model", "baseline"]
    model: str | None = None
    summary: tuple[CitedClaim, ...]
    findings: tuple[CitedClaim, ...] = ()
    uncertainties: tuple[CitedClaim, ...] = ()
    reason: str | None = None


class RequestReading(FrozenModel):
    """How the user's request was read, and by whom."""

    author: Literal["model", "baseline"]
    model: str | None = None
    expectation: Expectation
    reason: str | None = None


class PresignReport(FrozenModel):
    verdict: Severity
    headline: str
    chain: str
    source: Literal["transaction", "signature", "message"]
    function: str | None
    intents: tuple[Intent, ...]
    reasons: tuple[Reason, ...]
    # Reasons that fired but did not fit in the list above.
    reasons_omitted: int = 0
    claims: tuple[CitedClaim, ...]
    evidence: tuple[Evidence, ...]
    coverage_gaps: tuple[str, ...]
    block: BlockRef | None
    checks: tuple[CheckStep, ...]
    explanation: Explanation | None = None
    request: RequestReading | None = None
    # What executing the transaction did. None for signatures and messages.
    simulation: Simulation | None = None
    duration_ms: int
    note: str = "Read-only check. Nothing was signed or sent."

    def to_json(self) -> dict[str, Any]:
        """JSON for agents: evidence data as objects rather than encoded strings."""
        data = self.model_dump(mode="json")
        data["evidence"] = [
            {"id": e.id, "source": e.source, "description": e.description, "data": e.data()}
            for e in self.evidence
        ]
        return data


def baseline_explanation(catalog: Catalog, reasons: int, why: str) -> Explanation:
    """The rule-based selection, and `why` no model wrote it."""
    claims = catalog.by_id()
    verdicts = [f"v{i}" for i in range(reasons) if f"v{i}" in claims]
    support = [c for c in claims if c.startswith("p") and ":" not in c] + [
        c for c in claims if c.startswith("p") and c.endswith((":reach", ":spender", ":control"))
    ]
    gaps = [c for c in claims if c.startswith("gap:")]
    return Explanation(
        author="baseline",
        summary=tuple(claims[i] for i in verdicts[:2] or support[:1] or ["input"]),
        findings=tuple(claims[i] for i in support[:4]),
        uncertainties=tuple(claims[i] for i in gaps[:3]),
        reason=f"{why} Showing rule-based explanation.",
    )
