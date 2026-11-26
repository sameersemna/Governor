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

from dataclasses import dataclass


@dataclass(frozen=True)
class ScoreBreakdown:
    model_id: str
    quality: float
    reliability: float
    latency: float
    cost: float
    total: float


# TODO(P2-T3): implement compute_scores(...) -> list[ScoreBreakdown]
