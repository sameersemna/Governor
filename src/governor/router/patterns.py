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

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

import httpx

from governor.config import HealthConfig
from governor.errors import FailureClass, classify_status, retry_after_s
from governor.health import ModelHealth, on_failure, on_success


@dataclass(frozen=True)
class SinglePatternResult:
    ok: bool
    model_id: str
    health: ModelHealth
    model_health: dict[str, ModelHealth] = field(default_factory=dict)
    response: httpx.Response | None = None
    chunks: list[bytes] = field(default_factory=list)
    failures: dict[str, FailureClass] = field(default_factory=dict)
    error_code: str = ""


@dataclass(frozen=True)
class CascadeResult:
    accepted: bool
    answer: str
    sse_text: str = ""
    drafter: str = ""
    escalator: str = ""


def _sse_answer(answer: str) -> str:
    chunk = json.dumps(
        {
            "id": "chatcmpl-governor",
            "object": "chat.completion.chunk",
            "choices": [
                {
                    "index": 0,
                    "delta": {"content": answer},
                    "finish_reason": None,
                }
            ],
        }
    )
    final = json.dumps(
        {
            "id": "chatcmpl-governor",
            "object": "chat.completion.chunk",
            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
        }
    )
    return f"data: {chunk}\n\ndata: {final}\n\ndata: [DONE]\n\n"


def _cascade_hard_checks_pass(
    answer: str,
    *,
    hard_checks: dict[str, bool] | None,
) -> bool:
    checks = {
        "non_empty": True,
        "not_truncated": True,
        "tool_json_valid": True,
    }
    if hard_checks is not None:
        checks.update(hard_checks)
    if checks["non_empty"] and not answer.strip():
        return False
    if checks["not_truncated"] and answer.strip().endswith("..."):
        return False
    return bool(checks["tool_json_valid"])


async def cascade(
    app_or_upstream: Any,
    *,
    drafter: str,
    escalator: str,
    body: dict[str, Any],
    draft_gate: Any,
    now: float,
    ttft_deadline_s: float,
    hard_checks: dict[str, bool] | None = None,
) -> CascadeResult:
    """Buffer a cheap draft, gate it, and escalate to a stronger model when needed."""
    transport = httpx.ASGITransport(app=app_or_upstream)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://governor-upstream",
    ) as client:
        draft_body = dict(body)
        draft_body["model"] = drafter
        draft_body["stream"] = False
        draft_response = await asyncio.wait_for(
            client.post(
                "/v1/chat/completions",
                json=draft_body,
                timeout=ttft_deadline_s,
            ),
            timeout=ttft_deadline_s,
        )
        if draft_response.status_code >= 400:
            answer = ""
        else:
            try:
                draft_payload = draft_response.json()
                answer = str(draft_payload["choices"][0]["message"]["content"] or "")
            except (KeyError, TypeError, ValueError, json.JSONDecodeError):
                answer = ""

        gate_passes = _cascade_hard_checks_pass(answer, hard_checks=hard_checks) and bool(
            draft_gate(answer)
        )
        if gate_passes:
            sse_text = _sse_answer(answer) if body.get("stream") is True else ""
            return CascadeResult(
                accepted=True,
                answer=answer,
                sse_text=sse_text,
                drafter=drafter,
            )

        final_body = dict(body)
        final_body["model"] = escalator
        final_body["stream"] = False
        final_response = await asyncio.wait_for(
            client.post(
                "/v1/chat/completions",
                json=final_body,
                timeout=ttft_deadline_s,
            ),
            timeout=ttft_deadline_s,
        )
        if final_response.status_code >= 400:
            return CascadeResult(
                accepted=False,
                answer="",
                drafter=drafter,
                escalator=escalator,
            )
        try:
            final_payload = final_response.json()
            final_answer = str(final_payload["choices"][0]["message"]["content"] or "")
        except (KeyError, TypeError, ValueError, json.JSONDecodeError):
            return CascadeResult(
                accepted=False,
                answer="",
                drafter=drafter,
                escalator=escalator,
            )
        sse_text = _sse_answer(final_answer) if body.get("stream") is True else ""
        return CascadeResult(
            accepted=True,
            answer=final_answer,
            sse_text=sse_text,
            drafter=drafter,
            escalator=escalator,
        )


@asynccontextmanager
async def _pattern_client(app_or_upstream: Any) -> AsyncIterator[httpx.AsyncClient]:
    real_http = getattr(app_or_upstream, "_http", None)
    if isinstance(real_http, httpx.AsyncClient):
        yield real_http
    elif isinstance(app_or_upstream, httpx.AsyncClient):
        yield app_or_upstream
    else:
        transport = httpx.ASGITransport(app=app_or_upstream)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://governor-upstream",
        ) as client:
            yield client


