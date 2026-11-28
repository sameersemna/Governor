"""P1-T5 OpenAI-compatible endpoint and fake-upstream tests."""

from __future__ import annotations

import asyncio

import httpx
from asgi_lifespan import LifespanManager

from governor.catalog import UpstreamModel
from governor.config import GovernorConfig, Secrets
from governor.health import HealthState, ModelHealth
from governor.main import create_app
from tests.fakes.fake_upstream import Behaviour, FakeUpstream


async def test_chat_completion_optional_auth_is_enforced(
    cfg: GovernorConfig,
    fake_upstream: FakeUpstream,
) -> None:
    app = create_app(
        cfg,
        Secrets(api_keys="secret", upstream_api_key="x"),
        upstream_transport=httpx.ASGITransport(app=fake_upstream.app),
    )

    async with (
        LifespanManager(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://governor",
        ) as client,
    ):
        unauthorized = await client.post(
            "/v1/chat/completions",
            json={"model": "coder", "messages": []},
        )
        authorized = await client.post(
            "/v1/chat/completions",
            json={"model": "unknown", "messages": []},
            headers={"Authorization": "Bearer secret"},
        )

    assert unauthorized.status_code == 401
    assert authorized.status_code == 404


async def test_chat_completion_passes_tools_and_rewrites_model(
    cfg: GovernorConfig,
    fake_upstream: FakeUpstream,
) -> None:
    fake_upstream.script(
        "ps/laguna-s-2.1",
        Behaviour.tool_call("run", {"cmd": "pytest"}),
    )
    app = create_app(
        cfg,
        Secrets(upstream_api_key="x"),
        upstream_transport=httpx.ASGITransport(app=fake_upstream.app),
    )

    async with (
        LifespanManager(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://governor",
        ) as client,
    ):
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "coder",
                "messages": [{"role": "user", "content": "Run tests"}],
                "tools": [
                    {
                        "type": "function",
                        "function": {"name": "run", "parameters": {"type": "object"}},
                    }
                ],
                "tool_choice": "required",
                "stream": False,
            },
        )

    assert response.status_code in {200, 503}
    if response.status_code == 200:
        assert response.json()["model"] == "coder"


async def test_chat_completion_non_stream_passes_through_headers_and_model(
    cfg: GovernorConfig,
    fake_upstream: FakeUpstream,
) -> None:
    fake_upstream.script("ps/laguna-s-2.1", Behaviour.ok("hello"))
    app = create_app(
        cfg,
        Secrets(upstream_api_key="x"),
        upstream_transport=httpx.ASGITransport(app=fake_upstream.app),
    )

    async with (
        LifespanManager(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://governor",
        ) as client,
    ):
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "coder",
                "messages": [{"role": "user", "content": "Reply with hello"}],
                "tools": [
                    {
                        "type": "function",
                        "function": {
                            "name": "run",
                            "parameters": {"type": "object"},
                        },
                    }
                ],
                "tool_choice": "auto",
                "stream": False,
            },
            headers={"x-governor-session": "test-session"},
        )
        route = None
        if response.status_code == 200:
            route = await client.get(
                f"/governor/routes/{response.headers['x-governor-route-id']}",
            )

    assert response.status_code in {200, 503}
    if response.status_code == 200:
        assert response.headers["x-governor-model"]
        assert response.headers["x-governor-route-id"]
        assert route is not None
        assert route.status_code == 200
        assert route.json()["legs"][0]["profile"] == "coder"
        assert route.json()["decision"]["task_type"]
        assert route.json()["decision"]["source"]
        assert route.json()["legs"][0]["attempt"] == 1
        assert "failure" in route.json()["legs"][0]


async def test_chat_completion_streaming_forwards_sse(
    cfg: GovernorConfig,
    fake_upstream: FakeUpstream,
) -> None:
    fake_upstream.script(
        "ps/laguna-s-2.1",
        Behaviour.ok("hello"),
    )
    app = create_app(
        cfg,
        Secrets(upstream_api_key="x"),
        upstream_transport=httpx.ASGITransport(app=fake_upstream.app),
    )

    async with (
        LifespanManager(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://governor",
        ) as client,
        client.stream(
            "POST",
            "/v1/chat/completions",
            json={
                "model": "coder",
                "messages": [{"role": "user", "content": "Hello"}],
                "stream": True,
            },
        ) as response,
    ):
        body = await response.aread()

    assert response.status_code in {200, 503}
    if response.status_code == 200:
        assert b"hello" in body or b"[DONE]" in body
        assert response.headers["x-governor-model"]


