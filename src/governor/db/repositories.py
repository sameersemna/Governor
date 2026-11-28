"""P1-T5 catalog and request-log repositories."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from governor.catalog import UpstreamModel
from governor.db.models import (
    AccountQuotaRow,
    EvalResult,
    EvalRun,
    Model,
    ModelPriceRow,
    PaidSpendCapRow,
    PaidSpendUsageRow,
    ProbeResult,
    RequestLog,
    ScoreSnapshot,
    SecretLifecycleRow,
    Upstream,
)
from governor.db.models import (
    ExperimentTransition as ExperimentTransitionRow,
)
from governor.db.models import (
    RouteOutcome as RouteOutcomeRow,
)
from governor.db.models import (
    RouteTrace as RouteTraceRow,
)
from governor.db.models import (
    ShadowEvidence as ShadowEvidenceRow,
)
from governor.router.scoring import (
    EvalOutcome,
    ProbeOutcome,
    RequestOutcome,
    ScoreBreakdown,
)
from governor.telemetry import RequestLeg, RouteTrace


@dataclass(frozen=True)
class CatalogSyncSummary:
    upstream_id: int
    seen: int
    removed: int
    added: tuple[str, ...] = ()
    removed_ids: tuple[str, ...] = ()
    changed: tuple[str, ...] = ()
    quarantined: tuple[str, ...] = ()
    approved: tuple[str, ...] = ()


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
            existing_rows = (
                await session.execute(
                    select(Model).where(
                        Model.upstream_id == upstream.id,
                    )
                )
            ).scalars()
            existing_by_id = {row.id: row for row in existing_rows}
            initial_sync = len(existing_by_id) == 0
            added: list[str] = []
            removed_ids: list[str] = []
            changed: list[str] = []
            quarantined: list[str] = []
            approved: list[str] = []

            for catalog_model in catalog:
                existing = existing_by_id.get(catalog_model.id)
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
                            verified_search=None,
                            verified_reasoning=None,
                            verified_pdf=None,
                            verified_image_output=None,
                            verified_audio_input=None,
                            verified_video_input=None,
                            verified_at=None,
                            excluded=not initial_sync,
                            excluded_reason=(
                                None if initial_sync else "catalog-quarantine:new-model"
                            ),
                            first_seen_at=now,
                            last_seen_at=now,
                            removed_at=None,
                        )
                    )
                    added.append(catalog_model.id)
                    if initial_sync:
                        approved.append(catalog_model.id)
                    else:
                        quarantined.append(catalog_model.id)
                else:
                    declared_caps = catalog_model.capabilities.model_dump(by_alias=True)
                    capability_or_class_changed = (
                        existing.cls != catalog_model.cls
                        or existing.provider != catalog_model.provider
                        or existing.family != catalog_model.family
                        or existing.tier != catalog_model.tier
                        or existing.context_window != catalog_model.context
                        or existing.max_output != catalog_model.max_completion_tokens
                        or existing.declared_caps != declared_caps
                        or existing.thinking_levels != catalog_model.thinking_levels
                    )
                    existing.upstream_id = upstream.id
                    existing.owned_by = catalog_model.owned_by
                    existing.provider = catalog_model.provider
                    existing.family = catalog_model.family
                    existing.cls = catalog_model.cls
                    existing.tier = catalog_model.tier
                    existing.context_window = catalog_model.context
                    existing.max_output = catalog_model.max_completion_tokens
                    existing.declared_caps = declared_caps
                    existing.thinking_levels = catalog_model.thinking_levels
                    existing.last_seen_at = now
                    existing.removed_at = None
                    if capability_or_class_changed:
                        changed.append(catalog_model.id)
                        if not (
                            existing.excluded_reason
                            and existing.excluded_reason.startswith("admin:")
                        ):
                            existing.excluded = True
                            existing.excluded_reason = "catalog-quarantine:changed"
                        quarantined.append(catalog_model.id)
                    elif not existing.excluded:
                        approved.append(catalog_model.id)

            removed = 0
            rows = (await session.execute(select(Model))).scalars()
            for existing in rows:
                if existing.id not in seen_ids and existing.removed_at is None:
                    existing.removed_at = now
                    existing.excluded = True
                    existing.excluded_reason = "catalog-quarantine:removed"
                    removed_ids.append(existing.id)
                    quarantined.append(existing.id)
                    removed += 1

            await session.commit()
            return CatalogSyncSummary(
                upstream_id=upstream.id,
                seen=len(seen_ids),
                removed=removed,
                added=tuple(sorted(set(added))),
                removed_ids=tuple(sorted(set(removed_ids))),
                changed=tuple(sorted(set(changed))),
                quarantined=tuple(sorted(set(quarantined))),
                approved=tuple(sorted(set(approved))),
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

    async def update_capability_conformance(
        self,
        model_id: str,
        *,
        search: bool | None = None,
        reasoning: bool | None = None,
        pdf: bool | None = None,
        image_output: bool | None = None,
        audio_input: bool | None = None,
        video_input: bool | None = None,
        now: datetime,
    ) -> bool:
        async with self._session_factory() as session:
            model = await session.get(Model, model_id)
            if model is None:
                return False
            model.verified_search = search
            model.verified_reasoning = reasoning
            model.verified_pdf = pdf
            model.verified_image_output = image_output
            model.verified_audio_input = audio_input
            model.verified_video_input = video_input
            model.verified_at = now
            await session.commit()
            return True

    async def list_model_states(self) -> dict[str, dict[str, object]]:
        async with self._session_factory() as session:
            rows = (await session.execute(select(Model))).scalars()
            return {
                row.id: {
                    "excluded": bool(row.excluded),
                    "excluded_reason": row.excluded_reason,
                    "removed_at": row.removed_at,
                }
                for row in rows
            }

    async def set_model_exclusion(
        self,
        model_id: str,
        *,
        excluded: bool,
        reason: str | None,
    ) -> bool:
        async with self._session_factory() as session:
            model = await session.get(Model, model_id)
            if model is None:
                return False
            model.excluded = excluded
            model.excluded_reason = reason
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
                        sample_count=score.sample_count,
                        confidence=score.confidence,
                        prior_version=score.prior_version,
                        policy_version=score.policy_version,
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

    async def list_recent(self, limit: int = 10000) -> list[EvalOutcome]:
        try:
            async with self._session_factory() as session:
                rows = (
                    await session.execute(
                        select(EvalResult).order_by(desc(EvalResult.at)).limit(limit)
                    )
                ).scalars()
                return [
                    EvalOutcome(
                        model_id=row.model_id,
                        profile=row.profile,
                        task_type=row.task_type,
                        score=float(row.score),
                        at=row.at.timestamp(),
                    )
                    for row in rows
                ]
        except Exception:
            return []


class SecretLifecycleRepository:
    def __init__(self, engine: AsyncEngine) -> None:
        self._session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async def upsert(
        self,
        *,
        name: str,
        reference: str,
        previous_reference: str,
        status: str,
        fingerprint: str,
        test_status: str,
        last_test_at: float,
        approved_by: str | None,
        at: float,
    ) -> None:
        try:
            async with self._session_factory() as session:
                await session.merge(
                    SecretLifecycleRow(
                        name=name,
                        reference=reference,
                        previous_reference=previous_reference,
                        status=status,
                        fingerprint=fingerprint,
                        test_status=test_status,
                        last_test_at=last_test_at,
                        approved_by=approved_by,
                        at=datetime.fromtimestamp(at, UTC),
                    )
                )
                await session.commit()
        except Exception:
            return

    async def list_recent(self, limit: int = 10000) -> list[dict[str, object]]:
        try:
            async with self._session_factory() as session:
                rows = (
                    await session.execute(
                        select(SecretLifecycleRow)
                        .order_by(desc(SecretLifecycleRow.at))
                        .limit(limit)
                    )
                ).scalars()
                return [
                    {
                        "name": row.name,
                        "reference": row.reference,
                        "previous_reference": row.previous_reference,
                        "status": row.status,
                        "fingerprint": row.fingerprint,
                        "test_status": row.test_status,
                        "last_test_at": float(row.last_test_at),
                        "approved_by": row.approved_by,
                        "at": row.at.timestamp(),
                    }
                    for row in rows
                ]
        except Exception:
            return []


class CostMetadataRepository:
    def __init__(self, engine: AsyncEngine) -> None:
        self._session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async def write_price(
        self,
        *,
        model_id: str,
        input_usd_per_million: float,
        output_usd_per_million: float,
        source: str,
        verified_at: float,
    ) -> None:
        try:
            async with self._session_factory() as session:
                await session.merge(
                    ModelPriceRow(
                        model_id=model_id,
                        input_usd_per_million=input_usd_per_million,
                        output_usd_per_million=output_usd_per_million,
                        source=source,
                        verified_at=datetime.fromtimestamp(verified_at, UTC),
                    )
                )
                await session.commit()
        except Exception:
            return

    async def list_prices(self) -> list[dict[str, object]]:
        try:
            async with self._session_factory() as session:
                rows = (await session.execute(select(ModelPriceRow))).scalars()
                return [
                    {
                        "model_id": row.model_id,
                        "input_usd_per_million": float(row.input_usd_per_million),
                        "output_usd_per_million": float(row.output_usd_per_million),
                        "source": row.source,
                        "verified_at": row.verified_at.timestamp(),
                    }
                    for row in rows
                ]
        except Exception:
            return []

    async def write_quota(
        self,
        *,
        provider: str,
        remaining: float,
        limit: float,
        reset_at: float,
        source: str,
        verified_at: float,
    ) -> None:
        try:
            async with self._session_factory() as session:
                await session.merge(
                    AccountQuotaRow(
                        provider=provider,
                        remaining=remaining,
                        limit=limit,
                        reset_at=reset_at,
                        source=source,
                        verified_at=datetime.fromtimestamp(verified_at, UTC),
                    )
                )
                await session.commit()
        except Exception:
            return

    async def list_quotas(self) -> list[dict[str, object]]:
        try:
            async with self._session_factory() as session:
                rows = (await session.execute(select(AccountQuotaRow))).scalars()
                return [
                    {
                        "provider": row.provider,
                        "remaining": float(row.remaining),
                        "limit": float(row.limit),
                        "reset_at": float(row.reset_at),
                        "source": row.source,
                        "verified_at": row.verified_at.timestamp(),
                    }
                    for row in rows
                ]
        except Exception:
            return []

    async def write_spend_cap(
        self,
        *,
        daily_usd: float,
        approved: bool,
        approved_by: str,
        at: float,
    ) -> None:
        try:
            async with self._session_factory() as session:
                await session.merge(
                    PaidSpendCapRow(
                        id=1,
                        daily_usd=daily_usd,
                        approved=approved,
                        approved_by=approved_by,
                        at=datetime.fromtimestamp(at, UTC),
                    )
                )
                await session.commit()
        except Exception:
            return

    async def get_spend_cap(self) -> dict[str, object] | None:
        try:
            async with self._session_factory() as session:
                row = await session.get(PaidSpendCapRow, 1)
                if row is None:
                    return None
                return {
                    "daily_usd": float(row.daily_usd),
                    "approved": bool(row.approved),
                    "approved_by": row.approved_by,
                }
        except Exception:
            return None

    async def write_usage(self, *, day: str, usd: float) -> None:
        try:
            async with self._session_factory() as session:
                await session.merge(PaidSpendUsageRow(day=day, usd=usd))
                await session.commit()
        except Exception:
            return

    async def get_usage(self, day: str) -> dict[str, object] | None:
        try:
            async with self._session_factory() as session:
                row = await session.get(PaidSpendUsageRow, day)
                if row is None:
                    return None
                return {"day": row.day, "usd": float(row.usd)}
        except Exception:
            return None


class ExperimentTransitionRepository:
    def __init__(self, engine: AsyncEngine) -> None:
        self._session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async def insert(
        self,
        *,
        mode: str,
        kind: str,
        from_percent: float,
        to_percent: float,
        reason: str,
        approved_by: str | None,
        at: float,
    ) -> None:
        try:
            async with self._session_factory() as session:
                session.add(
                    ExperimentTransitionRow(
                        mode=mode,
                        kind=kind,
                        from_percent=max(0.0, min(1.0, from_percent)),
                        to_percent=max(0.0, min(1.0, to_percent)),
                        reason=reason,
                        approved_by=approved_by,
                        at=datetime.fromtimestamp(at, UTC),
                    )
                )
                await session.commit()
        except Exception:
            return

    async def list_recent(self, limit: int = 10000) -> list[dict[str, object]]:
        try:
            async with self._session_factory() as session:
                rows = (
                    await session.execute(
                        select(ExperimentTransitionRow)
                        .order_by(desc(ExperimentTransitionRow.at))
                        .limit(limit)
                    )
                ).scalars()
                return [
                    {
                        "mode": row.mode,
                        "kind": row.kind,
                        "from_percent": float(row.from_percent),
                        "to_percent": float(row.to_percent),
                        "reason": row.reason,
                        "approved_by": row.approved_by,
                        "at": row.at.timestamp(),
                    }
                    for row in rows
                ]
        except Exception:
            return []


class ShadowEvidenceRepository:
    def __init__(self, engine: AsyncEngine) -> None:
        self._session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async def insert(
        self,
        *,
        route_id: str,
        live_model_id: str,
        candidate_model_id: str,
        profile: str,
        task_type: str,
        status: str,
        latency_ms: int,
        result_sha256: str,
        at: float,
    ) -> None:
        try:
            async with self._session_factory() as session:
                await session.merge(
                    ShadowEvidenceRow(
                        route_id=UUID(route_id),
                        live_model_id=live_model_id,
                        candidate_model_id=candidate_model_id,
                        profile=profile,
                        task_type=task_type,
                        status=status,
                        latency_ms=max(0, latency_ms),
                        result_sha256=result_sha256,
                        at=datetime.fromtimestamp(at, UTC),
                    )
                )
                await session.commit()
        except Exception:
            return

    async def list_recent(self, limit: int = 10000) -> list[dict[str, object]]:
        try:
            async with self._session_factory() as session:
                rows = (
                    await session.execute(
                        select(ShadowEvidenceRow).order_by(desc(ShadowEvidenceRow.at)).limit(limit)
                    )
                ).scalars()
                return [
                    {
                        "route_id": str(row.route_id),
                        "live_model_id": row.live_model_id,
                        "candidate_model_id": row.candidate_model_id,
                        "profile": row.profile,
                        "task_type": row.task_type,
                        "status": row.status,
                        "latency_ms": int(row.latency_ms),
                        "result_sha256": row.result_sha256,
                        "at": row.at.timestamp(),
                    }
                    for row in rows
                ]
        except Exception:
            return []


class ProbeRepository:
    def __init__(self, engine: AsyncEngine) -> None:
        self._session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async def insert_many(
        self,
        *,
        probe_results: list[tuple[str, str, bool, str | None, int | None, int | None]],
    ) -> None:
        async with self._session_factory() as session:
            session.add_all(
                [
                    ProbeResult(
                        model_id=model_id,
                        kind=kind,
                        ok=ok,
                        failure=failure,
                        ttft_ms=ttft_ms,
                        total_ms=total_ms,
                        at=datetime.now(UTC),
                    )
                    for model_id, kind, ok, failure, ttft_ms, total_ms in probe_results
                ]
            )
            await session.commit()

    async def list_recent(self, limit: int = 10000) -> list[ProbeOutcome]:
        try:
            async with self._session_factory() as session:
                rows = (
                    await session.execute(
                        select(ProbeResult).order_by(desc(ProbeResult.at)).limit(limit)
                    )
                ).scalars()
                return [
                    ProbeOutcome(
                        model_id=row.model_id,
                        at=row.at.timestamp(),
                        ok=row.ok,
                        failure=row.failure,
                        ttft_ms=row.ttft_ms,
                        total_ms=row.total_ms,
                    )
                    for row in rows
                ]
        except Exception:
            return []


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
                        session_key=getattr(leg, "session_key", None),
                        http_status=getattr(leg, "http_status", None),
                        ttft_ms=getattr(leg, "ttft_ms", None),
                        total_ms=getattr(leg, "total_ms", None),
                        prompt_tokens=getattr(leg, "prompt_tokens", None),
                        completion_tokens=getattr(leg, "completion_tokens", None),
                        finish_reason=getattr(leg, "finish_reason", None),
                        tool_json_valid=getattr(leg, "tool_json_valid", None),
                        truncated=getattr(leg, "truncated", None),
                        at=datetime.now(UTC),
                        client_retry=leg.client_retry,
                    )
                    for leg in legs
                ]
            )
            await session.commit()

    async def list_recent(self, limit: int = 10000) -> list[RequestOutcome]:
        try:
            async with self._session_factory() as session:
                rows = (
                    await session.execute(
                        select(RequestLog).order_by(desc(RequestLog.at)).limit(limit)
                    )
                ).scalars()
                return [
                    RequestOutcome(
                        model_id=row.model_id,
                        at=row.at.timestamp(),
                        ok=row.ok,
                        profile=row.profile,
                        task_type=row.task_type,
                        failure=row.failure,
                        ttft_ms=row.ttft_ms,
                        total_ms=row.total_ms,
                        prompt_tokens=row.prompt_tokens,
                        completion_tokens=row.completion_tokens,
                        finish_reason=row.finish_reason,
                        tool_json_valid=row.tool_json_valid,
                        truncated=row.truncated,
                        client_retry=row.client_retry,
                    )
                    for row in rows
                ]
        except Exception:
            return []


class RouteTraceRepository:
    def __init__(self, engine: AsyncEngine) -> None:
        self._session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async def insert_many(self, traces: list[RouteTrace]) -> None:
        try:
            async with self._session_factory() as session:
                for trace in traces:
                    await session.merge(
                        RouteTraceRow(
                            route_id=UUID(trace.route_id),
                            profile=trace.profile,
                            status=trace.status,
                            primary_model=trace.primary_model,
                            decision=trace.decision,
                            legs=trace.legs,
                            at=datetime.now(UTC),
                        )
                    )
                await session.commit()
        except Exception:
            return

    async def get(self, route_id: str) -> dict[str, object] | None:
        try:
            async with self._session_factory() as session:
                row = await session.get(
                    RouteTraceRow,
                    UUID(route_id),
                )
                if row is None:
                    return None
                return self._serialize(row)
        except Exception:
            return None

    async def list_recent(self, limit: int = 50) -> list[dict[str, object]]:
        try:
            async with self._session_factory() as session:
                rows = (
                    await session.execute(
                        select(RouteTraceRow).order_by(desc(RouteTraceRow.at)).limit(limit)
                    )
                ).scalars()
                return [self._serialize(row) for row in rows]
        except Exception:
            return []

    @staticmethod
    def _serialize(row: RouteTraceRow) -> dict[str, object]:
        legs = row.legs if isinstance(row.legs, list) else []
        decision = row.decision if isinstance(row.decision, dict) else {}
        return {
            "route_id": str(row.route_id),
            "profile": row.profile,
            "status": row.status,
            "primary_model": row.primary_model,
            "decision": decision,
            "legs": legs,
        }


class RouteOutcomeRepository:
    def __init__(self, engine: AsyncEngine) -> None:
        self._session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async def insert(
        self,
        *,
        route_id: str,
        confidence: float,
        outcome: float,
        basis: str,
        label_source: str = "unknown",
        privacy: str = "unknown",
        model_id: str | None = None,
        profile: str | None = None,
        task_type: str | None = None,
    ) -> None:
        try:
            async with self._session_factory() as session:
                await session.merge(
                    RouteOutcomeRow(
                        route_id=UUID(route_id),
                        confidence=confidence,
                        outcome=outcome,
                        basis=basis,
                        label_source=label_source,
                        privacy=privacy,
                        model_id=model_id,
                        profile=profile,
                        task_type=task_type,
                        at=datetime.now(UTC),
                    )
                )
                await session.commit()
        except Exception:
            return

    async def get(self, route_id: str) -> dict[str, object] | None:
        try:
            async with self._session_factory() as session:
                row = await session.get(RouteOutcomeRow, UUID(route_id))
                if row is None:
                    return None
                return {
                    "route_id": str(row.route_id),
                    "confidence": float(row.confidence),
                    "outcome": float(row.outcome),
                    "basis": row.basis,
                    "label_source": row.label_source,
                    "privacy": row.privacy,
                    "at": row.at.timestamp(),
                    "model_id": row.model_id,
                    "profile": row.profile,
                    "task_type": row.task_type,
                }
        except Exception:
            return None

    async def list_recent(self, limit: int = 10000) -> list[dict[str, object]]:
        try:
            async with self._session_factory() as session:
                rows = (
                    await session.execute(
                        select(RouteOutcomeRow).order_by(desc(RouteOutcomeRow.at)).limit(limit)
                    )
                ).scalars()
                return [
                    {
                        "route_id": str(row.route_id),
                        "confidence": float(row.confidence),
                        "outcome": float(row.outcome),
                        "basis": row.basis,
                        "label_source": row.label_source,
                        "privacy": row.privacy,
                        "at": row.at.timestamp(),
                        "model_id": row.model_id,
                        "profile": row.profile,
                        "task_type": row.task_type,
                    }
                    for row in rows
                ]
        except Exception:
            return []
