"""P1-T5 catalog and request-log repositories."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from governor.catalog import UpstreamModel
from governor.db.models import (
    EvalResult,
    EvalRun,
    Model,
    RequestLog,
    ScoreSnapshot,
    Upstream,
)
from governor.router.scoring import ScoreBreakdown
from governor.telemetry import RequestLeg


@dataclass(frozen=True)
class CatalogSyncSummary:
    upstream_id: int
    seen: int
    removed: int


class CatalogRepository:
    def __init__(self, engine: AsyncEngine) -> None:
        self._session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async def sync_catalog(
        self,
        upstream_name: str,
        upstream_base_url: str,
        catalog: list[UpstreamModel],
    ) -> CatalogSyncSummary:
        async with self._session_factory() as session:
            upstream = await self._get_or_create_upstream(
                session,
                upstream_name,
                upstream_base_url,
            )
            now = datetime.now(UTC)
            seen_ids = {catalog_model.id for catalog_model in catalog}

            for catalog_model in catalog:
                existing = await session.get(Model, catalog_model.id)
                if existing is None:
                    session.add(
                        Model(
                            id=catalog_model.id,
                            upstream_id=upstream.id,
                            owned_by=catalog_model.owned_by,
                            provider=catalog_model.provider,
                            family=catalog_model.family,
                            cls=catalog_model.cls,
                            tier=catalog_model.tier,
                            context_window=catalog_model.context,
                            max_output=catalog_model.max_completion_tokens,
                            declared_caps=catalog_model.capabilities.model_dump(by_alias=True),
                            thinking_levels=catalog_model.thinking_levels,
                            verified_tools=None,
                            verified_vision=None,
                            verified_at=None,
                            excluded=False,
                            excluded_reason=None,
                            first_seen_at=now,
                            last_seen_at=now,
                            removed_at=None,
                        )
                    )
                else:
                    existing.upstream_id = upstream.id
                    existing.owned_by = catalog_model.owned_by
                    existing.provider = catalog_model.provider
                    existing.family = catalog_model.family
                    existing.cls = catalog_model.cls
                    existing.tier = catalog_model.tier
                    existing.context_window = catalog_model.context
                    existing.max_output = catalog_model.max_completion_tokens
                    existing.declared_caps = catalog_model.capabilities.model_dump(by_alias=True)
                    existing.thinking_levels = catalog_model.thinking_levels
                    existing.last_seen_at = now
                    existing.removed_at = None

            removed = 0
            rows = (await session.execute(select(Model))).scalars()
            for existing in rows:
                if existing.id not in seen_ids and existing.removed_at is None:
                    existing.removed_at = now
                    removed += 1

            await session.commit()
            return CatalogSyncSummary(
                upstream_id=upstream.id,
                seen=len(seen_ids),
                removed=removed,
            )

    @staticmethod
    async def _get_or_create_upstream(
        session: AsyncSession,
        name: str,
        base_url: str,
    ) -> Upstream:
        result = await session.execute(select(Upstream).where(Upstream.name == name))
        upstream = result.scalar_one_or_none()
        if upstream is not None:
            upstream.base_url = base_url
            return upstream
        upstream = Upstream(
            name=name,
            base_url=base_url,
            created_at=datetime.now(UTC),
        )
        session.add(upstream)
        await session.flush()
        return upstream

    async def update_verified_capabilities(
        self,
        model_id: str,
        *,
        verified_tools: bool,
        verified_vision: bool,
        now: datetime,
    ) -> bool:
        async with self._session_factory() as session:
            model = await session.get(Model, model_id)
            if model is None:
                return False
            model.verified_tools = verified_tools
            model.verified_vision = verified_vision
            model.verified_at = now
            await session.commit()
            return True


class ScoreSnapshotRepository:
    def __init__(self, engine: AsyncEngine) -> None:
        self._session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async def insert_many(
        self,
        *,
        profile: str,
        task_type: str,
        scores: list[ScoreBreakdown],
        now: datetime,
    ) -> None:
        async with self._session_factory() as session:
            session.add_all(
                [
                    ScoreSnapshot(
                        profile=profile,
                        task_type=task_type,
                        model_id=score.model_id,
                        quality=score.quality,
                        reliability=score.reliability,
                        latency=score.latency,
                        cost=score.cost,
                        total=score.total,
                        at=now,
                    )
                    for score in scores
                ]
            )
            await session.commit()


class EvalRepository:
    def __init__(self, engine: AsyncEngine) -> None:
        self._session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async def write_results(
        self,
        *,
        suite_hash: str,
        results: list[tuple[str, str, str, str, bool, float, str | None]],
    ) -> int:
        async with self._session_factory() as session:
            run = EvalRun(
                suite_hash=suite_hash,
                started_at=datetime.now(UTC),
                note="nightly governor eval",
            )
            session.add(run)
            await session.flush()
            now = datetime.now(UTC)
            for model_id, task_id, profile, task_type, passed, score, detail in results:
                session.add(
                    EvalResult(
                        run_id=run.id,
                        model_id=model_id,
                        task_id=task_id,
                        profile=profile,
                        task_type=task_type,
                        passed=passed,
                        score=score,
                        detail=detail,
                        at=now,
                    )
                )
            run.finished_at = datetime.now(UTC)
            await session.commit()
            return run.id


class RequestLogRepository:
    def __init__(self, engine: AsyncEngine) -> None:
        self._session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async def insert_many(self, legs: list[RequestLeg]) -> None:
        async with self._session_factory() as session:
            session.add_all(
                [
                    RequestLog(
                        route_id=UUID(leg.route_id),
                        profile=leg.profile,
                        model_id=leg.model_id,
                        leg_role=leg.leg_role,
                        pattern=leg.pattern,
                        stream=leg.stream,
                        ok=leg.ok,
                        failure=leg.failure,
                        task_type=leg.task_type,
                        complexity=leg.complexity,
                        decision_source=leg.decision_source,
                        at=datetime.now(UTC),
                        client_retry=leg.client_retry,
                    )
                    for leg in legs
                ]
            )
            await session.commit()
