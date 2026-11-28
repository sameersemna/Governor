"""P4-T4 retention purge tests."""

from __future__ import annotations

from datetime import UTC, datetime

import httpx
from asgi_lifespan import LifespanManager

from governor.config import GovernorConfig, Secrets
from governor.main import create_app
from governor.retention import RetentionPurgeSummary, retention_cutoffs
from tests.fakes.fake_upstream import FakeUpstream


def test_retention_cutoffs_are_derived_from_config(cfg: GovernorConfig) -> None:
    now = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
    cutoffs = retention_cutoffs(cfg.storage, now)

    assert cutoffs.request_log_at < now
    assert cutoffs.route_trace_at < now
    assert cutoffs.probe_at < now
    assert cutoffs.eval_at < now
    assert cutoffs.score_snapshot_at < now
    assert cutoffs.route_outcome_at < now
    assert cutoffs.shadow_evidence_at < now
    assert cutoffs.experiment_transition_at < now


async def test_admin_retention_status_and_manual_purge(
    cfg: GovernorConfig,
    fake_upstream: FakeUpstream,
) -> None:
    class FakeRetentionRepository:
        async def purge(self, cutoffs: object) -> RetentionPurgeSummary:
            return RetentionPurgeSummary(
                request_logs=3,
                route_traces=2,
                probe_results=1,
                health_events=4,
                score_snapshots=5,
                route_outcomes=1,
                eval_results=2,
                eval_runs=1,
            )

    app = create_app(
        cfg,
        Secrets(database_url="", database_url_sync="", upstream_api_key="x"),
        upstream_transport=httpx.ASGITransport(app=fake_upstream.app),
    )
    app.state.gov.retention_repository = FakeRetentionRepository()
    async with (
        LifespanManager(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://governor",
        ) as client,
    ):
        status = await client.get("/governor/storage/status")
        purge = await client.post("/governor/storage/purge")

    assert status.status_code == 200
    assert status.json()["retention"]["request_log_retention_days"] == 30
    assert purge.status_code == 200
    assert purge.json()["request_logs"] == 3