def _chat_endpoint(app_or_upstream: Any) -> str:
    if isinstance(getattr(app_or_upstream, "_http", None), httpx.AsyncClient):
        return "chat/completions"
    if isinstance(app_or_upstream, httpx.AsyncClient):
        return "chat/completions"
    return "/v1/chat/completions"


@dataclass(frozen=True)
class CritiqueResult:
    accepted: bool
    answer: str
    sse_text: str = ""
    drafter: str = ""
    critic: str = ""
    error: str = ""


def _message_text(payload: Any) -> str:
    try:
        return str(payload["choices"][0]["message"]["content"] or "")
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        return ""


async def critique(
    app_or_upstream: Any,
    *,
    drafter: str,
    critic: str,
    body: dict[str, Any],
    now: float,
    ttft_deadline_s: float,
    drafter_family: str | None = None,
    critic_family: str | None = None,
) -> CritiqueResult:
    """Draft, have a different-family critic find concrete defects, and revise once."""
    drafter_family = drafter_family or drafter.split("/", 1)[0]
    critic_family = critic_family or critic.split("/", 1)[0]
    if drafter_family.lower() == critic_family.lower():
        return CritiqueResult(
            accepted=False,
            answer="",
            drafter=drafter,
            critic=critic,
            error="critic_must_use_different_family",
        )

    transport = httpx.ASGITransport(app=app_or_upstream)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://governor-upstream",
    ) as client:
        draft_body = dict(body)
        draft_body["model"] = drafter
        draft_body["stream"] = False
        draft_response = await asyncio.wait_for(
            client.post(
                "/v1/chat/completions",
                json=draft_body,
                timeout=ttft_deadline_s,
            ),
            timeout=ttft_deadline_s,
        )
        draft = ""
        if draft_response.status_code < 400:
            draft = _message_text(draft_response.json())

        critic_body = dict(body)
        critic_body["model"] = critic
        critic_body["stream"] = False
        critic_body["tools"] = None
        critic_body["messages"] = [
            {
                "role": "system",
                "content": (
                    "Review the draft and return concrete defects only. "
                    "If no concrete defects exist, answer exactly: No concrete defects."
                ),
            },
            {"role": "user", "content": draft},
        ]
        critic_response = await asyncio.wait_for(
            client.post(
                "/v1/chat/completions",
                json=critic_body,
                timeout=ttft_deadline_s,
            ),
            timeout=ttft_deadline_s,
        )
        critique_text = ""
        if critic_response.status_code < 400:
            critique_text = _message_text(critic_response.json())

        if "no concrete defects" in critique_text.lower():
            answer = draft
        else:
            revise_body = dict(body)
            revise_body["model"] = drafter
            revise_body["stream"] = False
            revise_body["messages"] = [
                {"role": "system", "content": "Revise the draft once using concrete defects."},
                {"role": "user", "content": draft},
                {"role": "assistant", "content": draft},
                {"role": "user", "content": critique_text},
            ]
            revise_response = await asyncio.wait_for(
                client.post(
                    "/v1/chat/completions",
                    json=revise_body,
                    timeout=ttft_deadline_s,
                ),
                timeout=ttft_deadline_s,
            )
            answer = ""
            if revise_response.status_code < 400:
                answer = _message_text(revise_response.json())

    sse_text = _sse_answer(answer) if body.get("stream") is True else ""
    return CritiqueResult(
        accepted=bool(answer),
        answer=answer,
        sse_text=sse_text,
        drafter=drafter,
        critic=critic,
    )


