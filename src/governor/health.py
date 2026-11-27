"""Per-model health state machine (docs/ROUTING.md §5).

    UNKNOWN ──ok──> HEALTHY <──ok── DEGRADED
       │              │  ▲             ▲
       │        N fails│  │trial ok     │ slow / partial errors
       ▼              ▼  │             │
      DEAD          OPEN ──open_for_s──> HALF_OPEN
   (auth/404)     COOLDOWN (429, until reset)

Hot state lives in Redis (key ``gov:health:{model_id}``), history in Postgres
(``probe_results`` + ``request_log``).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol

from governor.errors import MODEL_FAULTS, FailureClass


class HealthState(StrEnum):
    UNKNOWN = "unknown"
    HEALTHY = "healthy"
    DEGRADED = "degraded"
    OPEN = "open"  # circuit open: skip
    HALF_OPEN = "half_open"  # allow exactly one trial request
    COOLDOWN = "cooldown"  # quota exhausted until `until`
    DEAD = "dead"  # auth / not found; recheck after dead_recheck_s
    EXCLUDED = "excluded"  # banned by admin / config


ROUTABLE = frozenset(
    {HealthState.UNKNOWN, HealthState.HEALTHY, HealthState.DEGRADED, HealthState.HALF_OPEN}
)


@dataclass
class ModelHealth:
    model_id: str
    state: HealthState = HealthState.UNKNOWN
    consecutive_failures: int = 0
    until: float = 0.0  # epoch seconds; meaning depends on state
    last_ok: float = 0.0
    last_failure: FailureClass | None = None


def on_success(h: ModelHealth, now: float) -> ModelHealth:
    """Record a successful model response and reset circuit-breaker state."""
    if h.state == HealthState.EXCLUDED:
        return h
    return ModelHealth(
        model_id=h.model_id,
        state=HealthState.HEALTHY,
        consecutive_failures=0,
        until=0.0,
        last_ok=now,
        last_failure=None,
    )


def on_failure(
    h: ModelHealth,
    failure: FailureClass,
    now: float,
    *,
    threshold: int,
    open_for_s: int,
    cooldown_s: int,
    dead_recheck_s: int,
) -> ModelHealth:
    """Apply one model-fault event without changing request-specific failures."""
    if failure not in MODEL_FAULTS:
        return h

    if failure == FailureClass.QUOTA:
        return ModelHealth(
            model_id=h.model_id,
            state=HealthState.COOLDOWN,
            consecutive_failures=h.consecutive_failures + 1,
            until=now + cooldown_s,
            last_ok=h.last_ok,
            last_failure=failure,
        )

    if failure in {FailureClass.AUTH, FailureClass.NOT_FOUND}:
        return ModelHealth(
            model_id=h.model_id,
            state=HealthState.DEAD,
            consecutive_failures=h.consecutive_failures + 1,
            until=now + dead_recheck_s,
            last_ok=h.last_ok,
            last_failure=failure,
        )

    if h.state == HealthState.HALF_OPEN:
        return ModelHealth(
            model_id=h.model_id,
            state=HealthState.OPEN,
            consecutive_failures=h.consecutive_failures + 1,
            until=now + open_for_s,
            last_ok=h.last_ok,
            last_failure=failure,
        )

    failures = h.consecutive_failures + 1
    if failures >= threshold:
        return ModelHealth(
            model_id=h.model_id,
            state=HealthState.OPEN,
            consecutive_failures=failures,
            until=now + open_for_s,
            last_ok=h.last_ok,
            last_failure=failure,
        )

    return ModelHealth(
        model_id=h.model_id,
        state=HealthState.DEGRADED,
        consecutive_failures=failures,
        until=h.until,
        last_ok=h.last_ok,
        last_failure=failure,
    )


def is_routable(h: ModelHealth, now: float) -> bool:
    """Return whether a health record is routable at this time."""
    effective = apply_time_transition(h, now)
    return effective.state in ROUTABLE


def apply_time_transition(h: ModelHealth, now: float) -> ModelHealth:
    """Advance OPEN/COOLDOWN/DEAD states whose deadlines have elapsed."""
    if h.state == HealthState.OPEN and h.until <= now:
        return ModelHealth(
            model_id=h.model_id,
            state=HealthState.HALF_OPEN,
            consecutive_failures=h.consecutive_failures,
            until=0.0,
            last_ok=h.last_ok,
            last_failure=h.last_failure,
        )
    if h.state in {HealthState.COOLDOWN, HealthState.DEAD} and h.until <= now:
        return ModelHealth(
            model_id=h.model_id,
            state=HealthState.UNKNOWN,
            consecutive_failures=h.consecutive_failures,
            until=0.0,
            last_ok=h.last_ok,
            last_failure=h.last_failure,
        )
    return h


class RedisProtocol(Protocol):
    async def hgetall(self, name: str) -> Mapping[str, str]: ...

    async def hset(self, name: str, mapping: Mapping[str, Any]) -> int: ...

    async def ping(self) -> bool: ...


class RedisHealthAdapter:
    """Typed adapter around redis-py's broader overloads."""

    def __init__(self, redis: Any) -> None:
        self._redis = redis

    async def hgetall(self, name: str) -> Mapping[str, str]:
        value = await self._redis.hgetall(name)
        return {str(key): str(item) for key, item in value.items()}

    async def hset(self, name: str, mapping: Mapping[str, Any]) -> int:
        return int(await self._redis.hset(name, mapping=dict(mapping)))

    async def ping(self) -> bool:
        return bool(await self._redis.ping())


class HealthStore:
    """Store model health in Redis with an in-process fallback on Redis failures."""

    def __init__(self, redis: RedisProtocol | None = None, prefix: str = "gov") -> None:
        self.redis = redis
        self.prefix = prefix.strip().strip(":")
        self._memory: dict[str, ModelHealth] = {}

    def _key(self, model_id: str) -> str:
        return f"{self.prefix}:health:{model_id}"

    async def get(self, model_id: str) -> ModelHealth:
        if self.redis is not None:
            try:
                await self.redis.ping()
                raw = await self.redis.hgetall(self._key(model_id))
                if raw:
                    return self._deserialize(model_id, raw)
            except Exception:
                pass
        return self._memory.get(model_id, ModelHealth(model_id=model_id))

    async def set(self, health: ModelHealth) -> None:
        self._memory[health.model_id] = health
        if self.redis is not None:
            try:
                await self.redis.ping()
                await self.redis.hset(
                    self._key(health.model_id),
                    mapping=self._serialize(health),
                )
            except Exception:
                pass

    @staticmethod
    def _serialize(health: ModelHealth) -> dict[str, str]:
        return {
            "state": health.state.value,
            "consecutive_failures": str(health.consecutive_failures),
            "until": str(health.until),
            "last_ok": str(health.last_ok),
            "last_failure": health.last_failure.value if health.last_failure else "",
        }

    @staticmethod
    def _deserialize(model_id: str, raw: Mapping[str, str]) -> ModelHealth:
        state = HealthState(str(raw.get("state", HealthState.UNKNOWN.value)))
        failure_text = str(raw.get("last_failure", ""))
        failure = FailureClass(failure_text) if failure_text else None
        return ModelHealth(
            model_id=model_id,
            state=state,
            consecutive_failures=int(raw.get("consecutive_failures", "0")),
            until=float(raw.get("until", "0")),
            last_ok=float(raw.get("last_ok", "0")),
            last_failure=failure,
        )
