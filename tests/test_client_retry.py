"""P2-T7 client retry detection and passive-quality tests."""

from __future__ import annotations

from fakeredis import aioredis

from governor.catalog import DeclaredCapabilities, UpstreamModel
from governor.config import GovernorConfig
from governor.router.scoring import RequestOutcome, compute_scores
from governor.telemetry import InMemoryClientRetryTracker, RedisClientRetryTracker


def test_in_memory_retry_detects_same_session_and_text() -> None:
    tracker = InMemoryClientRetryTracker(ttl_s=90)

    assert tracker.check("session-1", "Fix this bug", now=100) is None
    tracker.record("session-1", "Fix this bug", "route-1", now=100)

    assert tracker.check("session-1", "Fix this bug", now=150) == "route-1"
    assert tracker.check("session-1", "Different prompt", now=150) is None
    assert tracker.check("session-1", "Fix this bug", now=191) is None


async def test_redis_retry_store_round_trip() -> None:
    redis = aioredis.FakeRedis(decode_responses=True)
    tracker = RedisClientRetryTracker(redis=redis, prefix="gov", ttl_s=90)

    assert await tracker.check("session-1", "Fix this bug") is None
    await tracker.record("session-1", "Fix this bug", "route-1")

    assert await tracker.check("session-1", "Fix this bug") == "route-1"
    assert await redis.ttl("gov:lastreq:session-1") > 0

    await redis.aclose()


def test_client_retry_reduces_passive_quality(cfg: GovernorConfig) -> None:
    model = UpstreamModel(
        id="free/a",
        cls="chat",
        tier="free",
        provider="free",
        family="a",
        capabilities=DeclaredCapabilities(tools=True),
        context_length=128000,
    )
    outcomes = [
        RequestOutcome(
            model_id="free/a",
            at=100,
            profile="coder",
            task_type="debug",
            ok=True,
            client_retry=False,
        ),
        RequestOutcome(
            model_id="free/a",
            at=100,
            profile="coder",
            task_type="debug",
            ok=True,
            client_retry=True,
        ),
    ]

    normal = compute_scores(
        models=[model],
        profile="coder",
        task_type="debug",
        priors={"*": 0.5},
        weights=cfg.profiles["coder"].weights,
        now=100,
        request_logs=[outcomes[0]],
        probe_results=[],
        eval_results=[],
        scoring_config=cfg.scoring,
    )[0]
    retried = compute_scores(
        models=[model],
        profile="coder",
        task_type="debug",
        priors={"*": 0.5},
        weights=cfg.profiles["coder"].weights,
        now=100,
        request_logs=[outcomes[1]],
        probe_results=[],
        eval_results=[],
        scoring_config=cfg.scoring,
    )[0]

    assert retried.quality < normal.quality
