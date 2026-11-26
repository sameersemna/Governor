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

from dataclasses import dataclass
from enum import StrEnum

from governor.errors import FailureClass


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
    """TODO(P1-T2): implement; HALF_OPEN -> HEALTHY, reset counters."""
    raise NotImplementedError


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
    """TODO(P1-T2): implement transitions per docs/ROUTING.md §5 table.

    BAD_REQUEST / CONTEXT / NETWORK must NOT change model health (not the model's fault).
    """
    raise NotImplementedError


def is_routable(h: ModelHealth, now: float) -> bool:
    """TODO(P1-T2): time-based transitions (OPEN->HALF_OPEN, COOLDOWN->UNKNOWN, ...)."""
    raise NotImplementedError
