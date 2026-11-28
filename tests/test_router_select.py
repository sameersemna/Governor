"""P1-T3 static-prior route selection acceptance tests."""

from __future__ import annotations

import httpx

from governor.catalog import DeclaredCapabilities, UpstreamModel
from governor.config import GovernorConfig
from governor.health import HealthState, ModelHealth
from governor.router.features import extract
from governor.router.select import select_route
from governor.upstream import UpstreamClient


def test_coder_select_never_uses_paid_non_chat_or_no_tools(
    cfg: GovernorConfig,
    catalog: list[UpstreamModel],
) -> None:
    features = extract("coder", {"messages": [{"role": "user", "content": "Fix bug"}]}, {})

    route = select_route(
        catalog,
        cfg.profiles["coder"],
        features,
        priors=cfg.priors["coder"],
        now=100,
    )

    chosen = {route.primary, *route.fallbacks}
    by_id = {model.id: model for model in catalog}
    assert route.primary
    assert all(by_id[model_id].cls == "chat" for model_id in chosen)
    assert all(by_id[model_id].tier == "free" for model_id in chosen)
    assert all(by_id[model_id].capabilities.tools for model_id in chosen)


def test_vision_request_never_selects_non_vision_model(
    cfg: GovernorConfig,
    catalog: list[UpstreamModel],
) -> None:
    features = extract(
        "vision",
        {
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "Describe"},
                        {"type": "image_url", "image_url": {"url": "image"}},
                    ],
                }
            ]
        },
        {},
    )

    route = select_route(
        catalog,
        cfg.profiles["vision"],
        features,
        priors=cfg.priors["vision"],
        now=100,
    )

    by_id = {model.id: model for model in catalog}
    chosen = {route.primary, *route.fallbacks}
    assert route.primary
    assert all(by_id[model_id].capabilities.vision for model_id in chosen)


def test_context_overflow_filters_models(
    cfg: GovernorConfig,
    catalog: list[UpstreamModel],
) -> None:
    features = extract(
        "coder",
        {
            "messages": [{"role": "user", "content": "x" * 100000}],
            "max_tokens": 9000,
        },
        {},
    )

    route = select_route(
        catalog,
        cfg.profiles["coder"],
        features,
        priors=cfg.priors["coder"],
        routing_config=cfg.routing,
        now=100,
    )

    by_id = {model.id: model for model in catalog}
    if route.primary:
        context_required = route.primary
        assert by_id[context_required].context >= 9000


def test_cooldown_model_is_skipped(
    cfg: GovernorConfig,
    catalog: list[UpstreamModel],
) -> None:
    features = extract("coder", {"messages": [{"role": "user", "content": "Fix bug"}]}, {})
    health = {
        model.id: ModelHealth(model_id=model.id, state=HealthState.COOLDOWN, until=500)
        for model in catalog
        if model.cls == "chat"
    }

    route = select_route(
        catalog,
        cfg.profiles["coder"],
        features,
        health_states=health,
        priors=cfg.priors["coder"],
        now=100,
    )

    assert not route.primary
    assert "no routable" in route.reason


def test_fallbacks_prefer_different_providers(
    cfg: GovernorConfig,
    catalog: list[UpstreamModel],
) -> None:
    features = extract("coder", {"messages": [{"role": "user", "content": "Fix bug"}]}, {})
    route = select_route(
        catalog,
        cfg.profiles["coder"],
        features,
        priors=cfg.priors["coder"],
        now=100,
    )

    by_id = {model.id: model for model in catalog}
    assert route.primary
    primary_provider = by_id[route.primary].provider
    fallback_providers = [by_id[model_id].provider for model_id in route.fallbacks]
    assert len(route.fallbacks) <= cfg.routing.max_fallbacks
    assert all(provider != primary_provider for provider in fallback_providers)


