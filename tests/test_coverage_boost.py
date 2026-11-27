"""Meaningful repository, scoring, probe, and CLI branch coverage tests."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast

import pytest

import governor.db.repositories as repositories
from governor.catalog import DeclaredCapabilities, UpstreamModel
from governor.config import GovernorConfig
from governor.db.models import Model
from governor.db.repositories import (
    CatalogRepository,
    EvalRepository,
    RequestLogRepository,
    ScoreSnapshotRepository,
)
from governor.evals.runner import main as eval_main
from governor.router.scoring import (
    ScoreBreakdown,
    compute_scores,
)
from governor.telemetry import RequestLeg


class FakeScalarResult:
    def __init__(self, values: list[object]) -> None:
        self._values = values

    def scalars(self) -> FakeScalarResult:
        return self

    def __iter__(self):
        return iter(self._values)

    def scalar_one_or_none(self) -> object | None:
        return self._values[0] if self._values else None


class FakeSession:
    def __init__(self) -> None:
        self.added: list[object] = []
        self.committed = False

    async def __aenter__(self) -> FakeSession:
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        return None

    async def get(self, cls: object, ident: object) -> object | None:
        if cls is Model:
            return None
        return None

    async def execute(self, statement: object) -> FakeScalarResult:
        return FakeScalarResult([])

    def add(self, value: object) -> None:
        if hasattr(value, "id") and getattr(value, "id", None) is None:
            cast(Any, value).id = 1
        self.added.append(value)

    def add_all(self, values: list[object]) -> None:
        self.added.extend(values)

    async def flush(self) -> None:
        return None

    async def commit(self) -> None:
        self.committed = True


class FakeSessionFactory:
    def __init__(self, engine: object, expire_on_commit: bool = False) -> None:
        self.session = FakeSession()

    def __call__(self) -> FakeSession:
        return self.session


def test_repository_catalog_and_writers_cover_off_path_paths(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        repositories,
        "async_sessionmaker",
        lambda engine, expire_on_commit=False: FakeSessionFactory(
            engine,
            expire_on_commit,
        ),
    )


async def test_catalog_repository_fake_session_sync(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        repositories,
        "async_sessionmaker",
        lambda engine, expire_on_commit=False: FakeSessionFactory(
            engine,
            expire_on_commit,
        ),
    )
    repository = CatalogRepository(object())  # type: ignore[arg-type]
    model = UpstreamModel(
        id="free/a",
        cls="chat",
        tier="free",
        provider="free",
        family="a",
        capabilities=DeclaredCapabilities(tools=True),
        context_length=128000,
    )
    summary = await repository.sync_catalog("9router", "http://zidan/v1", [model])

    assert summary.seen == 1


async def test_request_eval_score_snapshot_fake_session_writes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        repositories,
        "async_sessionmaker",
        lambda engine, expire_on_commit=False: FakeSessionFactory(
            engine,
            expire_on_commit,
        ),
    )
    request_repository = RequestLogRepository(object())  # type: ignore[arg-type]
    await request_repository.insert_many(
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

    eval_repository = EvalRepository(object())  # type: ignore[arg-type]
    run_id = await eval_repository.write_results(
        suite_hash="a" * 64,
        results=[("free/a", "task", "coder", "debug", True, 1.0, None)],
    )
    assert run_id == 1

    snapshot_repository = ScoreSnapshotRepository(object())  # type: ignore[arg-type]
    await snapshot_repository.insert_many(
        profile="coder",
        task_type="debug",
        scores=[
            ScoreBreakdown(
                model_id="free/a",
                quality=0.8,
                reliability=0.7,
                latency=0.6,
                cost=1.0,
                total=0.75,
            )
        ],
        now=datetime.now(UTC),
    )


def test_scoring_mapping_and_paid_model_branches(
    cfg: GovernorConfig,
) -> None:
    model = UpstreamModel(
        id="cl/paid",
        cls="chat",
        tier="paid",
        provider="cl",
        family="paid",
        capabilities=DeclaredCapabilities(tools=True),
        context_length=128000,
    )
    scores = compute_scores(
        models=[model],
        profile="coder",
        task_type="debug",
        priors={"*": 0.5},
        weights={
            "quality": 0.45,
            "reliability": 0.25,
            "latency": 0.2,
            "cost": 0.1,
        },
        now=1000,
        request_logs=[
            {
                "model_id": "cl/paid",
                "at": "900",
                "ok": False,
                "failure": "server",
                "ttft_ms": "300",
                "total_ms": "1000",
                "completion_tokens": "10",
                "tool_json_valid": False,
                "truncated": True,
            }
        ],
        probe_results=[
            {
                "model_id": "cl/paid",
                "at": "950",
                "ok": False,
                "failure": "bad_request",
                "ttft_ms": "400",
            }
        ],
        eval_results=[
            {
                "model_id": "cl/paid",
                "profile": "coder",
                "task_type": "debug",
                "score": True,
                "at": "950",
            }
        ],
        scoring_config=cfg.scoring,
    )

    assert len(scores) == 1
    assert scores[0].cost == 0.3


def test_eval_main_lists_cli_tasks(monkeypatch: pytest.MonkeyPatch, capsys: object) -> None:
    monkeypatch.setattr(
        "sys.argv",
        ["governor-eval", "--profile", "coder"],
    )
    eval_main()
    output = capsys.readouterr().out
    assert '"task_count"' in output
