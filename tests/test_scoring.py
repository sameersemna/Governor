"""P2-T3 pure model scoring acceptance tests."""

from __future__ import annotations

from fakeredis import aioredis

from governor.catalog import DeclaredCapabilities, UpstreamModel
from governor.config import GovernorConfig
from governor.errors import FailureClass
from governor.router.calibration import calibration_summary
from governor.router.scoring import (
    EvalOutcome,
    RequestOutcome,
    ScoreBreakdown,
    compute_scores,
    materialize_scores,
    statistical_confidence,
)


def model(model_id: str, *, tier: str = "free") -> UpstreamModel:
    return UpstreamModel(
        id=model_id,
        cls="chat",
        tier=tier,
        provider=model_id.split("/", 1)[0],
        family=model_id.rsplit("/", 1)[-1],
        capabilities=DeclaredCapabilities(tools=True),
        context_length=128000,
    )


def test_statistical_confidence_grows_with_observation_count() -> None:
    zero = statistical_confidence(0, minimum_samples=30)
    ten = statistical_confidence(10, minimum_samples=30)
    thirty = statistical_confidence(30, minimum_samples=30)
    hundred = statistical_confidence(100, minimum_samples=30)

    assert zero == 0.0
    assert 0.0 < ten < thirty < hundred <= 1.0


def test_priors_dominate_with_no_history(cfg: GovernorConfig) -> None:
    models = [model("free/a"), model("free/b")]
    priors = {"free/a": 0.90, "free/b": 0.50, "*": 0.50}

    scores = compute_scores(
        models=models,
        profile="coder",
        task_type="debug",
        priors=priors,
        weights=cfg.profiles["coder"].weights,
        now=1000,
        request_logs=[],
        probe_results=[],
        eval_results=[],
        scoring_config=cfg.scoring,
    )

    assert scores[0].model_id == "free/a"
    assert scores[0].quality > scores[1].quality
    assert scores[0].sample_count == 0
    assert scores[0].confidence == 0.0
    assert scores[0].prior_version
    assert scores[0].policy_version


def test_fast_flaky_model_loses_to_slow_reliable_model(
    cfg: GovernorConfig,
) -> None:
    now = 100000
    fast = model("free/fast")
    slow = model("free/slow")
    request_logs = [
        RequestOutcome(
            model_id="free/fast",
            profile="coder",
            task_type="debug",
            at=now - 60,
            ok=True,
            ttft_ms=300,
            completion_tokens=80,
            total_ms=1000,
        ),
        RequestOutcome(
            model_id="free/fast",
            profile="coder",
            task_type="debug",
            at=now - 30,
            ok=False,
            failure=FailureClass.SERVER,
        ),
        RequestOutcome(
            model_id="free/slow",
            profile="coder",
            task_type="debug",
            at=now - 60,
            ok=True,
            ttft_ms=3000,
            completion_tokens=50,
            total_ms=3000,
        ),
        RequestOutcome(
            model_id="free/slow",
            profile="coder",
            task_type="debug",
            at=now - 30,
            ok=True,
            ttft_ms=3000,
            completion_tokens=50,
            total_ms=3000,
        ),
    ]

    scores = compute_scores(
        models=[fast, slow],
        profile="coder",
        task_type="debug",
        priors={"*": 0.70},
        weights=cfg.profiles["coder"].weights,
        now=now,
        request_logs=request_logs,
        probe_results=[],
        eval_results=[],
        scoring_config=cfg.scoring,
    )

    by_id = {score.model_id: score for score in scores}
    assert by_id["free/slow"].total > by_id["free/fast"].total


