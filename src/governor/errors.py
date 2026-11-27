"""Upstream failure classification. Drives health state transitions (docs/ROUTING.md §5)."""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum

import httpx


class FailureClass(StrEnum):
    QUOTA = "quota"  # 429 / quota exhausted -> COOLDOWN until reset
    AUTH = "auth"  # 401/403 -> DEAD (recheck daily)
    NOT_FOUND = "not_found"  # 404 / unknown model -> DEAD
    BAD_REQUEST = "bad_request"  # 400/413/422 -> request-specific; do NOT penalise model health
    CONTEXT = "context"  # context length exceeded -> request-specific
    SERVER = "server"  # 5xx -> counts toward circuit breaker
    TIMEOUT = "timeout"  # connect/read/TTFT timeout -> circuit breaker
    NETWORK = "network"  # connection refused/reset -> upstream-wide, not model-specific
    PROTOCOL = "protocol"  # 200 but unparseable body / broken stream -> circuit breaker


_CONTEXT_HINTS = ("context length", "context_length", "maximum context", "too many tokens")


def classify_status(status: int, body_text: str = "") -> FailureClass | None:
    """Return the failure class for an HTTP status, or None for success."""
    if status < 400:
        return None
    low = body_text.lower()
    if status == 429 or "quota" in low or "rate limit" in low:
        return FailureClass.QUOTA
    if status in (401, 403):
        return FailureClass.AUTH
    if status == 404:
        return FailureClass.NOT_FOUND
    if status == 410:
        return FailureClass.NOT_FOUND
    if any(h in low for h in _CONTEXT_HINTS):
        return FailureClass.CONTEXT
    if 400 <= status < 500:
        return FailureClass.BAD_REQUEST
    return FailureClass.SERVER


def classify_exception(exc: BaseException) -> FailureClass:
    if isinstance(exc, httpx.TimeoutException):
        return FailureClass.TIMEOUT
    if isinstance(exc, httpx.TransportError):
        return FailureClass.NETWORK
    return FailureClass.PROTOCOL


def retry_after_s(headers: Mapping[str, str], default: int) -> int:
    raw = headers.get("retry-after") or headers.get("x-ratelimit-reset-requests")
    if raw is None:
        return default
    try:
        return max(1, int(float(raw)))
    except ValueError:
        return default


#: Failure classes that say something about the *model* (and should affect its health).
MODEL_FAULTS = frozenset(
    {
        FailureClass.QUOTA,
        FailureClass.AUTH,
        FailureClass.NOT_FOUND,
        FailureClass.SERVER,
        FailureClass.TIMEOUT,
        FailureClass.PROTOCOL,
    }
)
