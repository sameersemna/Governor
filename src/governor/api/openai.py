"""OpenAI-compatible chat-completions API."""

from __future__ import annotations

import random
import time
import uuid
from contextlib import suppress
from typing import Any

from fastapi import APIRouter, Header, Request
from fastapi.responses import JSONResponse, StreamingResponse

from governor.catalog import UpstreamModel
from governor.router.decision import heuristic_decide
from governor.router.experiments import canary_is_enabled
from governor.router.features import extract
from governor.router.patterns import single
from governor.router.select import select_route
from governor.telemetry import (
    DECISION_ATTEMPTS_TOTAL,
    DECISION_DURATION_SECONDS,
    DECISION_TOTAL,
    FALLBACKS_TOTAL,
    REQUESTS_TOTAL,
    RequestLeg,
    RouteTrace,
)
from governor.upstream import UpstreamClient

router = APIRouter()


def _authorized(request: Request, secrets: Any) -> bool:
    keys: set[str] = getattr(secrets, "client_keys", lambda: set())()
    if not keys:
        return True
    authorization = request.headers.get("authorization", "")
    if not authorization.lower().startswith("bearer "):
        return False
    return authorization.split(" ", 1)[1].strip() in keys


async def _persist_route_trace(
    state: Any,
    *,
    route_id: str,
    profile: str,
    status: str,
    primary_model: str,
) -> None:
    await state.route_trace_writer.enqueue(
        RouteTrace(
            route_id=route_id,
            profile=profile,
            status=status,
            primary_model=primary_model,
            decision=state.route_decisions.get(route_id, {}),
            legs=list(state.route_legs.get(route_id, [])),
        )
    )