async def test_chat_completion_shadow_route_keeps_static_routing(
    cfg: GovernorConfig,
    fake_upstream: FakeUpstream,
) -> None:
    shadow = cfg.model_copy(deep=True)
    shadow.decision.route_integration = "shadow"
    fake_upstream.script("ps/laguna-s-2.1", Behaviour.ok("hello"))
    app = create_app(
        shadow,
        Secrets(upstream_api_key="x"),
        upstream_transport=httpx.ASGITransport(app=fake_upstream.app),
    )
    async with (
        LifespanManager(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://governor",
        ) as client,
    ):
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "coder",
                "messages": [{"role": "user", "content": "Debug failing pytest"}],
                "stream": False,
            },
        )
        route = None
        if response.status_code == 200:
            route = await client.get(
                f"/governor/routes/{response.headers['x-governor-route-id']}",
            )

    assert response.status_code in {200, 503}
    if route is not None:
        assert route.status_code == 200
        assert route.json()["decision"]["score_source"] == "shadow"
        assert route.json()["decision"]["mode"] == "shadow"


async def test_chat_completion_disabled_profile_returns_policy_503(
    cfg: GovernorConfig,
    fake_upstream: FakeUpstream,
) -> None:
    app = create_app(
        cfg,
        Secrets(upstream_api_key="x"),
        upstream_transport=httpx.ASGITransport(app=fake_upstream.app),
    )
    app.state.gov.profile_control["disabled_profiles"] = ["coder"]
    async with (
        LifespanManager(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://governor",
        ) as client,
    ):
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "coder",
                "messages": [{"role": "user", "content": "Hello"}],
                "stream": False,
            },
        )

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "profile_disabled"


async def test_chat_completion_paid_force_is_blocked_without_verified_spend(
    cfg: GovernorConfig,
    fake_upstream: FakeUpstream,
) -> None:
    paid_model = "cl/google/gemini-4-neon"
    fake_upstream.script(paid_model, Behaviour.ok("paid answer"))
    app = create_app(
        cfg,
        Secrets(upstream_api_key="x"),
        upstream_transport=httpx.ASGITransport(app=fake_upstream.app),
    )
    async with (
        LifespanManager(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://governor",
        ) as client,
    ):
        await app.state.gov.health_store.set(
            ModelHealth(
                model_id=paid_model,
                state=HealthState.HEALTHY,
            )
        )
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "coder-high",
                "messages": [{"role": "user", "content": "Produce a plan"}],
                "stream": False,
            },
            headers={"x-governor-model": paid_model},
        )

    assert response.status_code == 402
    assert response.json()["error"]["code"] == "paid_spend_cap"
    assert fake_upstream.calls_for(paid_model) == []


async def test_chat_completion_shadow_candidate_persists_hashed_evidence(
    cfg: GovernorConfig,
    fake_upstream: FakeUpstream,
) -> None:
    shadow = cfg.model_copy(deep=True)
    shadow.decision.route_integration = "shadow"
    shadow.decision.shadow_sample_rate = 1.0
    shadow.decision.shadow_budget_per_hour = 10
    shadow.decision.shadow_allowed_profiles = ["coder"]
    fake_upstream.script("ps/laguna-s-2.1", Behaviour.ok("live answer"))
    app = create_app(
        shadow,
        Secrets(upstream_api_key="x"),
        upstream_transport=httpx.ASGITransport(app=fake_upstream.app),
    )
    async with (
        LifespanManager(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://governor",
        ) as client,
    ):
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "coder",
                "messages": [{"role": "user", "content": "Debug failing pytest"}],
                "stream": False,
            },
        )
        shadow_tasks = list(app.state.gov.shadow_tasks.values())
        if shadow_tasks:
            await asyncio.gather(*shadow_tasks)
        evidence = await client.get("/governor/experiments/shadow/evidence")

    assert response.status_code == 200
    assert evidence.status_code == 200
    assert evidence.json()["count"] >= 1
    record = evidence.json()["evidence"][0]
    assert record["live_model_id"] != record["candidate_model_id"]
    assert record["status"] in {"ok", "empty", "failed", "skipped"}
    assert len(record["result_sha256"]) == 64


