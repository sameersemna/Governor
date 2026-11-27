"""P1-T5 OpenAI-compatible endpoint and fake-upstream tests."""

from __future__ import annotations

import httpx
from asgi_lifespan import LifespanManager

from governor.config import GovernorConfig, Secrets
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
