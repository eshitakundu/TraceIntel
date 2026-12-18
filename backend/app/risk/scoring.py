from typing import Literal

from app.models.risk import RiskAssessment, RiskSignal

Level = Literal["minimal", "low", "moderate", "high"]
LEVELS: dict[str, Level] = {"high": "high", "medium": "moderate", "low": "low", "info": "minimal"}
ORDER: tuple[Level, ...] = ("minimal", "low", "moderate", "high")


def aggregate(signals: tuple[RiskSignal, ...]) -> RiskAssessment:
    """The level is the most severe indicator that contributes points, not a sum: adding
    points from unrelated rules would imply a calibration that does not exist."""
    # One contribution per rule code avoids inflating scores for repeated emissions.
    weights: dict[str, int] = {}
    for signal in signals:
        weights[signal.code] = max(weights.get(signal.code, 0), signal.score)
    level = max(
        (LEVELS[s.severity] for s in signals if s.score),
        key=ORDER.index,
        default="minimal",
    )
    return RiskAssessment(score=min(100, sum(weights.values())), level=level, signals=signals)
