"""P4-T14 secret reference and lifecycle tests."""

from __future__ import annotations

from governor.secret_lifecycle import (
    secret_fingerprint,
    secret_rotation_allowed,
    validate_secret_reference,
)


def test_secret_reference_accepts_env_reference_only() -> None:
    assert validate_secret_reference("env://GOVERNOR_UPSTREAM_API_KEY") == ()
    issues = validate_secret_reference("sk-live-secret-value")
    assert any("env://" in issue for issue in issues)


def test_secret_fingerprint_is_non_reversible() -> None:
    fingerprint = secret_fingerprint("super-secret-value")

    assert fingerprint != "super-secret-value"
    assert "secret" not in fingerprint
    assert len(fingerprint) == 16


def test_secret_rotation_requires_approval_and_reference() -> None:
    assert (
        secret_rotation_allowed(
            new_reference="env://GOVERNOR_UPSTREAM_API_KEY",
            approved=True,
            approved_by="operator",
        )
        is True
    )
    assert (
        secret_rotation_allowed(
            new_reference="env://GOVERNOR_UPSTREAM_API_KEY",
            approved=False,
            approved_by="operator",
        )
        is False
    )