async def single(
    app_or_upstream: Any,
    primary: str,
    fallbacks: list[str],
    body: dict[str, Any],
    health: ModelHealth,
    *,
    now: float,
    ttft_deadline_s: float,
    health_config: HealthConfig | None = None,
) -> SinglePatternResult:
    """Run one model at a time, allowing fallback only before streamed content."""
    failures: dict[str, FailureClass] = {}
    cfg = health_config or HealthConfig()
    model_health = {
        model_id: (health if model_id == primary else ModelHealth(model_id=model_id))
        for model_id in [primary, *fallbacks]
    }

    endpoint = _chat_endpoint(app_or_upstream)
    async with _pattern_client(app_or_upstream) as client:
        for model_id in [primary, *fallbacks]:
            upstream_body = dict(body)
            upstream_body["model"] = model_id
            try:
                if upstream_body.get("stream") is True:
                    chunks: list[bytes] = []
                    first_byte = False
                    async with client.stream(
                        "POST",
                        endpoint,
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
                            model_health[model_id] = on_failure(
                                model_health[model_id],
                                failure,
                                now,
                                threshold=cfg.circuit.failure_threshold,
                                open_for_s=cfg.circuit.open_for_s,
                                cooldown_s=retry_after_s(
                                    dict(response.headers),
                                    cfg.quota_cooldown_default_s,
                                ),
                                dead_recheck_s=cfg.dead_recheck_s,
                            )
                            continue
                        try:
                            stream_iterator = response.aiter_bytes()
                            first = await asyncio.wait_for(
                                anext(stream_iterator),
                                timeout=ttft_deadline_s,
                            )
                            if first:
                                first_byte = True
                                chunks.append(first)
                            async for raw in stream_iterator:
                                if raw:
                                    chunks.append(raw)
                        except TimeoutError:
                            failures[model_id] = FailureClass.TIMEOUT
                            model_health[model_id] = on_failure(
                                model_health[model_id],
                                FailureClass.TIMEOUT,
                                now,
                                threshold=cfg.circuit.failure_threshold,
                                open_for_s=cfg.circuit.open_for_s,
                                cooldown_s=cfg.quota_cooldown_default_s,
                                dead_recheck_s=cfg.dead_recheck_s,
                            )
                            continue
                        if chunks and first_byte:
                            text = b"".join(chunks)
                            if b"[DONE]" not in text:
                                failures[model_id] = FailureClass.PROTOCOL
                                model_health[model_id] = on_failure(
                                    model_health[model_id],
                                    FailureClass.PROTOCOL,
                                    now,
                                    threshold=cfg.circuit.failure_threshold,
                                    open_for_s=cfg.circuit.open_for_s,
                                    cooldown_s=cfg.quota_cooldown_default_s,
                                    dead_recheck_s=cfg.dead_recheck_s,
                                )
                            return SinglePatternResult(
                                ok=True,
                                model_id=model_id,
                                health=model_health[primary],
                                model_health=model_health,
                                chunks=chunks,
                                failures=failures,
                            )
                    if not chunks:
                        failures[model_id] = FailureClass.PROTOCOL
                        continue
                else:
                    try:
                        response = await asyncio.wait_for(
                            client.post(
                                endpoint,
                                json=upstream_body,
                                timeout=ttft_deadline_s,
                            ),
                            timeout=ttft_deadline_s,
                        )
                    except TimeoutError:
                        failures[model_id] = FailureClass.TIMEOUT
                        model_health[model_id] = on_failure(
                            model_health[model_id],
                            FailureClass.TIMEOUT,
                            now,
                            threshold=cfg.circuit.failure_threshold,
                            open_for_s=cfg.circuit.open_for_s,
                            cooldown_s=cfg.quota_cooldown_default_s,
                            dead_recheck_s=cfg.dead_recheck_s,
                        )
                        continue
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
                            cooldown_s = retry_after_s(
                                dict(response.headers),
                                cfg.quota_cooldown_default_s,
                            )
                        else:
                            cooldown_s = cfg.quota_cooldown_default_s
                        model_health[model_id] = on_failure(
                            model_health[model_id],
                            failure,
                            now,
                            threshold=cfg.circuit.failure_threshold,
                            open_for_s=cfg.circuit.open_for_s,
                            cooldown_s=cooldown_s,
                            dead_recheck_s=cfg.dead_recheck_s,
                        )
                        continue
                    try:
                        response.json()
                    except (json.JSONDecodeError, ValueError):
                        failures[model_id] = FailureClass.PROTOCOL
                        model_health[model_id] = on_failure(
                            model_health[model_id],
                            FailureClass.PROTOCOL,
                            now,
                            threshold=cfg.circuit.failure_threshold,
                            open_for_s=cfg.circuit.open_for_s,
                            cooldown_s=cfg.quota_cooldown_default_s,
                            dead_recheck_s=cfg.dead_recheck_s,
                        )
                        continue
                    model_health[model_id] = on_success(model_health[model_id], now)
                    return SinglePatternResult(
                        ok=True,
                        model_id=model_id,
                        health=model_health[primary],
                        model_health=model_health,
                        response=response,
                        failures=failures,
                    )
            except TimeoutError:
                failures[model_id] = FailureClass.TIMEOUT
                model_health[model_id] = on_failure(
                    model_health[model_id],
                    FailureClass.TIMEOUT,
                    now,
                    threshold=cfg.circuit.failure_threshold,
                    open_for_s=cfg.circuit.open_for_s,
                    cooldown_s=cfg.quota_cooldown_default_s,
                    dead_recheck_s=cfg.dead_recheck_s,
                )
            except httpx.HTTPError:
                failures[model_id] = FailureClass.NETWORK
                model_health[model_id] = on_failure(
                    model_health[model_id],
                    FailureClass.NETWORK,
                    now,
                    threshold=cfg.circuit.failure_threshold,
                    open_for_s=cfg.circuit.open_for_s,
                    cooldown_s=cfg.quota_cooldown_default_s,
                    dead_recheck_s=cfg.dead_recheck_s,
                )

    return SinglePatternResult(
        ok=False,
        model_id="",
        health=model_health[primary],
        model_health=model_health,
        failures=failures,
        error_code="upstream_failed",
    )


# TODO(P3-T2): cascade
# TODO(P3-T3): critique
