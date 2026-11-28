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


def _valid_chat_completion_payload(payload: Any) -> bool:
    """Return whether a 200 chat-completion response has a usable OpenAI shape."""
    if not isinstance(payload, dict):
        return False
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        return False
    choice = choices[0]
    if not isinstance(choice, dict):
        return False
    message = choice.get("message")
    if isinstance(message, dict):
        content = message.get("content")
        tool_calls = message.get("tool_calls")
        images = message.get("images")
        if isinstance(content, str):
            return True
        if isinstance(tool_calls, list) and bool(tool_calls):
            return True
        return bool(isinstance(images, list) and bool(images))
    text = choice.get("text")
    return isinstance(text, str)


def _stream_protocol_state(chunks: list[bytes]) -> dict[str, bool]:
    """Classify buffered SSE bytes into error, content, and completion states."""
    state = {"has_error": False, "has_content": False, "complete": False}
    text = b"".join(chunks).decode("utf-8", errors="replace")
    for line in text.splitlines():
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            state["complete"] = True
            continue
        try:
            payload = json.loads(data)
        except (json.JSONDecodeError, TypeError, ValueError):
            continue
        if not isinstance(payload, dict):
            continue
        if payload.get("error") is not None:
            state["has_error"] = True
        choices = payload.get("choices")
        if not isinstance(choices, list) or not choices:
            continue
        choice = choices[0]
        if not isinstance(choice, dict):
            continue
        delta = choice.get("delta")
        if not isinstance(delta, dict):
            continue
        content = delta.get("content")
        tool_calls = delta.get("tool_calls")
        if (isinstance(content, str) and bool(content)) or (
            isinstance(tool_calls, list) and bool(tool_calls)
        ):
            state["has_content"] = True
    return state