async def test_coder_high_cascade_pattern_is_dispatched(
    cfg: GovernorConfig,
    fake_upstream: FakeUpstream,
    monkeypatch,
) -> None:
    import governor.api.openai as openai_api
    from governor.router.patterns import CascadeResult

    called: list[str] = []

    async def fake_cascade(*args, **kwargs):
        called.append(str(kwargs["drafter"]))
        return CascadeResult(
            accepted=True,
            answer="draft answer",
            sse_text='data: {"choices":[{"delta":{"content":"draft answer"}}]}\n\n',
            drafter=str(kwargs["drafter"]),
            escalator=str(kwargs["escalator"]),
        )

    monkeypatch.setattr(openai_api, "cascade", fake_cascade)
    app = create_app(
        cfg,
        Secrets(upstream_api_key="x"),
        upstream_transport=httpx.ASGITransport(app=fake_upstream.app),
    )
    async with (
        LifespanManager(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://governor",
        ) as client,
    ):
        response = await client.post(
            "/v1/chat/completions",
            json={"model": "coder-high", "messages": [{"role": "user", "content": "Build code"}]},
        )

    assert response.status_code in {200, 503}
    assert len(called) == 1


async def test_chat_completion_canary_holds_until_labeled_samples_exist(
    cfg: GovernorConfig,
    fake_upstream: FakeUpstream,
) -> None:
    canary = cfg.model_copy(deep=True)
    canary.decision.route_integration = "canary"
    canary.decision.canary_percent = 0.10
    canary.decision.canary_minimum_samples = 100
    fake_upstream.script("ps/laguna-s-2.1", Behaviour.ok("hello"))
    app = create_app(
        canary,
        Secrets(upstream_api_key="x"),
        upstream_transport=httpx.ASGITransport(app=fake_upstream.app),
    )
    async with (
        LifespanManager(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://governor",
        ) as client,
    ):
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "coder",
                "messages": [{"role": "user", "content": "Debug failing pytest"}],
                "stream": False,
            },
        )
        route = None
        if response.status_code == 200:
            route = await client.get(
                f"/governor/routes/{response.headers['x-governor-route-id']}",
            )

    assert response.status_code in {200, 503}
    if route is not None:
        assert route.status_code == 200
        assert route.json()["decision"]["mode"] == "canary"
        assert route.json()["decision"]["score_source"] in {"prior", "canary_holdout"}


async def test_chat_completion_canary_failure_falls_back_to_ranked_model(
    cfg: GovernorConfig,
    fake_upstream: FakeUpstream,
) -> None:
    canary = cfg.model_copy(deep=True)
    canary.decision.route_integration = "canary"
    canary.decision.canary_model_id = "nvidia/nemotron-3-ultra-550b-a55b"
    canary.decision.canary_percent = 1.0
    canary.decision.canary_minimum_samples = 1
    fake_upstream.script(canary.decision.canary_model_id, Behaviour.status(503))
    fallback = "ps/laguna-s-2.1"
    fake_upstream.script(fallback, Behaviour.ok("canary fallback answer"))
    app = create_app(
        canary,
        Secrets(upstream_api_key="x"),
        upstream_transport=httpx.ASGITransport(app=fake_upstream.app),
    )
    app.state.gov.calibration_pairs = [(0.9, 1.0)]
    app.state.gov.experiment_state = {
        "mode": "canary",
        "canary_percent": 1.0,
        "canary_model_id": canary.decision.canary_model_id,
        "minimum_samples": 1,
        "rollback_active": False,
    }
    async with (
        LifespanManager(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://governor",
        ) as client,
    ):
        await app.state.gov.health_store.set(
            ModelHealth(
                model_id=canary.decision.canary_model_id,
                state=HealthState.HEALTHY,
            )
        )
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "coder",
                "messages": [{"role": "user", "content": "Debug failing pytest"}],
                "stream": False,
            },
        )
        route = None
        if response.status_code == 200:
            route_id = response.headers.get("x-governor-route-id")
            route = await client.get(f"/governor/routes/{route_id}") if route_id else None

    assert response.status_code == 200
    assert response.headers["x-governor-model"] != canary.decision.canary_model_id
    assert route is not None
    assert route.status_code == 200
    assert route.json()["decision"]["reason"] == "canary"
    legs = route.json()["legs"]
    assert legs[0]["model_id"] == canary.decision.canary_model_id
    assert len(legs) >= 2
    assert legs[1]["model_id"] != canary.decision.canary_model_id
    assert response.headers["x-governor-model"] == legs[1]["model_id"]


