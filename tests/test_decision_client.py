"""P2-T4 System One decision client tests."""

from __future__ import annotations

import json
import time

import httpx
from fakeredis import aioredis

from governor.config import GovernorConfig, Secrets
from governor.router.decision import SystemOneDecisionClient
from governor.router.features import extract


def native_decision(task_type: str, complexity: str, confidence: float) -> dict[str, object]:
    return {
        "model": "jev",
        "answers": {
            "task_type": {
                "type": "choice",
                "choice": task_type,
                "probabilities": {task_type: confidence},
                "confidence": confidence,
            },
            "complexity": {
                "type": "choice",
                "choice": complexity,
                "probabilities": {complexity: confidence},
                "confidence": confidence,
            },
        },
        "usage": {"input_tokens": 10, "output_tokens": 1},
    }


async def test_decision_cache_hit_makes_zero_second_upstream_call(
    cfg: GovernorConfig,
) -> None:
    calls = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200,
            json=native_decision("debug", "normal", 0.9),
        )

    redis = aioredis.FakeRedis(decode_responses=True)
    client = SystemOneDecisionClient(
        cfg,
        redis=redis,
        transport=httpx.MockTransport(handler),
    )
    features = extract(
        "coder",
        {"messages": [{"role": "user", "content": "Debug failing pytest"}]},
        {},
    )
    try:
        first = await client.decide(features)
        second = await client.decide(features)
    finally:
        await client.aclose()
        await redis.aclose()

    assert first.task_type == "debug"
    assert second.task_type == "debug"
    assert second.source == "cache"
    assert second.cache_hit is True
    assert second.attempted_models == ()
    assert calls == 1


async def test_decision_chain_falls_back_to_next_model(
    cfg: GovernorConfig,
) -> None:
    calls: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        model = str(body["model"])
        calls.append(model)
        if model == cfg.decision.chain[0]:
            return httpx.Response(400, json={"error": "unsupported"})
        return httpx.Response(
            200,
            json=native_decision("review", "hard", 0.85),
        )

    redis = aioredis.FakeRedis(decode_responses=True)
    client = SystemOneDecisionClient(
        cfg,
        redis=redis,
        transport=httpx.MockTransport(handler),
    )
    features = extract(
        "coder",
        {"messages": [{"role": "user", "content": "Review this diff"}]},
        {},
    )
    try:
        decision = await client.decide(features)
    finally:
        await client.aclose()
        await redis.aclose()

    assert decision.task_type == "review"
    assert calls[:2] == cfg.decision.chain[:2]
    assert decision.attempt_outcomes
    assert decision.attempt_outcomes[-1] == (cfg.decision.chain[1], "success")


async def test_decision_timeout_never_waits_more_than_budget(
    cfg: GovernorConfig,
) -> None:
    config_timeout = cfg.model_copy(deep=True)
    config_timeout.decision.timeout_ms = 20

    async def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow native decision", request=request)

    redis = aioredis.FakeRedis(decode_responses=True)
    client = SystemOneDecisionClient(
        config_timeout,
        redis=redis,
        transport=httpx.MockTransport(handler),
    )
    features = extract(
        "coder",
        {"messages": [{"role": "user", "content": "Traceback: failing test"}]},
        {},
    )
    started = time.monotonic()
    try:
        decision = await client.decide(features)
    finally:
        await client.aclose()
        await redis.aclose()
    elapsed = time.monotonic() - started

    assert decision.source == "heuristic"
    assert decision.task_type == "debug"
    assert decision.timeout is True
    assert decision.attempt_outcomes
    assert decision.attempt_outcomes[-1][1] == "timeout"
    assert elapsed < 0.2


