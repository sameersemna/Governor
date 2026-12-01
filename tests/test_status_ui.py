"""Dashboard UI structure and live-data assertions."""

from __future__ import annotations

import httpx
from asgi_lifespan import LifespanManager

from governor.config import GovernorConfig, Secrets
from governor.main import create_app
from tests.fakes.fake_upstream import FakeUpstream


async def test_status_ui_enforces_optional_api_key(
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
        unauthorized = await client.get("/governor/ui")
        authorized = await client.get(
            "/governor/ui",
            headers={"Authorization": "Bearer secret"},
        )

    assert unauthorized.status_code == 401
    assert authorized.status_code == 200


async def test_status_ui_has_operations_dashboard_sections(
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
    html = response.text
    assert "System overview" in html
    assert "Request activity" in html
    assert "Model health" in html
    assert "Routing leaderboard" in html
    assert "/governor/upstream" in html
    assert "/governor/models" in html
    assert 'id="view-overview"' in html
    assert 'id="view-models"' in html
    assert 'data-sort="id"' in html
    assert 'data-sort="provider"' in html
    assert 'data-sort="health"' in html
    assert 'data-sort="prior"' in html
    assert 'data-sort="tools"' in html
    assert 'data-sort="vision"' in html
    assert "modelSort" in html
    assert "applyModelSort" in html
    assert 'id="view-routes"' in html
    assert 'id="view-requests"' in html
    assert 'id="view-metrics"' in html
    assert 'id="view-decisions"' in html
    assert 'id="decision-graph"' in html
    assert 'getJson("/governor/decisions/graph")' in html
    assert 'id="replay-models"' in html
    assert 'id="replay-run"' in html
    assert 'id="replay-cancel"' in html
    assert 'id="replay-status"' in html
    assert '"/governor/evals/replay"' in html
    assert 'id="experiment-status"' in html
    assert '"/governor/experiments"' in html
    assert "/governor/experiments/canary/approve" in html or "canary/approve" in html
    assert 'id="shadow-evidence-status"' in html
    assert '"/governor/experiments/shadow/evidence"' in html
    assert 'id="calibration-status"' in html
    assert '"/governor/calibration"' in html
    assert 'id="score-status"' in html
    assert '"/governor/scores/status"' in html
    assert 'id="cost-status"' in html
    assert '"/governor/pricing/status"' in html
    assert 'id="profile-control-status"' in html
    assert '"/governor/control/status"' in html
    assert 'id="secret-lifecycle-status"' in html
    assert '"/governor/secrets/status"' in html
    assert 'id="theme-toggle"' in html
    assert 'id="main-content"' in html
    assert 'class="skip-link"' in html
    assert "function applyTheme(theme)" in html
    assert "prefers-reduced-motion" in html
    assert 'role="status" aria-live="polite"' in html
    assert "function openDrawer(drawer" in html
    assert "function trapDrawerFocus(event)" in html
    assert "drawerTriggerDetail" in html
    assert "drawerTriggerRoute" in html
    assert "restore?.focus({" in html
    assert '<dialog class="detail-drawer"' in html
    assert "drawer.showModal()" in html
    assert "drawer.close()" in html
    assert 'drawer.addEventListener("close"' in html
    assert 'EventSource("/governor/events/stream")' in html
    assert "window.confirm(" in html
    assert 'data-tab="decisions"' in html
    assert 'id="view-chat"' in html
    assert 'id="view-settings"' in html
    assert 'id="chat-profile"' in html
    assert 'id="chat-model-select"' in html
    assert 'id="chat-systemone-questions"' in html
    assert 'id="chat-image-preview"' in html
    assert "text2image" in html
    assert "systemone" in html
    assert "agent" in html
    assert "tool-calling" in html
    assert "research" in html
    assert "search-capable" in html
    assert "long-context" in html
    assert "1M" in html
    assert "reasoning" in html
    assert "reasoning-capable" in html
    assert "document" in html
    assert "PDF-capable" in html
    assert 'const documentProfile=chatProfile==="document";' in html
    assert "const document=" not in html
    assert "documentPanel.hidden=!documentProfile" in html
    assert 'id="chat-document-panel"' in html
    assert 'getJson("/v1/models")' in html
    assert "data-profile=" not in html
    assert 'id="chat-prompt"' in html
    assert 'id="chat-send"' in html
    assert 'id="chat-messages"' in html
    assert 'id="chat-upstream-model"' in html
    assert 'id="chat-route-id"' in html
    assert 'id="chat-stream-toggle"' in html
    assert "x-governor-model" in html
    assert "x-governor-route-id" in html
    assert 'fetch("/v1/chat/completions"' in html
    assert 'id="detail-drawer"' in html
    assert 'id="route-drawer"' in html
    assert 'id="view-overview" class="view active"' in html
    assert 'id="view-models" class="view" role="tabpanel"' in html
    assert 'id="detail-drawer"' in html
    assert 'aria-hidden="true" inert' in html
    assert 'data-tab="requests"' in html
    assert 'data-tab="metrics"' in html
    assert 'data-tab="chat"' in html
    assert "activateTab" in html
    assert "location.hash" in html
    assert html.count('<html lang="en">') == 1
    assert html.count("<head>") == 1
    assert 'id="activityChart"' in html
    assert 'fetch("/metrics"' in html
    assert 'getJson("/governor/routes")' in html
    assert "drawActivity(routes" in html
    assert "[.18,.26,.22,.42,.38,.61,.52,.76,.68,.83,.72,.96]" not in html
    assert "System One decision" in html
    assert "governor_decision_total" in html
    assert 'id="catalog-reconciliation"' in html
    assert '"/governor/catalog/reconciliation"' in html
    assert '"/governor/capabilities"' in html
    assert 'id="governor-alert-status"' in html
    assert '"/governor/alerts/status"' in html
    assert 'id="storage-retention-status"' in html
    assert '"/governor/storage/status"' in html


async def test_status_ui_has_viewport_safe_mobile_chat_layout(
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
    html = response.text
    assert 'document.body.classList.toggle("chat-active", tab === "chat");' in html
    assert "body.chat-active .sidebar" in html
    assert "body.chat-active .topbar" in html
    assert "body.chat-active .chat-panel" in html
    assert "height:calc(100dvh - 84px)" in html
    assert "String.fromCharCode(10)" in html
    assert "String.fromCharCode(10,10)" in html
    assert "setInterval(refresh,30000)" in html


async def test_status_ui_has_round2_layout_accessibility_primitives(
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
    html = response.text
    assert "@media (max-width:900px)" in html
    assert "font: 14px/1.5" in html
    assert "text-wrap:balance" in html
    assert "text-wrap:pretty" in html
    assert "font-variant-numeric:tabular-nums" in html
    assert "@media (forced-colors: active)" in html
    assert "@media (prefers-reduced-motion: reduce)" in html
    assert "html { width:100%;max-width:100%;overflow-x:hidden; }" in html
    assert 'nav button[aria-selected="true"]' in html
    assert "--z-sidebar:" in html
    assert "--z-drawer:" in html
    assert "--z-toast:" in html
    assert "--z-skip:" in html
    assert "z-index:var(--z-" in html
    assert "z-index:100;" not in html
    assert "z-index:80;" not in html
    assert "z-index:20;" not in html
    assert "z-index:12;" not in html
    assert 'class="skeleton"' in html
    assert 'role="tablist"' in html
    assert 'role="tab"' in html
    assert "aria-selected=" in html
    assert "ArrowRight" in html
    assert "ArrowLeft" in html
    assert 'event.key==="/"' in html
    assert "metaKey" in html and "ctrlKey" in html
    assert 'id="chat-prompt-error"' in html
    assert 'autocomplete="off"' in html
    assert 'inputmode="text"' in html
    assert 'enterkeyhint="send"' in html
    assert 'spellcheck="false"' in html
    assert "required" in html
    assert 'setAttribute("aria-invalid","true")' in html
    assert "focus({preventScroll:false})" in html
