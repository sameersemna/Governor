"""Pure shadow/canary experiment gates."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass


@dataclass(frozen=True)
class OutcomeSample:
    outcome: float
    at: float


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
