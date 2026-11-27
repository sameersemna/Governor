"""P1-T2 health state machine and HealthStore acceptance tests."""

from __future__ import annotations

from typing import Any

import pytest
from fakeredis import aioredis

from governor.errors import FailureClass
from governor.health import (
    HealthState,
    HealthStore,
    ModelHealth,
    apply_time_transition,
    is_routable,
    on_failure,
    on_success,
)

THRESHOLD = 3
OPEN_FOR = 300
COOLDOWN = 3600
DEAD_RECHECK = 86400


def fail(
    health: ModelHealth,
    failure: FailureClass,
    now: float,
) -> ModelHealth:
    return on_failure(
        health,
        failure,
        now,
        threshold=THRESHOLD,
        open_for_s=OPEN_FOR,
        cooldown_s=COOLDOWN,
        dead_recheck_s=DEAD_RECHECK,
    )


@pytest.mark.parametrize(
    "state",
    [
        HealthState.UNKNOWN,
        HealthState.HEALTHY,
        HealthState.DEGRADED,
        HealthState.OPEN,
        HealthState.HALF_OPEN,
        HealthState.COOLDOWN,
        HealthState.DEAD,
    ],
)
def test_success_from_routable_state_returns_healthy(state: HealthState) -> None:
    health = ModelHealth(model_id="m", state=state, consecutive_failures=4, until=999)

    updated = on_success(health, now=100)

    assert updated.state == HealthState.HEALTHY
    assert updated.consecutive_failures == 0
    assert updated.until == 0
    assert updated.last_ok == 100


def test_success_does_not_unban_excluded_model() -> None:
    health = ModelHealth(model_id="m", state=HealthState.EXCLUDED)

    updated = on_success(health, now=100)

    assert updated.state == HealthState.EXCLUDED


def test_quota_from_any_state_enters_cooldown_until_retry_after() -> None:
    health = ModelHealth(model_id="m", state=HealthState.HEALTHY)

    updated = fail(health, FailureClass.QUOTA, now=100)

    assert updated.state == HealthState.COOLDOWN
    assert updated.until == 3700


@pytest.mark.parametrize("failure", [FailureClass.AUTH, FailureClass.NOT_FOUND])
def test_auth_or_not_found_enters_dead(failure: FailureClass) -> None:
    health = ModelHealth(model_id="m", state=HealthState.HEALTHY)

    updated = fail(health, failure, now=100)

    assert updated.state == HealthState.DEAD
    assert updated.until == 86500


@pytest.mark.parametrize(
    "failure",
    [FailureClass.SERVER, FailureClass.TIMEOUT, FailureClass.PROTOCOL],
)
def test_server_timeout_protocol_degrade_then_open(failure: FailureClass) -> None:
    health = ModelHealth(model_id="m", state=HealthState.UNKNOWN)

    degraded = fail(health, failure, now=100)
    assert degraded.state == HealthState.DEGRADED
    assert degraded.consecutive_failures == 1

    degraded2 = fail(degraded, failure, now=101)
    degraded3 = fail(degraded2, failure, now=102)
    assert degraded3.state == HealthState.OPEN
    assert degraded3.until == 402


@pytest.mark.parametrize(
    "failure",
    [FailureClass.BAD_REQUEST, FailureClass.CONTEXT, FailureClass.NETWORK],
)
def test_request_or_network_fault_does_not_change_health(failure: FailureClass) -> None:
    health = ModelHealth(model_id="m", state=HealthState.HEALTHY, consecutive_failures=2)

    updated = fail(health, failure, now=100)

    assert updated == health


@pytest.mark.parametrize("from_state", [HealthState.HEALTHY, HealthState.UNKNOWN])
def test_model_fault_from_healthy_or_unknown_reaches_degraded(
    from_state: HealthState,
) -> None:
    health = ModelHealth(model_id="m", state=from_state)

    updated = fail(health, FailureClass.SERVER, now=100)

    assert updated.state == HealthState.DEGRADED


def test_any_model_fault_from_half_open_restarts_open() -> None:
    health = ModelHealth(model_id="m", state=HealthState.HALF_OPEN)

    updated = fail(health, FailureClass.SERVER, now=100)

    assert updated.state == HealthState.OPEN
    assert updated.until == 400


@pytest.mark.parametrize(
    ("state", "until", "now", "expected"),
    [
        (HealthState.OPEN, 100, 99, HealthState.OPEN),
        (HealthState.OPEN, 100, 100, HealthState.HALF_OPEN),
        (HealthState.COOLDOWN, 100, 100, HealthState.UNKNOWN),
        (HealthState.DEAD, 100, 100, HealthState.UNKNOWN),
    ],
)
def test_is_routable_applies_time_transitions(
    state: HealthState,
    until: float,
    now: float,
    expected: HealthState,
) -> None:
    health = ModelHealth(model_id="m", state=state, until=until)

    updated = apply_time_transition(health, now)

    assert updated.state == expected


@pytest.mark.parametrize(
    ("state", "until", "now", "routable"),
    [
        (HealthState.UNKNOWN, 0, 100, True),
        (HealthState.HEALTHY, 0, 100, True),
        (HealthState.DEGRADED, 0, 100, True),
        (HealthState.HALF_OPEN, 0, 100, True),
        (HealthState.COOLDOWN, 200, 100, False),
        (HealthState.DEAD, 200, 100, False),
        (HealthState.EXCLUDED, 0, 100, False),
        (HealthState.OPEN, 200, 100, False),
    ],
)
def test_routability_matrix(
    state: HealthState,
    until: float,
    now: float,
    routable: bool,
) -> None:
    health = ModelHealth(model_id="m", state=state, until=until)

    assert is_routable(health, now) is routable


async def test_health_store_fakeredis_round_trip() -> None:
    redis = aioredis.FakeRedis(decode_responses=True)
    store = HealthStore(redis=redis, prefix="gov")
    original = ModelHealth(
        model_id="m",
        state=HealthState.COOLDOWN,
        consecutive_failures=2,
        until=500,
        last_ok=100,
        last_failure=FailureClass.QUOTA,
    )

    await store.set(original)
    restored = await store.get("m")

    assert restored == original
    await redis.aclose()


async def test_health_store_reuses_memory_when_redis_is_down() -> None:
    redis = aioredis.FakeRedis(decode_responses=True)
    store = HealthStore(redis=redis, prefix="gov")

    async def fail_ping() -> Any:
        raise ConnectionError("redis unavailable")

    redis.ping = fail_ping  # type: ignore[method-assign]

    await store.set(ModelHealth(model_id="m", state=HealthState.HEALTHY))
    restored = await store.get("m")

    assert restored.model_id == "m"
    assert restored.state == HealthState.HEALTHY
