"""P1-T4 fake-upstream single-pattern tests."""

from __future__ import annotations

from governor.errors import FailureClass
from governor.health import HealthState, ModelHealth
from governor.router.patterns import single
from tests.fakes.fake_upstream import Behaviour, FakeUpstream


async def test_429_primary_falls_back_and_primary_enters_cooldown(
    fake_upstream: FakeUpstream,
) -> None:
    primary = "ps/laguna-s-2.1"
    fallback = "nvidia/openai/gpt-oss-20b"
    fake_upstream.script(primary, Behaviour.status(429, retry_after=60))
    fake_upstream.script(fallback, Behaviour.ok("fallback answer"))

    result = await single(
        fake_upstream.app,
        primary,
        [fallback],
        {"model": primary, "messages": [{"role": "user", "content": "hello"}]},
        ModelHealth(model_id=primary),
        now=100,
        ttft_deadline_s=0.5,
    )

    assert result.ok is True
    assert result.model_id == fallback
    assert result.health.state == HealthState.COOLDOWN
    assert result.health.until == 3700
    assert [call["model"] for call in fake_upstream.calls] == [primary, fallback]


async def test_slow_primary_past_ttft_falls_back(
    fake_upstream: FakeUpstream,
) -> None:
    primary = "ps/laguna-s-2.1"
    fallback = "nvidia/openai/gpt-oss-20b"
    fake_upstream.script(primary, Behaviour.slow(ttft_s=1))
    fake_upstream.script(fallback, Behaviour.ok("fallback answer"))

    result = await single(
        fake_upstream.app,
        primary,
        [fallback],
        {"model": primary, "messages": [{"role": "user", "content": "hello"}]},
        ModelHealth(model_id=primary),
        now=100,
        ttft_deadline_s=0.05,
    )

    assert result.ok is True
    assert result.model_id == fallback
    assert [call["model"] for call in fake_upstream.calls] == [primary, fallback]


async def test_garbage_200_falls_back_with_protocol_failure(
    fake_upstream: FakeUpstream,
) -> None:
    primary = "ps/laguna-s-2.1"
    fallback = "nvidia/openai/gpt-oss-20b"
    fake_upstream.script(primary, Behaviour.garbage())
    fake_upstream.script(fallback, Behaviour.ok("fallback answer"))

    result = await single(
        fake_upstream.app,
        primary,
        [fallback],
        {"model": primary, "messages": [{"role": "user", "content": "hello"}]},
        ModelHealth(model_id=primary),
        now=100,
        ttft_deadline_s=0.5,
    )

    assert result.ok is True
    assert result.model_id == fallback
    assert result.failures[primary] == FailureClass.PROTOCOL


async def test_cut_stream_after_first_byte_never_falls_back(
    fake_upstream: FakeUpstream,
) -> None:
    primary = "ps/laguna-s-2.1"
    fallback = "nvidia/openai/gpt-oss-20b"
    fake_upstream.script(primary, Behaviour.cut_stream("partial "))
    fake_upstream.script(fallback, Behaviour.ok("fallback answer"))

    result = await single(
        fake_upstream.app,
        primary,
        [fallback],
        {"model": primary, "messages": [{"role": "user", "content": "hello"}], "stream": True},
        ModelHealth(model_id=primary),
        now=100,
        ttft_deadline_s=0.5,
    )

    assert result.ok is True
    assert result.model_id == primary
    assert len(fake_upstream.calls) == 1
    assert result.failures[primary] == FailureClass.PROTOCOL


async def test_all_models_failing_returns_upstream_failed() -> None:
    fake = FakeUpstream()
    primary = "ps/laguna-s-2.1"
    fallback = "nvidia/openai/gpt-oss-20b"
    fake.script(primary, Behaviour.status(503))
    fake.script(fallback, Behaviour.status(503))

    result = await single(
        fake.app,
        primary,
        [fallback],
        {"model": primary, "messages": [{"role": "user", "content": "hello"}]},
        ModelHealth(model_id=primary),
        now=100,
        ttft_deadline_s=0.5,
    )

    assert result.ok is False
    assert result.error_code == "upstream_failed"