async def test_upstream_chat_completion_accepts_per_request_timeout(
    cfg: GovernorConfig,
) -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/chat/completions")
        return httpx.Response(200, json={"ok": True})

    transport = httpx.MockTransport(handler)
    client = UpstreamClient(
        cfg,
        transport=transport,
    )
    try:
        response = await client.chat_completion(
            {"model": "ps/laguna-s-2.1", "messages": []},
            request_timeout=1.25,
        )
        assert response.status_code == 200
    finally:
        await client.aclose()


def test_live_healthy_model_beats_unknown_higher_prior(
    cfg: GovernorConfig,
    catalog: list[UpstreamModel],
) -> None:
    features = extract("coder", {"messages": [{"role": "user", "content": "Fix"}]}, {})
    candidates = [
        model
        for model in catalog
        if model.id
        in {
            "gemini/gemini-3.5-flash-lite",
            "nvidia/poolside/laguna-xs-2.1",
            "ps/laguna-s-2.1",
        }
    ]
    health = {
        model.id: (
            ModelHealth(model_id=model.id, state=HealthState.HEALTHY)
            if model.id
            in {
                "gemini/gemini-3.5-flash-lite",
                "nvidia/poolside/laguna-xs-2.1",
            }
            else ModelHealth(model_id=model.id, state=HealthState.OPEN, until=1000)
        )
        for model in candidates
    }

    route = select_route(
        candidates,
        cfg.profiles["coder"],
        features,
        priors={
            "*laguna-s*": 0.95,
            "*": 0.50,
        },
        health_states=health,
        now=100,
    )

    assert route.primary in {
        "gemini/gemini-3.5-flash-lite",
        "nvidia/poolside/laguna-xs-2.1",
    }


def test_task_aware_scores_override_static_prior_ranking(
    cfg: GovernorConfig,
) -> None:
    from governor.router.decision import Decision

    faster = UpstreamModel(
        id="provider/faster",
        cls="chat",
        tier="free",
        provider="provider",
        family="faster",
        capabilities=DeclaredCapabilities(tools=True),
        context_length=128000,
    )
    reliable = UpstreamModel(
        id="provider/reliable",
        cls="chat",
        tier="free",
        provider="provider",
        family="reliable",
        capabilities=DeclaredCapabilities(tools=True),
        context_length=128000,
    )
    features = extract("coder", {"messages": [{"role": "user", "content": "Debug the crash"}]}, {})
    decision = Decision(
        task_type="debug",
        complexity="hard",
        confidence=0.95,
        source="oc/jev-1.13-free",
    )

    route = select_route(
        [faster, reliable],
        cfg.profiles["coder"],
        features,
        priors={"*": 0.80, "*reliable*": 0.40, "*faster*": 0.40},
        measured_scores={"provider/faster": 0.55, "provider/reliable": 0.91},
        decision=decision,
        task_score_weight=0.35,
        now=100,
    )

    assert route.primary == "provider/reliable"
    assert route.decision_task_type == "debug"
    assert route.decision_complexity == "hard"
    assert route.decision_source == "oc/jev-1.13-free"


def test_task_score_absent_falls_back_to_static_prior(
    cfg: GovernorConfig,
) -> None:
    higher_prior = UpstreamModel(
        id="provider/higher",
        cls="chat",
        tier="free",
        provider="provider",
        family="higher",
        capabilities=DeclaredCapabilities(tools=True),
        context_length=128000,
    )
    lower_prior = UpstreamModel(
        id="provider/lower",
        cls="chat",
        tier="free",
        provider="provider",
        family="lower",
        capabilities=DeclaredCapabilities(tools=True),
        context_length=128000,
    )
    features = extract("coder", {"messages": [{"role": "user", "content": "Fix bug"}]}, {})

    route = select_route(
        [lower_prior, higher_prior],
        cfg.profiles["coder"],
        features,
        priors={"*higher*": 0.90, "*": 0.50},
        now=100,
    )

    assert route.primary == "provider/higher"
    assert route.score_source == "prior"