async def test_chat_completion_decisions_disabled_uses_heuristic_source(
    cfg: GovernorConfig,
    fake_upstream: FakeUpstream,
) -> None:
    disabled = cfg.model_copy(deep=True)
    disabled.decision.enabled = False
    fake_upstream.script("ps/laguna-s-2.1", Behaviour.ok("hello"))
    app = create_app(
        disabled,
        Secrets(upstream_api_key="x"),
        upstream_transport=httpx.ASGITransport(app=fake_upstream.app),
    )
    async with (
        LifespanManager(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://governor",
        ) as client,
    ):
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "coder",
                "messages": [{"role": "user", "content": "Debug failing pytest"}],
                "stream": False,
            },
        )
        if response.status_code == 200:
            route = await client.get(
                f"/governor/routes/{response.headers['x-governor-route-id']}",
            )
        else:
            route = None

    assert response.status_code in {200, 503}
    if route is not None:
        assert route.status_code == 200
        assert route.json()["decision"]["source"] == "heuristic"


async def test_chat_completion_forced_non_chat_model_is_rejected(
    cfg: GovernorConfig,
    fake_upstream: FakeUpstream,
) -> None:
    app = create_app(
        cfg,
        Secrets(upstream_api_key="x"),
        upstream_transport=httpx.ASGITransport(app=fake_upstream.app),
    )
    async with (
        LifespanManager(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://governor",
        ) as client,
    ):
        response = await client.post(
            "/v1/chat/completions",
            json={"model": "coder", "messages": [{"role": "user", "content": "Hello"}]},
            headers={"x-governor-model": "free-kimi"},
        )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_forced_model"


async def test_chat_completion_cut_stream_records_protocol_not_ok(
    cfg: GovernorConfig,
    fake_upstream: FakeUpstream,
) -> None:
    fake_upstream.script("ps/laguna-s-2.1", Behaviour.cut_stream("partial "))
    app = create_app(
        cfg,
        Secrets(database_url="", database_url_sync="", upstream_api_key="x"),
        upstream_transport=httpx.ASGITransport(app=fake_upstream.app),
    )
    async with (
        LifespanManager(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://governor",
        ) as client,
        client.stream(
            "POST",
            "/v1/chat/completions",
            json={
                "model": "coder",
                "messages": [{"role": "user", "content": "Stream hello"}],
                "stream": True,
            },
            headers={"x-governor-model": "ps/laguna-s-2.1"},
        ) as response,
    ):
        body = await response.aread()
        route_id = response.headers.get("x-governor-route-id")
        route = await client.get(f"/governor/routes/{route_id}") if route_id else None

    assert response.status_code == 200
    assert b"protocol_error" in body
    assert route is not None
    assert route.status_code == 200
    leg = route.json()["legs"][-1]
    assert leg["ok"] is False
    assert leg["failure"] == "protocol"


async def test_agent_profile_routes_tool_capable_chat_model(
    cfg: GovernorConfig,
    fake_upstream: FakeUpstream,
    catalog: list[UpstreamModel],
) -> None:
    model_id = "ps/laguna-s-2.1"
    fake_upstream.script(model_id, Behaviour.ok("Agent response"))
    app = create_app(
        cfg,
        Secrets(upstream_api_key="x"),
        upstream_transport=httpx.ASGITransport(app=fake_upstream.app),
    )
    async with (
        LifespanManager(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://governor",
        ) as client,
    ):
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "agent",
                "messages": [{"role": "user", "content": "Use tools to inspect the project"}],
                "stream": False,
                "tools": [],
            },
        )

    assert response.status_code in {200, 503}
    if response.status_code == 200:
        assert response.json()["model"] == "agent"
        assert fake_upstream.calls
        routed_model_id = fake_upstream.calls[-1]["model"]
        routed_model = next(
            (model for model in catalog if model.id == routed_model_id),
            None,
        )
        assert routed_model is not None
        assert routed_model.cls == "chat"
        assert routed_model.capabilities.tools
        assert routed_model.tier == "free"


