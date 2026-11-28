"""Shadow/canary experiment gate tests."""

from __future__ import annotations

from governor.router.experiments import (
    OutcomeSample,
    advance_canary_stage,
    canary_is_enabled,
    rollback_recommended,
    shadow_should_sample,
)


def test_canary_requires_minimum_labeled_samples() -> None:
    assert (
        canary_is_enabled(
            session_key="session-a",
            percent=0.10,
            labeled_sample_count=99,
            minimum_samples=100,
            rollback_active=False,
        )
        is False
    )


def test_canary_is_deterministic_and_rollback_disables_it() -> None:
    first = canary_is_enabled(
        session_key="stable-session",
        percent=0.50,
        labeled_sample_count=100,
        minimum_samples=100,
        rollback_active=False,
    )
    second = canary_is_enabled(
        session_key="stable-session",
        percent=0.50,
        labeled_sample_count=100,
        minimum_samples=100,
        rollback_active=False,
    )
    assert first is second
    assert (
        canary_is_enabled(
            session_key="stable-session",
            percent=0.50,
            labeled_sample_count=100,
            minimum_samples=100,
            rollback_active=True,
        )
        is False
    )


def test_rollback_requires_windowed_labeled_failure_threshold() -> None:
    now = 1000.0
    samples = [
        OutcomeSample(outcome=0.0, at=now - 10),
        OutcomeSample(outcome=0.0, at=now - 20),
        OutcomeSample(outcome=1.0, at=now - 30),
        OutcomeSample(outcome=1.0, at=now - 40),
    ]
    assert (
        rollback_recommended(
            samples,
            now=now,
            window_s=300,
            minimum_samples=4,
            failure_rate_threshold=0.20,
        )
        is True
    )


def test_shadow_gate_rejects_tools_disallowed_profiles_expiry_and_budget() -> None:
    base = {
        "profile": "coder",
        "allowed_profiles": ("coder", "vision"),
        "has_tools": False,
        "sample_rate": 1.0,
        "budget_used": 0,
        "budget_per_hour": 10,
        "session_key": "stable-session",
        "now": 1000.0,
        "expires_at": 2000.0,
    }

    assert shadow_should_sample(**base) is True
    assert shadow_should_sample(**{**base, "has_tools": True}) is False
    assert shadow_should_sample(**{**base, "profile": "agent"}) is False
    assert shadow_should_sample(**{**base, "now": 2000.0}) is False
    assert shadow_should_sample(**{**base, "budget_used": 10}) is False


def test_shadow_gate_is_deterministic_and_respects_sample_rate() -> None:
    kwargs = {
        "profile": "vision",
        "allowed_profiles": ["vision"],
        "has_tools": False,
        "sample_rate": 0.0,
        "budget_used": 0,
        "budget_per_hour": 10,
        "session_key": "stable-session",
        "now": 1000.0,
        "expires_at": 2000.0,
    }
    assert shadow_should_sample(**kwargs) is False
    assert shadow_should_sample(**{**kwargs, "sample_rate": 1.0}) is True


def test_canary_stage_advancement_requires_guardrails_and_human_approval() -> None:
    kwargs = {
        "current_percent": 0.01,
        "stages": [0.01, 0.05, 0.10],
        "labeled_samples": 100,
        "exposure_count": 100,
        "failure_rate": 0.10,
        "minimum_samples": 100,
        "minimum_exposure": 100,
        "failure_rate_threshold": 0.20,
        "rollback_active": False,
        "human_approved": True,
    }

    percent, reason = advance_canary_stage(**kwargs)
    assert percent == 0.05
    assert reason == "advanced"

    percent, reason = advance_canary_stage(
        **{**kwargs, "labeled_samples": 99},
    )
    assert percent == 0.01
    assert "labeled" in reason

    percent, reason = advance_canary_stage(
        **{**kwargs, "exposure_count": 99},
    )
    assert percent == 0.01
    assert "exposure" in reason

    percent, reason = advance_canary_stage(
        **{**kwargs, "failure_rate": 0.25},
    )
    assert percent == 0.01
    assert "failure" in reason

    percent, reason = advance_canary_stage(
        **{**kwargs, "human_approved": False},
    )
    assert percent == 0.01
    assert "human" in reason
