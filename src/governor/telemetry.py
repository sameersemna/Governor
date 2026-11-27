"""Passive telemetry: one row per upstream leg into request_log (async, batched, never blocks
the request path), plus Prometheus metrics.

Signals recorded per leg: profile, route_id, model_id, task_type, decision source, pattern,
leg role (primary/fallback/draft/critic/escalation), status, failure class, ttft_ms,
total_ms, prompt/completion tokens, tokens/s, finish_reason, tool_json_valid, truncated,
client_retry (set later: same session + same last user message within 90 s marks the
previous route unsatisfactory).

Metrics: governor_requests_total{profile,model,outcome}, governor_ttft_seconds{model},
governor_fallbacks_total{profile}, governor_model_state{model,state}.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from typing import Any

from prometheus_client import Counter, Gauge, Histogram

REQUESTS_TOTAL = Counter(
    "governor_requests_total",
    "Governor chat-completion requests",
    ["profile", "model", "outcome"],
)
TTFT_SECONDS = Histogram(
    "governor_ttft_seconds",
    "Governor upstream time to first byte",
    ["model"],
)
FALLBACKS_TOTAL = Counter(
    "governor_fallbacks_total",
    "Governor upstream fallback count",
    ["profile"],
)
MODEL_STATE = Gauge(
    "governor_model_state",
    "Governor model health state",
    ["model", "state"],
)
DECISION_TOTAL = Counter(
    "governor_decision_total",
    "Governor System One or heuristic decisions",
    ["source", "task_type", "complexity", "cache_hit", "timeout"],
)
DECISION_ATTEMPTS_TOTAL = Counter(
    "governor_decision_attempts_total",
    "Governor decision-model chain attempts",
    ["model", "outcome"],
)
DECISION_DURATION_SECONDS = Histogram(
    "governor_decision_duration_seconds",
    "Governor decision classification duration",
    ["source"],
)


@dataclass(frozen=True)
class RequestLeg:
    route_id: str
    profile: str
    model_id: str
    leg_role: str
    pattern: str
    stream: bool
    ok: bool
    failure: str | None = None
    client_retry: bool = False
    task_type: str | None = None
    complexity: str | None = None
    decision_source: str | None = None
    session_key: str | None = None
    http_status: int | None = None
    ttft_ms: int | None = None
    total_ms: int | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    finish_reason: str | None = None
    tool_json_valid: bool | None = None
    truncated: bool | None = None


@dataclass(frozen=True)
class RouteTrace:
    route_id: str
    profile: str
    status: str
    primary_model: str
    decision: dict[str, Any]
    legs: list[dict[str, Any]]


class InMemoryClientRetryTracker:
    def __init__(self, ttl_s: float = 90) -> None:
        self.ttl_s = ttl_s
        self._records: dict[str, tuple[str, str, float]] = {}

    @staticmethod
    def _digest(last_user_text: str) -> str:
        return hashlib.sha256(last_user_text[:2000].encode("utf-8")).hexdigest()

    def check(
        self,
        session_key: str,
        last_user_text: str,
        *,
        now: float | None = None,
    ) -> str | None:
        current = time.time() if now is None else now
        record = self._records.get(session_key)
        if record is None:
            return None
        digest, route_id, expires_at = record
        if expires_at <= current:
            self._records.pop(session_key, None)
            return None
        if digest != self._digest(last_user_text):
            return None
        return route_id

    def record(
        self,
        session_key: str,
        last_user_text: str,
        route_id: str,
        *,
        now: float | None = None,
    ) -> None:
        current = time.time() if now is None else now
        self._records[session_key] = (
            self._digest(last_user_text),
            route_id,
            current + self.ttl_s,
        )


class RedisClientRetryTracker:
    def __init__(self, redis: Any, *, prefix: str = "gov", ttl_s: int = 90) -> None:
        self.redis = redis
        self.prefix = prefix.strip().strip(":")
        self.ttl_s = ttl_s

    def _key(self, session_key: str) -> str:
        return f"{self.prefix}:lastreq:{session_key}"

    @staticmethod
    def _digest(last_user_text: str) -> str:
        return hashlib.sha256(last_user_text[:2000].encode("utf-8")).hexdigest()

    async def check(self, session_key: str, last_user_text: str) -> str | None:
        try:
            value = await self.redis.get(self._key(session_key))
        except Exception:
            return None
        if value is None:
            return None
        if isinstance(value, bytes):
            value = value.decode("utf-8")
        try:
            payload = json.loads(value)
            digest = payload.get("digest")
            route_id = payload.get("route_id")
        except (TypeError, json.JSONDecodeError):
            return None
        if digest != self._digest(last_user_text) or not isinstance(route_id, str):
            return None
        return route_id

    async def record(
        self,
        session_key: str,
        last_user_text: str,
        route_id: str,
    ) -> None:
        payload = json.dumps(
            {
                "digest": self._digest(last_user_text),
                "route_id": route_id,
            }
        )
        try:
            await self.redis.set(
                self._key(session_key),
                payload,
                ex=self.ttl_s,
            )
        except Exception:
            return


class TelemetryWriter:
    """Queue request legs; flush to an injected async sink every batch or interval."""

    def __init__(
        self,
        sink: Callable[[list[RequestLeg]], Awaitable[None]],
        *,
        batch_size: int = 100,
        flush_interval_s: float = 1.0,
    ) -> None:
        self._sink = sink
        self._batch_size = batch_size
        self._flush_interval_s = flush_interval_s
        self._queue: asyncio.Queue[RequestLeg] = asyncio.Queue()
        self._task: asyncio.Task[None] | None = None
        self._closed = False

    async def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop())

    async def enqueue(self, leg: RequestLeg) -> None:
        await self._queue.put(leg)

    async def close(self) -> None:
        self._closed = True
        await self.flush()
        if self._task is not None:
            await self._task

    async def flush(self) -> None:
        batch: list[RequestLeg] = []
        while True:
            try:
                batch.append(self._queue.get_nowait())
            except asyncio.QueueEmpty:
                break
        if batch:
            await self._sink(batch)

    async def _loop(self) -> None:
        while not self._closed:
            try:
                leg = await asyncio.wait_for(
                    self._queue.get(),
                    timeout=self._flush_interval_s,
                )
                batch = [leg]
                while len(batch) < self._batch_size:
                    try:
                        batch.append(self._queue.get_nowait())
                    except asyncio.QueueEmpty:
                        break
                with suppress(Exception):
                    await self._sink(batch)
            except TimeoutError:
                pass


class RouteTraceWriter:
    """Batch route/decision traces into Postgres without touching the request path."""

    def __init__(
        self,
        sink: Callable[[list[RouteTrace]], Awaitable[None]],
        *,
        batch_size: int = 100,
        flush_interval_s: float = 1.0,
    ) -> None:
        self._sink = sink
        self._batch_size = batch_size
        self._flush_interval_s = flush_interval_s
        self._queue: asyncio.Queue[RouteTrace] = asyncio.Queue()
        self._task: asyncio.Task[None] | None = None
        self._closed = False

    async def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop())

    async def enqueue(self, trace: RouteTrace) -> None:
        await self._queue.put(trace)

    async def close(self) -> None:
        self._closed = True
        await self.flush()
        if self._task is not None:
            await self._task

    async def flush(self) -> None:
        batch: list[RouteTrace] = []
        while True:
            try:
                batch.append(self._queue.get_nowait())
            except asyncio.QueueEmpty:
                break
        if batch:
            await self._sink(batch)

    async def _loop(self) -> None:
        while not self._closed:
            try:
                trace = await asyncio.wait_for(
                    self._queue.get(),
                    timeout=self._flush_interval_s,
                )
                batch = [trace]
                while len(batch) < self._batch_size:
                    try:
                        batch.append(self._queue.get_nowait())
                    except asyncio.QueueEmpty:
                        break
                with suppress(Exception):
                    await self._sink(batch)
            except TimeoutError:
                pass
