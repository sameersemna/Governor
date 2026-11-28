"""OpenAI-compatible chat-completions API."""

from __future__ import annotations

import asyncio
import hashlib
import json
import random
import time
import uuid
from contextlib import suppress
from typing import Any

import httpx
from fastapi import APIRouter, Header, Request
from fastapi.responses import JSONResponse, StreamingResponse

from governor.catalog import UpstreamModel
from governor.errors import FailureClass
from governor.health import apply_time_transition, is_routable, on_failure, on_success
from governor.pricing import (
    ModelPrice,
    SpendCap,
    SpendUsage,
    estimate_paid_request_usd,
    price_is_fresh,
    spend_cap_allows,
)
from governor.profile_controls import profile_control_block_reason
from governor.router.decision import heuristic_decide
from governor.router.experiments import canary_is_enabled, shadow_should_sample
from governor.router.features import extract
from governor.router.patterns import cascade, critique, single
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


def _paid_spend_gate(
    state: Any,
    *,
    model_id: str,
    body: dict[str, Any],
) -> bool:
    record = state.model_prices.get(model_id)
    if not isinstance(record, dict):
        return False
    try:
        price = ModelPrice(
            model_id=model_id,
            input_usd_per_million=float(record["input_usd_per_million"]),
            output_usd_per_million=float(record["output_usd_per_million"]),
            source=str(record["source"]),
            verified_at=float(record["verified_at"]),
        )
    except (KeyError, TypeError, ValueError):
        return False
    now = time.time()
    if not price_is_fresh(
        price,
        now=now,
        max_age_s=state.cfg.cost.price_metadata_max_age_s,
    ):
        return False
    cap_record = state.paid_spend_cap
    cap = SpendCap(
        daily_usd=float(cap_record["daily_usd"]),
        approved=bool(cap_record["approved"]),
        approved_by=str(cap_record["approved_by"]),
    )
    today = time.strftime("%Y-%m-%d", time.gmtime())
    usage_record = state.paid_spend_usage
    if usage_record["day"] != today:
        usage_record = {"day": today, "usd": 0.0}
        state.paid_spend_usage = usage_record
    usage = SpendUsage(day=today, usd=float(usage_record["usd"]))

    messages = body.get("messages")
    prompt_chars = 0
    if isinstance(messages, list):
        for message in messages:
            if not isinstance(message, dict):
                continue
            content = message.get("content")
            if isinstance(content, str):
                prompt_chars += len(content)
            elif isinstance(content, list):
                prompt_chars += sum(
                    len(str(item.get("text", ""))) for item in content if isinstance(item, dict)
                )
    input_tokens = int(prompt_chars / max(0.1, state.cfg.routing.prompt_chars_per_token))
    max_tokens_value = body.get("max_tokens")
    output_tokens = (
        max_tokens_value
        if isinstance(max_tokens_value, int)
        else state.cfg.cost.estimated_output_tokens
    )
    increment = estimate_paid_request_usd(
        price,
        input_tokens=input_tokens,
        output_tokens=max(1, output_tokens),
    )
    if not spend_cap_allows(cap, usage, increment_usd=increment):
        return False
    state.paid_spend_usage = {
        "day": today,
        "usd": usage.usd + increment,
    }
    repository = getattr(state, "cost_metadata_repository", None)
    if repository is not None:
        usage_task = asyncio.create_task(
            repository.write_usage(
                day=today,
                usd=usage.usd + increment,
            )
        )
        state.paid_spend_usage_tasks[today] = usage_task

        def usage_done(completed: asyncio.Task[None]) -> None:
            state.paid_spend_usage_tasks.pop(today, None)
            with suppress(Exception):
                completed.result()

        usage_task.add_done_callback(usage_done)
    return True


def _shadow_text_body(
    body: dict[str, Any], model_id: str, max_tokens: int
) -> dict[str, Any] | None:
    messages = body.get("messages")
    if not isinstance(messages, list):
        return None
    for message in reversed(messages):
        if not isinstance(message, dict) or message.get("role") != "user":
            continue
        content = message.get("content")
        if isinstance(content, str):
            text = content.strip()
        elif isinstance(content, list):
            text = "\n".join(
                str(item.get("text", ""))
                for item in content
                if isinstance(item, dict) and isinstance(item.get("text"), str)
            ).strip()
        else:
            text = ""
        if text:
            return {
                "model": model_id,
                "messages": [{"role": "user", "content": text}],
                "stream": False,
                "max_tokens": max_tokens,
            }
    return None