def test_eval_decay_recent_score_weighs_more_than_old_score(
    cfg: GovernorConfig,
) -> None:
    now = 100000
    models = [model("free/a"), model("free/b")]
    eval_results = [
        EvalOutcome(
            model_id="free/a",
            profile="coder",
            task_type="debug",
            score=1.0,
            at=now,
        ),
        EvalOutcome(
            model_id="free/b",
            profile="coder",
            task_type="debug",
            score=1.0,
            at=now - cfg.scoring.eval_half_life_h * 3600,
        ),
    ]

    scores = compute_scores(
        models=models,
        profile="coder",
        task_type="debug",
        priors={"*": 0.50},
        weights=cfg.profiles["coder"].weights,
        now=now,
        request_logs=[],
        probe_results=[],
        eval_results=eval_results,
        scoring_config=cfg.scoring,
    )

    by_id = {score.model_id: score for score in scores}
    assert by_id["free/a"].quality > by_id["free/b"].quality


def test_profile_wide_eval_is_used_when_task_has_no_data(
    cfg: GovernorConfig,
) -> None:
    models = [model("free/a")]
    eval_results = [
        EvalOutcome(
            model_id="free/a",
            profile="coder",
            task_type="code_gen",
            score=1.0,
            at=100000,
        )
    ]

    scores = compute_scores(
        models=models,
        profile="coder",
        task_type="debug",
        priors={"*": 0.50},
        weights=cfg.profiles["coder"].weights,
        now=100000,
        request_logs=[],
        probe_results=[],
        eval_results=eval_results,
        scoring_config=cfg.scoring,
    )

    assert scores[0].quality > 0.58


async def test_materialize_scores_to_fakeredis_zset() -> None:
    redis = aioredis.FakeRedis(decode_responses=True)
    scores = [
        ScoreBreakdown(
            model_id="free/a",
            quality=0.9,
            reliability=0.8,
            latency=0.7,
            cost=1.0,
            total=0.86,
        ),
        ScoreBreakdown(
            model_id="free/b",
            quality=0.5,
            reliability=0.7,
            latency=0.6,
            cost=1.0,
            total=0.57,
        ),
    ]

    await materialize_scores(
        redis,
        profile="coder",
        task_type="debug",
        scores=scores,
        ttl_s=600,
    )

    ranked = await redis.zrange("gov:score:coder:debug", 0, -1, desc=True)
    assert ranked == ["free/a", "free/b"]
    assert await redis.ttl("gov:score:coder:debug") > 0
    assert await redis.hget("gov:scoreparts:coder:debug", "free/a")
    await redis.aclose()


def test_cost_score_preserves_unknown_paid_and_configured_free_behavior(
    cfg: GovernorConfig,
) -> None:
    free = model("free/a", tier="free")
    unknown_paid = model("cl/paid", tier="paid")

    scores = compute_scores(
        models=[free, unknown_paid],
        profile="coder",
        task_type="debug",
        priors={"*": 0.50},
        weights=cfg.profiles["coder"].weights,
        now=100000,
        scoring_config=cfg.scoring,
    )

    by_id = {score.model_id: score for score in scores}
    assert by_id["free/a"].cost == 1.0
    assert by_id["cl/paid"].cost == 0.3


def test_cost_score_uses_only_complete_verified_prices(
    cfg: GovernorConfig,
) -> None:
    scoring = cfg.scoring.model_copy(deep=True)
    scoring.verified_model_prices = {
        "cl/known": {
            "input_usd_per_million": 1.0,
            "output_usd_per_million": 4.0,
        },
        "cl/incomplete": {
            "input_usd_per_million": 1.0,
        },
    }
    known = model("cl/known", tier="paid")
    incomplete = model("cl/incomplete", tier="paid")

    scores = compute_scores(
        models=[known, incomplete],
        profile="coder",
        task_type="debug",
        priors={"*": 0.50},
        weights=cfg.profiles["coder"].weights,
        now=100000,
        scoring_config=scoring,
    )

    by_id = {score.model_id: score for score in scores}
    assert by_id["cl/known"].cost == 0.875
    assert by_id["cl/incomplete"].cost == 0.3


def test_calibration_summary_uses_only_labeled_eval_outcomes() -> None:
    summary = calibration_summary(
        [
            (0.9, 1.0),
            (0.7, 1.0),
            (0.2, 0.0),
        ]
    )

    assert summary.sample_count == 3
    assert summary.mean_confidence == 0.6
    assert summary.mean_outcome == 2.0 / 3.0
    assert summary.brier_score > 0.0