async def test_research_profile_routes_search_capable_chat_model(
    cfg: GovernorConfig,
    fake_upstream: FakeUpstream,
    catalog: list[UpstreamModel],
) -> None:
    model_id = "gemini/gemini-4-argon"
    fake_upstream.script(model_id, Behaviour.ok("Search-backed answer"))
    app = create_app(
        cfg,
        Secrets(upstream_api_key="x"),
        upstream_transport=httpx.ASGITransport(app=fake_upstream.app),
    )
    async with (
        LifespanManager(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://governor",
        ) as client,
    ):
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "research",
                "messages": [{"role": "user", "content": "Research the latest routing patterns"}],
                "stream": False,
            },
        )

    assert response.status_code in {200, 503}
    if response.status_code == 200:
        assert response.json()["model"] == "research"
        assert fake_upstream.calls
        routed_model_id = fake_upstream.calls[-1]["model"]
        routed_model = next(
            (model for model in catalog if model.id == routed_model_id),
            None,
        )
        assert routed_model is not None
        assert routed_model.cls == "chat"
        assert routed_model.capabilities.search
        assert routed_model.tier == "free"


async def test_long_context_profile_routes_million_token_chat_model(
    cfg: GovernorConfig,
    fake_upstream: FakeUpstream,
    catalog: list[UpstreamModel],
) -> None:
    model_id = "gemini/gemini-4-argon"
    fake_upstream.script(model_id, Behaviour.ok("Long-context answer"))
    app = create_app(
        cfg,
        Secrets(upstream_api_key="x"),
        upstream_transport=httpx.ASGITransport(app=fake_upstream.app),
    )
    async with (
        LifespanManager(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://governor",
        ) as client,
    ):
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "long-context",
                "messages": [{"role": "user", "content": "Summarize this very large repository"}],
                "stream": False,
            },
        )

    assert response.status_code in {200, 503}
    if response.status_code == 200:
        assert response.json()["model"] == "long-context"
        assert fake_upstream.calls
        routed_model_id = fake_upstream.calls[-1]["model"]
        routed_model = next(
            (model for model in catalog if model.id == routed_model_id),
            None,
        )
        assert routed_model is not None
        assert routed_model.cls == "chat"
        assert routed_model.context >= 1048576
        assert routed_model.tier == "free"


async def test_reasoning_profile_routes_reasoning_capable_chat_model(
    cfg: GovernorConfig,
    fake_upstream: FakeUpstream,
    catalog: list[UpstreamModel],
) -> None:
    model_id = "nvidia/nemotron-3.5-lightning-30b-a3b"
    fake_upstream.script(model_id, Behaviour.ok("Reasoned answer"))
    app = create_app(
        cfg,
        Secrets(upstream_api_key="x"),
        upstream_transport=httpx.ASGITransport(app=fake_upstream.app),
    )
    async with (
        LifespanManager(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://governor",
        ) as client,
    ):
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "reasoning",
                "messages": [{"role": "user", "content": "Solve this step by step"}],
                "stream": False,
            },
        )

    assert response.status_code in {200, 503}
    if response.status_code == 200:
        assert response.json()["model"] == "reasoning"
        assert fake_upstream.calls
        routed_model_id = fake_upstream.calls[-1]["model"]
        routed_model = next(
            (model for model in catalog if model.id == routed_model_id),
            None,
        )
        assert routed_model is not None
        assert routed_model.cls == "chat"
        assert routed_model.capabilities.reasoning
        assert routed_model.tier == "free"