async def _run_shadow_candidate(
    state: Any,
    *,
    route_id: str,
    live_model_id: str,
    candidate_model_id: str,
    profile: str,
    task_type: str,
    body: dict[str, Any],
) -> None:
    shadow_body = _shadow_text_body(
        body,
        candidate_model_id,
        int(state.cfg.decision.shadow_max_tokens),
    )
    started = time.time()
    status = "skipped"
    result_sha256 = hashlib.sha256(b"no-result").hexdigest()
    if shadow_body is None:
        latency_ms = int((time.time() - started) * 1000)
    else:
        try:
            response = await state.upstream.chat_completion(
                shadow_body,
                request_timeout=float(state.cfg.decision.shadow_timeout_s),
            )
            payload = response.json()
            choices = payload.get("choices") if isinstance(payload, dict) else None
            content = ""
            if isinstance(choices, list) and choices:
                message = choices[0].get("message") if isinstance(choices[0], dict) else None
                if isinstance(message, dict) and isinstance(message.get("content"), str):
                    content = str(message["content"])
            status = "ok" if response.status_code == 200 and content else "empty"
            result_sha256 = hashlib.sha256(content.encode("utf-8")).hexdigest()
        except (httpx.HTTPError, TimeoutError, ValueError):
            status = "failed"
        latency_ms = int((time.time() - started) * 1000)

    recorded_at = time.time()
    evidence = {
        "route_id": route_id,
        "live_model_id": live_model_id,
        "candidate_model_id": candidate_model_id,
        "profile": profile,
        "task_type": task_type,
        "status": status,
        "latency_ms": max(0, latency_ms),
        "result_sha256": result_sha256,
        "at": recorded_at,
    }
    state.shadow_evidence[route_id] = evidence
    repository = getattr(state, "shadow_evidence_repository", None)
    if repository is not None:
        await repository.insert(
            route_id=route_id,
            live_model_id=live_model_id,
            candidate_model_id=candidate_model_id,
            profile=profile,
            task_type=task_type,
            status=status,
            latency_ms=max(0, latency_ms),
            result_sha256=result_sha256,
            at=recorded_at,
        )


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
    state = request.app.state.gov
    cfg = state.cfg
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
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > cfg.server.max_request_body_bytes:
                return JSONResponse(
                    status_code=413,
                    content={
                        "error": {
                            "message": "Request body too large",
                            "type": "invalid_request_error",
                            "code": "request_too_large",
                        }
                    },
                )
        except ValueError:
            pass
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

    control = getattr(state, "profile_control", {})
    block_reason = profile_control_block_reason(
        profile,
        maintenance=bool(control.get("maintenance", False)),
        kill_switch=bool(control.get("kill_switch", False)),
        disabled_profiles=tuple(control.get("disabled_profiles", [])),
    )
    if block_reason is not None:
        return JSONResponse(
            status_code=503,
            content={
                "error": {
                    "message": f"Profile unavailable: {block_reason}",
                    "type": "policy_block",
                    "code": block_reason,
                }
            },
            headers={
                "x-governor-route-id": str(uuid.uuid4()),
                "x-governor-reason": block_reason,
            },
        )

    catalog: list[UpstreamModel] = [
        model for model in state.catalog if model.id not in state.excluded_models
    ]

    headers = {
        "x-governor-session": x_governor_session or "",
        "x-governor-effort": x_governor_effort or "",
    }
    features = extract(profile, body, headers)
    if profile == "systemone":
        custom_questions = body.get("questions")
        if isinstance(custom_questions, dict):
            questions = custom_questions
        else:
            questions = {
                "task_type": {
                    "type": "choice",
                    "instructions": "Which task type best describes the request?",
                    "criteria": {
                        "chat": "explanation or general question",
                        "code_gen": "write new code",
                        "code_edit": "modify or refactor existing code",
                        "debug": "diagnose an error or failing test",
                        "review": "critique a diff or code",
                        "agentic": "use tools or perform a workflow",
                        "vision_ui": "understand UI screenshot",
                        "vision_diagram": "understand architecture or chart",
                        "vision_ocr": "read text in an image",
                    },
                },
                "complexity": {
                    "type": "choice",
                    "instructions": "How complex is the request?",
                    "criteria": {
                        "trivial": "simple or direct",
                        "normal": "moderate implementation",
                        "hard": "hard debugging or deep reasoning",
                    },
                },
            }
        now = time.time()
        decision_models = [
            model_id
            for model_id in cfg.decision.chain
            if any(model.id == model_id and model.cls == "decision" for model in catalog)
        ]
        for model in catalog:
            if model.cls == "decision" and model.id not in decision_models:
                decision_models.append(model.id)
        routable_models: list[str] = []
        for model_id in decision_models:
            health = await state.health_store.get(model_id)
            effective = apply_time_transition(health, now)
            if is_routable(effective, now):
                routable_models.append(model_id)
        if not routable_models:
            route_id = str(uuid.uuid4())
            state.route_legs[route_id] = [
                {
                    "leg_role": "primary",
                    "profile": profile,
                    "model_id": "",
                    "status": "no_candidates",
                    "ok": False,
                    "attempt": 0,
                    "failure": "no_candidates",
                }
            ]
            state.route_decisions[route_id] = {
                "created_at": time.time(),
                "mode": "systemone",
                "task_type": "chat",
                "complexity": "normal",
                "confidence": 1.0,
                "source": "native-systemone",
                "attempted_models": [],
                "attempt_outcomes": [],
                "timeout": False,
                "score_source": "native",
                "reason": "no routable System One decision models",
            }
            await _persist_route_trace(
                state,
                route_id=route_id,
                profile=profile,
                status="no_candidates",
                primary_model="",
            )
            return JSONResponse(
                status_code=503,
                content={
                    "error": {
                        "message": "No healthy System One decision model satisfies the request",
                        "type": "no_candidates",
                        "code": "no_candidates",
                    }
                },
                headers={
                    "x-governor-route-id": route_id,
                    "x-governor-fallbacks": "0",
                    "x-governor-reason": "no routable System One decision models",
                },
            )
        native_result = await state.decision_client.run_native(
            state=features.last_user_text,
            questions=questions,
            models=routable_models,
        )
        route_id = str(uuid.uuid4())
        state.route_legs[route_id] = []
        state.route_decisions[route_id] = {
            "created_at": time.time(),
            "mode": "systemone",
            "task_type": "native_systemone",
            "complexity": "normal",
            "confidence": 1.0,
            "source": native_result.model_id or "native-systemone",
            "cache_hit": False,
            "duration_ms": native_result.duration_ms,
            "attempted_models": list(native_result.attempted_models),
            "attempt_outcomes": [
                {"model": model, "outcome": outcome}
                for model, outcome in native_result.attempt_outcomes
            ],
            "timeout": native_result.timeout,
            "score_source": "native",
            "reason": "native System One model",
        }
        for model_id, outcome in native_result.attempt_outcomes:
            health = await state.health_store.get(model_id)
            if outcome == "success":
                await state.health_store.set(on_success(health, now))
            elif outcome == "timeout":
                await state.health_store.set(
                    on_failure(
                        health,
                        FailureClass.TIMEOUT,
                        now,
                        threshold=cfg.health.circuit.failure_threshold,
                        open_for_s=cfg.health.circuit.open_for_s,
                        cooldown_s=cfg.health.quota_cooldown_default_s,
                        dead_recheck_s=cfg.health.dead_recheck_s,
                    )
                )
            elif outcome.startswith("http_429"):
                await state.health_store.set(
                    on_failure(
                        health,
                        FailureClass.QUOTA,
                        now,
                        threshold=cfg.health.circuit.failure_threshold,
                        open_for_s=cfg.health.circuit.open_for_s,
                        cooldown_s=cfg.health.quota_cooldown_default_s,
                        dead_recheck_s=cfg.health.dead_recheck_s,
                    )
                )
        if native_result.payload is None:
            state.route_legs[route_id].append(
                {
                    "leg_role": "primary",
                    "profile": profile,
                    "model_id": "",
                    "status": "upstream_failed",
                    "ok": False,
                    "attempt": 1,
                    "failure": "systemone_failed",
                }
            )
            await _persist_route_trace(
                state,
                route_id=route_id,
                profile=profile,
                status="upstream_failed",
                primary_model="",
            )
            return JSONResponse(
                status_code=503,
                content={
                    "error": {
                        "message": "All System One decision models failed",
                        "type": "upstream_failed",
                        "code": "upstream_failed",
                    }
                },
                headers={
                    "x-governor-route-id": route_id,
                    "x-governor-fallbacks": "0",
                    "x-governor-reason": "System One chain failed",
                },
            )
        answers = native_result.payload.get("answers")
        answer_text = json.dumps(
            answers if isinstance(answers, dict) else native_result.payload,
            sort_keys=True,
        )
        state.route_legs[route_id].append(
            {
                "leg_role": "primary",
                "profile": profile,
                "model_id": native_result.model_id,
                "status": "ok",
                "ok": True,
                "attempt": len(native_result.attempted_models),
                "failure": None,
            }
        )
        await state.telemetry.enqueue(
            RequestLeg(
                route_id=route_id,
                profile=profile,
                model_id=native_result.model_id,
                leg_role="primary",
                pattern="single",
                stream=bool(body.get("stream")),
                ok=True,
                task_type="native_systemone",
                complexity="normal",
                decision_source=native_result.model_id,
                session_key=features.session_key,
            )
        )
        await _persist_route_trace(
            state,
            route_id=route_id,
            profile=profile,
            status="ok",
            primary_model=native_result.model_id,
        )
        headers = {
            "x-governor-model": native_result.model_id,
            "x-governor-route-id": route_id,
            "x-governor-fallbacks": str(max(0, len(native_result.attempted_models) - 1)),
            "x-governor-reason": "native System One model",
        }
        if body.get("stream") is True:
            chunk = json.dumps(
                {
                    "id": "chatcmpl-governor",
                    "object": "chat.completion.chunk",
                    "choices": [
                        {
                            "index": 0,
                            "delta": {"content": answer_text},
                            "finish_reason": None,
                        }
                    ],
                }
            )
            final = json.dumps(
                {
                    "id": "chatcmpl-governor",
                    "object": "chat.completion.chunk",
                    "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                }
            )
            return StreamingResponse(
                iter(
                    [
                        f"data: {chunk}\n\n".encode(),
                        f"data: {final}\n\n".encode(),
                        b"data: [DONE]\n\n",
                    ]
                ),
                status_code=200,
                media_type="text/event-stream",
                headers=headers,
            )
        return JSONResponse(
            status_code=200,
            content={
                "id": "chatcmpl-governor",
                "object": "chat.completion",
                "model": "systemone",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": answer_text},
                        "finish_reason": "stop",
                    }
                ],
                "systemone": native_result.payload,
            },
            headers=headers,
        )
    previous_route = await state.retry_tracker.check(
        features.session_key,
        features.last_user_text,
    )
    client_retry = previous_route is not None
    if profile == "text2image":
        decision = heuristic_decide(features, cfg.decision)
    elif cfg.decision.enabled:
        decision = await state.decision_client.decide(features)
    else:
        decision = heuristic_decide(features, cfg.decision)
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
        human_required = bool(
            runtime_experiment.get(
                "canary_require_human_approval",
                cfg.decision.canary_require_human_approval,
            )
        )
        human_approved = bool(runtime_experiment.get("canary_human_approved", True))
        if human_required and not human_approved:
            canary_enabled = False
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
    if experiment_mode == "canary" and canary_enabled:
        canary_model_id = str(
            runtime_experiment.get("canary_model_id") or cfg.decision.canary_model_id
        )
        if canary_model_id:
            canary_model = next(
                (model for model in catalog if model.id == canary_model_id),
                None,
            )
            canary_health = health_states.get(canary_model_id) if canary_model is not None else None
            effective_canary_health = (
                apply_time_transition(canary_health, now) if canary_health is not None else None
            )
            canary_tools = (
                canary_model.verified_tools
                if canary_model is not None and canary_model.verified_tools is not None
                else canary_model.capabilities.tools
                if canary_model is not None
                else False
            )
            canary_vision = (
                canary_model.verified_vision
                if canary_model is not None and canary_model.verified_vision is not None
                else canary_model.capabilities.vision
                if canary_model is not None
                else False
            )
            canary_search = canary_model.capabilities.search if canary_model is not None else False
            canary_reasoning = (
                canary_model.capabilities.reasoning if canary_model is not None else False
            )
            canary_pdf = canary_model.capabilities.pdf if canary_model is not None else False
            canary_valid = (
                canary_model is not None
                and canary_model.cls == "chat"
                and (canary_model.tier == "free" or cfg.profiles[profile].allow_paid)
                and (not cfg.profiles[profile].requires.tools or canary_tools)
                and (not cfg.profiles[profile].requires.vision or canary_vision)
                and (not cfg.profiles[profile].requires.search or canary_search)
                and (not cfg.profiles[profile].requires.reasoning or canary_reasoning)
                and (not cfg.profiles[profile].requires.pdf or canary_pdf)
                and (not features.has_images or canary_vision)
                and (not features.has_tools or canary_tools)
                and (effective_canary_health is None or is_routable(effective_canary_health, now))
                and (
                    not cfg.profiles[profile].requires.min_context
                    or canary_model.context >= cfg.profiles[profile].requires.min_context
                )
                and (
                    not canary_model.context
                    or canary_model.context
                    >= int(
                        features.est_prompt_tokens * cfg.routing.context_safety_margin
                        + (features.max_tokens or 0)
                    )
                )
            )
            if canary_valid:
                original_fallbacks = list(route.fallbacks)
                route.primary = canary_model_id
                route.fallbacks = [
                    model_id for model_id in original_fallbacks if model_id != canary_model_id
                ]
                route.reason = "canary"
                route.score_source = "canary"
    if x_governor_model:
        forced = next(
            (model for model in catalog if model.id == x_governor_model),
            None,
        )
        forced_healthy = (
            await state.health_store.get(x_governor_model) if forced is not None else None
        )
        effective_forced_health = (
            apply_time_transition(forced_healthy, now) if forced_healthy is not None else None
        )
        forced_tools = (
            forced.verified_tools
            if forced is not None and forced.verified_tools is not None
            else forced.capabilities.tools
            if forced is not None
            else False
        )
        forced_vision = (
            forced.verified_vision
            if forced is not None and forced.verified_vision is not None
            else forced.capabilities.vision
            if forced is not None
            else False
        )
        forced_image_output = forced.capabilities.image_output if forced is not None else False
        forced_search = forced.capabilities.search if forced is not None else False
        forced_reasoning = forced.capabilities.reasoning if forced is not None else False
        forced_pdf = forced.capabilities.pdf if forced is not None else False
        required_tokens = int(
            features.est_prompt_tokens * cfg.routing.context_safety_margin
            + (features.max_tokens or 0)
        )
        forced_invalid = (
            forced is None
            or x_governor_model in state.excluded_models
            or (
                forced.cls != "chat"
                and not (cfg.profiles[profile].requires.systemone and forced.cls == "decision")
            )
            or (forced.tier == "paid" and not cfg.profiles[profile].allow_paid)
            or (cfg.profiles[profile].requires.tools and not forced_tools)
            or (cfg.profiles[profile].requires.vision and not forced_vision)
            or (cfg.profiles[profile].requires.text2image and not forced_image_output)
            or (cfg.profiles[profile].requires.systemone and forced.cls != "decision")
            or (cfg.profiles[profile].requires.search and not forced_search)
            or (cfg.profiles[profile].requires.reasoning and not forced_reasoning)
            or (cfg.profiles[profile].requires.pdf and not forced_pdf)
            or (
                cfg.profiles[profile].requires.min_context
                and (
                    not forced.context
                    or forced.context < cfg.profiles[profile].requires.min_context
                )
            )
            or (features.has_images and not forced_vision)
            or (features.has_tools and not forced_tools)
            or (forced.context and forced.context < required_tokens)
            or (effective_forced_health is None or not is_routable(effective_forced_health, now))
        )
        if forced_invalid:
            return JSONResponse(
                status_code=400,
                content={
                    "error": {
                        "message": "Forced model is unavailable or does not satisfy the profile",
                        "type": "invalid_forced_model",
                        "code": "invalid_forced_model",
                    }
                },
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
    primary_catalog_model = next(
        (model for model in catalog if model.id == primary),
        None,
    )
    if (
        primary_catalog_model is not None
        and primary_catalog_model.tier == "paid"
        and not _paid_spend_gate(state, model_id=primary, body=upstream_body)
    ):
        free_fallback = next(
            (
                model_id
                for model_id in fallbacks
                if (
                    (
                        fallback_model := next(
                            (item for item in catalog if item.id == model_id),
                            None,
                        )
                    )
                    is not None
                    and fallback_model.cls == "chat"
                    and fallback_model.tier == "free"
                )
            ),
            "",
        )
        if free_fallback:
            primary = free_fallback
            fallbacks = [model_id for model_id in fallbacks if model_id != free_fallback]
            upstream_body["model"] = primary
        else:
            state.route_legs[route_id].append(
                {
                    "leg_role": "primary",
                    "profile": profile,
                    "model_id": primary,
                    "status": "paid_spend_cap",
                    "ok": False,
                    "attempt": 0,
                    "failure": "paid_spend_cap",
                }
            )
            await _persist_route_trace(
                state,
                route_id=route_id,
                profile=profile,
                status="paid_spend_cap",
                primary_model=primary,
            )
            REQUESTS_TOTAL.labels(
                profile=profile,
                model=primary,
                outcome="paid_spend_cap",
            ).inc()
            return JSONResponse(
                status_code=402,
                content={
                    "error": {
                        "message": "Paid model blocked by spend policy",
                        "type": "paid_spend_cap",
                        "code": "paid_spend_cap",
                    }
                },
                headers={
                    "x-governor-route-id": route_id,
                    "x-governor-fallbacks": "0",
                    "x-governor-reason": "paid spend not approved or budget unavailable",
                },
            )
    if experiment_mode == "canary" and canary_enabled:
        runtime_experiment["canary_exposure_count"] = (
            int(runtime_experiment.get("canary_exposure_count") or 0) + 1
        )
    if (
        experiment_mode == "shadow"
        and primary
        and not bool(upstream_body.get("tools"))
        and not bool(upstream_body.get("tool_choice"))
    ):
        allowed_profiles = runtime_experiment.get(
            "shadow_allowed_profiles",
            cfg.decision.shadow_allowed_profiles,
        )
        allowed_profile_names = list(allowed_profiles) if isinstance(allowed_profiles, list) else []
        expires_at = float(
            runtime_experiment.get(
                "shadow_expires_at",
                now + cfg.decision.shadow_ttl_s,
            )
        )
        sample_times_raw = runtime_experiment.get("shadow_sample_times", [])
        budget_window_s = int(
            runtime_experiment.get(
                "shadow_budget_window_s",
                cfg.decision.shadow_budget_window_s,
            )
        )
        sample_times = [
            float(sample_at)
            for sample_at in sample_times_raw
            if isinstance(sample_at, (int, float)) and float(sample_at) >= now - budget_window_s
        ]
        runtime_experiment["shadow_sample_times"] = sample_times
        budget_per_hour = int(
            runtime_experiment.get(
                "shadow_budget_per_hour",
                cfg.decision.shadow_budget_per_hour,
            )
        )
        candidate_model_id = ""
        for fallback_model_id in fallbacks:
            candidate = next(
                (model for model in catalog if model.id == fallback_model_id),
                None,
            )
            if (
                candidate is not None
                and candidate.id != primary
                and candidate.cls == "chat"
                and candidate.tier == "free"
            ):
                candidate_model_id = candidate.id
                break
        if candidate_model_id and shadow_should_sample(
            profile=profile,
            allowed_profiles=allowed_profile_names,
            has_tools=bool(upstream_body.get("tools") or upstream_body.get("tool_choice")),
            sample_rate=float(
                runtime_experiment.get(
                    "shadow_sample_rate",
                    cfg.decision.shadow_sample_rate,
                )
            ),
            budget_used=len(sample_times),
            budget_per_hour=budget_per_hour,
            session_key=features.session_key,
            now=now,
            expires_at=expires_at,
        ):
            sample_times.append(now)
            runtime_experiment["shadow_sample_times"] = sample_times
            runtime_experiment["shadow_budget_used"] = len(sample_times)
            shadow_task = asyncio.create_task(
                _run_shadow_candidate(
                    state,
                    route_id=route_id,
                    live_model_id=primary,
                    candidate_model_id=candidate_model_id,
                    profile=profile,
                    task_type=decision.task_type,
                    body=upstream_body,
                )
            )
            state.shadow_tasks[route_id] = shadow_task

            def shadow_done(completed: asyncio.Task[None]) -> None:
                state.shadow_tasks.pop(route_id, None)
                with suppress(Exception):
                    completed.result()

            shadow_task.add_done_callback(shadow_done)
    if profile == "text2image":
        upstream_body["stream"] = False
        upstream_body["modalities"] = ["image", "text"]
    if not x_governor_model and route.pattern == "cascade":
        drafter = route.primary
        escalator = route.fallbacks[0] if route.fallbacks else drafter
        try:
            cascade_result = await cascade(
                state.upstream,
                drafter=drafter,
                escalator=escalator,
                fallback_escalators=route.fallbacks[1:] if len(route.fallbacks) > 1 else [],
                body=upstream_body,
                draft_gate=lambda answer: bool(answer.strip()),
                now=now,
                ttft_deadline_s=cfg.routing.ttft_deadline_s,
            )
        except (httpx.HTTPError, TimeoutError, ValueError):
            cascade_result = None
        if cascade_result is not None:
            chosen = escalator if cascade_result.escalator else drafter
            state.route_legs[route_id].append(
                {
                    "leg_role": "draft",
                    "profile": profile,
                    "model_id": drafter,
                    "status": "accepted" if cascade_result.accepted else "draft",
                    "ok": cascade_result.accepted,
                    "attempt": 1,
                    "failure": None if cascade_result.accepted else "cascade_not_accepted",
                }
            )
            if cascade_result.escalator:
                state.route_legs[route_id].append(
                    {
                        "leg_role": "escalation",
                        "profile": profile,
                        "model_id": escalator,
                        "status": "ok",
                        "ok": True,
                        "attempt": 2,
                        "failure": None,
                    }
                )
            await state.telemetry.enqueue(
                RequestLeg(
                    route_id=route_id,
                    profile=profile,
                    model_id=chosen,
                    leg_role="escalation" if cascade_result.escalator else "draft",
                    pattern="cascade",
                    stream=bool(upstream_body.get("stream")),
                    ok=cascade_result.accepted,
                    failure=None if cascade_result.accepted else "cascade_not_accepted",
                    client_retry=client_retry,
                    task_type=decision.task_type,
                    complexity=decision.complexity,
                    decision_source=decision.source,
                    session_key=features.session_key,
                )
            )
            await _persist_route_trace(
                state,
                route_id=route_id,
                profile=profile,
                status="ok" if cascade_result.accepted else "upstream_failed",
                primary_model=chosen,
            )
            if not cascade_result.accepted:
                return JSONResponse(
                    status_code=503,
                    content={
                        "error": {
                            "message": "Cascade pattern did not produce an accepted answer",
                            "type": "upstream_failed",
                            "code": "upstream_failed",
                        }
                    },
                    headers={"x-governor-route-id": route_id, "x-governor-reason": route.reason},
                )
            await state.pin_store.set(features.session_key, chosen)
            if upstream_body.get("stream") is True:
                return StreamingResponse(
                    iter([cascade_result.sse_text.encode("utf-8")]),
                    status_code=200,
                    media_type="text/event-stream",
                    headers={
                        "x-governor-model": chosen,
                        "x-governor-route-id": route_id,
                        "x-governor-fallbacks": "1" if cascade_result.escalator else "0",
                        "x-governor-reason": route.reason,
                    },
                )
            return JSONResponse(
                status_code=200,
                content={
                    "id": "chatcmpl-governor",
                    "object": "chat.completion",
                    "model": profile,
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": cascade_result.answer},
                            "finish_reason": "stop",
                        }
                    ],
                },
                headers={
                    "x-governor-model": chosen,
                    "x-governor-route-id": route_id,
                    "x-governor-fallbacks": "1" if cascade_result.escalator else "0",
                    "x-governor-reason": route.reason,
                },
            )

    if not x_governor_model and profile == "coder-high" and decision.task_type == "review":
        drafter = route.primary
        drafter_model = next(
            (model for model in catalog if model.id == drafter),
            None,
        )
        critic = drafter
        if drafter_model is not None:
            critic = drafter
            for model_id in route.fallbacks:
                fallback_model = next(
                    (model for model in catalog if model.id == model_id),
                    None,
                )
                if fallback_model is not None and fallback_model.family != drafter_model.family:
                    critic = model_id
                    break
        try:
            critique_result = await critique(
                state.upstream,
                drafter=drafter,
                critic=critic,
                fallback_drafters=route.fallbacks,
                fallback_critics=route.fallbacks,
                body=upstream_body,
                now=now,
                ttft_deadline_s=cfg.routing.ttft_deadline_s,
                drafter_family=drafter_model.family if drafter_model is not None else None,
                critic_family=(
                    next(
                        (model.family for model in catalog if model.id == critic),
                        None,
                    )
                ),
            )
        except (httpx.HTTPError, TimeoutError, ValueError):
            critique_result = None
        if critique_result is not None:
            chosen = drafter
            state.route_legs[route_id].append(
                {
                    "leg_role": "drafter",
                    "profile": profile,
                    "model_id": drafter,
                    "status": "ok" if critique_result.accepted else "upstream_failed",
                    "ok": critique_result.accepted,
                    "attempt": 1,
                    "failure": None if critique_result.accepted else critique_result.error,
                }
            )
            await state.telemetry.enqueue(
                RequestLeg(
                    route_id=route_id,
                    profile=profile,
                    model_id=drafter,
                    leg_role="critic" if critic != drafter else "drafter",
                    pattern="critique",
                    stream=bool(upstream_body.get("stream")),
                    ok=critique_result.accepted,
                    failure=critique_result.error if not critique_result.accepted else None,
                    client_retry=client_retry,
                    task_type=decision.task_type,
                    complexity=decision.complexity,
                    decision_source=decision.source,
                    session_key=features.session_key,
                )
            )
            await _persist_route_trace(
                state,
                route_id=route_id,
                profile=profile,
                status="ok" if critique_result.accepted else "upstream_failed",
                primary_model=drafter,
            )
            if not critique_result.accepted:
                return JSONResponse(
                    status_code=503,
                    content={
                        "error": {
                            "message": "Critique pattern did not produce an accepted answer",
                            "type": "upstream_failed",
                            "code": "upstream_failed",
                        }
                    },
                    headers={"x-governor-route-id": route_id, "x-governor-reason": route.reason},
                )
            await state.pin_store.set(features.session_key, chosen)
            if upstream_body.get("stream") is True:
                return StreamingResponse(
                    iter([critique_result.sse_text.encode("utf-8")]),
                    status_code=200,
                    media_type="text/event-stream",
                    headers={
                        "x-governor-model": chosen,
                        "x-governor-route-id": route_id,
                        "x-governor-fallbacks": "0",
                        "x-governor-reason": route.reason,
                    },
                )
            return JSONResponse(
                status_code=200,
                content={
                    "id": "chatcmpl-governor",
                    "object": "chat.completion",
                    "model": profile,
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": critique_result.answer},
                            "finish_reason": "stop",
                        }
                    ],
                },
                headers={
                    "x-governor-model": chosen,
                    "x-governor-route-id": route_id,
                    "x-governor-fallbacks": "0",
                    "x-governor-reason": route.reason,
                },
            )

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
        for model_id in result.failures:
            state.observation_counts[model_id] = state.observation_counts.get(model_id, 0) + 1
        attempted_models = [
            primary,
            *[model_id for model_id in fallbacks if model_id in result.failures],
        ]
        for attempt, model_id in enumerate(attempted_models, start=1):
            failure = result.failures.get(model_id)
            await state.telemetry.enqueue(
                RequestLeg(
                    route_id=route_id,
                    profile=profile,
                    model_id=model_id,
                    leg_role="fallback" if attempt > 1 else "primary",
                    pattern=route.pattern,
                    stream=bool(upstream_body.get("stream")),
                    ok=False,
                    failure=failure.value if failure is not None else result.error_code,
                    client_retry=client_retry,
                    task_type=decision.task_type,
                    complexity=decision.complexity,
                    decision_source=decision.source,
                    session_key=features.session_key,
                )
            )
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
    state.observation_counts[chosen] = state.observation_counts.get(chosen, 0) + 1
    fallback_count = len([model_id for model_id in fallbacks if model_id in result.failures])
    if not x_governor_model:
        await state.pin_store.set(features.session_key, chosen)

    if upstream_body.get("stream") is True:
        chunks = result.chunks
        cut_stream = result.failures.get(chosen) == FailureClass.PROTOCOL
        for attempt, failed_model in enumerate(
            [model_id for model_id in [primary, *fallbacks] if model_id in result.failures],
            start=1,
        ):
            failure = result.failures.get(failed_model)
            await state.telemetry.enqueue(
                RequestLeg(
                    route_id=route_id,
                    profile=profile,
                    model_id=failed_model,
                    leg_role="fallback" if failed_model != primary else "primary",
                    pattern=route.pattern,
                    stream=True,
                    ok=False,
                    failure=failure.value if failure is not None else "upstream_failed",
                    client_retry=client_retry,
                    task_type=decision.task_type,
                    complexity=decision.complexity,
                    decision_source=decision.source,
                    session_key=features.session_key,
                )
            )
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
                "status": "protocol_error" if cut_stream else "ok",
                "ok": not cut_stream,
                "attempt": len(result.failures) + 1,
                "failure": "protocol" if cut_stream else None,
            }
        )
        await _persist_route_trace(
            state,
            route_id=route_id,
            profile=profile,
            status="protocol_error" if cut_stream else "ok",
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
                ok=not cut_stream,
                failure="protocol" if cut_stream else None,
                client_retry=client_retry,
                task_type=decision.task_type,
                complexity=decision.complexity,
                decision_source=decision.source,
                session_key=features.session_key,
            )
        )
        REQUESTS_TOTAL.labels(
            profile=profile,
            model=chosen,
            outcome="protocol_error" if cut_stream else "ok",
        ).inc()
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
        state.route_legs[route_id].append(
            {
                "leg_role": "primary",
                "profile": profile,
                "model_id": chosen,
                "status": "upstream_failed",
                "ok": False,
                "attempt": 1,
                "failure": "no_response",
            }
        )
        await state.telemetry.enqueue(
            RequestLeg(
                route_id=route_id,
                profile=profile,
                model_id=chosen,
                leg_role="primary",
                pattern=route.pattern,
                stream=False,
                ok=False,
                failure="no_response",
                client_retry=client_retry,
                task_type=decision.task_type,
                complexity=decision.complexity,
                decision_source=decision.source,
                session_key=features.session_key,
            )
        )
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
    for attempt, failed_model in enumerate(
        [model_id for model_id in [primary, *fallbacks] if model_id in result.failures],
        start=1,
    ):
        failure = result.failures.get(failed_model)
        await state.telemetry.enqueue(
            RequestLeg(
                route_id=route_id,
                profile=profile,
                model_id=failed_model,
                leg_role="fallback" if failed_model != primary else "primary",
                pattern=route.pattern,
                stream=False,
                ok=False,
                failure=failure.value if failure is not None else "upstream_failed",
                client_retry=client_retry,
                task_type=decision.task_type,
                complexity=decision.complexity,
                decision_source=decision.source,
                session_key=features.session_key,
            )
        )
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
