"""P1-T6 liveness and sweep probe tests."""

from __future__ import annotations

import asyncio

import httpx

from governor.config import GovernorConfig
from governor.health import HealthState, HealthStore, ModelHealth
from governor.probes import (
    liveness_should_skip,
    run_liveness_probe,
    run_sweep,
    safe_job,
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
