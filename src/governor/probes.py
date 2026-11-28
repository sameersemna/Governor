"""Active probes. Free-tier quotas are precious: keep probes tiny and rare.

liveness     {"messages":[{"role":"user","content":"Reply with OK"}],"max_tokens":1}
             active set every health.liveness_interval_s; full pool once per day, staggered,
             concurrency health.sweep_concurrency.
capability   on discovery of a new model id, verify declared flags:
             tools  -> one forced function call, arguments must parse as JSON
             vision -> tests/fixtures/probe_image.png (text "GOV 42"), answer must contain 42
             Result stored as capabilities.verified_* (declared stays as 9Router reported).
             Note: all kimchi/* models declare tools=false; the probe decides for real.

Every probe writes a probe_results row and feeds health.on_success / on_failure.
"""

from __future__ import annotations

import asyncio
import base64
import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import structlog

# APScheduler 3.11 does not ship py.typed; the public API is used without extensions.
from apscheduler.schedulers.asyncio import AsyncIOScheduler  # type: ignore[import-untyped]

from governor.alerts import evaluate_governor_alerts, send_alert_webhook
from governor.config import HealthConfig
from governor.errors import FailureClass, classify_status, retry_after_s
from governor.health import HealthState, HealthStore, on_failure, on_success
from governor.retention import retention_cutoffs
from governor.router.scoring import (
    TASK_TYPES,
    EvalOutcome,
    compute_scores,
    materialize_scores,
)
from governor.upstream import UpstreamClient

log = structlog.get_logger("governor.probes")


async def probe_tool_capability(
    upstream: UpstreamClient,
    model_id: str,
    *,
    max_tokens: int,
) -> bool:
    """Force a tiny function call and verify that arguments are valid JSON."""
    body = {
        "model": model_id,
        "messages": [{"role": "user", "content": "Call the verification function."}],
        "tools": [
            {
                "type": "function",
                "function": {
                    "name": "__governor_probe",
                    "description": "Return a JSON object for Governor capability verification.",
                    "parameters": {
                        "type": "object",
                        "properties": {"ok": {"type": "boolean"}},
                        "required": ["ok"],
                    },
                },
            }
        ],
        "tool_choice": {
            "type": "function",
            "function": {"name": "__governor_probe"},
        },
        "stream": False,
        "max_tokens": max_tokens,
    }
    try:
        response = await upstream.chat_completion(body)
        if response.status_code >= 400:
            return False
        payload = response.json()
    except (httpx.HTTPError, ValueError, json.JSONDecodeError):
        return False

    choices = payload.get("choices") if isinstance(payload, dict) else None
    if not isinstance(choices, list) or not choices:
        return False
    message = choices[0].get("message") if isinstance(choices[0], dict) else None
    if not isinstance(message, dict):
        return False
    tool_calls = message.get("tool_calls")
    if not isinstance(tool_calls, list) or not tool_calls:
        return False
    function = tool_calls[0].get("function") if isinstance(tool_calls[0], dict) else None
    if not isinstance(function, dict) or function.get("name") != "__governor_probe":
        return False
    arguments = function.get("arguments")
    if isinstance(arguments, dict):
        parsed = arguments
    elif isinstance(arguments, str):
        try:
            parsed = json.loads(arguments)
        except json.JSONDecodeError:
            return False
    else:
        return False
    return isinstance(parsed, dict)


def _response_text(payload: Any) -> str:
    if not isinstance(payload, dict):
        return ""
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        return ""
    message = choices[0].get("message") if isinstance(choices[0], dict) else None
    if not isinstance(message, dict):
        return ""
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
        return "".join(parts)
    return ""


async def probe_vision_capability(
    upstream: UpstreamClient,
    model_id: str,
    image_path: Path,
    *,
    max_tokens: int,
) -> bool:
    """Send the gov42 vision fixture and require the response to contain 42."""
    try:
        image_bytes = await asyncio.to_thread(image_path.read_bytes)
    except OSError:
        return False
    image_data = base64.b64encode(image_bytes).decode("ascii")
    body = {
        "model": model_id,
        "messages": [
            {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": "Read the number in this image. Reply with only the number.",
                    },
                    {
                        "type": "input_image",
                        "image_url": f"data:image/png;base64,{image_data}",
                    },
                ],
            }
        ],
        "stream": False,
        "max_tokens": max_tokens,
    }
    try:
        response = await upstream.chat_completion(body)
        if response.status_code >= 400:
            return False
        text = _response_text(response.json())
    except (httpx.HTTPError, ValueError, json.JSONDecodeError):
        return False
    return "42" in text


