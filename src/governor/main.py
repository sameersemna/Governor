"""FastAPI application factory and entrypoint."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import structlog
import uvicorn
from fastapi import FastAPI
from redis.asyncio import Redis

from governor.api.admin import router as admin_router
from governor.api.openai import router as openai_router
from governor.catalog import UpstreamModel, catalog_diff, parse_models
from governor.config import GovernorConfig, Secrets, load_config
from governor.db import create_database_engine
from governor.db.repositories import (
    CatalogRepository,
    CostMetadataRepository,
    EvalRepository,
    ExperimentTransitionRepository,
    ProbeRepository,
    RequestLogRepository,
    RouteOutcomeRepository,
    RouteTraceRepository,
    ScoreSnapshotRepository,
    SecretLifecycleRepository,
    ShadowEvidenceRepository,
)
from governor.health import HealthStore, RedisHealthAdapter
from governor.probes import GovernorScheduler
from governor.retention import RetentionPurgeSummary, RetentionRepository
from governor.router.decision import RedisDecisionAdapter, SystemOneDecisionClient
from governor.router.scoring import ScoreBreakdown
from governor.router.select import RedisPinStore
from governor.secret_lifecycle import secret_fingerprint
from governor.telemetry import (
    RedisClientRetryTracker,
    RequestLeg,
    RouteTrace,
    RouteTraceWriter,
    TelemetryWriter,
)
from governor.upstream import UpstreamClient

SNAPSHOT_FIXTURE = (
    Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "9router_models.json"
)


class AppState:
    """Process-wide state. Real persistence lives in Postgres/Redis (see docs/DATA_MODEL.md)."""

    def __init__(
        self,
        cfg: GovernorConfig,
        upstream: UpstreamClient,
        secrets: Secrets,
        upstream_transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.cfg = cfg
        self.last_good_config = cfg.model_copy(deep=True)
        self.profile_control: dict[str, Any] = {
            "maintenance": cfg.controls.maintenance,
            "kill_switch": cfg.controls.kill_switch,
            "disabled_profiles": list(cfg.controls.disabled_profiles),
            "maximum_disabled_profiles": cfg.controls.maximum_disabled_profiles,
            "rollback_cooldown_s": cfg.controls.rollback_cooldown_s,
            "maintenance_reason": "",
            "kill_switch_reason": "",
            "last_rollback_at": 0.0,
        }
        self.last_good_profiles: dict[str, dict[str, Any]] = {
            name: profile.model_dump(mode="python") for name, profile in cfg.profiles.items()
        }
        self.profile_control_history: list[dict[str, Any]] = []
        self.config_version = 0
        self.config_published_at = 0.0
        self.alerts_last_notified = 0.0
        self.last_retention_purge = 0.0
        self.last_retention_summary: RetentionPurgeSummary | None = None
        self.upstream = upstream
        self.secrets = secrets
        self.upstream_transport = upstream_transport
        secret_values = {
            "upstream_api_key": secrets.upstream_api_key,
            "api_keys": secrets.api_keys,
            "database_url": secrets.database_url,
            "database_url_sync": secrets.database_url_sync,
            "redis_url": secrets.redis_url,
            "redis_prefix": secrets.redis_prefix,
            "alert_webhook_url": secrets.alert_webhook_url,
        }
        secret_refs = {
            "upstream_api_key": secrets.upstream_api_key_ref,
            "api_keys": secrets.api_keys_ref,
            "database_url": secrets.database_url_ref,
            "database_url_sync": secrets.database_url_sync_ref,
            "redis_url": secrets.redis_url_ref,
            "redis_prefix": secrets.redis_prefix_ref,
            "alert_webhook_url": secrets.alert_webhook_url_ref,
        }
        self.secret_lifecycle: dict[str, dict[str, Any]] = {
            name: {
                "reference": secret_refs[name],
                "previous_reference": "",
                "status": "configured" if secret_values[name] else "missing",
                "fingerprint": secret_fingerprint(secret_values[name]),
                "last_test_at": 0.0,
                "test_status": "untested",
            }
            for name in secret_values
        }
        self.secret_lifecycle_history: list[dict[str, Any]] = []
        self.catalog: list[UpstreamModel] = []
        self.catalog_loaded_at: float = 0.0
        self.excluded_models: set[str] = set()
        self.manual_excluded_models: set[str] = set()
        self.catalog_excluded_models: set[str] = set()
        self.quarantined_models: set[str] = set()
        self.removed_models: set[str] = set()
        self.catalog_status: dict[str, str] = {}
        self.known_catalog: dict[str, UpstreamModel] = {}
        self.catalog_reconciliation: dict[str, list[str]] = {
            "added": [],
            "removed": [],
            "changed": [],
            "quarantined": [],
            "approved": [],
        }
        self.route_legs: dict[str, list[dict[str, Any]]] = {}
        self.route_decisions: dict[str, dict[str, Any]] = {}
        self.calibration_pairs: list[tuple[float, float]] = []
        self.calibration_pairs_by_route: dict[str, tuple[float, float]] = {}
        self.route_outcomes: dict[str, dict[str, Any]] = {}
        self.route_outcome_samples: list[tuple[float, float]] = []
        self.replay_runs: dict[str, dict[str, Any]] = {}
        self.replay_tasks: dict[str, asyncio.Task[None]] = {}
        self.shadow_evidence: dict[str, dict[str, Any]] = {}
        self.shadow_tasks: dict[str, asyncio.Task[None]] = {}
        self.experiment_transitions: list[dict[str, Any]] = []
        shadow_started_at = time.time()
        self.experiment_state: dict[str, Any] = {
            "mode": cfg.decision.route_integration,
            "canary_percent": cfg.decision.canary_percent,
            "canary_model_id": cfg.decision.canary_model_id,
            "minimum_samples": cfg.decision.canary_minimum_samples,
            "rollback_active": False,
            "rollback_failure_rate": cfg.decision.canary_rollback_failure_rate,
            "rollback_window_s": cfg.decision.canary_rollback_window_s,
            "canary_stages": list(cfg.decision.canary_stages),
            "canary_minimum_exposure": cfg.decision.canary_minimum_exposure,
            "canary_auto_promote": cfg.decision.canary_auto_promote,
            "canary_require_human_approval": cfg.decision.canary_require_human_approval,
            "canary_human_approved": False,
            "canary_human_approved_by": "",
            "canary_exposure_count": 0,
            "canary_advance_reason": "configured",
            "shadow_sample_rate": cfg.decision.shadow_sample_rate,
            "shadow_budget_per_hour": cfg.decision.shadow_budget_per_hour,
            "shadow_budget_window_s": cfg.decision.shadow_budget_window_s,
            "shadow_ttl_s": cfg.decision.shadow_ttl_s,
            "shadow_allowed_profiles": list(cfg.decision.shadow_allowed_profiles),
            "shadow_started_at": shadow_started_at,
            "shadow_expires_at": shadow_started_at + cfg.decision.shadow_ttl_s,
            "shadow_budget_used": 0,
            "shadow_sample_times": [],
        }
        self.database_engine = (
            create_database_engine(secrets.database_url) if secrets.database_url else None
        )
        redis = Redis.from_url(secrets.redis_url, decode_responses=True)
        self.raw_redis = redis
        self.health_store = HealthStore(
            redis=RedisHealthAdapter(redis),
            prefix=secrets.redis_prefix,
        )
        self.pin_store = RedisPinStore(
            redis,
            prefix=secrets.redis_prefix,
            ttl_s=cfg.routing.session_pin_ttl_s,
        )
        self.retry_tracker = RedisClientRetryTracker(
            redis,
            prefix=secrets.redis_prefix,
            ttl_s=cfg.routing.client_retry_ttl_s,
        )
        self.observation_counts: dict[str, int] = {}
        self.decision_client = SystemOneDecisionClient(
            cfg,
            redis=RedisDecisionAdapter(redis),
            prefix=secrets.redis_prefix,
            transport=upstream_transport,
            secrets=secrets,
        )
        self.latest_scores: dict[tuple[str, str], list[ScoreBreakdown]] = {}
        self.score_recompute_at: float = 0.0
        self.scoring_prior_version: str = cfg.scoring.prior_version
        self.scoring_policy_version: str = cfg.scoring.policy_version
        self.model_prices: dict[str, dict[str, Any]] = {}
        for model_id, price in cfg.scoring.verified_model_prices.items():
            input_usd = price.get("input_usd_per_million")
            output_usd = price.get("output_usd_per_million")
            if (
                isinstance(input_usd, float)
                and isinstance(output_usd, float)
                and input_usd >= 0
                and output_usd >= 0
            ):
                self.model_prices[model_id] = {
                    "model_id": model_id,
                    "input_usd_per_million": input_usd,
                    "output_usd_per_million": output_usd,
                    "source": "config",
                    "verified_at": time.time(),
                }
        self.account_quotas: dict[str, dict[str, Any]] = {}
        self.paid_spend_cap: dict[str, Any] = {
            "daily_usd": cfg.cost.daily_paid_spend_usd,
            "approved": cfg.cost.paid_spend_human_approved,
            "approved_by": cfg.cost.paid_spend_approved_by,
        }
        self.paid_spend_usage: dict[str, Any] = {
            "day": time.strftime("%Y-%m-%d", time.gmtime()),
            "usd": 0.0,
        }
        self.paid_spend_usage_tasks: dict[str, asyncio.Task[None]] = {}
        self.snapshot_repository = (
            ScoreSnapshotRepository(self.database_engine)
            if self.database_engine is not None
            else None
        )
        self.retention_repository = (
            RetentionRepository(self.database_engine) if self.database_engine is not None else None
        )
        self.request_log_repository = (
            RequestLogRepository(self.database_engine) if self.database_engine is not None else None
        )
        self.route_trace_repository = (
            RouteTraceRepository(self.database_engine) if self.database_engine is not None else None
        )
        self.route_outcome_repository = (
            RouteOutcomeRepository(self.database_engine)
            if self.database_engine is not None
            else None
        )
        self.probe_repository = (
            ProbeRepository(self.database_engine) if self.database_engine is not None else None
        )
        self.eval_repository = (
            EvalRepository(self.database_engine) if self.database_engine is not None else None
        )
        self.shadow_evidence_repository = (
            ShadowEvidenceRepository(self.database_engine)
            if self.database_engine is not None
            else None
        )
        self.experiment_transition_repository = (
            ExperimentTransitionRepository(self.database_engine)
            if self.database_engine is not None
            else None
        )
        self.cost_metadata_repository = (
            CostMetadataRepository(self.database_engine)
            if self.database_engine is not None
            else None
        )
        self.secret_lifecycle_repository = (
            SecretLifecycleRepository(self.database_engine)
            if self.database_engine is not None
            else None
        )

        request_log_repository = (
            RequestLogRepository(self.database_engine) if self.database_engine is not None else None
        )
        if request_log_repository is None:

            async def drop_sink(legs: list[RequestLeg]) -> None:
                return None

            self.telemetry = TelemetryWriter(drop_sink)
        else:
            self.telemetry = TelemetryWriter(request_log_repository.insert_many)

        if self.route_trace_repository is None:

            async def drop_trace_sink(traces: list[RouteTrace]) -> None:
                return None

            self.route_trace_writer = RouteTraceWriter(drop_trace_sink)
        else:
            self.route_trace_writer = RouteTraceWriter(self.route_trace_repository.insert_many)

    async def refresh_catalog(self) -> None:
        try:
            live_catalog = await self.upstream.list_models()
            self.catalog_loaded_at = time.time()
        except Exception as exc:
            structlog.get_logger("governor.catalog").warning(
                "catalog_refresh.degraded",
                error_type=type(exc).__name__,
            )
            live_catalog = None
            if not self.catalog:
                try:
                    payload = json.loads(
                        await asyncio.to_thread(
                            SNAPSHOT_FIXTURE.read_text,
                            encoding="utf-8",
                        )
                    )
                    live_catalog = parse_models(payload, self.cfg.catalog)
                    self.catalog_loaded_at = time.time()
                except Exception as fixture_exc:
                    structlog.get_logger("governor.catalog").error(
                        "catalog_snapshot.unavailable",
                        error_type=type(fixture_exc).__name__,
                    )
        if live_catalog is not None:
            diff = catalog_diff(self.known_catalog, live_catalog)
            live_by_id = {model.id: model for model in live_catalog}

            if not self.known_catalog:
                for model_id in live_by_id:
                    self.catalog_status.setdefault(model_id, "approved")
            else:
                for model_id in diff.added:
                    self.quarantined_models.add(model_id)
                    self.catalog_excluded_models.add(model_id)
                    self.catalog_status[model_id] = "quarantined"
                for model_id in diff.removed:
                    self.removed_models.add(model_id)
                    self.catalog_excluded_models.add(model_id)
                    self.catalog_status[model_id] = "removed"
                for model_id in diff.changed:
                    self.quarantined_models.add(model_id)
                    self.catalog_excluded_models.add(model_id)
                    self.catalog_status[model_id] = "quarantined"

                for model_id in set(live_by_id) - set(diff.added) - set(diff.changed):
                    if (
                        model_id not in self.quarantined_models
                        and model_id not in self.removed_models
                    ):
                        self.catalog_status.setdefault(model_id, "approved")

            self.catalog = live_catalog
            self.known_catalog = live_by_id
            self.catalog_reconciliation = {
                "added": list(diff.added),
                "removed": list(diff.removed),
                "changed": list(diff.changed),
                "quarantined": sorted(self.quarantined_models),
                "approved": sorted(
                    model_id
                    for model_id in live_by_id
                    if self.catalog_status.get(model_id, "approved") == "approved"
                ),
            }
            self.excluded_models = set(self.manual_excluded_models) | set(
                self.catalog_excluded_models
            )

        if self.database_engine is not None:
            try:
                repository = CatalogRepository(self.database_engine)
                summary = await repository.sync_catalog(
                    self.cfg.upstream.name,
                    self.cfg.upstream.base_url,
                    self.catalog,
                )
                for model_id in summary.quarantined:
                    self.quarantined_models.add(model_id)
                    self.catalog_excluded_models.add(model_id)
                    self.catalog_status[model_id] = "quarantined"
                for model_id in summary.removed_ids:
                    self.removed_models.add(model_id)
                    self.catalog_excluded_models.add(model_id)
                    self.catalog_status[model_id] = "removed"
                for model_id in summary.approved:
                    if model_id not in self.quarantined_models:
                        self.catalog_status.setdefault(model_id, "approved")
                states = await repository.list_model_states()
                for model_id, state in states.items():
                    reason = str(state.get("excluded_reason") or "")
                    if state.get("excluded"):
                        if reason.startswith("catalog-quarantine:"):
                            self.quarantined_models.add(model_id)
                            self.catalog_excluded_models.add(model_id)
                            self.catalog_status[model_id] = "quarantined"
                        elif reason.startswith("catalog-removed:"):
                            self.removed_models.add(model_id)
                            self.catalog_excluded_models.add(model_id)
                            self.catalog_status[model_id] = "removed"
                        elif reason.startswith("admin:"):
                            self.manual_excluded_models.add(model_id)
                        else:
                            self.catalog_excluded_models.add(model_id)
                self.excluded_models = set(self.manual_excluded_models) | set(
                    self.catalog_excluded_models
                )
                self.catalog_reconciliation["quarantined"] = sorted(self.quarantined_models)
                self.catalog_reconciliation["approved"] = sorted(
                    model_id
                    for model_id in self.known_catalog
                    if self.catalog_status.get(model_id, "approved") == "approved"
                )
            except Exception as exc:
                structlog.get_logger("governor.db").warning(
                    "catalog_sync.degraded",
                    error_type=type(exc).__name__,
                )

    async def approve_catalog_model(self, model_id: str) -> bool:
        if model_id not in self.known_catalog:
            return False
        self.quarantined_models.discard(model_id)
        self.catalog_excluded_models.discard(model_id)
        self.catalog_status[model_id] = "approved"
        self.excluded_models = set(self.manual_excluded_models) | set(self.catalog_excluded_models)
        if self.database_engine is not None:
            try:
                repository = CatalogRepository(self.database_engine)
                await repository.set_model_exclusion(
                    model_id,
                    excluded=False,
                    reason=None,
                )
            except Exception as exc:
                structlog.get_logger("governor.db").warning(
                    "catalog_approve.degraded",
                    model_id=model_id,
                    error_type=type(exc).__name__,
                )
        return True

    async def quarantine_catalog_model(self, model_id: str) -> bool:
        if model_id not in self.known_catalog:
            return False
        self.quarantined_models.add(model_id)
        self.catalog_excluded_models.add(model_id)
        self.catalog_status[model_id] = "quarantined"
        self.excluded_models = set(self.manual_excluded_models) | set(self.catalog_excluded_models)
        if self.database_engine is not None:
            try:
                repository = CatalogRepository(self.database_engine)
                await repository.set_model_exclusion(
                    model_id,
                    excluded=True,
                    reason="catalog-quarantine:manual",
                )
            except Exception as exc:
                structlog.get_logger("governor.db").warning(
                    "catalog_quarantine.degraded",
                    model_id=model_id,
                    error_type=type(exc).__name__,
                )
        return True


def create_app(
    cfg: GovernorConfig | None = None,
    secrets: Secrets | None = None,
    upstream_transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    cfg = cfg or load_config()
    secrets = secrets or Secrets()
    state = AppState(
        cfg,
        UpstreamClient(cfg, secrets.upstream_api_key, upstream_transport),
        secrets,
        upstream_transport,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        await state.refresh_catalog()
        outcome_repository = getattr(state, "route_outcome_repository", None)
        if outcome_repository is not None:
            try:
                durable_outcomes = await outcome_repository.list_recent(limit=10000)
                for row in durable_outcomes:
                    route_id = str(row["route_id"])
                    confidence = float(row["confidence"])
                    outcome = float(row["outcome"])
                    at = float(row["at"])
                    state.calibration_pairs_by_route[route_id] = (confidence, outcome)
                    state.calibration_pairs.append((confidence, outcome))
                    state.route_outcome_samples.append((outcome, at))
                    state.route_outcomes[route_id] = {
                        "outcome": outcome,
                        "basis": row["basis"],
                        "label_source": row.get("label_source", "unknown"),
                        "privacy": row.get("privacy", "unknown"),
                        "model_id": row.get("model_id"),
                        "profile": row.get("profile"),
                        "task_type": row.get("task_type"),
                        "at": at,
                    }
            except Exception as exc:
                structlog.get_logger("governor.db").warning(
                    "outcome_startup_load.degraded",
                    error_type=type(exc).__name__,
                )
        shadow_repository = getattr(state, "shadow_evidence_repository", None)
        if shadow_repository is not None:
            try:
                for row in await shadow_repository.list_recent(limit=10000):
                    route_id = str(row["route_id"])
                    state.shadow_evidence[route_id] = dict(row)
            except Exception as exc:
                structlog.get_logger("governor.db").warning(
                    "shadow_evidence_startup_load.degraded",
                    error_type=type(exc).__name__,
                )
        transition_repository = getattr(state, "experiment_transition_repository", None)
        if transition_repository is not None:
            try:
                state.experiment_transitions = [
                    dict(row) for row in await transition_repository.list_recent(limit=10000)
                ]
            except Exception as exc:
                structlog.get_logger("governor.db").warning(
                    "experiment_transition_startup_load.degraded",
                    error_type=type(exc).__name__,
                )
        cost_repository = getattr(state, "cost_metadata_repository", None)
        if cost_repository is not None:
            try:
                for row in await cost_repository.list_prices():
                    model_id = str(row["model_id"])
                    state.model_prices[model_id] = dict(row)
                for row in await cost_repository.list_quotas():
                    provider = str(row["provider"])
                    state.account_quotas[provider] = dict(row)
                cap = await cost_repository.get_spend_cap()
                if cap is not None:
                    state.paid_spend_cap = dict(cap)
                today = time.strftime("%Y-%m-%d", time.gmtime())
                usage = await cost_repository.get_usage(today)
                if usage is not None:
                    state.paid_spend_usage = dict(usage)
            except Exception as exc:
                structlog.get_logger("governor.db").warning(
                    "cost_metadata_startup_load.degraded",
                    error_type=type(exc).__name__,
                )
        secret_repository = getattr(state, "secret_lifecycle_repository", None)
        if secret_repository is not None:
            try:
                for row in await secret_repository.list_recent(limit=10000):
                    name = str(row["name"])
                    if name in state.secret_lifecycle:
                        state.secret_lifecycle[name].update(
                            {
                                "reference": row["reference"],
                                "previous_reference": row["previous_reference"],
                                "status": row["status"],
                                "fingerprint": row["fingerprint"],
                                "test_status": row["test_status"],
                                "last_test_at": row["last_test_at"],
                            }
                        )
            except Exception as exc:
                structlog.get_logger("governor.db").warning(
                    "secret_lifecycle_startup_load.degraded",
                    error_type=type(exc).__name__,
                )
        await state.telemetry.start()
        await state.route_trace_writer.start()
        scheduler = GovernorScheduler(state, cfg)
        scheduler.start()
        try:
            await asyncio.wait_for(
                scheduler._rotating_pool_sweep(),
                timeout=(
                    float(cfg.health.full_sweep_batch_size)
                    * cfg.health.pool_sweep_timeout_s
                    / cfg.health.sweep_concurrency
                    + cfg.health.pool_sweep_initial_delay_s
                ),
            )
        except Exception as exc:
            structlog.get_logger("governor.probes").warning(
                "pool_sweep.initial_failed",
                error_type=type(exc).__name__,
            )
        yield
        await scheduler.shutdown()
        await state.decision_client.aclose()
        await state.telemetry.close()
        await state.route_trace_writer.close()
        if state.database_engine is not None:
            await state.database_engine.dispose()
        await state.raw_redis.aclose()
        await state.upstream.aclose()

    app = FastAPI(title="Governor", version="0.0.1", lifespan=lifespan)
    app.state.gov = state

    @app.get("/healthz")
    async def healthz() -> dict[str, Any]:
        return {"ok": True, "catalog_size": len(state.catalog)}

    @app.get("/v1/models")
    async def models() -> dict[str, Any]:
        created = int(state.catalog_loaded_at)
        return {
            "object": "list",
            "data": [
                {
                    "id": name,
                    "object": "model",
                    "created": created,
                    "owned_by": "governor",
                    "description": p.description,
                }
                for name, p in cfg.profiles.items()
            ],
        }

    app.include_router(openai_router, prefix="/v1")
    app.include_router(admin_router)
    return app


def run() -> None:
    cfg = load_config()
    uvicorn.run(create_app(cfg), host=cfg.server.host, port=cfg.server.port)


if __name__ == "__main__":
    run()