async def test_cached_decision_applies_current_feature_overrides(
    cfg: GovernorConfig,
) -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=native_decision("chat", "trivial", 0.9),
        )

    redis = aioredis.FakeRedis(decode_responses=True)
    client = SystemOneDecisionClient(
        cfg,
        redis=redis,
        transport=httpx.MockTransport(handler),
    )
    first = extract(
        "coder",
        {"messages": [{"role": "user", "content": "Call a tool"}]},
        {},
    )
    with_tools = extract(
        "coder",
        {
            "messages": [{"role": "user", "content": "Call a tool"}],
            "tools": [{"type": "function", "function": {"name": "run"}}],
        },
        {},
    )
    try:
        initial = await client.decide(first)
        cached = await client.decide(with_tools)
    finally:
        await client.aclose()
        await redis.aclose()

    assert initial.task_type == "chat"
    assert cached.source == "cache"
    assert cached.task_type == "agentic"


async def test_run_native_accepts_custom_questions_and_chains_models(
    cfg: GovernorConfig,
) -> None:
    calls: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        model = str(body["model"])
        calls.append(model)
        if model == "oc/jev-1.13-free":
            return httpx.Response(400, json={"error": "unsupported"})
        return httpx.Response(
            200,
            json={
                "model": model,
                "answers": {
                    "sentiment": {
                        "choice": "positive",
                        "confidence": 0.9,
                        "probabilities": {"positive": 0.9},
                    }
                },
                "usage": {"input_tokens": 10, "output_tokens": 1},
            },
        )

    client = SystemOneDecisionClient(
        cfg,
        secrets=Secrets(upstream_api_key="injected-key"),
        transport=httpx.MockTransport(handler),
    )
    try:
        result = await client.run_native(
            state="A positive test",
            questions={
                "sentiment": {
                    "type": "choice",
                    "instructions": "Choose sentiment",
                    "criteria": {"positive": "positive", "negative": "negative"},
                }
            },
            models=["oc/jev-1.13-free", "openrouter/typesafe/jev-1.13"],
        )
    finally:
        await client.aclose()

    assert calls == ["oc/jev-1.13-free", "openrouter/typesafe/jev-1.13"]
    assert result.model_id == "openrouter/typesafe/jev-1.13"
    assert result.payload is not None
    assert result.payload["answers"]["sentiment"]["choice"] == "positive"


async def test_decision_client_uses_injected_upstream_api_key(
    cfg: GovernorConfig,
) -> None:
    seen_authorization: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen_authorization.append(request.headers.get("authorization", ""))
        return httpx.Response(
            200,
            json=native_decision("chat", "trivial", 0.9),
        )

    redis = aioredis.FakeRedis(decode_responses=True)
    client = SystemOneDecisionClient(
        cfg,
        secrets=Secrets(upstream_api_key="injected-key"),
        redis=redis,
        transport=httpx.MockTransport(handler),
    )
    features = extract(
        "coder",
        {"messages": [{"role": "user", "content": "Simple question"}]},
        {},
    )
    try:
        await client.decide(features)
    finally:
        await client.aclose()
        await redis.aclose()

    assert seen_authorization == ["Bearer injected-key"]


async def test_feature_overrides_native_agentic_and_vision_answers(
    cfg: GovernorConfig,
) -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=native_decision("chat", "trivial", 0.9),
        )

    redis = aioredis.FakeRedis(decode_responses=True)
    client = SystemOneDecisionClient(
        cfg,
        redis=redis,
        transport=httpx.MockTransport(handler),
    )
    agentic = extract(
        "coder",
        {
            "messages": [{"role": "user", "content": "Call tools"}],
            "tools": [{"type": "function", "function": {"name": "run"}}],
        },
        {},
    )
    vision = extract(
        "vision",
        {
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "Describe screenshot"},
                        {"type": "input_image", "image_url": "image"},
                    ],
                }
            ]
        },
        {},
    )
    try:
        agentic_decision = await client.decide(agentic)
        vision_decision = await client.decide(vision)
    finally:
        await client.aclose()
        await redis.aclose()

    assert agentic_decision.task_type == "agentic"
    assert vision_decision.task_type == "vision_ui"
