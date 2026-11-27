"""P1-T6 liveness and sweep probe tests."""

from __future__ import annotations

import asyncio
import time

import httpx

from governor.catalog import DeclaredCapabilities, UpstreamModel
from governor.config import GovernorConfig
from governor.health import HealthState, HealthStore, ModelHealth
from governor.probes import (
    GovernorScheduler,
    liveness_should_skip,
    run_liveness_probe,
    run_sweep,
    safe_job,
)
from governor.router.scoring import (
    TASK_TYPES,
    EvalOutcome,
    ProbeOutcome,
    RequestOutcome,
)
from governor.upstream import UpstreamClient
from tests.fakes.fake_upstream import Behaviour, FakeUpstream


async def test_liveness_probe_uses_max_tokens_one(
    cfg: GovernorConfig,
    fake_upstream: FakeUpstream,
) -> None:
    model_id = "ps/laguna-s-2.1"
    fake_upstream.script(model_id, Behaviour.ok("OK"))
    store = HealthStore(prefix="gov")
    client = UpstreamClient(
        cfg,
        transport=httpx.ASGITransport(app=fake_upstream.app),
    )
    try:
        health = await run_liveness_probe(
            client,
            store,
            model_id,
            cfg.health,
            now=100,
        )
        assert health.state == HealthState.HEALTHY
        assert fake_upstream.calls_for(model_id)[0]["max_tokens"] == 1
    finally:
        await client.aclose()


async def test_liveness_probe_429_updates_cooldown(
    cfg: GovernorConfig,
    fake_upstream: FakeUpstream,
) -> None:
    model_id = "ps/laguna-s-2.1"
    fake_upstream.script(model_id, Behaviour.status(429, retry_after=60))
    store = HealthStore(prefix="gov")
    client = UpstreamClient(
        cfg,
        transport=httpx.ASGITransport(app=fake_upstream.app),
    )
    try:
        health = await run_liveness_probe(
            client,
            store,
            model_id,
            cfg.health,
            now=100,
        )
        assert health.state == HealthState.COOLDOWN
        assert health.until == 160
    finally:
        await client.aclose()


def test_liveness_recent_real_success_is_skipped() -> None:
    health = ModelHealth(
        model_id="m",
        state=HealthState.HEALTHY,
        last_ok=950,
    )

    assert liveness_should_skip(health, now=1000, interval_s=600) is True
    assert liveness_should_skip(health, now=1600, interval_s=600) is False


async def test_sweep_respects_configured_concurrency() -> None:
    active = 0
    maximum = 0

    async def probe(model_id: str) -> None:
        nonlocal active, maximum
        active += 1
        maximum = max(maximum, active)
        await asyncio.sleep(0.01)
        active -= 1

    await run_sweep(
        [f"model-{index}" for index in range(8)],
        probe,
        concurrency=3,
    )

    assert maximum == 3


async def test_safe_job_catches_exception_and_returns() -> None:
    raised = False

    async def failing_job() -> None:
        nonlocal raised
        raised = True
        raise RuntimeError("job failure")

    await safe_job("test.job", failing_job)

    assert raised is True


async def test_score_recompute_keeps_in_memory_scores_when_storage_is_offline(
    cfg: GovernorConfig,
) -> None:
    class EmptyRepository:
        async def list_recent(self, limit: int = 10000) -> list[object]:
            return []

    class BrokenRedis:
        async def zadd(self, *args: object, **kwargs: object) -> None:
            raise ConnectionError("redis down")

        async def hset(self, *args: object, **kwargs: object) -> None:
            raise ConnectionError("redis down")

        async def delete(self, *args: object, **kwargs: object) -> None:
            raise ConnectionError("redis down")

        async def expire(self, *args: object, **kwargs: object) -> None:
            raise ConnectionError("redis down")

    class State:
        def __init__(self) -> None:
            self.catalog = [
                UpstreamModel(
                    id="provider/model",
                    cls="chat",
                    tier="free",
                    provider="provider",
                    family="model",
                    capabilities=DeclaredCapabilities(tools=True),
                    context_length=128000,
                )
            ]
            self.latest_scores: dict[object, list[object]] = {}
            self.request_log_repository = EmptyRepository()
            self.probe_repository = EmptyRepository()
            self.eval_repository = EmptyRepository()
            self.raw_redis = BrokenRedis()

    state = State()
    scheduler = GovernorScheduler(state, cfg)  # type: ignore[arg-type]
    await scheduler._score_recompute()

    assert isinstance(state.latest_scores, dict)
    for task_type in TASK_TYPES:
        scores = state.latest_scores.get(("coder", task_type), [])
        assert len(scores) == 1
        assert scores[0].model_id == "provider/model"


