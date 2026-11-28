"""Data retention cutoffs and bounded PostgreSQL purge."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from governor.config import StorageConfig
from governor.db.models import (
    EvalResult,
    EvalRun,
    ExperimentTransition,
    HealthEvent,
    ProbeResult,
    RequestLog,
    RouteOutcome,
    RouteTrace,
    ScoreSnapshot,
    ShadowEvidence,
)


@dataclass(frozen=True)
class RetentionCutoffs:
    request_log_at: datetime
    route_trace_at: datetime
    probe_at: datetime
    health_event_at: datetime
    score_snapshot_at: datetime
    route_outcome_at: datetime
    shadow_evidence_at: datetime
    experiment_transition_at: datetime
    eval_at: datetime


@dataclass(frozen=True)
class RetentionPurgeSummary:
    request_logs: int = 0
    route_traces: int = 0
    probe_results: int = 0
    health_events: int = 0
    score_snapshots: int = 0
    route_outcomes: int = 0
    shadow_evidence: int = 0
    experiment_transitions: int = 0
    eval_results: int = 0
    eval_runs: int = 0


def retention_cutoffs(storage: StorageConfig, now: datetime) -> RetentionCutoffs:
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    return RetentionCutoffs(
        request_log_at=now - timedelta(days=storage.request_log_retention_days),
        route_trace_at=now - timedelta(days=storage.route_trace_retention_days),
        probe_at=now - timedelta(days=storage.probe_retention_days),
        health_event_at=now - timedelta(days=storage.health_event_retention_days),
        score_snapshot_at=now - timedelta(days=storage.score_snapshot_retention_days),
        route_outcome_at=now - timedelta(days=storage.route_outcome_retention_days),
        shadow_evidence_at=now - timedelta(days=storage.shadow_evidence_retention_days),
        experiment_transition_at=now - timedelta(days=storage.experiment_transition_retention_days),
        eval_at=now - timedelta(days=storage.eval_retention_days),
    )


class RetentionRepository:
    def __init__(self, engine: AsyncEngine) -> None:
        self._session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async def purge(self, cutoffs: RetentionCutoffs) -> RetentionPurgeSummary:
        counts = {}
        async with self._session_factory() as session:
            counts["request_logs"] = await self._delete(
                session,
                RequestLog,
                RequestLog.at,
                cutoffs.request_log_at,
            )
            counts["route_traces"] = await self._delete(
                session,
                RouteTrace,
                RouteTrace.at,
                cutoffs.route_trace_at,
            )
            counts["probe_results"] = await self._delete(
                session,
                ProbeResult,
                ProbeResult.at,
                cutoffs.probe_at,
            )
            counts["health_events"] = await self._delete(
                session,
                HealthEvent,
                HealthEvent.at,
                cutoffs.health_event_at,
            )
            counts["score_snapshots"] = await self._delete(
                session,
                ScoreSnapshot,
                ScoreSnapshot.at,
                cutoffs.score_snapshot_at,
            )
            counts["route_outcomes"] = await self._delete(
                session,
                RouteOutcome,
                RouteOutcome.at,
                cutoffs.route_outcome_at,
            )
            counts["shadow_evidence"] = await self._delete(
                session,
                ShadowEvidence,
                ShadowEvidence.at,
                cutoffs.shadow_evidence_at,
            )
            counts["experiment_transitions"] = await self._delete(
                session,
                ExperimentTransition,
                ExperimentTransition.at,
                cutoffs.experiment_transition_at,
            )
            counts["eval_results"] = await self._delete(
                session,
                EvalResult,
                EvalResult.at,
                cutoffs.eval_at,
            )
            counts["eval_runs"] = await self._delete(
                session,
                EvalRun,
                EvalRun.started_at,
                cutoffs.eval_at,
            )
            await session.commit()
        return RetentionPurgeSummary(**counts)

    @staticmethod
    async def _delete(
        session: AsyncSession,
        table: type[Any],
        timestamp_column: Any,
        cutoff: datetime,
    ) -> int:
        result = await session.execute(delete(table).where(timestamp_column < cutoff))
        return int(getattr(result, "rowcount", 0) or 0)
