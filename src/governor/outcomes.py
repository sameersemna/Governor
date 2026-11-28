"""Verified downstream outcome ingestion helpers."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class OutcomeEnvelope:
    route_id: str
    basis: str
    outcome: float
    label_source: str = ""
    privacy: str = ""


def validate_outcome_envelope(envelope: OutcomeEnvelope) -> tuple[str, ...]:
    issues: list[str] = []
    if not envelope.route_id.strip():
        issues.append("route_id: is required")
    if envelope.basis not in {"eval", "verified_human"}:
        issues.append("basis: must be eval or verified_human")
    if envelope.outcome < 0.0 or envelope.outcome > 1.0:
        issues.append("outcome: must be between 0 and 1")
    if not envelope.label_source.strip():
        issues.append("label_source: is required")
    if not envelope.privacy.strip():
        issues.append("privacy: is required")
    return tuple(sorted(set(issues)))
