"""Candidate scoring (docs/ROUTING.md §4).

    score = w_q * quality(model, profile, task_type)
          + w_r * reliability(model)
          + w_l * latency_score(model)
          + w_c * cost_score(model)
          + pin_bonus + exploration_noise

quality      Bayesian blend: config prior (weight 5 pseudo-observations) + eval pass rate
             + passive quality signals (valid tool JSON, no truncation, no client retry)
reliability  Beta(2,1)-prior success rate over a 24h EWMA window, model-fault failures only
latency      1 - clamp(ttft_p50 / profile_ttft_budget) blended with tokens/s
cost         1.0 free, 0.3 paid (until real prices are wired in)

All component scores are 0..1. Scores are recomputed every minute into Redis
``gov:score:{profile}:{task_type}`` (sorted set) so the request path is a single ZREVRANGE.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from typing import Any

from governor.catalog import UpstreamModel, prior_for
from governor.config import ScoringConfig, Weights
from governor.errors import MODEL_FAULTS, FailureClass


@dataclass(frozen=True)
class ScoreBreakdown:
    model_id: str
    quality: float
    reliability: float
    latency: float
    cost: float
    total: float
    sample_count: int = 0
    confidence: float = 0.0
    prior_version: str = "v1"
    policy_version: str = "v1"


TASK_TYPES: tuple[str, ...] = (
    "chat",
    "code_gen",
    "code_edit",
    "debug",
    "review",
    "agentic",
    "vision_ui",
    "vision_diagram",
    "vision_ocr",
)


@dataclass(frozen=True)
class RequestOutcome:
    model_id: str
    at: float
    ok: bool = True
    profile: str | None = None
    task_type: str | None = None
    failure: FailureClass | str | None = None
    ttft_ms: int | None = None
    total_ms: int | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    finish_reason: str | None = None
    tool_json_valid: bool | None = None
    truncated: bool | None = None
    client_retry: bool = False
    max_tokens_by_client: int | None = None


@dataclass(frozen=True)
class EvalOutcome:
    model_id: str
    profile: str
    task_type: str
    score: float
    at: float


@dataclass(frozen=True)
class ProbeOutcome:
    model_id: str
    at: float
    ok: bool
    failure: FailureClass | str | None = None
    ttft_ms: int | None = None
    total_ms: int | None = None
    completion_tokens: int | None = None


def _clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


def statistical_confidence(sample_count: int, *, minimum_samples: int = 30) -> float:
    evidence_count = max(0, sample_count)
    if evidence_count <= 0:
        return 0.0
    pseudo_count = max(1, minimum_samples)
    return _clamp(evidence_count / (evidence_count + pseudo_count))


def _verified_cost_score(
    model: UpstreamModel,
    scoring_config: ScoringConfig,
) -> float:
    if model.tier == "free":
        return 1.0
    price = scoring_config.verified_model_prices.get(model.id)
    if price is None:
        return scoring_config.unknown_paid_cost_score
    input_usd = price.get("input_usd_per_million")
    output_usd = price.get("output_usd_per_million")
    if input_usd is None or output_usd is None or input_usd < 0 or output_usd < 0:
        return scoring_config.unknown_paid_cost_score
    combined_usd = input_usd + output_usd
    if combined_usd <= 0:
        return 1.0
    return _clamp(1.0 - (combined_usd / scoring_config.verified_cost_reference_usd_per_million))


def _float_value(value: Any, default: float = 0.0) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            pass
    return default


def _int_value(value: Any) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            pass
    return None


def _get_value(item: Any, name: str, default: Any = None) -> Any:
    if isinstance(item, Mapping):
        return item.get(name, default)
    return getattr(item, name, default)


def _coerce_request(item: RequestOutcome | Mapping[str, Any] | Any) -> RequestOutcome:
    if isinstance(item, RequestOutcome):
        return item
    failure_value = _get_value(item, "failure")
    failure: FailureClass | str | None
    if isinstance(failure_value, FailureClass):
        failure = failure_value
    elif isinstance(failure_value, str) and failure_value:
        try:
            failure = FailureClass(failure_value)
        except ValueError:
            failure = failure_value
    else:
        failure = None
    return RequestOutcome(
        model_id=str(_get_value(item, "model_id", "")),
        at=_float_value(_get_value(item, "at", _get_value(item, "timestamp", 0))),
        ok=bool(_get_value(item, "ok", _get_value(item, "success", True))),
        profile=_get_value(item, "profile"),
        task_type=_get_value(item, "task_type"),
        failure=failure,
        ttft_ms=_int_value(_get_value(item, "ttft_ms")),
        total_ms=_int_value(_get_value(item, "total_ms")),
        prompt_tokens=_int_value(_get_value(item, "prompt_tokens")),
        completion_tokens=_int_value(_get_value(item, "completion_tokens")),
        finish_reason=_get_value(item, "finish_reason"),
        tool_json_valid=_get_value(item, "tool_json_valid"),
        truncated=_get_value(item, "truncated"),
        client_retry=bool(_get_value(item, "client_retry", False)),
        max_tokens_by_client=_int_value(_get_value(item, "max_tokens_by_client")),
    )


def _coerce_eval(item: EvalOutcome | Mapping[str, Any] | Any) -> EvalOutcome:
    if isinstance(item, EvalOutcome):
        return item
    return EvalOutcome(
        model_id=str(_get_value(item, "model_id", "")),
        profile=str(_get_value(item, "profile", "")),
        task_type=str(_get_value(item, "task_type", "")),
        score=_float_value(_get_value(item, "score", _get_value(item, "passed", 0)), 0),
        at=_float_value(_get_value(item, "at", _get_value(item, "timestamp", 0))),
    )


def _coerce_probe(item: ProbeOutcome | Mapping[str, Any] | Any) -> ProbeOutcome:
    if isinstance(item, ProbeOutcome):
        return item
    failure_value = _get_value(item, "failure")
    failure: FailureClass | str | None
    if isinstance(failure_value, FailureClass):
        failure = failure_value
    elif isinstance(failure_value, str) and failure_value:
        try:
            failure = FailureClass(failure_value)
        except ValueError:
            failure = failure_value
    else:
        failure = None
    return ProbeOutcome(
        model_id=str(_get_value(item, "model_id", "")),
        at=_float_value(_get_value(item, "at", _get_value(item, "timestamp", 0))),
        ok=bool(_get_value(item, "ok", _get_value(item, "success", True))),
        failure=failure,
        ttft_ms=_int_value(_get_value(item, "ttft_ms")),
        total_ms=_int_value(_get_value(item, "total_ms")),
        completion_tokens=_int_value(_get_value(item, "completion_tokens")),
    )


def _passive_quality(outcome: RequestOutcome) -> float:
    if not outcome.ok:
        if outcome.client_retry:
            return 0.3
        return 0.0
    quality = 1.0
    if outcome.tool_json_valid is False:
        quality -= 0.5
    truncated = outcome.truncated is True
    if outcome.finish_reason == "length" and outcome.max_tokens_by_client is None:
        truncated = True
    if truncated:
        quality -= 0.5
    if outcome.client_retry:
        quality -= 0.7
    return max(0.0, quality)


def _quality_score(
    model_id: str,
    profile: str,
    task_type: str,
    prior: float,
    request_logs: list[RequestOutcome],
    eval_results: list[EvalOutcome],
    now: float,
    scoring_config: ScoringConfig,
) -> float:
    task_evals = [
        item
        for item in eval_results
        if item.model_id == model_id and item.profile == profile and item.task_type == task_type
    ]
    task_passives = [
        item for item in request_logs if item.model_id == model_id and item.task_type == task_type
    ]

    if not task_evals and not task_passives:
        task_evals = [
            item for item in eval_results if item.model_id == model_id and item.profile == profile
        ]
        task_passives = [
            item
            for item in request_logs
            if item.model_id == model_id and item.profile == profile and item.task_type is None
        ]

    eval_numerator = 0.0
    eval_weight = 0.0
    if scoring_config.eval_half_life_h > 0:
        half_life_s = scoring_config.eval_half_life_h * 3600
        for item in task_evals:
            age_s = max(0.0, now - item.at)
            decay = 0.5 ** (age_s / half_life_s)
            eval_numerator += _clamp(item.score) * decay
            eval_weight += decay

    passive_values = [_passive_quality(item) for item in task_passives]
    prior_count = max(1, scoring_config.bayesian_prior_count)
    denominator = prior_count + eval_weight + len(passive_values)
    return (prior_count * prior + eval_numerator + sum(passive_values)) / denominator


def _quality_sample_count(
    model_id: str,
    profile: str,
    task_type: str,
    request_logs: list[RequestOutcome],
    eval_results: list[EvalOutcome],
) -> int:
    task_evals = [
        item
        for item in eval_results
        if item.model_id == model_id and item.profile == profile and item.task_type == task_type
    ]
    task_passives = [
        item for item in request_logs if item.model_id == model_id and item.task_type == task_type
    ]
    if not task_evals and not task_passives:
        task_evals = [
            item for item in eval_results if item.model_id == model_id and item.profile == profile
        ]
        task_passives = [
            item
            for item in request_logs
            if item.model_id == model_id and item.profile == profile and item.task_type is None
        ]
    return len(task_evals) + len(task_passives)


def _reliability_score(
    model_id: str,
    request_logs: list[RequestOutcome],
    probe_results: list[ProbeOutcome],
    now: float,
    scoring_config: ScoringConfig,
) -> float:
    weighted_successes = 0.0
    weighted_failures = 0.0
    half_life_s = scoring_config.reliability_half_life_h * 3600

    if half_life_s <= 0:
        half_life_s = 3600

    for request_item in request_logs:
        if request_item.model_id != model_id:
            continue
        request_failure: FailureClass | None
        if request_item.failure is not None:
            if isinstance(request_item.failure, FailureClass):
                request_failure = request_item.failure
            else:
                try:
                    request_failure = FailureClass(str(request_item.failure))
                except ValueError:
                    continue
            if request_failure not in MODEL_FAULTS:
                continue
        else:
            request_failure = FailureClass.SERVER if not request_item.ok else None

        decay = 0.5 ** (max(0.0, now - request_item.at) / half_life_s)
        if request_item.ok and request_failure is None:
            weighted_successes += decay
        elif request_failure in MODEL_FAULTS:
            weighted_failures += decay

    for probe_item in probe_results:
        if probe_item.model_id != model_id:
            continue
        probe_failure: FailureClass | None
        if probe_item.failure is not None:
            if isinstance(probe_item.failure, FailureClass):
                probe_failure = probe_item.failure
            else:
                try:
                    probe_failure = FailureClass(str(probe_item.failure))
                except ValueError:
                    continue
            if probe_failure not in MODEL_FAULTS:
                continue
        elif not probe_item.ok:
            probe_failure = FailureClass.SERVER
        else:
            probe_failure = None

        decay = 0.5 ** (max(0.0, now - probe_item.at) / half_life_s)
        if probe_item.ok and probe_failure is None:
            weighted_successes += decay
        elif probe_failure in MODEL_FAULTS:
            weighted_failures += decay

    weighted_count = weighted_successes + weighted_failures
    if weighted_count <= 0:
        return 2.0 / 3.0
    return (weighted_successes + 2.0) / (weighted_count + 3.0)


def _reliability_sample_count(
    model_id: str,
    request_logs: list[RequestOutcome],
    probe_results: list[ProbeOutcome],
) -> int:
    count = 0
    for item in request_logs:
        if item.model_id != model_id:
            continue
        if item.failure is not None:
            failure: FailureClass | None
            if isinstance(item.failure, FailureClass):
                failure = item.failure
            else:
                try:
                    failure = FailureClass(str(item.failure))
                except ValueError:
                    continue
            if failure not in MODEL_FAULTS:
                continue
        elif not item.ok:
            failure = FailureClass.SERVER
        else:
            failure = None
        if item.ok or failure in MODEL_FAULTS:
            count += 1
    for probe_item in probe_results:
        if probe_item.model_id == model_id:
            count += 1
    return count


def _median(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2


def _latency_score(
    model_id: str,
    request_logs: list[RequestOutcome],
    probe_results: list[ProbeOutcome],
    now: float,
    scoring_config: ScoringConfig,
) -> float:
    cutoff = now - scoring_config.latency_window_h * 3600
    ttft_values: list[float] = []
    tokens_per_s_values: list[float] = []

    for item in request_logs:
        if item.model_id != model_id or item.at < cutoff or item.at > now:
            continue
        if item.ttft_ms is not None:
            ttft_values.append(float(item.ttft_ms) / 1000)
        if item.total_ms is not None and item.total_ms > 0 and item.completion_tokens is not None:
            tokens_per_s_values.append(item.completion_tokens * 1000 / item.total_ms)

    for probe_item in probe_results:
        if probe_item.model_id != model_id or probe_item.at < cutoff or probe_item.at > now:
            continue
        if probe_item.ttft_ms is not None:
            ttft_values.append(float(probe_item.ttft_ms) / 1000)
        if (
            probe_item.total_ms is not None
            and probe_item.total_ms > 0
            and probe_item.completion_tokens is not None
        ):
            tokens_per_s_values.append(probe_item.completion_tokens * 1000 / probe_item.total_ms)

    if not ttft_values and not tokens_per_s_values:
        return 0.5

    ttft_p50 = _median(ttft_values) if ttft_values else scoring_config.ttft_budget_s
    ttft_component = 1.0 - _clamp(ttft_p50 / scoring_config.ttft_budget_s)
    tokens_component = (
        _clamp(_median(tokens_per_s_values) / scoring_config.tokens_per_s_budget)
        if tokens_per_s_values
        else 0.0
    )
    return 0.7 * ttft_component + 0.3 * tokens_component


def _latency_sample_count(
    model_id: str,
    request_logs: list[RequestOutcome],
    probe_results: list[ProbeOutcome],
    now: float,
    scoring_config: ScoringConfig,
) -> int:
    cutoff = now - scoring_config.latency_window_h * 3600
    count = 0
    for item in request_logs:
        if (
            item.model_id == model_id
            and cutoff <= item.at <= now
            and (item.ttft_ms is not None or item.total_ms is not None)
        ):
            count += 1
    for probe_item in probe_results:
        if (
            probe_item.model_id == model_id
            and cutoff <= probe_item.at <= now
            and (probe_item.ttft_ms is not None or probe_item.total_ms is not None)
        ):
            count += 1
    return count


def _weight_value(weights: Weights | Mapping[str, Any], name: str) -> float:
    if isinstance(weights, Mapping):
        return _float_value(weights.get(name), 0)
    return _float_value(getattr(weights, name, 0), 0)


def compute_scores(
    *,
    models: Iterable[UpstreamModel],
    profile: str,
    task_type: str,
    priors: Mapping[str, float],
    weights: Weights | Mapping[str, Any],
    now: float,
    request_logs: Iterable[RequestOutcome | Mapping[str, Any] | Any] = (),
    probe_results: Iterable[ProbeOutcome | Mapping[str, Any] | Any] = (),
    eval_results: Iterable[EvalOutcome | Mapping[str, Any] | Any] = (),
    scoring_config: ScoringConfig | None = None,
) -> list[ScoreBreakdown]:
    """Compute pure per-model ranking components for one profile/task pair."""
    cfg = scoring_config or ScoringConfig()
    request_items = [_coerce_request(item) for item in request_logs]
    probe_items = [_coerce_probe(item) for item in probe_results]
    eval_items = [_coerce_eval(item) for item in eval_results]

    priors_dict = dict(priors)
    results: list[ScoreBreakdown] = []
    for model in models:
        prior = prior_for(model.id, priors_dict)
        quality = _quality_score(
            model.id,
            profile,
            task_type,
            prior,
            request_items,
            eval_items,
            now,
            cfg,
        )
        reliability = _reliability_score(
            model.id,
            request_items,
            probe_items,
            now,
            cfg,
        )
        latency = _latency_score(
            model.id,
            request_items,
            probe_items,
            now,
            cfg,
        )
        cost = _verified_cost_score(model, cfg)
        quality_count = _quality_sample_count(
            model.id,
            profile,
            task_type,
            request_items,
            eval_items,
        )
        reliability_count = _reliability_sample_count(
            model.id,
            request_items,
            probe_items,
        )
        latency_count = _latency_sample_count(
            model.id,
            request_items,
            probe_items,
            now,
            cfg,
        )
        sample_count = quality_count + reliability_count + latency_count
        confidence = statistical_confidence(
            sample_count,
            minimum_samples=cfg.recalibration_min_samples,
        )
        total = (
            _weight_value(weights, "quality") * quality
            + _weight_value(weights, "reliability") * reliability
            + _weight_value(weights, "latency") * latency
            + _weight_value(weights, "cost") * cost
        )
        results.append(
            ScoreBreakdown(
                model_id=model.id,
                quality=quality,
                reliability=reliability,
                latency=latency,
                cost=cost,
                total=total,
                sample_count=sample_count,
                confidence=confidence,
                prior_version=cfg.prior_version,
                policy_version=cfg.policy_version,
            )
        )

    return sorted(results, key=lambda item: item.total, reverse=True)


async def materialize_scores(
    redis: Any,
    *,
    profile: str,
    task_type: str,
    scores: Iterable[ScoreBreakdown],
    ttl_s: int,
) -> None:
    """Write one profile/task ranking to Redis zset and scoreparts hash."""
    score_list = list(scores)
    zkey = f"gov:score:{profile}:{task_type}"
    parts_key = f"gov:scoreparts:{profile}:{task_type}"
    await redis.delete(zkey, parts_key)
    if score_list:
        await redis.zadd(
            zkey,
            mapping={item.model_id: item.total for item in score_list},
        )
        await redis.hset(
            parts_key,
            mapping={
                item.model_id: json.dumps(asdict(item), sort_keys=True) for item in score_list
            },
        )
    await redis.expire(zkey, ttl_s)
    await redis.expire(parts_key, ttl_s)