@router.post("/chat/completions", response_model=None)
async def chat_completions(
    request: Request,
    x_governor_session: str | None = Header(default=None, alias="x-governor-session"),
    x_governor_effort: str | None = Header(default=None, alias="x-governor-effort"),
    x_governor_model: str | None = Header(default=None, alias="x-governor-model"),
) -> JSONResponse | StreamingResponse:
    secrets = getattr(getattr(request.app.state, "gov", None), "secrets", None)
    if secrets is not None and not _authorized(request, secrets):
        return JSONResponse(
            status_code=401,
            content={
                "error": {
                    "message": "Unauthorized",
                    "type": "authentication_error",
                    "code": "invalid_api_key",
                }
            },
        )
    body = await request.json()
    if not isinstance(body, dict):
        return JSONResponse(
            status_code=400,
            content={
                "error": {
                    "message": "Request body must be a JSON object",
                    "type": "invalid_request_error",
                }
            },
        )

    profile = str(body.get("model") or "coder").removeprefix("governor/")
    state = request.app.state.gov
    cfg = state.cfg
    if profile not in cfg.profiles:
        return JSONResponse(
            status_code=404,
            content={
                "error": {"message": f"Unknown model: {profile}", "type": "invalid_request_error"}
            },
        )

    headers = {
        "x-governor-session": x_governor_session or "",
        "x-governor-effort": x_governor_effort or "",
    }
    features = extract(profile, body, headers)
    previous_route = await state.retry_tracker.check(
        features.session_key,
        features.last_user_text,
    )
    client_retry = previous_route is not None
    if cfg.decision.enabled:
        decision = await state.decision_client.decide(features)
    else:
        decision = heuristic_decide(features, cfg.decision)
    catalog: list[UpstreamModel] = state.catalog
    health_states = {model.id: await state.health_store.get(model.id) for model in catalog}
    now = time.time()
    pinned_model = await state.pin_store.get(features.session_key)
    task_scores = {
        score.model_id: score.total
        for score in state.latest_scores.get((profile, decision.task_type), [])
    }
    routing_task_scores = task_scores or None
    experiment_mode = cfg.decision.route_integration
    runtime_experiment = getattr(state, "experiment_state", {})
    if isinstance(runtime_experiment, dict):
        experiment_mode = str(runtime_experiment.get("mode") or experiment_mode)
    canary_enabled = False
    if experiment_mode == "canary":
        labeled_sample_count = len(state.calibration_pairs)
        outcome_repository = getattr(state, "route_outcome_repository", None)
        if outcome_repository is not None:
            with suppress(Exception):
                durable_outcomes = await outcome_repository.list_recent(limit=10000)
                labeled_sample_count = max(labeled_sample_count, len(durable_outcomes))
        canary_enabled = canary_is_enabled(
            session_key=features.session_key,
            percent=float(
                runtime_experiment.get(
                    "canary_percent",
                    cfg.decision.canary_percent,
                )
            ),
            labeled_sample_count=labeled_sample_count,
            minimum_samples=int(
                runtime_experiment.get(
                    "minimum_samples",
                    cfg.decision.canary_minimum_samples,
                )
            ),
            rollback_active=bool(runtime_experiment.get("rollback_active", False)),
        )
    if experiment_mode not in {"task_scores", "canary"} or (
        experiment_mode == "canary" and not canary_enabled
    ):
        routing_task_scores = None
    route = select_route(
        catalog,
        cfg.profiles[profile],
        features,
        priors=cfg.priors.get(profile, {}),
        decision=decision,
        measured_scores=routing_task_scores,
        task_score_weight=cfg.decision.task_score_weight,
        health_states=health_states,
        pinned_model=pinned_model,
        observation_counts=state.observation_counts,
        exploration_draw=random.random(),
        exploration_rate=cfg.routing.exploration_rate,
        now=now,
    )
    route_id = str(uuid.uuid4())
    state.route_legs[route_id] = []
    state.route_decisions[route_id] = {
        "created_at": time.time(),
        "mode": experiment_mode,
        "route_integration": experiment_mode,
        "task_type": decision.task_type,
        "complexity": decision.complexity,
        "confidence": decision.confidence,
        "source": decision.source,
        "cache_hit": decision.cache_hit,
        "duration_ms": decision.duration_ms,
        "attempted_models": list(decision.attempted_models),
        "attempt_outcomes": [
            {"model": model, "outcome": outcome} for model, outcome in decision.attempt_outcomes
        ],
        "timeout": decision.timeout,
        "score_source": (
            "shadow"
            if experiment_mode == "shadow"
            else "canary"
            if experiment_mode == "canary" and canary_enabled
            else "canary_holdout"
            if experiment_mode == "canary"
            else "disabled"
            if cfg.decision.route_integration == "off"
            else route.score_source
        ),
        "reason": route.reason,
    }
    DECISION_TOTAL.labels(
        source=decision.source,
        task_type=decision.task_type,
        complexity=decision.complexity,
        cache_hit=str(decision.cache_hit).lower(),
        timeout=str(decision.timeout).lower(),
    ).inc()
    DECISION_DURATION_SECONDS.labels(source=decision.source).observe(decision.duration_ms / 1000)
    if decision.attempt_outcomes:
        for attempted_model, outcome in decision.attempt_outcomes:
            DECISION_ATTEMPTS_TOTAL.labels(
                model=attempted_model,
                outcome=outcome,
            ).inc()
    await state.retry_tracker.record(
        features.session_key,
        features.last_user_text,
        route_id,
    )

    if not route.primary:
        state.route_legs[route_id].append(
            {
                "leg_role": "primary",
                "profile": profile,
                "model_id": "",
                "status": "no_candidates",
                "ok": False,
                "attempt": 0,
                "failure": "no_candidates",
            }
        )
        await _persist_route_trace(
            state,
            route_id=route_id,
            profile=profile,
            status="no_candidates",
            primary_model="",
        )
        REQUESTS_TOTAL.labels(profile=profile, model="", outcome="no_candidates").inc()
        return JSONResponse(
            status_code=503,
            content={
                "error": {
                    "message": "No healthy upstream model satisfies the request",
                    "type": "no_candidates",
                    "code": "no_candidates",
                    "details": [route.reason],
                }
            },
            headers={
                "x-governor-route-id": route_id,
                "x-governor-fallbacks": "0",
                "x-governor-reason": route.reason,
            },
        )

    primary = x_governor_model or route.primary
    fallbacks = [] if x_governor_model else route.fallbacks
    upstream_body = dict(body)
    upstream_body["model"] = primary
    upstream: UpstreamClient = state.upstream
    primary_health = await state.health_store.get(primary)
    result = await single(
        upstream,
        primary,
        fallbacks,
        upstream_body,
        primary_health,
        now=now,
        ttft_deadline_s=cfg.routing.ttft_deadline_s,
        health_config=cfg.health,
    )
    for model_health in result.model_health.values():
        await state.health_store.set(model_health)

    if not result.ok:
        await state.telemetry.enqueue(
            RequestLeg(
                route_id=route_id,
                profile=profile,
                model_id=primary,
                leg_role="primary",
                pattern=route.pattern,
                stream=bool(upstream_body.get("stream")),
                ok=False,
                failure=result.error_code,
                client_retry=client_retry,
                task_type=decision.task_type,
                complexity=decision.complexity,
                decision_source=decision.source,
                session_key=features.session_key,
            )
        )
        attempted_models = [
            primary,
            *[model_id for model_id in fallbacks if model_id in result.failures],
        ]
        for attempt, model_id in enumerate(attempted_models, start=1):
            failure = result.failures.get(model_id)
            state.route_legs[route_id].append(
                {
                    "leg_role": "fallback" if attempt > 1 else "primary",
                    "profile": profile,
                    "model_id": model_id,
                    "status": "upstream_failed",
                    "ok": False,
                    "attempt": attempt,
                    "failure": failure.value if failure is not None else result.error_code,
                }
            )
        await _persist_route_trace(
            state,
            route_id=route_id,
            profile=profile,
            status="upstream_failed",
            primary_model=primary,
        )
        REQUESTS_TOTAL.labels(
            profile=profile,
            model=primary,
            outcome="upstream_failed",
        ).inc()
        FALLBACKS_TOTAL.labels(profile=profile).inc(
            len([item for item in fallbacks if item in result.failures])
        )
        return JSONResponse(
            status_code=503,
            content={
                "error": {
                    "message": "All upstream models failed",
                    "type": "upstream_failed",
                    "code": "upstream_failed",
                    "details": [
                        f"{model_id}:{failure.value}"
                        for model_id, failure in result.failures.items()
                    ],
                }
            },
            headers={
                "x-governor-route-id": route_id,
                "x-governor-fallbacks": str(
                    len([item for item in fallbacks if item in result.failures])
                ),
                "x-governor-reason": route.reason,
            },
        )

    chosen = result.model_id
    fallback_count = len([model_id for model_id in fallbacks if model_id in result.failures])
    if not x_governor_model:
        await state.pin_store.set(features.session_key, chosen)

    if upstream_body.get("stream") is True:
        chunks = result.chunks
        for attempt, failed_model in enumerate(
            [model_id for model_id in [primary, *fallbacks] if model_id in result.failures],
            start=1,
        ):
            failure = result.failures.get(failed_model)
            state.route_legs[route_id].append(
                {
                    "leg_role": "fallback" if failed_model != primary else "primary",
                    "profile": profile,
                    "model_id": failed_model,
                    "status": "upstream_failed",
                    "ok": False,
                    "attempt": attempt,
                    "failure": failure.value if failure is not None else None,
                }
            )
        state.route_legs[route_id].append(
            {
                "leg_role": "fallback" if chosen != primary else "primary",
                "profile": profile,
                "model_id": chosen,
                "status": "ok",
                "ok": True,
                "attempt": len(result.failures) + 1,
                "failure": None,
            }
        )
        await _persist_route_trace(
            state,
            route_id=route_id,
            profile=profile,
            status="ok",
            primary_model=chosen,
        )

        async def stream() -> Any:
            for chunk in chunks:
                yield chunk
            if result.failures.get(chosen) is not None:
                yield (
                    b'data: {"error":{"message":"Upstream stream ended before [DONE]",'
                    b'"type":"protocol_error"}}\n\ndata: [DONE]\n\n'
                )

        await state.telemetry.enqueue(
            RequestLeg(
                route_id=route_id,
                profile=profile,
                model_id=chosen,
                leg_role="primary",
                pattern=route.pattern,
                stream=True,
                ok=True,
                client_retry=client_retry,
                task_type=decision.task_type,
                complexity=decision.complexity,
                decision_source=decision.source,
                session_key=features.session_key,
            )
        )
        REQUESTS_TOTAL.labels(profile=profile, model=chosen, outcome="ok").inc()
        if fallback_count:
            FALLBACKS_TOTAL.labels(profile=profile).inc(fallback_count)
        return StreamingResponse(
            stream(),
            status_code=200,
            media_type="text/event-stream",
            headers={
                "x-governor-model": chosen,
                "x-governor-route-id": route_id,
                "x-governor-fallbacks": str(fallback_count),
                "x-governor-reason": route.reason,
            },
        )

    if result.response is None:
        await _persist_route_trace(
            state,
            route_id=route_id,
            profile=profile,
            status="upstream_failed",
            primary_model=chosen,
        )
        return JSONResponse(
            status_code=502,
            content={
                "error": {
                    "message": "Upstream returned no completion",
                    "type": "upstream_failed",
                    "code": "upstream_failed",
                }
            },
        )
    payload = result.response.json()
    if cfg.server.rewrite_model_field and isinstance(payload, dict):
        payload["model"] = profile
    finish_reason: str | None = None
    completion_tokens: int | None = None
    prompt_tokens: int | None = None
    if isinstance(payload, dict):
        choices = payload.get("choices")
        if isinstance(choices, list) and choices:
            first_choice = choices[0]
            if isinstance(first_choice, dict):
                candidate = first_choice.get("finish_reason")
                if isinstance(candidate, str):
                    finish_reason = candidate
        usage = payload.get("usage")
        if isinstance(usage, dict):
            completion = usage.get("completion_tokens")
            if isinstance(completion, int) and not isinstance(completion, bool):
                completion_tokens = completion
            prompt = usage.get("prompt_tokens")
            if isinstance(prompt, int) and not isinstance(prompt, bool):
                prompt_tokens = prompt
    await state.telemetry.enqueue(
        RequestLeg(
            route_id=route_id,
            profile=profile,
            model_id=chosen,
            leg_role="primary",
            pattern=route.pattern,
            stream=False,
            ok=True,
            client_retry=client_retry,
            task_type=decision.task_type,
            complexity=decision.complexity,
            decision_source=decision.source,
            session_key=features.session_key,
            finish_reason=finish_reason,
            completion_tokens=completion_tokens,
            prompt_tokens=prompt_tokens,
            http_status=result.response.status_code,
        )
    )
    for attempt, failed_model in enumerate(
        [model_id for model_id in [primary, *fallbacks] if model_id in result.failures],
        start=1,
    ):
        failure = result.failures.get(failed_model)
        state.route_legs[route_id].append(
            {
                "leg_role": "fallback" if failed_model != primary else "primary",
                "profile": profile,
                "model_id": failed_model,
                "status": "upstream_failed",
                "ok": False,
                "attempt": attempt,
                "failure": failure.value if failure is not None else None,
            }
        )
    state.route_legs[route_id].append(
        {
            "leg_role": "fallback" if chosen != primary else "primary",
            "profile": profile,
            "model_id": chosen,
            "status": "ok",
            "ok": True,
            "attempt": len(result.failures) + 1,
            "failure": None,
        }
    )
    REQUESTS_TOTAL.labels(profile=profile, model=chosen, outcome="ok").inc()
    if fallback_count:
        FALLBACKS_TOTAL.labels(profile=profile).inc(fallback_count)
    return JSONResponse(
        status_code=result.response.status_code,
        content=payload,
        headers={
            "x-governor-model": chosen,
            "x-governor-route-id": route_id,
            "x-governor-fallbacks": str(fallback_count),
            "x-governor-reason": route.reason,
        },
    )
