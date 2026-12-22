from typing import Literal

from pydantic import Field

from app.models.base import FrozenModel


class RiskSignal(FrozenModel):
    code: str
    severity: Literal["info", "low", "medium", "high"]
    score: int = Field(ge=0, le=100)
    title: str
    description: str
    reason: str
    source: str
    evidence_ids: tuple[str, ...]


class RiskAssessment(FrozenModel):
    # 1.1.0: only approvals granted by the transaction sender are scored.
    # 1.2.0: level is the most severe contributing indicator; score is kept as the sum of
    # rule points for API compatibility, and is not a calibrated scale.
    version: str = "1.2.0"
    score: int = Field(ge=0, le=100)
    # "critical" is no longer produced; it stays valid for reports stored before 1.2.0.
    level: Literal["minimal", "low", "moderate", "high", "critical"]
    signals: tuple[RiskSignal, ...]
    interpretation: str = "Observed indicators only; not a safety rating or probability of loss."
