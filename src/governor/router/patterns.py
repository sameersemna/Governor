"""Execution patterns, borrowed from GitHub's HydraFusion design.

single    one model, streamed. Fallback only before first byte.
cascade   cheap model drafts (non-streamed) -> quality gate -> accept or escalate to a stronger
          model. Gate = decision model question "is this draft sufficient? yes/no" plus hard
          checks (non-empty, finish_reason != length, tool-call JSON parses).
critique  drafter -> critic from a *different family* reviews (no tools) -> drafter revises
          once. Used for task_type == review on coder-high only.

Choose the least complex pattern likely to meet the quality bar. Cascade/critique buffer
output; when the client asked for stream=true, the final answer is replayed as SSE chunks.
Every leg has its own timeout and is fully accounted in request_log (one row per leg,
same route_id).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

import httpx

from governor.errors import FailureClass, classify_status, retry_after_s
from governor.health import ModelHealth, on_failure, on_success


@dataclass(frozen=True)
class SinglePatternResult:
    ok: bool
    model_id: str
    health: ModelHealth
    response: httpx.Response | None = None
    chunks: list[bytes] = field(default_factory=list)
    failures: dict[str, FailureClass] = field(default_factory=dict)
    error_code: str = ""


async def single(
    app_or_upstream: Any,
    primary: str,
    fallbacks: list[str],
    body: dict[str, Any],
    health: ModelHealth,
    *,
    now: float,
    ttft_deadline_s: float,
) -> SinglePatternResult:
    """Run one model at a time, allowing fallback only before streamed content."""
    failures: dict[str, FailureClass] = {}

    transport = httpx.ASGITransport(app=app_or_upstream)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://governor-upstream"
    ) as client:
        for model_id in [primary, *fallbacks]:
            upstream_body = dict(body)
            upstream_body["model"] = model_id
            try:
                if upstream_body.get("stream") is True:
                    chunks: list[bytes] = []
                    first_byte = False
                    async with client.stream(
                        "POST",
                        "/v1/chat/completions",
                        json=upstream_body,
                        timeout=ttft_deadline_s,
                    ) as response:
                        if response.status_code >= 400:
                            text = await response.aread()
                            failure = (
                                classify_status(
                                    response.status_code,
                                    text.decode("utf-8", errors="replace"),
                                )
                                or FailureClass.SERVER
                            )
                            failures[model_id] = failure
                            health = on_failure(
                                health,
                                failure,
                                now,
                                threshold=3,
                                open_for_s=300,
                                cooldown_s=retry_after_s(
                                    dict(response.headers),
                                    3600,
                                ),
                                dead_recheck_s=86400,
                            )
                            continue
                        async for raw in response.aiter_bytes():
                            if not raw:
                                continue
                            if not first_byte:
                                first_byte = True
                            chunks.append(raw)
                            if b"[DONE]" not in raw:
                                continue
                        if chunks and first_byte:
                            text = b"".join(chunks)
                            if b"data:" not in text and b"[DONE]" not in text:
                                failures[model_id] = FailureClass.PROTOCOL
                                health = on_failure(
                                    health,
                                    FailureClass.PROTOCOL,
                                    now,
                                    threshold=3,
                                    open_for_s=300,
                                    cooldown_s=3600,
                                    dead_recheck_s=86400,
                                )
                            return SinglePatternResult(
                                ok=True,
                                model_id=model_id,
                                health=health,
                                chunks=chunks,
                                failures=failures,
                            )
                    if not chunks:
                        failures[model_id] = FailureClass.PROTOCOL
                        continue
                else:
                    response = await client.post(
                        "/v1/chat/completions",
                        json=upstream_body,
                        timeout=ttft_deadline_s,
                    )
                    if response.status_code >= 400:
                        failure = (
                            classify_status(
                                response.status_code,
                                response.text,
                            )
                            or FailureClass.SERVER
                        )
                        failures[model_id] = failure
                        if failure == FailureClass.QUOTA:
                            cooldown_s = retry_after_s(dict(response.headers), 3600)
                        else:
                            cooldown_s = 3600
                        health = on_failure(
                            health,
                            failure,
                            now,
                            threshold=3,
                            open_for_s=300,
                            cooldown_s=cooldown_s,
                            dead_recheck_s=86400,
                        )
                        continue
                    try:
                        response.json()
                    except (json.JSONDecodeError, ValueError):
                        failures[model_id] = FailureClass.PROTOCOL
                        health = on_failure(
                            health,
                            FailureClass.PROTOCOL,
                            now,
                            threshold=3,
                            open_for_s=300,
                            cooldown_s=3600,
                            dead_recheck_s=86400,
                        )
                        continue
                    health = on_success(health, now)
                    return SinglePatternResult(
                        ok=True,
                        model_id=model_id,
                        health=health,
                        response=response,
                        failures=failures,
                    )
            except TimeoutError:
                failures[model_id] = FailureClass.TIMEOUT
                health = on_failure(
                    health,
                    FailureClass.TIMEOUT,
                    now,
                    threshold=3,
                    open_for_s=300,
                    cooldown_s=3600,
                    dead_recheck_s=86400,
                )
            except httpx.HTTPError:
                failures[model_id] = FailureClass.NETWORK

    return SinglePatternResult(
        ok=False,
        model_id="",
        health=health,
        failures=failures,
        error_code="upstream_failed",
    )


# TODO(P3-T2): cascade
# TODO(P3-T3): critique