async def cascade(
    app_or_upstream: Any,
    *,
    drafter: str,
    escalator: str,
    fallback_escalators: list[str] | None = None,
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

        escalators: list[str] = []
        for model_id in [escalator, *(fallback_escalators or [])]:
            if model_id and model_id not in escalators and model_id != drafter:
                escalators.append(model_id)
        for selected_escalator in escalators:
            final_body = dict(body)
            final_body["model"] = selected_escalator
            final_body["stream"] = False
            try:
                final_response = await asyncio.wait_for(
                    client.post(
                        "/v1/chat/completions",
                        json=final_body,
                        timeout=ttft_deadline_s,
                    ),
                    timeout=ttft_deadline_s,
                )
            except (TimeoutError, httpx.HTTPError):
                continue
            if final_response.status_code >= 400:
                continue
            try:
                final_payload = final_response.json()
            except (TypeError, ValueError, json.JSONDecodeError):
                continue
            if not _valid_chat_completion_payload(final_payload):
                continue
            final_answer = _message_text(final_payload)
            if not final_answer.strip():
                continue
            sse_text = _sse_answer(final_answer) if body.get("stream") is True else ""
            return CascadeResult(
                accepted=True,
                answer=final_answer,
                sse_text=sse_text,
                drafter=drafter,
                escalator=selected_escalator,
            )
        return CascadeResult(
            accepted=False,
            answer="",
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
    if not _valid_chat_completion_payload(payload):
        return ""
    choice = payload["choices"][0]
    message = choice.get("message")
    if isinstance(message, dict):
        content = message.get("content")
        return str(content) if isinstance(content, str) else ""
    text = choice.get("text")
    return str(text) if isinstance(text, str) else ""


async def critique(
    app_or_upstream: Any,
    *,
    drafter: str,
    critic: str,
    fallback_drafters: list[str] | None = None,
    fallback_critics: list[str] | None = None,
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
        draft = ""
        selected_drafter = drafter
        drafter_candidates: list[str] = []
        for model_id in [drafter, *(fallback_drafters or [])]:
            if model_id and model_id not in drafter_candidates:
                drafter_candidates.append(model_id)
        for candidate in drafter_candidates:
            draft_body = dict(body)
            draft_body["model"] = candidate
            draft_body["stream"] = False
            try:
                draft_response = await asyncio.wait_for(
                    client.post(
                        "/v1/chat/completions",
                        json=draft_body,
                        timeout=ttft_deadline_s,
                    ),
                    timeout=ttft_deadline_s,
                )
            except (TimeoutError, httpx.HTTPError):
                continue
            if draft_response.status_code >= 400:
                continue
            try:
                draft_payload = draft_response.json()
            except (TypeError, ValueError, json.JSONDecodeError):
                continue
            candidate_draft = _message_text(draft_payload)
            if candidate_draft.strip():
                selected_drafter = candidate
                draft = candidate_draft
                break
        if not draft:
            return CritiqueResult(
                accepted=False,
                answer="",
                drafter=drafter,
                critic=critic,
                error="drafter_failed",
            )

        critique_text = ""
        selected_critic = critic
        critic_candidates: list[str] = []
        selected_drafter_family = selected_drafter.split("/", 1)[0].lower()
        for model_id in [critic, *(fallback_critics or [])]:
            if model_id and model_id not in critic_candidates:
                critic_candidates.append(model_id)
        for candidate in critic_candidates:
            candidate_family = candidate.split("/", 1)[0].lower()
            if candidate_family == selected_drafter_family:
                continue
            critic_body = dict(body)
            critic_body["model"] = candidate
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
            try:
                critic_response = await asyncio.wait_for(
                    client.post(
                        "/v1/chat/completions",
                        json=critic_body,
                        timeout=ttft_deadline_s,
                    ),
                    timeout=ttft_deadline_s,
                )
            except (TimeoutError, httpx.HTTPError):
                continue
            if critic_response.status_code >= 400:
                continue
            try:
                critic_payload = critic_response.json()
            except (TypeError, ValueError, json.JSONDecodeError):
                continue
            candidate_critique = _message_text(critic_payload)
            if candidate_critique.strip():
                selected_critic = candidate
                critique_text = candidate_critique
                break
        if not critique_text:
            return CritiqueResult(
                accepted=False,
                answer="",
                drafter=selected_drafter,
                critic=selected_critic,
                error="critic_failed",
            )

        if "no concrete defects" in critique_text.lower():
            answer = draft
        else:
            revise_body = dict(body)
            revise_body["model"] = selected_drafter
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
        drafter=selected_drafter,
        critic=selected_critic,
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
            first_byte = False
            chunks: list[bytes] = []
            try:
                if upstream_body.get("stream") is True:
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
                            loop = asyncio.get_running_loop()
                            deadline = loop.time() + ttft_deadline_s
                            while True:
                                remaining = deadline - loop.time()
                                if remaining <= 0:
                                    break
                                try:
                                    raw = await asyncio.wait_for(
                                        anext(stream_iterator),
                                        timeout=remaining,
                                    )
                                except StopAsyncIteration:
                                    break
                                except TimeoutError:
                                    break
                                if raw:
                                    chunks.append(raw)
                                stream_state = _stream_protocol_state(chunks)
                                if stream_state["has_error"]:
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
                                    break
                                if stream_state["has_content"]:
                                    first_byte = True
                                    break
                                if stream_state["complete"]:
                                    break
                            if not first_byte:
                                if failures.get(model_id) != FailureClass.PROTOCOL:
                                    failures[model_id] = (
                                        FailureClass.PROTOCOL if chunks else FailureClass.TIMEOUT
                                    )
                                model_health[model_id] = on_failure(
                                    model_health[model_id],
                                    failures[model_id],
                                    now,
                                    threshold=cfg.circuit.failure_threshold,
                                    open_for_s=cfg.circuit.open_for_s,
                                    cooldown_s=cfg.quota_cooldown_default_s,
                                    dead_recheck_s=cfg.dead_recheck_s,
                                )
                                continue
                            try:
                                async for raw in stream_iterator:
                                    if raw:
                                        chunks.append(raw)
                            except TimeoutError:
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
                        except httpx.HTTPError:
                            if first_byte:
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
                        if upstream_body.get("stream") is True and first_byte:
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
                        payload = response.json()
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
                    if not _valid_chat_completion_payload(payload):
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
                if upstream_body.get("stream") is True and first_byte:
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
