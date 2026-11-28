"""Route selection: primary + fallbacks.

Rules (docs/ROUTING.md §4.3):
1. Hard filter: profile requirements, request features (vision/tools/context), health routable.
2. Session pin: if the session's pinned model is still routable, use it (cache + consistency).
3. Otherwise highest score; with probability exploration_rate pick a promising
   under-observed model instead (never for coder-high).
4. Fallbacks: next best, preferring a *different provider* first, then a different family,
   so one provider outage cannot take out the whole chain.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from governor.catalog import UpstreamModel, prior_for
from governor.config import ProfileConfig, RoutingConfig
from governor.health import HealthState, ModelHealth, apply_time_transition, is_routable
from governor.router.decision import Decision
from governor.router.features import RequestFeatures


@dataclass
class Route:
    profile: str
    primary: str
    fallbacks: list[str] = field(default_factory=list)
    pattern: str = "single"
    reason: str = ""  # human-readable, logged and returned in x-governor-reason
    decision_task_type: str | None = None
    decision_complexity: str | None = None
    decision_confidence: float | None = None
    decision_source: str | None = None
    decision_cache_hit: bool = False
    decision_duration_ms: int = 0
    decision_attempted_models: tuple[str, ...] = ()
    score_source: str = "prior"


class InMemoryPinStore:
    def __init__(self) -> None:
        self._pins: dict[str, str] = {}

    async def get(self, session_key: str) -> str | None:
        return self._pins.get(session_key)

    async def set(self, session_key: str, model_id: str) -> None:
        self._pins[session_key] = model_id


class RedisPinStore:
    def __init__(self, redis: Any, *, prefix: str = "gov", ttl_s: int = 7200) -> None:
        self.redis = redis
        self.prefix = prefix.strip().strip(":")
        self.ttl_s = ttl_s

    def _key(self, session_key: str) -> str:
        return f"{self.prefix}:pin:{session_key}"

    async def get(self, session_key: str) -> str | None:
        value = await self.redis.get(self._key(session_key))
        if isinstance(value, bytes):
            return value.decode("utf-8")
        if isinstance(value, str):
            return value
        return None

    async def set(self, session_key: str, model_id: str) -> None:
        await self.redis.set(self._key(session_key), model_id, ex=self.ttl_s)


def select_route(
    catalog: list[UpstreamModel],
    profile: ProfileConfig,
    features: RequestFeatures,
    *,
    priors: Mapping[str, float],
    decision: Decision | None = None,
    measured_scores: Mapping[str, float] | None = None,
    task_score_weight: float = 0.35,
    health_states: Mapping[str, ModelHealth] | None = None,
    routing_config: RoutingConfig | None = None,
    pinned_model: str | None = None,
    observation_counts: Mapping[str, int] | None = None,
    exploration_draw: float | None = None,
    exploration_rate: float | None = None,
    now: float,
) -> Route:
    """Select a static-prior primary and provider/family-diverse fallbacks."""
    cfg = routing_config or RoutingConfig()
    states = health_states or {}
    candidates: list[UpstreamModel] = []
    reasons: set[str] = set()
    required_tokens = int(
        features.est_prompt_tokens * cfg.context_safety_margin + (features.max_tokens or 0)
    )

    for model in catalog:
        if model.cls != "chat":
            reasons.add("non-chat")
            continue
        if not profile.allow_paid and model.tier == "paid":
            reasons.add("paid model excluded")
            continue
        effective_tools = (
            model.verified_tools if model.verified_tools is not None else model.capabilities.tools
        )
        effective_vision = (
            model.verified_vision
            if model.verified_vision is not None
            else model.capabilities.vision
        )
        effective_image_output = model.capabilities.image_output
        if profile.requires.tools and not effective_tools:
            reasons.add("missing tools")
            continue
        if profile.requires.vision and not effective_vision:
            reasons.add("missing vision")
            continue
        if profile.requires.search and not model.capabilities.search:
            reasons.add("missing search")
            continue
        if profile.requires.reasoning and not model.capabilities.reasoning:
            reasons.add("missing reasoning")
            continue
        if profile.requires.pdf and not model.capabilities.pdf:
            reasons.add("missing pdf")
            continue
        if profile.requires.text2image and not effective_image_output:
            reasons.add("missing image output")
            continue
        if features.has_images and not effective_vision:
            reasons.add("request needs vision")
            continue
        if features.has_tools and not effective_tools:
            reasons.add("request needs tools")
            continue
        if model.context < profile.requires.min_context:
            reasons.add("minimum context")
            continue
        if model.context and model.context < required_tokens:
            reasons.add("context overflow")
            continue

        health = states.get(model.id)
        effective = apply_time_transition(health, now) if health is not None else None
        if effective is not None and not is_routable(effective, now):
            reasons.add("model not routable")
            continue
        if effective is None:
            effective = ModelHealth(model_id=model.id)
        candidates.append(model)

    healthy = [
        model
        for model in candidates
        if states.get(model.id, ModelHealth(model_id=model.id)).state == HealthState.HEALTHY
    ]
    if healthy:
        candidates = [
            model
            for model in candidates
            if states.get(model.id, ModelHealth(model_id=model.id)).state != HealthState.HALF_OPEN
        ]

    if not candidates:
        detail = "; ".join(sorted(reasons)) or "no eligible chat models"
        return Route(
            profile=features.profile,
            primary="",
            fallbacks=[],
            pattern=profile.pattern,
            reason=f"no routable model satisfies filters: {detail}",
        )

    ranked = sorted(
        candidates,
        key=lambda model: (
            1
            if states.get(model.id, ModelHealth(model_id=model.id)).state == HealthState.HEALTHY
            else 0,
            (
                (1.0 - task_score_weight)
                * (
                    prior_for(model.id, dict(priors))
                    * (
                        0.7
                        if states.get(model.id, ModelHealth(model_id=model.id)).state
                        == HealthState.DEGRADED
                        else 1.0
                    )
                    + cfg.verified_capability_bonus
                    * (
                        int(profile.requires.tools and model.verified_tools is True)
                        + int(profile.requires.vision and model.verified_vision is True)
                    )
                )
                + task_score_weight * measured_scores.get(model.id, 0.0)
                if measured_scores is not None and model.id in measured_scores
                else (
                    prior_for(model.id, dict(priors))
                    * (
                        0.7
                        if states.get(model.id, ModelHealth(model_id=model.id)).state
                        == HealthState.DEGRADED
                        else 1.0
                    )
                    + cfg.verified_capability_bonus
                    * (
                        int(profile.requires.tools and model.verified_tools is True)
                        + int(profile.requires.vision and model.verified_vision is True)
                    )
                )
            ),
            model.context,
            model.id,
        ),
        reverse=True,
    )
    primary = ranked[0]
    score_source = (
        "measured-task"
        if measured_scores is not None and bool(measured_scores) and primary.id in measured_scores
        else "prior"
    )
    if score_source == "measured-task":
        measured_score = None if measured_scores is None else measured_scores.get(primary.id)
        route_reason = (
            f"task score {decision.task_type if decision is not None else 'unknown'} "
            f"{measured_score if measured_score is not None else 0.0:.2f}"
        )
    else:
        route_reason = f"top static prior {prior_for(primary.id, dict(priors)):.2f}"

    pinned_candidate = (
        next((model for model in ranked if model.id == pinned_model), None)
        if pinned_model is not None
        else None
    )
    if pinned_candidate is not None:
        primary = pinned_candidate
        route_reason = "pinned"
    else:
        exploration_threshold = (
            exploration_rate if exploration_rate is not None else cfg.exploration_rate
        )
        counts = observation_counts or {}
        if (
            features.profile != "coder-high"
            and exploration_draw is not None
            and exploration_draw < exploration_threshold
        ):
            promising = [
                model
                for model in ranked
                if counts.get(model.id, 0) < 20 and prior_for(model.id, dict(priors)) >= 0.6
            ]
            if promising:
                primary = max(
                    promising,
                    key=lambda model: (
                        prior_for(model.id, dict(priors)),
                        model.context,
                        model.id,
                    ),
                )
                route_reason = "explore"

    ranking = [primary, *[model for model in ranked if model.id != primary.id]]
    fallbacks: list[str] = []
    providers = {primary.provider}
    families = {primary.family}

    remaining = ranking[1:]

    # 1. Prefer different provider and family for every fallback slot.
    for model in remaining:
        if len(fallbacks) >= cfg.max_fallbacks:
            break
        if model.provider not in providers and model.family not in families:
            fallbacks.append(model.id)
            providers.add(model.provider)
            families.add(model.family)

    # 2. If the pool cannot fill every slot, prefer a different provider.
    for model in remaining:
        if len(fallbacks) >= cfg.max_fallbacks:
            break
        if model.id in fallbacks:
            continue
        if model.provider not in providers:
            fallbacks.append(model.id)
            providers.add(model.provider)
            families.add(model.family)

    # 3. Prefer a different family before adding any remaining ranked candidate.
    for model in remaining:
        if len(fallbacks) >= cfg.max_fallbacks:
            break
        if model.id in fallbacks:
            continue
        if model.family not in families:
            fallbacks.append(model.id)
            providers.add(model.provider)
            families.add(model.family)

    # 4. Fill short pools deterministically from the remaining ranking.
    for model in remaining:
        if len(fallbacks) >= cfg.max_fallbacks:
            break
        if model.id not in fallbacks:
            fallbacks.append(model.id)
            providers.add(model.provider)
            families.add(model.family)

    return Route(
        profile=features.profile,
        primary=primary.id,
        fallbacks=fallbacks,
        pattern=profile.pattern,
        reason=route_reason,
        decision_task_type=decision.task_type if decision is not None else None,
        decision_complexity=decision.complexity if decision is not None else None,
        decision_confidence=decision.confidence if decision is not None else None,
        decision_source=decision.source if decision is not None else None,
        decision_cache_hit=decision.cache_hit if decision is not None else False,
        decision_duration_ms=decision.duration_ms if decision is not None else 0,
        decision_attempted_models=decision.attempted_models if decision is not None else (),
        score_source=score_source,
    )