async def test_score_recompute_uses_request_probe_and_eval_histories(
    cfg: GovernorConfig,
) -> None:
    now = time.time()

    class RequestRepository:
        async def list_recent(self, limit: int = 10000) -> list[RequestOutcome]:
            return [
                RequestOutcome(
                    model_id="provider/model",
                    at=now - 60,
                    ok=True,
                    profile="coder",
                    task_type="debug",
                    ttft_ms=500,
                    completion_tokens=20,
                    total_ms=1000,
                )
            ]

    class ProbeRepository:
        async def list_recent(self, limit: int = 10000) -> list[ProbeOutcome]:
            return [
                ProbeOutcome(
                    model_id="provider/model",
                    at=now - 30,
                    ok=True,
                    ttft_ms=500,
                    total_ms=1000,
                    completion_tokens=20,
                )
            ]

    class EvalRepository:
        async def list_recent(self, limit: int = 10000) -> list[EvalOutcome]:
            return [
                EvalOutcome(
                    model_id="provider/model",
                    profile="coder",
                    task_type="debug",
                    score=1.0,
                    at=now,
                )
            ]

    class Redis:
        async def delete(self, *args: object, **kwargs: object) -> None:
            return None

        async def zadd(self, *args: object, **kwargs: object) -> None:
            return None

        async def hset(self, *args: object, **kwargs: object) -> None:
            return None

        async def expire(self, *args: object, **kwargs: object) -> None:
            return None

    class State:
        def __init__(self) -> None:
            self.catalog = [
                UpstreamModel(
                    id="provider/model",
                    cls="chat",
                    tier="free",
                    provider="provider",
                    family="model",
                    capabilities=DeclaredCapabilities(tools=True),
                    context_length=128000,
                )
            ]
            self.latest_scores: dict[object, list[object]] = {}
            self.request_log_repository = RequestRepository()
            self.probe_repository = ProbeRepository()
            self.eval_repository = EvalRepository()
            self.raw_redis = Redis()

    state = State()
    scheduler = GovernorScheduler(state, cfg)  # type: ignore[arg-type]
    await scheduler._score_recompute()

    debug_scores = state.latest_scores.get(("coder", "debug"), [])
    assert len(debug_scores) == 1
    assert debug_scores[0].model_id == "provider/model"
    assert debug_scores[0].quality > 0.5


def test_pool_sweep_config_is_config_driven(cfg: GovernorConfig) -> None:
    assert cfg.health.full_sweep_interval_s == 1800
    assert cfg.health.full_sweep_batch_size == 64
    assert cfg.health.pool_sweep_timeout_s == 5


async def test_pool_liveness_uses_short_probe_timeout(
    cfg: GovernorConfig,
) -> None:
    model_id = "ps/laguna-s-2.1"
    store = HealthStore(prefix="gov")

    async def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("probe timed out", request=request)

    client = UpstreamClient(
        cfg,
        transport=httpx.MockTransport(handler),
    )
    try:
        health = await run_liveness_probe(
            client,
            store,
            model_id,
            cfg.health,
            now=100,
            request_timeout_s=0.05,
        )
    finally:
        await client.aclose()

    assert health.last_failure is not None


async def test_liveness_probe_429_uses_retry_after(
    cfg: GovernorConfig,
    fake_upstream: FakeUpstream,
) -> None:
    model_id = "ps/laguna-s-2.1"
    fake_upstream.script(model_id, Behaviour.status(429, retry_after=60))
    store = HealthStore(prefix="gov")
    client = UpstreamClient(
        cfg,
        transport=httpx.ASGITransport(app=fake_upstream.app),
    )
    try:
        health = await run_liveness_probe(
            client,
            store,
            model_id,
            cfg.health,
            now=100,
            request_timeout_s=1,
        )
    finally:
        await client.aclose()

    assert health.state.value == "cooldown"
    assert health.until == 160


async def test_liveness_probe_garbage_is_protocol_failure(
    cfg: GovernorConfig,
    fake_upstream: FakeUpstream,
) -> None:
    model_id = "ps/laguna-s-2.1"
    fake_upstream.script(model_id, Behaviour.garbage())
    store = HealthStore(prefix="gov")
    client = UpstreamClient(
        cfg,
        transport=httpx.ASGITransport(app=fake_upstream.app),
    )
    try:
        health = await run_liveness_probe(
            client,
            store,
            model_id,
            cfg.health,
            now=100,
            request_timeout_s=1,
        )
    finally:
        await client.aclose()

    assert health.last_failure is not None
