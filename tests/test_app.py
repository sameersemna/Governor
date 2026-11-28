from __future__ import annotations

import httpx
import pytest
from asgi_lifespan import LifespanManager

from governor.config import GovernorConfig, Secrets
from governor.main import create_app
from tests.fakes.fake_upstream import FakeUpstream


def test_secrets_load_environment_database_redis_and_prefix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "GOVERNOR_DATABASE_URL",
        "postgresql+asyncpg://governor:test@latitude:5432/governor",
    )
    monkeypatch.setenv(
        "GOVERNOR_DATABASE_URL_SYNC",
        "postgresql://governor:test@latitude:5432/governor",
    )
    monkeypatch.setenv("GOVERNOR_REDIS_URL", "redis://latitude:6379/3")
    monkeypatch.setenv("GOVERNOR_REDIS_PREFIX", "governor-test:")

    secrets = Secrets(_env_file=None)

    assert secrets.database_url.endswith("/governor")
    assert secrets.database_url_sync.startswith("postgresql://")
    assert secrets.redis_url == "redis://latitude:6379/3"
    assert secrets.redis_prefix == "governor-test:"
    assert secrets.redis_key("health", "model-a") == "governor-test:health:model-a"


async def test_models_endpoint_lists_profiles(
    cfg: GovernorConfig, fake_upstream: FakeUpstream
) -> None:
    app = create_app(
        cfg,
        Secrets(upstream_api_key="x"),
        upstream_transport=httpx.ASGITransport(app=fake_upstream.app),
    )
    async with LifespanManager(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://gov") as c:
            r = await c.get("/v1/models")
            assert r.status_code == 200
            ids = [m["id"] for m in r.json()["data"]]
            assert ids == [
                "coder",
                "coder-high",
                "vision",
                "text2image",
                "systemone",
                "agent",
                "research",
                "long-context",
                "reasoning",
                "document",
            ]

            h = await c.get("/healthz")
            assert h.json()["catalog_size"] == 625


async def test_catalog_refresh_quarantines_new_model(
    cfg: GovernorConfig,
    fake_upstream: FakeUpstream,
) -> None:
    app = create_app(
        cfg,
        Secrets(upstream_api_key="x"),
        upstream_transport=httpx.ASGITransport(app=fake_upstream.app),
    )
    async with LifespanManager(app):
        fake_upstream.models_payload["data"].append(
            {
                "id": "test/new-catalog-model",
                "owned_by": "test",
                "object": "model",
                "context_length": 128000,
                "max_completion_tokens": 64000,
                "capabilities": {
                    "tools": True,
                    "vision": False,
                    "reasoning": False,
                    "imageOutput": False,
                },
            }
        )
        await app.state.gov.refresh_catalog()

        assert "test/new-catalog-model" in app.state.gov.quarantined_models
        assert "test/new-catalog-model" in app.state.gov.excluded_models
        assert app.state.gov.catalog_status["test/new-catalog-model"] == "quarantined"

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://gov") as client:
            response = await client.post(
                "/v1/chat/completions",
                json={
                    "model": "coder",
                    "messages": [{"role": "user", "content": "Hello"}],
                    "stream": False,
                },
                headers={"x-governor-model": "test/new-catalog-model"},
            )

        assert response.status_code == 400
        assert response.json()["error"]["code"] == "invalid_forced_model"


async def test_lifespan_keeps_profiles_when_catalog_upstream_is_down(
    cfg: GovernorConfig,
) -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("9Router unavailable", request=request)

    app = create_app(
        cfg,
        Secrets(upstream_api_key="x"),
        upstream_transport=httpx.MockTransport(handler),
    )

    async with LifespanManager(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://gov") as client:
            health = await client.get("/healthz")
            models = await client.get("/v1/models")

            assert health.status_code == 200
            assert health.json()["catalog_size"] >= 625
            assert [model["id"] for model in models.json()["data"]] == [
                "coder",
                "coder-high",
                "vision",
                "text2image",
                "systemone",
                "agent",
                "research",
                "long-context",
                "reasoning",
                "document",
            ]
