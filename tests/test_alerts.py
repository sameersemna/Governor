"""P4-T3 alert evaluation and notification tests."""

from __future__ import annotations

import httpx

from governor.alerts import AlertStatus, evaluate_governor_alerts, send_alert_webhook


class AlertState:
    def __init__(self) -> None:
        self.catalog_loaded_at = 100.0
        self.quarantined_models = {"test/quarantined"}
        self.route_decisions = {
            "route-no-candidates": {"created_at": 950.0, "timeout": False},
            "route-timeout": {"created_at": 960.0, "timeout": True},
        }
        self.route_legs = {
            "route-no-candidates": [
                {"status": "no_candidates", "failure": "no_candidates"},
            ],
            "route-fallback": [
                {"status": "upstream_failed", "failure": "timeout"},
            ],
            "route-midstream": [
                {"status": "ok", "failure": "protocol"},
            ],
        }
        self.cfg = type(
            "AlertCfg",
            (),
            {
                "alerts": type(
                    "AlertSettings",
                    (),
                    {
                        "stale_catalog_s": 300,
                        "recent_route_window_s": 600,
                        "notification_cooldown_s": 300,
                        "notification_interval_s": 300,
                        "notification_timeout_s": 5,
                        "notification_webhook_url": "",
                    },
                )()
            },
        )()


def test_alert_evaluation_reports_catalog_route_and_timeout_states() -> None:
    alerts = evaluate_governor_alerts(AlertState(), now=1000.0)
    names = {alert.name for alert in alerts if alert.active}

    assert "catalog-stale" in names
    assert "catalog-quarantine" in names
    assert "no-candidates" in names
    assert "decision-timeouts" in names
    assert "midstream-protocol" in names


async def test_alert_webhook_posts_only_alert_payload() -> None:
    captured: dict[str, object] = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["body"] = await request.aread()
        return httpx.Response(204)

    result = await send_alert_webhook(
        "https://example.invalid/governor-alerts",
        [
            AlertStatus(
                name="catalog-stale",
                severity="warning",
                active=True,
                detail="catalog snapshot is stale",
            )
        ],
        timeout_s=1.0,
        transport=httpx.MockTransport(handler),
    )

    assert result is True
    assert captured["url"] == "https://example.invalid/governor-alerts"
    assert b"catalog-stale" in captured["body"]
    assert b"prompt" not in captured["body"]
