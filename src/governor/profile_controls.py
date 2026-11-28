"""Pure bounded profile control policy."""

from __future__ import annotations

from collections.abc import Sequence


def profile_control_block_reason(
    profile: str,
    *,
    maintenance: bool,
    kill_switch: bool,
    disabled_profiles: Sequence[str],
) -> str | None:
    if kill_switch:
        return "kill_switch"
    if maintenance:
        return "maintenance"
    if profile in disabled_profiles:
        return "profile_disabled"
    return None


def apply_profile_disable(
    *,
    disabled_profiles: Sequence[str],
    profile: str,
    known_profiles: Sequence[str],
    maximum_disabled: int,
) -> tuple[str, ...]:
    if profile not in known_profiles:
        raise ValueError("unknown profile")
    updated = set(disabled_profiles)
    updated.add(profile)
    bounded = tuple(sorted(updated))
    if len(bounded) > max(0, maximum_disabled):
        raise ValueError("maximum disabled profiles exceeded")
    return bounded
