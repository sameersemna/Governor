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
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass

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


# TODO(P2-T5): Prometheus metrics
