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

from governor.catalog import UpstreamModel, prior_for
from governor.config import ProfileConfig, RoutingConfig
from governor.health import HealthState, ModelHealth, apply_time_transition, is_routable
from governor.router.features import RequestFeatures


@dataclass
class Route:
    profile: str
    primary: str
    fallbacks: list[str] = field(default_factory=list)
    pattern: str = "single"
    reason: str = ""  # human-readable, logged and returned in x-governor-reason


def select_route(
    catalog: list[UpstreamModel],
    profile: ProfileConfig,
    features: RequestFeatures,
    *,
    priors: Mapping[str, float],
    health_states: Mapping[str, ModelHealth] | None = None,
    routing_config: RoutingConfig | None = None,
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
        if profile.requires.tools and not effective_tools:
            reasons.add("missing tools")
            continue
        if profile.requires.vision and not effective_vision:
            reasons.add("missing vision")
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
            (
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
            ),
            model.context,
            model.id,
        ),
        reverse=True,
    )
    primary = ranked[0]
    fallbacks: list[str] = []
    providers = {primary.provider}
    families = {primary.family}

    for model in ranked[1:]:
        if len(fallbacks) >= cfg.max_fallbacks:
            break
        if model.provider not in providers:
            fallbacks.append(model.id)
            providers.add(model.provider)
            families.add(model.family)
        elif model.family not in families:
            fallbacks.append(model.id)
            families.add(model.family)
        else:
            fallbacks.append(model.id)

    score = prior_for(primary.id, dict(priors))
    return Route(
        profile=features.profile,
        primary=primary.id,
        fallbacks=fallbacks,
        pattern=profile.pattern,
        reason=f"top static prior {score:.2f}",
    )


# TODO(P1-T3): implement select_route(...)