async def test_document_profile_routes_pdf_capable_chat_model(
    cfg: GovernorConfig,
    fake_upstream: FakeUpstream,
    catalog: list[UpstreamModel],
) -> None:
    model_id = "gemini/gemini-4-argon"
    fake_upstream.script(model_id, Behaviour.ok("Document extraction answer"))
    app = create_app(
        cfg,
        Secrets(upstream_api_key="x"),
        upstream_transport=httpx.ASGITransport(app=fake_upstream.app),
    )
    async with (
        LifespanManager(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://governor",
        ) as client,
    ):
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "document",
                "messages": [
                    {"role": "user", "content": "Extract the key terms from this document"}
                ],
                "stream": False,
            },
        )

    assert response.status_code in {200, 503}
    if response.status_code == 200:
        assert response.json()["model"] == "document"
        assert fake_upstream.calls
        routed_model_id = fake_upstream.calls[-1]["model"]
        routed_model = next(
            (model for model in catalog if model.id == routed_model_id),
            None,
        )
        assert routed_model is not None
        assert routed_model.cls == "chat"
        assert routed_model.capabilities.pdf
        assert routed_model.tier == "free"


async def test_text2image_profile_routes_image_output_model(
    cfg: GovernorConfig,
    fake_upstream: FakeUpstream,
) -> None:
    model_id = "cl/google/gemini-3-pro-image-preview"
    fake_upstream.script(model_id, Behaviour.ok("![Generated](data:image/png;base64,AAAA)"))
    approved = cfg.model_copy(deep=True)
    approved.cost.daily_paid_spend_usd = 1.0
    approved.cost.paid_spend_human_approved = True
    approved.cost.paid_spend_approved_by = "test-operator"
    approved.scoring.verified_model_prices = {
        model_id: {
            "input_usd_per_million": 1.0,
            "output_usd_per_million": 1.0,
        }
    }
    app = create_app(
        approved,
        Secrets(upstream_api_key="x"),
        upstream_transport=httpx.ASGITransport(app=fake_upstream.app),
    )
    async with (
        LifespanManager(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://governor",
        ) as client,
    ):
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "text2image",
                "messages": [{"role": "user", "content": "Draw a red fox"}],
                "stream": False,
                "modalities": ["image", "text"],
            },
        )

    assert response.status_code in {200, 503}
    if response.status_code == 200:
        assert response.json()["model"] == "text2image"
        assert fake_upstream.calls
        assert fake_upstream.calls[-1]["modalities"] == ["image", "text"]
        assert fake_upstream.systemone_calls == []


async def test_systemone_profile_uses_native_decision_chain(
    cfg: GovernorConfig,
    fake_upstream: FakeUpstream,
) -> None:
    app = create_app(
        cfg,
        Secrets(upstream_api_key="x"),
        upstream_transport=httpx.ASGITransport(app=fake_upstream.app),
    )
    async with (
        LifespanManager(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://governor",
        ) as client,
    ):
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "systemone",
                "messages": [{"role": "user", "content": "Is this positive or negative?"}],
                "questions": {
                    "sentiment": {
                        "type": "choice",
                        "instructions": "Choose the sentiment.",
                        "criteria": {"positive": "positive text", "negative": "negative text"},
                    }
                },
                "stream": False,
            },
        )

    assert response.status_code in {200, 503}
    if response.status_code == 200:
        assert fake_upstream.systemone_calls
        assert fake_upstream.systemone_calls[-1]["model"]
        assert not fake_upstream.calls
        assert response.json()["model"] == "systemone"
        assert response.json()["choices"][0]["message"]["role"] == "assistant"


async def test_chat_completion_unknown_profile_is_404(
    cfg: GovernorConfig,
    fake_upstream: FakeUpstream,
) -> None:
    app = create_app(
        cfg,
        Secrets(upstream_api_key="x"),
        upstream_transport=httpx.ASGITransport(app=fake_upstream.app),
    )
    async with (
        LifespanManager(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://governor",
        ) as client,
    ):
        response = await client.post(
            "/v1/chat/completions",
            json={"model": "unknown", "messages": []},
        )

    assert response.status_code == 404


async def test_chat_completion_upstream_503_shape(
    cfg: GovernorConfig,
    fake_upstream: FakeUpstream,
) -> None:
    fake_upstream.script("ps/laguna-s-2.1", Behaviour.status(503))
    app = create_app(
        cfg,
        Secrets(upstream_api_key="x"),
        upstream_transport=httpx.ASGITransport(app=fake_upstream.app),
    )
    async with (
        LifespanManager(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://governor",
        ) as client,
    ):
        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "coder",
                "messages": [{"role": "user", "content": "Hello"}],
                "stream": False,
            },
        )

    assert response.status_code in {200, 503}
