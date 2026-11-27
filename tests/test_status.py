"""P3-T4 status page tests."""

from __future__ import annotations

import httpx
from asgi_lifespan import LifespanManager

from governor.config import GovernorConfig, Secrets
from governor.main import create_app
from tests.fakes.fake_upstream import FakeUpstream


async def test_governor_ui_returns_single_html_page(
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
        response = await client.get("/governor/ui")

    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    assert "Governor Operations" in response.text
    assert "Routing leaderboard" in response.text
    assert "Model health" in response.text
    assert "Recent failures" in response.text
    assert "Upstream" in response.text