@dataclass(frozen=True)
class CapabilityProbeResult:
    verified_tools: bool
    verified_vision: bool


async def probe_capabilities(
    upstream: UpstreamClient,
    model_id: str,
    image_path: Path,
    health_config: HealthConfig,
) -> CapabilityProbeResult:
    """Probe tools and vision once on discovery."""
    verified_tools = await probe_tool_capability(
        upstream,
        model_id,
        max_tokens=health_config.capability_tool_probe_max_tokens,
    )
    verified_vision = await probe_vision_capability(
        upstream,
        model_id,
        image_path,
        max_tokens=health_config.capability_vision_probe_max_tokens,
    )
    return CapabilityProbeResult(
        verified_tools=verified_tools,
        verified_vision=verified_vision,
    )


def liveness_should_skip(health: Any, *, now: float, interval_s: float) -> bool:
    """Skip probing when real traffic proved the model healthy inside the interval."""
    return bool(
        health.state == HealthState.HEALTHY
        and health.last_ok > 0
        and now - health.last_ok < interval_s
    )


async def run_liveness_probe(
    upstream: UpstreamClient,
    store: HealthStore,
    model_id: str,
    health_config: HealthConfig,
    *,
    now: float,
    request_timeout_s: float | None = None,
) -> Any:
    """Run a one-output-token liveness probe and apply the health state machine."""
    health = await store.get(model_id)
    if liveness_should_skip(
        health,
        now=now,
        interval_s=health_config.liveness_interval_s,
    ):
        return health

    body = {
        "model": model_id,
        "messages": [{"role": "user", "content": "Reply with OK"}],
        "max_tokens": 1,
        "stream": False,
    }
    try:
        response = await upstream.chat_completion(
            body,
            request_timeout=request_timeout_s
            if request_timeout_s is not None
            else health_config.liveness_interval_s,
        )
    except httpx.TimeoutException:
        health = on_failure(
            health,
            FailureClass.TIMEOUT,
            now,
            threshold=health_config.circuit.failure_threshold,
            open_for_s=health_config.circuit.open_for_s,
            cooldown_s=health_config.quota_cooldown_default_s,
            dead_recheck_s=health_config.dead_recheck_s,
        )
        await store.set(health)
        return health
    except httpx.HTTPError:
        health = on_failure(
            health,
            FailureClass.NETWORK,
            now,
            threshold=health_config.circuit.failure_threshold,
            open_for_s=health_config.circuit.open_for_s,
            cooldown_s=health_config.quota_cooldown_default_s,
            dead_recheck_s=health_config.dead_recheck_s,
        )
        await store.set(health)
        return health

    if response.status_code >= 400:
        failure = classify_status(response.status_code, response.text) or FailureClass.SERVER
        cooldown_s = (
            retry_after_s(dict(response.headers), health_config.quota_cooldown_default_s)
            if failure == FailureClass.QUOTA
            else health_config.quota_cooldown_default_s
        )
        health = on_failure(
            health,
            failure,
            now,
            threshold=health_config.circuit.failure_threshold,
            open_for_s=health_config.circuit.open_for_s,
            cooldown_s=cooldown_s,
            dead_recheck_s=health_config.dead_recheck_s,
        )
        await store.set(health)
        return health

    try:
        response.json()
    except ValueError:
        health = on_failure(
            health,
            FailureClass.PROTOCOL,
            now,
            threshold=health_config.circuit.failure_threshold,
            open_for_s=health_config.circuit.open_for_s,
            cooldown_s=health_config.quota_cooldown_default_s,
            dead_recheck_s=health_config.dead_recheck_s,
        )
        await store.set(health)
        return health

    health = on_success(health, now)
    await store.set(health)
    return health


async def run_sweep(
    model_ids: list[str],
    probe: Callable[[str], Awaitable[None]],
    *,
    concurrency: int,
) -> None:
    """Run bounded concurrent probes and isolate individual failures."""
    semaphore = asyncio.Semaphore(max(1, concurrency))

    async def one(model_id: str) -> None:
        async with semaphore:
            await probe(model_id)

    await asyncio.gather(*(one(model_id) for model_id in model_ids), return_exceptions=True)


async def safe_job(name: str, job: Callable[[], Awaitable[None]]) -> None:
    """Catch a background job exception so it cannot stop the scheduler."""
    try:
        await job()
    except Exception as exc:
        log.warning("scheduler.job_failed", job=name, error_type=type(exc).__name__)


