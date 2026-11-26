"""P2-T2 capability probe and verified-capability selection tests."""

from __future__ import annotations

from pathlib import Path

import httpx

from governor.catalog import DeclaredCapabilities, UpstreamModel
from governor.config import GovernorConfig
from governor.probes import probe_tool_capability, probe_vision_capability
from governor.router.features import extract
from governor.router.select import select_route
from governor.upstream import UpstreamClient
from tests.fakes.fake_upstream import Behaviour, FakeUpstream


async def test_tool_probe_accepts_valid_forced_function_call(
    cfg: GovernorConfig,
    fake_upstream: FakeUpstream,
) -> None:
    model_id = "ps/laguna-s-2.1"
    fake_upstream.script(model_id, Behaviour.tool_call("__governor_probe", {"ok": True}))
    client = UpstreamClient(
        cfg,
        transport=httpx.ASGITransport(app=fake_upstream.app),
    )
    try:
        result = await probe_tool_capability(
            client,
            model_id,
            max_tokens=cfg.health.capability_tool_probe_max_tokens,
        )
    finally:
        await client.aclose()

    assert result is True
    assert (
        fake_upstream.calls_for(model_id)[0]["max_tokens"]
        == cfg.health.capability_tool_probe_max_tokens
    )


async def test_tool_probe_rejects_missing_tool_call(
    cfg: GovernorConfig,
    fake_upstream: FakeUpstream,
) -> None:
    model_id = "ps/laguna-s-2.1"
    fake_upstream.script(model_id, Behaviour.ok("I cannot call tools"))
    client = UpstreamClient(
        cfg,
        transport=httpx.ASGITransport(app=fake_upstream.app),
    )
    try:
        result = await probe_tool_capability(
            client,
            model_id,
            max_tokens=cfg.health.capability_tool_probe_max_tokens,
        )
    finally:
        await client.aclose()

    assert result is False


async def test_vision_probe_accepts_gov42(
    cfg: GovernorConfig,
    fake_upstream: FakeUpstream,
) -> None:
    model_id = "gemini/gemini-3.8-flash"
    fake_upstream.script(model_id, Behaviour.ok("42"))
    client = UpstreamClient(
        cfg,
        transport=httpx.ASGITransport(app=fake_upstream.app),
    )
    try:
        result = await probe_vision_capability(
            client,
            model_id,
            Path("evals/assets/gov42.png"),
            max_tokens=cfg.health.capability_vision_probe_max_tokens,
        )
    finally:
        await client.aclose()

    assert result is True


async def test_vision_probe_rejects_missing_42(
    cfg: GovernorConfig,
    fake_upstream: FakeUpstream,
) -> None:
    model_id = "gemini/gemini-3.8-flash"
    fake_upstream.script(model_id, Behaviour.ok("I see a chart"))
    client = UpstreamClient(
        cfg,
        transport=httpx.ASGITransport(app=fake_upstream.app),
    )
    try:
        result = await probe_vision_capability(
            client,
            model_id,
            Path("evals/assets/gov42.png"),
            max_tokens=cfg.health.capability_vision_probe_max_tokens,
        )
    finally:
        await client.aclose()

    assert result is False


def test_selection_prefers_verified_true_over_declared_unknown(
    cfg: GovernorConfig,
) -> None:
    unknown = UpstreamModel(
        id="unknown/model",
        cls="chat",
        tier="free",
        provider="unknown",
        family="unknown",
        capabilities=DeclaredCapabilities(tools=True),
        context_length=128000,
        verified_tools=None,
    )
    verified = UpstreamModel(
        id="verified/model",
        cls="chat",
        tier="free",
        provider="verified",
        family="verified",
        capabilities=DeclaredCapabilities(tools=True),
        context_length=128000,
        verified_tools=True,
    )
    features = extract("coder", {"messages": [{"role": "user", "content": "Implement"}]}, {})

    route = select_route(
        [unknown, verified],
        cfg.profiles["coder"],
        features,
        priors={"*": 0.70},
        now=100,
    )

    assert route.primary == "verified/model"


def test_selection_excludes_verified_false_tools(
    cfg: GovernorConfig,
) -> None:
    rejected = UpstreamModel(
        id="rejected/model",
        cls="chat",
        tier="free",
        provider="rejected",
        family="rejected",
        capabilities=DeclaredCapabilities(tools=True),
        context_length=128000,
        verified_tools=False,
    )
    accepted = UpstreamModel(
        id="accepted/model",
        cls="chat",
        tier="free",
        provider="accepted",
        family="accepted",
        capabilities=DeclaredCapabilities(tools=True),
        context_length=128000,
        verified_tools=True,
    )
    features = extract("coder", {"messages": [{"role": "user", "content": "Implement"}]}, {})

    route = select_route(
        [rejected, accepted],
        cfg.profiles["coder"],
        features,
        priors={"*": 0.70},
        now=100,
    )

    assert route.primary == "accepted/model"
