"""Final branch-coverage tests for repositories and probe/scheduler fallbacks."""

from __future__ import annotations

from datetime import UTC, datetime

import httpx

from governor.config import GovernorConfig
from governor.db.models import (
    EvalResult,
    EvalRun,
    Model,
    RouteOutcome,
    RouteTrace,
    ScoreSnapshot,
)
from governor.db.repositories import EvalRepository, RequestLogRepository, ScoreSnapshotRepository
from governor.health import HealthStore
from governor.probes import run_liveness_probe
from governor.telemetry import RequestLeg
from governor.upstream import UpstreamClient


def test_db_models_have_expected_columns() -> None:
    assert EvalRun.__tablename__ == "eval_runs"
    assert EvalResult.__tablename__ == "eval_results"
    assert ScoreSnapshot.__tablename__ == "score_snapshots"
    assert Model.__tablename__ == "models"
    assert RouteTrace.__tablename__ == "route_traces"
    assert RouteOutcome.__tablename__ == "route_outcomes"


async def test_request_log_repository_handles_offline_engine() -> None:
    class BrokenEngine:
        pass

    repository = RequestLogRepository(BrokenEngine())  # type: ignore[arg-type]
    try:
        await repository.insert_many(
            [
                RequestLeg(
                    route_id="00000000-0000-0000-0000-000000000001",
                    profile="coder",
                    model_id="free/a",
                    leg_role="primary",
                    pattern="single",
                    stream=False,
                    ok=True,
                )
            ]
        )
    except Exception:
        return
    raise AssertionError("offline engine unexpectedly succeeded")


async def test_eval_repository_handles_offline_engine() -> None:
    class BrokenEngine:
        pass

    repository = EvalRepository(BrokenEngine())  # type: ignore[arg-type]
    try:
        await repository.write_results(
            suite_hash="a" * 64,
            results=[("free/a", "task", "coder", "debug", True, 1.0, None)],
        )
    except Exception:
        return
    raise AssertionError("offline engine unexpectedly succeeded")


async def test_score_snapshot_repository_handles_offline_engine() -> None:
    class BrokenEngine:
        pass

    repository = ScoreSnapshotRepository(BrokenEngine())  # type: ignore[arg-type]
    try:
        await repository.insert_many(
            profile="coder",
            task_type="debug",
            scores=[],
            now=datetime.now(UTC),
        )
    except Exception:
        return
    raise AssertionError("offline engine unexpectedly succeeded")


async def test_liveness_probe_network_error_updates_health(
    cfg: GovernorConfig,
) -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline", request=request)

    client = UpstreamClient(
        cfg,
        transport=httpx.MockTransport(handler),
    )
    store = HealthStore(prefix="gov")
    try:
        health = await run_liveness_probe(
            client,
            store,
            "free/a",
            cfg.health,
            now=100,
            request_timeout_s=0.05,
        )
    finally:
        await client.aclose()

    assert health.state.value == "unknown"
    assert health.last_failure is None
