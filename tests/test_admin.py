"""P2-T5 admin API and Prometheus metrics tests."""

from __future__ import annotations

import httpx
import yaml
from asgi_lifespan import LifespanManager
from starlette.requests import Request

from governor.api.admin import governor_events_stream
from governor.config import GovernorConfig, Secrets
from governor.main import create_app
from governor.router.scoring import ScoreBreakdown
from tests.fakes.fake_upstream import FakeUpstream


async def test_admin_calibration_reports_no_unlabeled_evidence(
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
        response = await client.get("/governor/calibration")

    assert response.status_code == 200
    assert response.json()["sample_count"] == 0
    assert response.json()["basis"] == "labeled_eval_or_verified_human_outcome"


async def test_admin_price_quota_and_spend_metadata_is_visible_and_bounded(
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
        price = await client.post(
            "/governor/pricing/import",
            json={
                "model_id": "cl/known",
                "input_usd_per_million": 3.0,
                "output_usd_per_million": 15.0,
                "source": "verified-import",
            },
        )
        price_status = await client.get("/governor/pricing/status")
        quota = await client.post(
            "/governor/quota/import",
            json={
                "provider": "anthropic",
                "remaining": 12,
                "limit": 100,
                "reset_at": 2000000000.0,
                "source": "quota-import",
            },
        )
        quota_status = await client.get("/governor/quota/status")
        spend = await client.post(
            "/governor/spend/cap",
            json={
                "daily_usd": 1.25,
                "approved": True,
                "approved_by": "test-operator",
            },
        )
        spend_status = await client.get("/governor/spend/status")

    assert price.status_code == 200
    assert price_status.status_code == 200
    assert price_status.json()["prices"]["cl/known"]["status"] == "verified"
    assert quota.status_code == 200
    assert quota_status.status_code == 200
    assert quota_status.json()["quotas"]["anthropic"]["status"] == "verified"
    assert spend.status_code == 200
    assert spend_status.status_code == 200
    assert spend_status.json()["cap"]["daily_usd"] == 1.25
    assert spend_status.json()["cap"]["approved"] is True


async def test_admin_secret_lifecycle_never_exposes_values(
    cfg: GovernorConfig,
    fake_upstream: FakeUpstream,
) -> None:
    app = create_app(
        cfg,
        Secrets(upstream_api_key="super-secret-value"),
        upstream_transport=httpx.ASGITransport(app=fake_upstream.app),
    )
    async with (
        LifespanManager(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://governor",
        ) as client,
    ):
        status = await client.get("/governor/secrets/status")
        rotated = await client.post(
            "/governor/secrets/upstream_api_key/rotate",
            json={
                "new_reference": "env://GOVERNOR_UPSTREAM_API_KEY",
                "approved": True,
                "approved_by": "test-operator",
            },
        )
        revoked = await client.post(
            "/governor/secrets/upstream_api_key/revoke",
            json={
                "approved": True,
                "approved_by": "test-operator",
            },
        )

    assert status.status_code == 200
    assert "upstream_api_key" in status.json()["secrets"]
    assert "super-secret-value" not in status.text
    assert rotated.status_code == 200
    assert revoked.status_code == 200


async def test_admin_score_status_reports_sample_confidence_and_versions(
    cfg: GovernorConfig,
    fake_upstream: FakeUpstream,
) -> None:
    app = create_app(
        cfg,
        Secrets(upstream_api_key="x"),
        upstream_transport=httpx.ASGITransport(app=fake_upstream.app),
    )
    app.state.gov.latest_scores[("coder", "debug")] = [
        ScoreBreakdown(
            model_id="free/a",
            quality=0.8,
            reliability=0.9,
            latency=0.7,
            cost=1.0,
            total=0.84,
            sample_count=30,
            confidence=0.5,
            prior_version="prior-v1",
            policy_version="policy-v1",
        )
    ]
    async with (
        LifespanManager(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://governor",
        ) as client,
    ):
        response = await client.get("/governor/scores/status")

    assert response.status_code == 200
    assert response.json()["count"] == 1
    assert response.json()["scores"][0]["sample_count"] == 30
    assert response.json()["scores"][0]["confidence"] == 0.5


async def test_admin_alert_status_reports_active_governor_alerts(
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
        app.state.gov.quarantined_models.add("test/quarantined")
        response = await client.get("/governor/alerts/status")

    assert response.status_code == 200
    alerts = response.json()["alerts"]
    assert isinstance(alerts, list)
    assert any(
        alert["name"] == "catalog-quarantine" and alert["active"] is True for alert in alerts
    )


async def test_admin_capability_conformance_matrix(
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
        matrix = await client.get("/governor/capabilities")
        detail = await client.get("/governor/capabilities/ps/laguna-s-2.1")

    assert matrix.status_code == 200
    assert "ps/laguna-s-2.1" in matrix.json()
    assert detail.status_code == 200
    assert detail.json()["tools"] in {"supported", "unsupported", "declared", "unknown"}


async def test_admin_outcome_ingestion_status_and_generic_adapter(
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
        app.state.gov.route_decisions["route-outcome"] = {
            "task_type": "debug",
            "complexity": "normal",
            "confidence": 0.8,
            "source": "heuristic",
        }
        invalid = await client.post(
            "/governor/outcomes/ingest",
            json={
                "route_id": "route-outcome",
                "basis": "http_success",
                "outcome": 1.0,
                "label_source": "application",
                "privacy": "internal",
            },
        )
        valid = await client.post(
            "/governor/outcomes/ingest",
            json={
                "route_id": "route-outcome",
                "basis": "eval",
                "outcome": 1.0,
                "label_source": "pytest-eval",
                "privacy": "internal",
            },
        )
        status = await client.get("/governor/outcomes/status")

    assert invalid.status_code == 400
    assert valid.status_code == 200
    assert status.status_code == 200
    assert status.json()["count"] >= 1
    assert status.json()["bases"]["eval"] >= 1
    assert status.json()["label_sources"]["pytest-eval"] >= 1
    assert status.json()["privacy"]["internal"] >= 1


async def test_admin_catalog_reconciliation_and_approval(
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
        model_id = "ps/laguna-s-2.1"
        app.state.gov.quarantined_models.add(model_id)
        app.state.gov.excluded_models.add(model_id)
        app.state.gov.catalog_status[model_id] = "quarantined"
        reconciliation = await client.get("/governor/catalog/reconciliation")
        approve = await client.post(
            f"/governor/catalog/{model_id}/approve",
        )
        quarantined = await client.post(
            f"/governor/catalog/{model_id}/quarantine",
        )

    assert reconciliation.status_code == 200
    assert model_id in reconciliation.json()["quarantined"]
    assert approve.status_code == 200
    assert approve.json()["lifecycle"] == "approved"
    assert quarantined.status_code == 200
    assert quarantined.json()["lifecycle"] == "quarantined"


async def test_admin_config_validate_and_publish_is_atomic(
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
        validation = await client.get("/governor/config/validate")
        invalid = await client.post(
            "/governor/config/publish",
            json={"content": yaml.safe_dump({"server": {"port": 0}}, sort_keys=True)},
        )
        before = app.state.gov.cfg.model_dump(mode="python")
        valid = await client.post(
            "/governor/config/publish",
            json={
                "content": yaml.safe_dump(
                    cfg.model_dump(mode="python"),
                    sort_keys=True,
                )
            },
        )
        after = app.state.gov.cfg.model_dump(mode="python")

    assert validation.status_code == 200
    assert validation.json()["valid"] is True
    assert invalid.status_code == 400
    assert invalid.json()["detail"]["issues"]
    assert before == after
    assert valid.status_code == 200
    assert valid.json()["published"] is True
    assert valid.json()["version"] == 1


async def test_admin_experiment_controls_report_safe_canary_defaults(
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
        status = await client.get("/governor/experiments")
        invalid = await client.post(
            "/governor/experiments/canary",
            json={"percent": 1.5, "minimum_samples": 100},
        )
        configured_canary = await client.post(
            "/governor/experiments/canary",
            json={
                "percent": 0.01,
                "minimum_samples": 100,
                "stages": [0.01, 0.05, 0.10],
                "minimum_exposure": 100,
                "human_approved": False,
            },
        )
        blocked_advance = await client.post("/governor/experiments/canary/advance")
        approved = await client.post(
            "/governor/experiments/canary/approve",
            json={"approved_by": "test-operator"},
        )
        shadow = await client.post(
            "/governor/experiments/shadow",
            json={
                "ttl_s": 3600,
                "budget_per_hour": 10,
                "sample_rate": 0.25,
                "allowed_profiles": ["coder", "vision"],
            },
        )
        evidence = await client.get("/governor/experiments/shadow/evidence")

    assert status.status_code == 200
    assert status.json()["mode"] == "task_scores"
    assert status.json()["canary_percent"] == 0.0
    assert status.json()["rollback_active"] is False
    assert invalid.status_code == 422
    assert configured_canary.status_code == 200
    assert configured_canary.json()["canary_stages"] == [0.01, 0.05, 0.10]
    assert blocked_advance.status_code == 200
    assert blocked_advance.json()["reason"] == "human_approval_required"
    assert approved.status_code == 200
    assert approved.json()["canary_human_approved"] is True
    assert shadow.status_code == 200
    assert shadow.json()["mode"] == "shadow"
    assert shadow.json()["shadow_budget_per_hour"] == 10
    assert shadow.json()["shadow_allowed_profiles"] == ["coder", "vision"]
    assert evidence.status_code == 200
    assert evidence.json()["count"] == 0


async def test_admin_profile_controls_disable_maintenance_and_rollback(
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
        disabled = await client.post(
            "/governor/profiles/coder/disable",
            json={"reason": "health regression"},
        )
        maintenance = await client.post(
            "/governor/control/maintenance",
            json={"enabled": True, "reason": "planned failover"},
        )
        status = await client.get("/governor/control/status")
        rollback = await client.post("/governor/control/rollback")

    assert disabled.status_code == 200
    assert disabled.json()["disabled"] is True
    assert maintenance.status_code == 200
    assert maintenance.json()["maintenance"] is True
    assert status.status_code == 200
    assert "coder" in status.json()["disabled_profiles"]
    assert status.json()["maintenance"] is True
    assert rollback.status_code == 200
    assert rollback.json()["maintenance"] is False
    assert rollback.json()["disabled_profiles"] == []


async def test_admin_sse_stream_emits_governor_snapshot(
    cfg: GovernorConfig,
    fake_upstream: FakeUpstream,
) -> None:
    app = create_app(
        cfg,
        Secrets(upstream_api_key="x"),
        upstream_transport=httpx.ASGITransport(app=fake_upstream.app),
    )
    async with LifespanManager(app):

        async def receive() -> dict[str, object]:
            return {"type": "http.request", "body": b"", "more_body": False}

        scope = {
            "type": "http",
            "app": app,
            "method": "GET",
            "path": "/governor/events/stream",
            "root_path": "",
            "scheme": "http",
            "query_string": b"",
            "headers": [],
            "client": ("test", 123),
            "server": ("governor", 20140),
        }
        request = Request(scope, receive)
        response = await governor_events_stream(request)
        assert response.headers["content-type"].startswith("text/event-stream")
        first = await anext(response.body_iterator)
        saw_snapshot = b"data:" in first if isinstance(first, bytes) else "data:" in first

    assert saw_snapshot is True


async def test_admin_replay_is_bounded_and_returns_status(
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
        too_many = await client.post(
            "/governor/evals/replay",
            json={
                "profile": "coder",
                "models": [f"model-{index}" for index in range(cfg.evals.top_k_per_profile + 1)],
            },
        )
        queued = await client.post(
            "/governor/evals/replay",
            json={"profile": "coder", "models": ["free/replay-model"]},
        )
        status = await client.get("/governor/evals/replay")

    assert too_many.status_code == 400
    assert queued.status_code == 200
    assert queued.json()["status"] == "queued"
    assert queued.json()["models"] == ["free/replay-model"]
    assert len(queued.json()["suite_hash"]) == 64
    assert queued.json()["dataset_version"]
    assert queued.json()["policy_version"]
    assert queued.json()["policy"]["route"] == "bounded_representative_replay"
    assert status.status_code == 200
    assert status.json()["count"] == 1


async def test_admin_ranked_models_upstream_routes_and_metrics(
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
        ranked = await client.get(
            "/governor/models",
            params={"profile": "coder", "task_type": "debug"},
        )
        upstream = await client.get("/governor/upstream")
        metrics = await client.get("/metrics")
        missing_route = await client.get("/governor/routes/not-found")

    assert ranked.status_code == 200
    assert isinstance(ranked.json(), list)
    assert upstream.status_code == 200
    assert upstream.json()["catalog_size"] == 625
    assert metrics.status_code == 200
    assert "governor_requests_total" in metrics.text
    assert "governor_decision_total" in metrics.text
    assert "governor_decision_duration_seconds" in metrics.text
    assert missing_route.status_code == 404


async def test_admin_route_list_and_safe_config(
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
        app.state.gov.route_legs["route-test"] = [
            {
                "leg_role": "primary",
                "profile": "coder",
                "model_id": "nvidia/test-model",
                "status": "ok",
                "ok": True,
                "attempt": 1,
                "failure": None,
            }
        ]
        app.state.gov.route_decisions["route-test"] = {
            "task_type": "debug",
            "complexity": "hard",
            "confidence": 0.95,
            "source": "oc/jev-1.13-free",
            "cache_hit": False,
            "duration_ms": 42,
            "attempted_models": ["oc/jev-1.13-free"],
        }
        routes = await client.get("/governor/routes")
        decisions = await client.get("/governor/decisions")
        config = await client.get("/governor/config")

    assert routes.status_code == 200
    assert routes.json()[0]["route_id"] == "route-test"
    assert routes.json()[0]["legs"][0]["profile"] == "coder"
    assert routes.json()[0]["legs"][0]["model_id"] == "nvidia/test-model"
    assert routes.json()[0]["decision"]["task_type"] == "debug"
    assert routes.json()[0]["decision"]["complexity"] == "hard"
    assert routes.json()[0]["decision"]["source"] == "oc/jev-1.13-free"
    assert decisions.status_code == 200
    assert decisions.json()["count"] == 1
    assert decisions.json()["sources"]["oc/jev-1.13-free"] == 1
    assert decisions.json()["task_types"]["debug"] == 1
    assert config.status_code == 200
    assert set(config.json()["profiles"]) == {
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
    }
    assert "api_keys" not in config.json()
    assert "database_url" not in config.json()


async def test_admin_route_history_merges_durable_and_in_memory(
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
        app.state.gov.route_legs["memory-route"] = [
            {
                "leg_role": "primary",
                "profile": "coder",
                "model_id": "free/memory",
                "status": "ok",
                "ok": True,
                "attempt": 1,
            }
        ]
        app.state.gov.route_decisions["memory-route"] = {
            "task_type": "debug",
            "complexity": "normal",
            "confidence": 0.9,
            "source": "heuristic",
        }

        class FakeRouteTraceRepository:
            async def list_recent(
                self,
                limit: int = 50,
            ) -> list[dict[str, object]]:
                return [
                    {
                        "route_id": "durable-route",
                        "profile": "coder",
                        "status": "ok",
                        "primary_model": "free/durable",
                        "decision": {
                            "task_type": "code_gen",
                            "source": "cache",
                        },
                        "legs": [
                            {
                                "leg_role": "primary",
                                "profile": "coder",
                                "model_id": "free/durable",
                                "status": "ok",
                                "ok": True,
                            }
                        ],
                    }
                ]

            async def get(self, route_id: str) -> dict[str, object] | None:
                if route_id == "durable-route":
                    return {
                        "route_id": "durable-route",
                        "profile": "coder",
                        "status": "ok",
                        "primary_model": "free/durable",
                        "decision": {"task_type": "code_gen", "source": "cache"},
                        "legs": [
                            {
                                "leg_role": "primary",
                                "profile": "coder",
                                "model_id": "free/durable",
                                "status": "ok",
                                "ok": True,
                            }
                        ],
                    }
                return None

        app.state.gov.route_trace_repository = FakeRouteTraceRepository()

        routes = await client.get("/governor/routes")
        durable_detail = await client.get("/governor/routes/durable-route")
        decisions = await client.get("/governor/decisions")

    assert routes.status_code == 200
    assert {row["route_id"] for row in routes.json()} >= {
        "memory-route",
        "durable-route",
    }
    assert durable_detail.status_code == 200
    assert durable_detail.json()["legs"][0]["model_id"] == "free/durable"
    assert decisions.status_code == 200
    assert decisions.json()["task_types"]["debug"] == 1
    assert decisions.json()["task_types"]["code_gen"] == 1


async def test_admin_requests_endpoint_uses_route_history(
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
        app.state.gov.route_legs["request-route"] = [
            {
                "leg_role": "primary",
                "profile": "coder",
                "model_id": "free/request-model",
                "status": "ok",
                "ok": True,
                "attempt": 1,
            }
        ]
        app.state.gov.route_decisions["request-route"] = {
            "task_type": "debug",
            "complexity": "normal",
            "source": "heuristic",
        }
        requests = await client.get("/governor/requests")

    assert requests.status_code == 200
    assert requests.json()["count"] == 1
    assert requests.json()["requests"][0]["route_id"] == "request-route"
    assert requests.json()["requests"][0]["profile"] == "coder"
    assert requests.json()["requests"][0]["model_id"] == "free/request-model"
    assert requests.json()["requests"][0]["status"] == "ok"


async def test_admin_downstream_outcome_rejects_http_success_and_links_calibration(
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
        app.state.gov.route_decisions["outcome-route"] = {
            "task_type": "debug",
            "complexity": "normal",
            "confidence": 0.8,
            "source": "heuristic",
            "cache_hit": False,
            "duration_ms": 12,
        }
        response = await client.post(
            "/governor/routes/outcome-route/outcome",
            json={"outcome": 1.0, "basis": "http_success"},
        )
        valid = await client.post(
            "/governor/routes/outcome-route/outcome",
            json={
                "outcome": 1.0,
                "basis": "eval",
                "label_source": "pytest-eval",
                "privacy": "internal",
            },
        )
        calibration = await client.get("/governor/calibration")
        route_detail = await client.get("/governor/routes/outcome-route")

    assert response.status_code == 400
    assert valid.status_code == 200
    assert calibration.status_code == 200
    assert calibration.json()["sample_count"] == 1
    assert calibration.json()["mean_confidence"] == 0.8
    assert calibration.json()["mean_outcome"] == 1.0
    assert route_detail.status_code == 200
    assert route_detail.json()["outcome"]["label_source"] == "pytest-eval"
    assert route_detail.json()["outcome"]["privacy"] == "internal"


async def test_admin_decision_graph_uses_real_route_state(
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
        app.state.gov.route_decisions["graph-route"] = {
            "task_type": "debug",
            "complexity": "hard",
            "confidence": 0.9,
            "source": "oc/jev-1.13-free",
            "cache_hit": False,
            "duration_ms": 42,
            "attempted_models": ["oc/jev-1.13-free"],
            "attempt_outcomes": [{"model": "oc/jev-1.13-free", "outcome": "success"}],
            "timeout": False,
            "score_source": "measured-task",
        }
        app.state.gov.route_legs["graph-route"] = [
            {
                "leg_role": "primary",
                "profile": "coder",
                "model_id": "ps/laguna-s-2.1",
                "status": "ok",
                "ok": True,
                "attempt": 1,
            }
        ]
        response = await client.get("/governor/decisions/graph")

    assert response.status_code == 200
    graph = response.json()
    assert graph["route_count"] == 1
    assert {node["kind"] for node in graph["nodes"]} >= {
        "request",
        "cache",
        "classifier",
        "route",
        "upstream",
        "outcome",
    }
    assert graph["edges"]


async def test_admin_model_detail_ban_and_unban(
    cfg: GovernorConfig,
    fake_upstream: FakeUpstream,
) -> None:
    model_id = "ps/laguna-s-2.1"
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
    ):
        detail = await client.get(f"/governor/models/{model_id}")
        banned = await client.post(
            f"/governor/models/{model_id}/ban",
            json={"reason": "test"},
        )
        unbanned = await client.post(f"/governor/models/{model_id}/unban")

    assert detail.status_code == 200
    assert detail.json()["id"] == model_id
    assert banned.status_code == 200
    assert banned.json()["excluded"] is True
    assert unbanned.status_code == 200
    assert unbanned.json()["excluded"] is False


async def test_admin_requires_api_key_when_configured(
    cfg: GovernorConfig,
    fake_upstream: FakeUpstream,
) -> None:
    app = create_app(
        cfg,
        Secrets(api_keys="secret"),
        upstream_transport=httpx.ASGITransport(app=fake_upstream.app),
    )
    async with (
        LifespanManager(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://governor",
        ) as client,
    ):
        response = await client.get("/governor/upstream")

    assert response.status_code == 401


async def test_admin_probe_unknown_model_returns_404(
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
        response = await client.post("/governor/probe/not/a/model")

    assert response.status_code == 404
