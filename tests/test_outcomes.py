"""P4-T7 downstream outcome ingestion tests."""

from __future__ import annotations

from governor.outcomes import OutcomeEnvelope, validate_outcome_envelope


def test_outcome_envelope_accepts_only_labeled_bases() -> None:
    envelope = OutcomeEnvelope(
        route_id="route-1",
        basis="verified_human",
        outcome=1.0,
        label_source="support-ticket",
        privacy="customer-support",
    )

    assert validate_outcome_envelope(envelope) == ()


def test_outcome_envelope_rejects_http_success_and_invalid_range() -> None:
    envelope = OutcomeEnvelope(
        route_id="route-1",
        basis="http_success",
        outcome=1.5,
        label_source="application",
        privacy="internal",
    )

    issues = validate_outcome_envelope(envelope)

    assert any("basis" in issue for issue in issues)
    assert any("outcome" in issue for issue in issues)


def test_outcome_envelope_requires_label_source_and_privacy() -> None:
    envelope = OutcomeEnvelope(
        route_id="route-1",
        basis="eval",
        outcome=0.75,
    )

    issues = validate_outcome_envelope(envelope)

    assert any("label_source" in issue for issue in issues)
    assert any("privacy" in issue for issue in issues)
