from __future__ import annotations

import httpx
from asgi_lifespan import LifespanManager

from governor.config import GovernorConfig, Secrets
from governor.main import create_app
from tests.fakes.fake_upstream import FakeUpstream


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
            assert ids == ["coder", "coder-high", "vision"]

            h = await c.get("/healthz")
            assert h.json()["catalog_size"] == 625
