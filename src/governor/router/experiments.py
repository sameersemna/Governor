"""Pure shadow/canary experiment gates."""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class OutcomeSample:
    outcome: float
    at: float


@dataclass(frozen=True)
class ShadowEvidence:
    route_id: str
    live_model_id: str
    candidate_model_id: str
    profile: str
    task_type: str
    status: str
    latency_ms: int
    result_sha256: str
    at: float


def shadow_should_sample(
    *,
    profile: str,
    allowed_profiles: Sequence[str],
    has_tools: bool,
    sample_rate: float,
    budget_used: int,
    budget_per_hour: int,
    session_key: str,
    now: float,
    expires_at: float,
) -> bool:
    if now >= expires_at:
        return False
    if profile not in allowed_profiles:
        return False
    if has_tools:
        return False
    if budget_used >= max(0, budget_per_hour):
        return False
    bounded_rate = max(0.0, min(1.0, sample_rate))
    if bounded_rate <= 0.0:
        return False
    digest = hashlib.sha256(f"{session_key}:shadow".encode()).digest()
    bucket = int.from_bytes(digest[:8], "big") / float(1 << 64)
    return bucket < bounded_rate


def canary_is_enabled(
    *,
    session_key: str,
    percent: float,
    labeled_sample_count: int,
    minimum_samples: int,
    rollback_active: bool,
) -> bool:
    if rollback_active or percent <= 0.0 or labeled_sample_count < minimum_samples:
        return False
    bounded_percent = max(0.0, min(1.0, percent))
    digest = hashlib.sha256(session_key.encode("utf-8")).digest()
    bucket = int.from_bytes(digest[:8], "big") / float(1 << 64)
    return bucket < bounded_percent


def rollback_recommended(
    samples: list[OutcomeSample],
    *,
    now: float,
    window_s: int,
    minimum_samples: int,
    failure_rate_threshold: float,
) -> bool:
    cutoff = now - window_s
    windowed = [sample for sample in samples if cutoff <= sample.at <= now]
    if len(windowed) < minimum_samples:
        return False
    mean_outcome = sum(sample.outcome for sample in windowed) / len(windowed)
    failure_rate = 1.0 - max(0.0, min(1.0, mean_outcome))
    return failure_rate >= max(0.0, min(1.0, failure_rate_threshold))
