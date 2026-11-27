"""Outcome calibration for explicitly labeled routing and eval observations."""

from __future__ import annotations

from dataclasses import dataclass
from math import fsum


@dataclass(frozen=True)
class CalibrationSummary:
    sample_count: int
    mean_confidence: float
    mean_outcome: float
    brier_score: float


def calibration_summary(
    labeled_pairs: list[tuple[float, float]],
) -> CalibrationSummary:
    """Compute confidence calibration from explicit confidence/outcome pairs.

    Outcomes must come from a labeled eval or verified human outcome. A successful
    upstream HTTP response is not an answer-quality outcome and is intentionally not
    accepted by this function.
    """
    if not labeled_pairs:
        return CalibrationSummary(
            sample_count=0,
            mean_confidence=0.0,
            mean_outcome=0.0,
            brier_score=0.0,
        )

    confidences: list[float] = []
    outcomes: list[float] = []
    squared_errors: list[float] = []
    for confidence, outcome in labeled_pairs:
        bounded_confidence = max(0.0, min(1.0, confidence))
        bounded_outcome = max(0.0, min(1.0, outcome))
        confidences.append(bounded_confidence)
        outcomes.append(bounded_outcome)
        squared_errors.append((bounded_confidence - bounded_outcome) ** 2)

    sample_count = len(labeled_pairs)
    return CalibrationSummary(
        sample_count=sample_count,
        mean_confidence=fsum(confidences) / sample_count,
        mean_outcome=fsum(outcomes) / sample_count,
        brier_score=fsum(squared_errors) / sample_count,
    )