class GovernorScheduler:
    def __init__(self, state: Any, cfg: Any) -> None:
        self.state = state
        self.cfg = cfg
        self.scheduler = AsyncIOScheduler(timezone="UTC")
        self._sweep_cursor = 0

    async def _persist_probe(self, model_id: str, health: Any) -> None:
        repository = getattr(self.state, "probe_repository", None)
        if repository is None:
            return
        try:
            await repository.insert_many(
                probe_results=[
                    (
                        model_id,
                        "liveness",
                        health.state.value == "healthy",
                        health.last_failure.value if health.last_failure is not None else None,
                        None,
                        None,
                    )
                ]
            )
        except Exception as exc:
            log.warning(
                "probe_persist.degraded",
                model_id=model_id,
                error_type=type(exc).__name__,
            )

    def start(self) -> None:
        self.scheduler.add_job(
            safe_job,
            "interval",
            seconds=self.cfg.upstream.catalog_refresh_s,
            id="catalog-refresh",
            replace_existing=True,
            args=("catalog.refresh", self._refresh_catalog),
        )
        self.scheduler.add_job(
            safe_job,
            "interval",
            seconds=self.cfg.health.liveness_interval_s,
            id="liveness-active",
            replace_existing=True,
            args=("liveness.active", self._liveness_active),
        )
        self.scheduler.add_job(
            safe_job,
            "interval",
            seconds=self.cfg.health.full_sweep_interval_s,
            id="liveness-sweep",
            replace_existing=True,
            args=("liveness.sweep", self._full_sweep),
        )
        self.scheduler.add_job(
            safe_job,
            "interval",
            seconds=self.cfg.scoring.recompute_interval_s,
            id="score-recompute",
            replace_existing=True,
            args=("scoring.recompute", self._score_recompute),
        )
        self.scheduler.add_job(
            safe_job,
            "interval",
            seconds=self.cfg.scoring.snapshot_interval_s,
            id="score-snapshot",
            replace_existing=True,
            args=("scoring.snapshot", self._score_snapshot),
        )
        self.scheduler.add_job(
            safe_job,
            "interval",
            seconds=self.cfg.alerts.notification_interval_s,
            id="alert-notification",
            replace_existing=True,
            args=("alerts.notify", self._notify_alerts),
        )
        self.scheduler.add_job(
            safe_job,
            "interval",
            seconds=self.cfg.storage.purge_interval_s,
            id="retention-purge",
            replace_existing=True,
            args=("storage.purge", self._purge_retention),
        )
        self.scheduler.add_job(
            safe_job,
            "interval",
            seconds=86400,
            id="eval-nightly",
            replace_existing=True,
            args=("evals.nightly", self._nightly_evals),
        )
        self.scheduler.add_job(
            safe_job,
            "interval",
            seconds=self.cfg.health.full_sweep_interval_s,
            id="pool-sweep",
            replace_existing=True,
            args=("pool.sweep", self._rotating_pool_sweep),
        )
        self.scheduler.start()

    async def shutdown(self) -> None:
        if self.scheduler.running:
            self.scheduler.shutdown(wait=False)

    async def _refresh_catalog(self) -> None:
        await self.state.refresh_catalog()

    async def _liveness_active(self) -> None:
        ids = [
            model.id
            for model in self.state.catalog
            if model.cls == "chat"
            and model.id not in self.state.excluded_models
            and model.id not in self.state.quarantined_models
        ][: self.cfg.health.active_set_size]
        now = time.time()

        async def probe(model_id: str) -> None:
            health = await run_liveness_probe(
                self.state.upstream,
                self.state.health_store,
                model_id,
                self.cfg.health,
                now=now,
                request_timeout_s=self.cfg.health.pool_sweep_timeout_s,
            )
            await self._persist_probe(model_id, health)

        await run_sweep(
            ids,
            probe,
            concurrency=self.cfg.health.sweep_concurrency,
        )

    async def _full_sweep(self) -> None:
        ids = [
            model.id
            for model in self.state.catalog
            if model.cls == "chat"
            and model.id not in self.state.excluded_models
            and model.id not in self.state.quarantined_models
        ]
        now = time.time()

        async def probe(model_id: str) -> None:
            health = await run_liveness_probe(
                self.state.upstream,
                self.state.health_store,
                model_id,
                self.cfg.health,
                now=now,
                request_timeout_s=self.cfg.health.pool_sweep_timeout_s,
            )
            await self._persist_probe(model_id, health)

        await run_sweep(
            ids,
            probe,
            concurrency=self.cfg.health.sweep_concurrency,
        )

    async def _rotating_pool_sweep(self) -> None:
        chat_ids = [
            model.id
            for model in self.state.catalog
            if model.cls == "chat"
            and model.id not in self.state.excluded_models
            and model.id not in self.state.quarantined_models
        ]
        if not chat_ids:
            return

        batch_size = max(1, self.cfg.health.full_sweep_batch_size)
        cursor = self._sweep_cursor % len(chat_ids)
        batch = [
            chat_ids[(cursor + index) % len(chat_ids)]
            for index in range(min(batch_size, len(chat_ids)))
        ]
        self._sweep_cursor = (cursor + len(batch)) % len(chat_ids)
        now = time.time()

        async def probe(model_id: str) -> None:
            health = await run_liveness_probe(
                self.state.upstream,
                self.state.health_store,
                model_id,
                self.cfg.health,
                now=now,
                request_timeout_s=self.cfg.health.pool_sweep_timeout_s,
            )
            await self._persist_probe(model_id, health)

        await run_sweep(
            batch,
            probe,
            concurrency=self.cfg.health.sweep_concurrency,
        )
        log.info(
            "pool_sweep.completed",
            batch_size=len(batch),
            catalog_size=len(chat_ids),
        )

    async def _score_recompute(self) -> None:
        now = time.time()
        self.state.score_recompute_at = now
        self.state.scoring_prior_version = self.cfg.scoring.prior_version
        self.state.scoring_policy_version = self.cfg.scoring.policy_version
        request_logs: list[Any] = []
        probe_results: list[Any] = []
        eval_results: list[Any] = []
        request_repository = getattr(self.state, "request_log_repository", None)
        probe_repository = getattr(self.state, "probe_repository", None)
        eval_repository = getattr(self.state, "eval_repository", None)
        if request_repository is not None:
            try:
                request_logs = await request_repository.list_recent(limit=10000)
            except Exception:
                request_logs = []
        if probe_repository is not None:
            try:
                probe_results = await probe_repository.list_recent(limit=10000)
            except Exception:
                probe_results = []
        if eval_repository is not None:
            try:
                eval_results = await eval_repository.list_recent(limit=10000)
            except Exception:
                eval_results = []
        route_outcome_repository = getattr(
            self.state,
            "route_outcome_repository",
            None,
        )
        if route_outcome_repository is not None:
            try:
                route_outcomes = await route_outcome_repository.list_recent(limit=10000)
                for row in route_outcomes:
                    model_id = row.get("model_id")
                    profile = row.get("profile")
                    task_type = row.get("task_type")
                    if (
                        isinstance(model_id, str)
                        and isinstance(profile, str)
                        and isinstance(task_type, str)
                        and row.get("basis") in {"eval", "verified_human"}
                    ):
                        eval_results.append(
                            EvalOutcome(
                                model_id=model_id,
                                profile=profile,
                                task_type=task_type,
                                score=float(row["outcome"]),
                                at=float(row["at"]),
                            )
                        )
            except Exception:
                pass
        for profile_name, profile_cfg in self.cfg.profiles.items():
            for task_type in TASK_TYPES:
                scores = compute_scores(
                    models=self.state.catalog,
                    profile=profile_name,
                    task_type=task_type,
                    priors=self.cfg.priors.get(profile_name, {"*": 0.5}),
                    weights=profile_cfg.weights,
                    now=now,
                    request_logs=request_logs,
                    probe_results=probe_results,
                    eval_results=eval_results,
                    scoring_config=self.cfg.scoring,
                )
                self.state.latest_scores[(profile_name, task_type)] = scores
                try:
                    await materialize_scores(
                        self.state.raw_redis,
                        profile=profile_name,
                        task_type=task_type,
                        scores=scores,
                        ttl_s=self.cfg.scoring.score_ttl_s,
                    )
                except Exception as exc:
                    log.warning(
                        "score_materialize.degraded",
                        profile=profile_name,
                        task_type=task_type,
                        error_type=type(exc).__name__,
                    )

    async def _score_snapshot(self) -> None:
        snapshot_repository = getattr(
            self.state,
            "snapshot_repository",
            None,
        )
        if snapshot_repository is None:
            return
        now = datetime.now(UTC)
        for (profile_name, task_type), scores in self.state.latest_scores.items():
            await snapshot_repository.insert_many(
                profile=profile_name,
                task_type=task_type,
                scores=scores,
                now=now,
            )

    async def _notify_alerts(self) -> None:
        now = time.time()
        cooldown_s = self.cfg.alerts.notification_cooldown_s
        if now - getattr(self.state, "alerts_last_notified", 0.0) < cooldown_s:
            return
        alerts = evaluate_governor_alerts(self.state, now=now)
        webhook_url = getattr(self.state.secrets, "alert_webhook_url", "")
        if not webhook_url:
            return
        sent = await send_alert_webhook(
            webhook_url,
            alerts,
            timeout_s=self.cfg.alerts.notification_timeout_s,
        )
        if sent:
            self.state.alerts_last_notified = now

    async def _purge_retention(self) -> None:
        repository = getattr(self.state, "retention_repository", None)
        if repository is None:
            return
        now = datetime.now(UTC)
        cutoffs = retention_cutoffs(self.cfg.storage, now)
        try:
            summary = await repository.purge(cutoffs)
            self.state.last_retention_purge = now.timestamp()
            self.state.last_retention_summary = summary
            log.info(
                "retention.purge.completed",
                request_logs=summary.request_logs,
                route_traces=summary.route_traces,
                probe_results=summary.probe_results,
                health_events=summary.health_events,
                score_snapshots=summary.score_snapshots,
                route_outcomes=summary.route_outcomes,
                eval_results=summary.eval_results,
                eval_runs=summary.eval_runs,
            )
        except Exception as exc:
            log.warning(
                "retention.purge.degraded",
                error_type=type(exc).__name__,
            )

    async def _nightly_evals(self) -> None:
        import asyncio

        from governor.catalog import candidates_for, prior_for
        from governor.evals.runner import (
            ReplayRunner,
            calculate_suite_hash,
            load_suite_manifest,
            load_tasks,
            representative_tasks,
        )

        eval_repository = getattr(self.state, "eval_repository", None)
        manifest = load_suite_manifest()
        replay_policy = {
            "route": "bounded_representative_replay",
            **dict(manifest["policy"]),
        }
        for profile_name, profile_cfg in self.cfg.profiles.items():
            tasks = representative_tasks(load_tasks(profile=profile_name), limit_per_task_type=1)
            if not tasks:
                continue
            candidates = candidates_for(self.state.catalog, profile_cfg)
            candidates.sort(
                key=lambda model: (
                    prior_for(model.id, dict(self.cfg.priors.get(profile_name, {"*": 0.5}))),
                    model.context,
                    model.id,
                ),
                reverse=True,
            )
            models = [
                model.id
                for model in candidates[: self.cfg.evals.top_k_per_profile]
                if model.cls == "chat"
            ]
            if not models:
                continue
            runner = ReplayRunner(
                self.cfg.upstream.base_url,
                api_key=self.state.secrets.upstream_api_key,
                transport=getattr(self.state, "upstream_transport", None),
            )
            try:
                results = await asyncio.wait_for(
                    runner.replay(
                        tasks=tasks,
                        models=models,
                        timeout_s=float(self.cfg.evals.sandbox_timeout_s),
                        concurrency=min(
                            self.cfg.evals.replay_concurrency,
                            len(models),
                        ),
                    ),
                    timeout=float(self.cfg.evals.replay_timeout_s),
                )
                if eval_repository is not None:
                    task_by_id = {task.id: task for task in tasks}
                    await eval_repository.write_results(
                        suite_hash=calculate_suite_hash(
                            tasks,
                            model_ids=models,
                            policy=replay_policy,
                            dataset_version=str(manifest["dataset_version"]),
                        ),
                        results=[
                            (
                                result.model_id,
                                result.task_id,
                                profile_name,
                                task_by_id[result.task_id].task_type,
                                result.passed,
                                result.score,
                                result.detail,
                            )
                            for result in results
                            if result.task_id in task_by_id
                        ],
                    )
                log.info(
                    "eval.nightly.completed",
                    profile=profile_name,
                    suite_hash=calculate_suite_hash(
                        tasks,
                        model_ids=models,
                        policy=replay_policy,
                        dataset_version=str(manifest["dataset_version"]),
                    ),
                    task_count=len(tasks),
                    model_count=len(models),
                )
            except Exception as exc:
                log.warning(
                    "eval.nightly.degraded",
                    profile=profile_name,
                    error_type=type(exc).__name__,
                )
            finally:
                await runner.aclose()
