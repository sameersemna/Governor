"""P4-T13 self-healing profile control tests."""

from __future__ import annotations

from governor.profile_controls import (
    apply_profile_disable,
    profile_control_block_reason,
)


def test_profile_control_rejects_maintenance_kill_and_disabled_profile() -> None:
    assert (
        profile_control_block_reason(
            "coder",
            maintenance=False,
            kill_switch=False,
            disabled_profiles=(),
        )
        is None
    )
    assert (
        profile_control_block_reason(
            "coder",
            maintenance=True,
            kill_switch=False,
            disabled_profiles=(),
        )
        == "maintenance"
    )
    assert (
        profile_control_block_reason(
            "coder",
            maintenance=False,
            kill_switch=True,
            disabled_profiles=(),
        )
        == "kill_switch"
    )
    assert (
        profile_control_block_reason(
            "coder",
            maintenance=False,
            kill_switch=False,
            disabled_profiles=("coder",),
        )
        == "profile_disabled"
    )


def test_profile_disable_is_bounded_to_known_profiles() -> None:
    updated = apply_profile_disable(
        disabled_profiles=("coder",),
        profile="vision",
        known_profiles=("coder", "vision", "document"),
        maximum_disabled=2,
    )

    assert updated == ("coder", "vision")
    try:
        apply_profile_disable(
            disabled_profiles=("coder", "vision"),
            profile="document",
            known_profiles=("coder", "vision", "document"),
            maximum_disabled=2,
        )
    except ValueError as exc:
        assert "maximum" in str(exc)
    else:
        raise AssertionError("maximum-disabled policy was not enforced")
