# ruff: noqa: E501
"""P2-T5 admin API and Prometheus metrics."""

from __future__ import annotations

import asyncio
import json
import os
import time
from collections import Counter
from collections.abc import AsyncIterator
from contextlib import suppress
from datetime import UTC, datetime
from typing import Any

import yaml
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response, StreamingResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel, Field

from governor.alerts import evaluate_governor_alerts, send_alert_webhook
from governor.catalog import candidates_for, capability_conformance, prior_for
from governor.config import GovernorConfig, validate_governor_config
from governor.db.repositories import CatalogRepository
from governor.health import HealthState, ModelHealth
from governor.outcomes import OutcomeEnvelope, validate_outcome_envelope
from governor.pricing import AccountQuota, ModelPrice, price_is_fresh, quota_is_fresh
from governor.probes import run_liveness_probe
from governor.profile_controls import apply_profile_disable
from governor.retention import retention_cutoffs
from governor.router.calibration import calibration_summary
from governor.router.experiments import (
    OutcomeSample,
    advance_canary_stage,
    rollback_recommended,
)
from governor.secret_lifecycle import (
    secret_fingerprint,
    secret_rotation_allowed,
    validate_secret_reference,
)

router = APIRouter()


class BanRequest(BaseModel):
    reason: str = ""


class ConfigPublishRequest(BaseModel):
    content: str


class DownstreamOutcomeRequest(BaseModel):
    outcome: float
    basis: str
    label_source: str = "unknown"
    privacy: str = "unknown"


class GenericOutcomeRequest(BaseModel):
    route_id: str
    outcome: float
    basis: str
    label_source: str = "unknown"
    privacy: str = "unknown"


class ReplayRequest(BaseModel):
    profile: str = "coder"
    models: list[str] = Field(default_factory=list)
    limit_per_task_type: int = Field(default=1, ge=1, le=8)


class CanaryRequest(BaseModel):
    percent: float = Field(ge=0.0, le=1.0)
    minimum_samples: int = Field(default=100, ge=1)
    model_id: str = ""
    stages: list[float] = Field(default_factory=lambda: [0.01, 0.05, 0.10, 0.25, 0.50, 1.0])
    minimum_exposure: int = Field(default=100, ge=1)
    human_approved: bool = False
    approved_by: str = ""


class CanaryApproveRequest(BaseModel):
    approved_by: str = Field(min_length=1)


class PriceImportRequest(BaseModel):
    model_id: str
    input_usd_per_million: float = Field(ge=0.0)
    output_usd_per_million: float = Field(ge=0.0)
    source: str = Field(min_length=1)


class QuotaImportRequest(BaseModel):
    provider: str
    remaining: float = Field(ge=0.0)
    limit: float = Field(ge=0.0)
    reset_at: float = Field(gt=0.0)
    source: str = Field(min_length=1)


class SecretRotateRequest(BaseModel):
    new_reference: str
    approved: bool = False
    approved_by: str = ""


class SecretRevokeRequest(BaseModel):
    approved: bool = False
    approved_by: str = ""


class MaintenanceControlRequest(BaseModel):
    enabled: bool
    reason: str = ""


class KillSwitchRequest(BaseModel):
    enabled: bool
    reason: str = ""


class ProfileDisableRequest(BaseModel):
    reason: str = ""


class SpendCapRequest(BaseModel):
    daily_usd: float = Field(ge=0.0)
    approved: bool = False
    approved_by: str = ""


class ShadowRequest(BaseModel):
    ttl_s: int = Field(default=3600, ge=60)
    budget_per_hour: int = Field(default=100, ge=0)
    sample_rate: float = Field(default=0.01, ge=0.0, le=1.0)
    allowed_profiles: list[str] = Field(
        default_factory=lambda: [
            "coder",
            "coder-high",
            "vision",
            "research",
            "long-context",
            "reasoning",
            "document",
        ]
    )


def _authorized(request: Request) -> bool:
    secrets = getattr(getattr(request.app.state, "gov", None), "secrets", None)
    if secrets is None:
        return True
    keys: set[str] = getattr(secrets, "client_keys", lambda: set())()
    if not keys:
        return True
    authorization = request.headers.get("authorization", "")
    return authorization.lower().startswith("bearer ") and (
        authorization.split(" ", 1)[1].strip() in keys
    )


def _guard(request: Request) -> None:
    if not _authorized(request):
        raise HTTPException(status_code=401, detail="Unauthorized")


async def _persist_secret_lifecycle(
    state: Any,
    *,
    name: str,
    approved_by: str | None = None,
) -> None:
    record = state.secret_lifecycle[name]
    repository = getattr(state, "secret_lifecycle_repository", None)
    if repository is not None:
        await repository.upsert(
            name=name,
            reference=str(record["reference"]),
            previous_reference=str(record["previous_reference"]),
            status=str(record["status"]),
            fingerprint=str(record["fingerprint"]),
            test_status=str(record["test_status"]),
            last_test_at=float(record["last_test_at"]),
            approved_by=approved_by,
            at=time.time(),
        )


async def _record_experiment_transition(
    state: Any,
    *,
    mode: str,
    kind: str,
    from_percent: float,
    to_percent: float,
    reason: str,
    approved_by: str | None = None,
) -> None:
    at = time.time()
    state.experiment_transitions.append(
        {
            "mode": mode,
            "kind": kind,
            "from_percent": max(0.0, min(1.0, from_percent)),
            "to_percent": max(0.0, min(1.0, to_percent)),
            "reason": reason,
            "approved_by": approved_by,
            "at": at,
        }
    )
    repository = getattr(state, "experiment_transition_repository", None)
    if repository is not None:
        await repository.insert(
            mode=mode,
            kind=kind,
            from_percent=from_percent,
            to_percent=to_percent,
            reason=reason,
            approved_by=approved_by,
            at=at,
        )


@router.get("/governor/alerts/status")
async def alert_status(request: Request) -> dict[str, Any]:
    _guard(request)
    state = request.app.state.gov
    alerts = evaluate_governor_alerts(state)
    return {
        "active_count": sum(1 for alert in alerts if alert.active),
        "alerts": [
            {
                "name": alert.name,
                "severity": alert.severity,
                "active": alert.active,
                "detail": alert.detail,
            }
            for alert in alerts
        ],
    }


@router.post("/governor/alerts/test")
async def test_alert_webhook(request: Request) -> dict[str, Any]:
    _guard(request)
    state = request.app.state.gov
    webhook_url = state.secrets.alert_webhook_url
    if not webhook_url:
        return {"sent": False, "reason": "alert_webhook_url_not_configured"}
    alerts = evaluate_governor_alerts(state)
    sent = await send_alert_webhook(
        webhook_url,
        alerts,
        timeout_s=state.cfg.alerts.notification_timeout_s,
    )
    return {"sent": sent}


@router.get("/governor/catalog/reconciliation")
async def catalog_reconciliation(request: Request) -> dict[str, Any]:
    _guard(request)
    state = request.app.state.gov
    return {
        "added": list(state.catalog_reconciliation["added"]),
        "removed": list(state.catalog_reconciliation["removed"]),
        "changed": list(state.catalog_reconciliation["changed"]),
        "quarantined": sorted(state.quarantined_models),
        "approved": sorted(
            model_id
            for model_id in state.catalog_status
            if state.catalog_status[model_id] == "approved"
        ),
        "manual_excluded": sorted(state.manual_excluded_models),
    }


@router.post("/governor/catalog/{model_id:path}/approve")
async def approve_catalog_model(request: Request, model_id: str) -> dict[str, Any]:
    _guard(request)
    state = request.app.state.gov
    if not await state.approve_catalog_model(model_id):
        raise HTTPException(status_code=404, detail="Unknown catalog model")
    return {"id": model_id, "lifecycle": "approved"}


@router.post("/governor/catalog/{model_id:path}/quarantine")
async def quarantine_catalog_model(request: Request, model_id: str) -> dict[str, Any]:
    _guard(request)
    state = request.app.state.gov
    if not await state.quarantine_catalog_model(model_id):
        raise HTTPException(status_code=404, detail="Unknown catalog model")
    return {"id": model_id, "lifecycle": "quarantined"}


@router.get("/governor/models")
async def ranked_models(
    request: Request,
    profile: str = "coder",
    task_type: str = "chat",
) -> list[dict[str, Any]]:
    _guard(request)
    state = request.app.state.gov
    if profile not in state.cfg.profiles:
        raise HTTPException(status_code=404, detail=f"Unknown profile: {profile}")

    candidates = candidates_for(state.catalog, state.cfg.profiles[profile])
    ranked: list[dict[str, Any]] = []
    for model in candidates:
        excluded = model.id in state.excluded_models
        health = await state.health_store.get(model.id)
        ranked.append(
            {
                "id": model.id,
                "provider": model.provider,
                "family": model.family,
                "cls": model.cls,
                "tier": model.tier,
                "prior": prior_for(
                    model.id,
                    dict(state.cfg.priors.get(profile, {"*": 0.5})),
                ),
                "health": health.state.value,
                "excluded": excluded,
                "capabilities": {
                    "tools": model.verified_tools
                    if model.verified_tools is not None
                    else model.capabilities.tools,
                    "vision": model.verified_vision
                    if model.verified_vision is not None
                    else model.capabilities.vision,
                },
                "task_type": task_type,
            }
        )
    ranked.sort(
        key=lambda item: (-bool(item["excluded"]), -float(item["prior"]), str(item["id"])),
    )
    return ranked


@router.get("/governor/capabilities")
async def capability_matrix(request: Request) -> dict[str, dict[str, str]]:
    _guard(request)
    state = request.app.state.gov
    return {
        model.id: capability_conformance(model) for model in state.catalog if model.cls == "chat"
    }


@router.get("/governor/capabilities/{model_id:path}")
async def model_capability(request: Request, model_id: str) -> dict[str, str]:
    _guard(request)
    state = request.app.state.gov
    model = next((item for item in state.catalog if item.id == model_id), None)
    if model is None:
        raise HTTPException(status_code=404, detail=f"Unknown model: {model_id}")
    return capability_conformance(model)


@router.get("/governor/models/{model_id:path}")
async def model_detail(request: Request, model_id: str) -> dict[str, Any]:
    _guard(request)
    state = request.app.state.gov
    model = next((item for item in state.catalog if item.id == model_id), None)
    if model is None:
        raise HTTPException(status_code=404, detail=f"Unknown model: {model_id}")
    health = await state.health_store.get(model_id)
    return {
        "id": model.id,
        "owned_by": model.owned_by,
        "provider": model.provider,
        "family": model.family,
        "cls": model.cls,
        "tier": model.tier,
        "context_window": model.context,
        "max_output": model.max_completion_tokens,
        "declared": {
            "tools": model.capabilities.tools,
            "vision": model.capabilities.vision,
        },
        "verified": {
            "tools": model.verified_tools,
            "vision": model.verified_vision,
            "verified_at": model.verified_at,
        },
        "conformance": capability_conformance(model),
        "health": health.state.value,
        "excluded": model_id in state.excluded_models,
    }


@router.post("/governor/models/{model_id:path}/ban")
async def ban_model(request: Request, model_id: str, body: BanRequest) -> dict[str, Any]:
    _guard(request)
    state = request.app.state.gov
    model = next((item for item in state.catalog if item.id == model_id), None)
    if model is None:
        raise HTTPException(status_code=404, detail=f"Unknown model: {model_id}")
    state.manual_excluded_models.add(model_id)
    state.excluded_models = set(state.manual_excluded_models) | set(state.catalog_excluded_models)
    await state.health_store.set(
        ModelHealth(
            model_id=model_id,
            state=HealthState.EXCLUDED,
            last_failure=None,
        )
    )
    if state.database_engine is not None:
        try:
            repository = CatalogRepository(state.database_engine)
            await repository.set_model_exclusion(
                model_id,
                excluded=True,
                reason=f"admin:{body.reason}",
            )
        except Exception:
            pass
    return {"id": model_id, "excluded": True, "reason": body.reason}


@router.post("/governor/models/{model_id:path}/unban")
async def unban_model(request: Request, model_id: str) -> dict[str, Any]:
    _guard(request)
    state = request.app.state.gov
    model = next((item for item in state.catalog if item.id == model_id), None)
    if model is None:
        raise HTTPException(status_code=404, detail=f"Unknown model: {model_id}")
    state.manual_excluded_models.discard(model_id)
    state.excluded_models = set(state.manual_excluded_models) | set(state.catalog_excluded_models)
    await state.health_store.set(
        ModelHealth(
            model_id=model_id,
            state=HealthState.UNKNOWN,
        )
    )
    if state.database_engine is not None:
        try:
            repository = CatalogRepository(state.database_engine)
            catalog_excluded = model_id in state.catalog_excluded_models
            await repository.set_model_exclusion(
                model_id,
                excluded=catalog_excluded,
                reason=("catalog-quarantine:manual" if catalog_excluded else None),
            )
        except Exception:
            pass
    return {
        "id": model_id,
        "excluded": model_id in state.catalog_excluded_models,
    }


@router.post("/governor/probe/{model_id:path}")
async def probe_model(
    request: Request,
    model_id: str,
    full: bool = False,
) -> dict[str, Any]:
    _guard(request)
    state = request.app.state.gov
    model = next((item for item in state.catalog if item.id == model_id), None)
    if model is None:
        raise HTTPException(status_code=404, detail=f"Unknown model: {model_id}")
    health = await run_liveness_probe(
        state.upstream,
        state.health_store,
        model_id,
        state.cfg.health,
        now=__import__("time").time(),
    )
    return {
        "id": model_id,
        "state": health.state.value,
        "full": full,
    }


@router.get("/governor/routes/{route_id}")
async def route_detail(request: Request, route_id: str) -> dict[str, Any]:
    _guard(request)
    state = request.app.state.gov
    legs = state.route_legs.get(route_id)
    if legs is None:
        repository = getattr(state, "route_trace_repository", None)
        if repository is not None:
            durable = await repository.get(route_id)
            if durable is not None:
                outcome = state.route_outcomes.get(route_id)
                outcome_repository = getattr(state, "route_outcome_repository", None)
                if outcome is None and outcome_repository is not None:
                    outcome = await outcome_repository.get(route_id)
                return {
                    "route_id": str(durable["route_id"]),
                    "decision": (
                        dict(durable["decision"])
                        if isinstance(durable.get("decision"), dict)
                        else {}
                    ),
                    "legs": (
                        list(durable["legs"]) if isinstance(durable.get("legs"), list) else []
                    ),
                    "outcome": outcome,
                }
    if legs is None:
        if route_id not in state.route_decisions:
            raise HTTPException(status_code=404, detail=f"Unknown route: {route_id}")
        legs = []
    outcome = state.route_outcomes.get(route_id)
    if outcome is None:
        outcome_repository = getattr(state, "route_outcome_repository", None)
        if outcome_repository is not None:
            outcome = await outcome_repository.get(route_id)
    return {
        "route_id": route_id,
        "decision": state.route_decisions.get(route_id, {}),
        "legs": legs,
        "outcome": outcome,
    }


@router.post("/governor/outcomes/ingest")
async def ingest_generic_outcome(
    request: Request,
    body: GenericOutcomeRequest,
) -> dict[str, Any]:
    _guard(request)
    envelope = OutcomeEnvelope(
        route_id=body.route_id,
        basis=body.basis,
        outcome=body.outcome,
        label_source=body.label_source,
        privacy=body.privacy,
    )
    issues = validate_outcome_envelope(envelope)
    if issues:
        raise HTTPException(status_code=400, detail="; ".join(issues))
    return await record_downstream_outcome(
        request,
        body.route_id,
        DownstreamOutcomeRequest(
            outcome=body.outcome,
            basis=body.basis,
            label_source=body.label_source,
            privacy=body.privacy,
        ),
    )


@router.get("/governor/outcomes/status")
async def outcome_status(request: Request) -> dict[str, Any]:
    _guard(request)
    state = request.app.state.gov
    records: list[dict[str, Any]] = []
    for route_id, record in state.route_outcomes.items():
        record_copy = dict(record)
        record_copy.setdefault("route_id", route_id)
        records.append(record_copy)
    repository = getattr(state, "route_outcome_repository", None)
    if repository is not None:
        try:
            durable = await repository.list_recent(limit=10000)
            records.extend(durable)
        except Exception:
            pass

    unique: dict[str, dict[str, Any]] = {}
    for record in records:
        route_id = str(record.get("route_id", ""))
        if route_id:
            unique[route_id] = dict(record)
    bases = Counter(str(record.get("basis", "unknown")) for record in unique.values())
    label_sources = Counter(
        str(record.get("label_source", "unknown")) for record in unique.values()
    )
    privacy = Counter(str(record.get("privacy", "unknown")) for record in unique.values())
    return {
        "count": len(unique),
        "bases": dict(sorted(bases.items())),
        "label_sources": dict(sorted(label_sources.items())),
        "privacy": dict(sorted(privacy.items())),
    }


@router.post("/governor/routes/{route_id}/outcome")
async def record_downstream_outcome(
    request: Request,
    route_id: str,
    body: DownstreamOutcomeRequest,
) -> dict[str, Any]:
    _guard(request)
    envelope = OutcomeEnvelope(
        route_id=route_id,
        basis=body.basis,
        outcome=body.outcome,
        label_source=body.label_source,
        privacy=body.privacy,
    )
    issues = validate_outcome_envelope(envelope)
    if issues:
        raise HTTPException(status_code=400, detail="; ".join(issues))

    state = request.app.state.gov
    decision = state.route_decisions.get(route_id)
    if decision is None:
        trace_repository = getattr(state, "route_trace_repository", None)
        if trace_repository is not None:
            durable = await trace_repository.get(route_id)
            if durable is not None and isinstance(durable.get("decision"), dict):
                decision = dict(durable["decision"])
    if decision is None:
        raise HTTPException(status_code=404, detail="Unknown route")

    confidence = decision.get("confidence")
    if not isinstance(confidence, (int, float)):
        confidence = 0.0
    pair = (float(confidence), float(body.outcome))
    state.calibration_pairs.append(pair)
    state.calibration_pairs_by_route[route_id] = pair
    legs = state.route_legs.get(route_id, [])
    final_leg = next(
        (
            leg
            for leg in reversed(legs)
            if isinstance(leg, dict) and leg.get("leg_role") in {"primary", "fallback"}
        ),
        legs[-1] if legs else {},
    )
    final_leg = final_leg if isinstance(final_leg, dict) else {}
    model_id = final_leg.get("model_id")
    profile = final_leg.get("profile") or (
        str(decision.get("profile")) if isinstance(decision.get("profile"), str) else None
    )
    task_type = decision.get("task_type")
    state.route_outcomes[route_id] = {
        "outcome": float(body.outcome),
        "basis": body.basis,
        "label_source": body.label_source,
        "privacy": body.privacy,
        "model_id": model_id,
        "profile": profile,
        "task_type": task_type,
    }
    state.route_outcome_samples.append((float(body.outcome), time.time()))
    if state.experiment_state.get("mode") == "canary":
        minimum_samples = int(state.experiment_state.get("minimum_samples") or 100)
        threshold = float(state.experiment_state.get("rollback_failure_rate") or 0.20)
        samples = [
            OutcomeSample(outcome=outcome, at=at) for outcome, at in state.route_outcome_samples
        ]
        outcome_repository = getattr(state, "route_outcome_repository", None)
        if outcome_repository is not None:
            with suppress(Exception):
                for row in await outcome_repository.list_recent(limit=10000):
                    at = row.get("at")
                    if isinstance(at, (int, float)):
                        samples.append(
                            OutcomeSample(
                                outcome=float(row["outcome"]),
                                at=float(at),
                            )
                        )
        if rollback_recommended(
            samples,
            now=time.time(),
            window_s=int(state.experiment_state.get("rollback_window_s") or 3600),
            minimum_samples=minimum_samples,
            failure_rate_threshold=threshold,
        ):
            old_percent = float(state.experiment_state.get("canary_percent") or 0.0)
            state.experiment_state["rollback_active"] = True
            state.experiment_state["mode"] = "task_scores"
            state.experiment_state["canary_percent"] = 0.0
            await _record_experiment_transition(
                state,
                mode="rollback",
                kind="guardrail",
                from_percent=old_percent,
                to_percent=0.0,
                reason="labeled_failure_rate_guardrail",
            )
    outcome_repository = getattr(state, "route_outcome_repository", None)
    if outcome_repository is not None:
        await outcome_repository.insert(
            route_id=route_id,
            confidence=float(confidence),
            outcome=float(body.outcome),
            basis=body.basis,
            label_source=body.label_source,
            privacy=body.privacy,
            model_id=str(model_id) if isinstance(model_id, str) else None,
            profile=str(profile) if isinstance(profile, str) else None,
            task_type=str(task_type) if isinstance(task_type, str) else None,
        )
    return {
        "route_id": route_id,
        "outcome": float(body.outcome),
        "basis": body.basis,
        "label_source": body.label_source,
        "privacy": body.privacy,
        "confidence": float(confidence),
    }


@router.get("/governor/routes")
async def route_list(request: Request) -> list[dict[str, Any]]:
    _guard(request)
    state = request.app.state.gov
    memory_routes = [
        {
            "route_id": route_id,
            "decision": state.route_decisions.get(route_id, {}),
            "legs": legs,
        }
        for route_id, legs in reversed(list(state.route_legs.items()))
    ]
    durable_routes: list[dict[str, Any]] = []
    repository = getattr(state, "route_trace_repository", None)
    if repository is not None:
        durable_routes = await repository.list_recent(limit=50)
    by_route: dict[str, dict[str, Any]] = {
        str(route["route_id"]): dict(route) for route in durable_routes
    }
    for route in memory_routes:
        by_route[str(route["route_id"])] = route
    return list(by_route.values())


@router.get("/governor/requests")
async def request_list(request: Request) -> dict[str, Any]:
    _guard(request)
    state = request.app.state.gov
    memory_routes = [
        {
            "route_id": route_id,
            "decision": state.route_decisions.get(route_id, {}),
            "legs": legs,
        }
        for route_id, legs in reversed(list(state.route_legs.items()))
    ]
    durable_routes: list[dict[str, Any]] = []
    repository = getattr(state, "route_trace_repository", None)
    if repository is not None:
        durable_routes = await repository.list_recent(limit=50)
    by_route: dict[str, dict[str, Any]] = {
        str(route["route_id"]): dict(route) for route in durable_routes
    }
    for route in memory_routes:
        by_route[str(route["route_id"])] = route

    requests: list[dict[str, Any]] = []
    for route in by_route.values():
        legs = route.get("legs")
        leg_list = legs if isinstance(legs, list) else []
        leg = next(
            (
                item
                for item in reversed(leg_list)
                if isinstance(item, dict) and item.get("leg_role") in {"primary", "fallback"}
            ),
            leg_list[0] if leg_list else {},
        )
        leg_payload = leg if isinstance(leg, dict) else {}
        requests.append(
            {
                "route_id": str(route["route_id"]),
                "profile": (
                    str(leg_payload["profile"])
                    if leg_payload.get("profile") is not None
                    else str(route.get("profile") or "")
                ),
                "model_id": (
                    str(leg_payload["model_id"])
                    if leg_payload.get("model_id") is not None
                    else str(route.get("primary_model") or "")
                ),
                "status": str(leg_payload.get("status") or route.get("status") or "unknown"),
                "ok": bool(leg_payload.get("ok")) if "ok" in leg_payload else False,
                "decision": (
                    dict(route["decision"]) if isinstance(route.get("decision"), dict) else {}
                ),
                "legs": leg_list,
            }
        )
    return {"count": len(requests), "requests": requests}


@router.get("/governor/decisions")
async def decision_summary(request: Request) -> dict[str, Any]:
    _guard(request)
    state = request.app.state.gov
    decisions = [
        {"route_id": route_id, **decision}
        for route_id, decision in reversed(list(state.route_decisions.items()))
        if decision
    ]
    repository = getattr(state, "route_trace_repository", None)
    if repository is not None:
        durable_routes = await repository.list_recent(limit=50)
        durable_decisions = [
            {"route_id": str(route["route_id"]), **dict(route["decision"])}
            for route in durable_routes
            if isinstance(route.get("decision"), dict)
        ]
        by_route = {str(row["route_id"]): row for row in decisions}
        for row in durable_decisions:
            by_route.setdefault(str(row["route_id"]), row)
        decisions = list(by_route.values())
    return {
        "count": len(decisions),
        "sources": dict(Counter(str(d.get("source") or "unknown") for d in decisions)),
        "task_types": dict(Counter(str(d.get("task_type") or "unknown") for d in decisions)),
        "complexities": dict(Counter(str(d.get("complexity") or "unknown") for d in decisions)),
        "cache": dict(Counter("hit" if d.get("cache_hit") else "miss" for d in decisions)),
        "timeouts": dict(
            Counter("timeout" if d.get("timeout") else "completed" for d in decisions)
        ),
        "attempts": sum(len(d.get("attempted_models") or []) for d in decisions),
        "routes": decisions[:50],
    }


@router.get("/governor/decisions/graph")
async def decision_graph(request: Request) -> dict[str, Any]:
    _guard(request)
    state = request.app.state.gov
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    route_count = 0

    repository = getattr(state, "route_trace_repository", None)
    if repository is not None:
        durable_routes = await repository.list_recent(limit=50)
        for route in durable_routes:
            route_id = str(route["route_id"])
            decision = route.get("decision")
            legs = route.get("legs")
            if isinstance(decision, dict):
                state.route_decisions.setdefault(route_id, decision)
            if isinstance(legs, list):
                state.route_legs.setdefault(route_id, legs)
    outcome_repository = getattr(state, "route_outcome_repository", None)
    if outcome_repository is not None:
        for outcome in await outcome_repository.list_recent(limit=10000):
            route_id = str(outcome["route_id"])
            state.route_outcomes.setdefault(
                route_id,
                {
                    "outcome": outcome["outcome"],
                    "basis": outcome["basis"],
                    "model_id": outcome["model_id"],
                    "profile": outcome["profile"],
                    "task_type": outcome["task_type"],
                    "at": outcome["at"],
                },
            )

    for route_id, decision in reversed(list(state.route_decisions.items())):
        if not decision:
            continue
        route_count += 1
        legs = state.route_legs.get(route_id, [])
        request_node = f"request:{route_id}"
        cache_node = f"cache:{route_id}"
        classifier_node = f"classifier:{route_id}"
        route_node = f"route:{route_id}"
        outcome_node = f"outcome:{route_id}"
        nodes.extend(
            [
                {
                    "id": request_node,
                    "kind": "request",
                    "label": f"{decision.get('task_type') or 'unknown'} / {decision.get('complexity') or 'unknown'}",
                    "route_id": route_id,
                },
                {
                    "id": cache_node,
                    "kind": "cache",
                    "label": "cache hit" if decision.get("cache_hit") else "cache miss",
                    "route_id": route_id,
                },
                {
                    "id": classifier_node,
                    "kind": "classifier",
                    "label": str(decision.get("source") or "unknown"),
                    "confidence": decision.get("confidence"),
                    "route_id": route_id,
                },
                {
                    "id": route_node,
                    "kind": "route",
                    "label": str(decision.get("score_source") or "prior"),
                    "reason": decision.get("reason"),
                    "route_id": route_id,
                },
            ]
        )
        edges.extend(
            [
                {"from": request_node, "to": cache_node, "kind": "feature_lookup"},
                {"from": cache_node, "to": classifier_node, "kind": "decision"},
                {"from": classifier_node, "to": route_node, "kind": "rank"},
            ]
        )

        final_leg = next(
            (
                leg
                for leg in reversed(legs)
                if isinstance(leg, dict) and leg.get("leg_role") in {"primary", "fallback"}
            ),
            legs[-1] if legs else {},
        )
        final_leg = final_leg if isinstance(final_leg, dict) else {}
        upstream_node = f"upstream:{route_id}"
        nodes.append(
            {
                "id": upstream_node,
                "kind": "upstream",
                "label": str(final_leg.get("model_id") or "no model"),
                "route_id": route_id,
            }
        )
        edges.append({"from": route_node, "to": upstream_node, "kind": "upstream_attempt"})
        outcome_ok = bool(final_leg.get("ok"))
        nodes.append(
            {
                "id": outcome_node,
                "kind": "outcome",
                "label": (
                    f"{recorded_outcome['basis']} {float(recorded_outcome['outcome']):.2f}"
                    if isinstance(
                        recorded_outcome := state.route_outcomes.get(route_id),
                        dict,
                    )
                    else "success"
                    if outcome_ok
                    else str(final_leg.get("status") or "unknown")
                ),
                "route_id": route_id,
            }
        )
        edges.append({"from": upstream_node, "to": outcome_node, "kind": "result"})

    return {
        "route_count": route_count,
        "nodes": nodes,
        "edges": edges,
    }


@router.get("/governor/experiments")
async def experiment_status(request: Request) -> dict[str, Any]:
    _guard(request)
    state = request.app.state.gov
    transitions = list(state.experiment_transitions)
    repository = getattr(state, "experiment_transition_repository", None)
    if repository is not None:
        try:
            durable = await repository.list_recent(limit=1000)
            transitions.extend(dict(row) for row in durable)
        except Exception:
            pass
    unique: dict[str, dict[str, Any]] = {}
    for transition in reversed(transitions):
        key = (
            f"{transition.get('at')}:{transition.get('kind')}:"
            f"{transition.get('from_percent')}:{transition.get('to_percent')}"
        )
        unique.setdefault(key, dict(transition))
    recent = sorted(
        unique.values(),
        key=lambda row: float(row.get("at", 0.0)),
        reverse=True,
    )[:50]
    return {
        **dict(state.experiment_state),
        "transitions": recent,
    }


@router.post("/governor/experiments/canary")
async def configure_canary(request: Request, body: CanaryRequest) -> dict[str, Any]:
    _guard(request)
    state = request.app.state.gov
    stages = sorted(set(max(0.0, min(1.0, stage)) for stage in body.stages))
    if not stages or stages != sorted(set(stages)):
        raise HTTPException(
            status_code=400,
            detail="Canary stages must be non-empty and ascending",
        )
    if body.percent not in stages:
        stages.append(body.percent)
        stages.sort()
    old_percent = float(state.experiment_state.get("canary_percent") or 0.0)
    state.experiment_state["mode"] = "canary"
    state.experiment_state["canary_percent"] = body.percent
    state.experiment_state["minimum_samples"] = body.minimum_samples
    state.experiment_state["canary_model_id"] = body.model_id
    state.experiment_state["rollback_active"] = False
    state.experiment_state["canary_stages"] = stages
    state.experiment_state["canary_minimum_exposure"] = body.minimum_exposure
    state.experiment_state["canary_human_approved"] = body.human_approved
    state.experiment_state["canary_human_approved_by"] = (
        body.approved_by if body.human_approved and body.approved_by else ""
    )
    state.experiment_state["canary_exposure_count"] = 0
    state.experiment_state["canary_advance_reason"] = "configured"
    await _record_experiment_transition(
        state,
        mode="canary",
        kind="configure",
        from_percent=old_percent,
        to_percent=body.percent,
        reason="canary_configured",
        approved_by=body.approved_by if body.human_approved else None,
    )
    return dict(state.experiment_state)


@router.post("/governor/experiments/canary/approve")
async def approve_canary(
    request: Request,
    body: CanaryApproveRequest,
) -> dict[str, Any]:
    _guard(request)
    state = request.app.state.gov
    state.experiment_state["canary_human_approved"] = True
    state.experiment_state["canary_human_approved_by"] = body.approved_by
    state.experiment_state["canary_advance_reason"] = "human_approved"
    await _record_experiment_transition(
        state,
        mode="canary",
        kind="approve",
        from_percent=float(state.experiment_state.get("canary_percent") or 0.0),
        to_percent=float(state.experiment_state.get("canary_percent") or 0.0),
        reason="human_approval_granted",
        approved_by=body.approved_by,
    )
    return dict(state.experiment_state)


@router.post("/governor/experiments/canary/advance")
async def advance_canary(request: Request) -> dict[str, Any]:
    _guard(request)
    state = request.app.state.gov
    if state.experiment_state.get("mode") != "canary":
        raise HTTPException(status_code=409, detail="Canary mode is not active")
    if bool(state.experiment_state.get("canary_require_human_approval", True)) and not bool(
        state.experiment_state.get("canary_human_approved", False)
    ):
        state.experiment_state["canary_advance_reason"] = "human_approval_required"
        return {
            **dict(state.experiment_state),
            "reason": "human_approval_required",
        }

    labeled_samples = len(state.calibration_pairs)
    outcome_repository = getattr(state, "route_outcome_repository", None)
    if outcome_repository is not None:
        with suppress(Exception):
            labeled_samples = max(
                labeled_samples,
                len(await outcome_repository.list_recent(limit=10000)),
            )
    now = time.time()
    window_s = int(state.experiment_state.get("rollback_window_s") or 3600)
    windowed = [
        outcome for outcome, at in state.route_outcome_samples if now - window_s <= at <= now
    ]
    failure_rate = 1.0 - sum(windowed) / len(windowed) if windowed else 0.0
    current_percent = float(state.experiment_state.get("canary_percent") or 0.0)
    next_percent, reason = advance_canary_stage(
        current_percent=current_percent,
        stages=[
            float(stage) for stage in state.experiment_state.get("canary_stages", [current_percent])
        ],
        labeled_samples=labeled_samples,
        exposure_count=int(state.experiment_state.get("canary_exposure_count") or 0),
        failure_rate=max(0.0, min(1.0, failure_rate)),
        minimum_samples=int(state.experiment_state.get("minimum_samples") or 100),
        minimum_exposure=int(state.experiment_state.get("canary_minimum_exposure") or 100),
        failure_rate_threshold=float(state.experiment_state.get("rollback_failure_rate") or 0.20),
        rollback_active=bool(state.experiment_state.get("rollback_active", False)),
        human_approved=bool(state.experiment_state.get("canary_human_approved", False)),
    )
    state.experiment_state["canary_percent"] = next_percent
    state.experiment_state["canary_advance_reason"] = reason
    if next_percent != current_percent:
        await _record_experiment_transition(
            state,
            mode="canary",
            kind="advance",
            from_percent=current_percent,
            to_percent=next_percent,
            reason=reason,
            approved_by=(
                str(state.experiment_state["canary_human_approved_by"])
                if state.experiment_state["canary_human_approved_by"]
                else None
            ),
        )
    return {
        **dict(state.experiment_state),
        "reason": reason,
    }


@router.post("/governor/experiments/shadow")
async def configure_shadow(
    request: Request,
    body: ShadowRequest | None = None,
) -> dict[str, Any]:
    _guard(request)
    state = request.app.state.gov
    now = time.time()
    if body is None:
        ttl_s = state.cfg.decision.shadow_ttl_s
        budget_per_hour = state.cfg.decision.shadow_budget_per_hour
        sample_rate = state.cfg.decision.shadow_sample_rate
        allowed_profiles = list(state.cfg.decision.shadow_allowed_profiles)
    else:
        unknown = sorted(
            profile for profile in body.allowed_profiles if profile not in state.cfg.profiles
        )
        if unknown:
            raise HTTPException(
                status_code=400,
                detail="Unknown shadow profiles: " + ", ".join(unknown),
            )
        ttl_s = body.ttl_s
        budget_per_hour = body.budget_per_hour
        sample_rate = body.sample_rate
        allowed_profiles = list(body.allowed_profiles)
    state.experiment_state["mode"] = "shadow"
    state.experiment_state["rollback_active"] = False
    state.experiment_state["shadow_sample_rate"] = sample_rate
    state.experiment_state["shadow_budget_per_hour"] = budget_per_hour
    state.experiment_state["shadow_ttl_s"] = ttl_s
    state.experiment_state["shadow_allowed_profiles"] = allowed_profiles
    state.experiment_state["shadow_started_at"] = now
    state.experiment_state["shadow_expires_at"] = now + ttl_s
    state.experiment_state["shadow_budget_used"] = 0
    state.experiment_state["shadow_sample_times"] = []
    return dict(state.experiment_state)


@router.get("/governor/experiments/shadow/evidence")
async def shadow_evidence_status(request: Request) -> dict[str, Any]:
    _guard(request)
    state = request.app.state.gov
    evidence = {route_id: dict(row) for route_id, row in state.shadow_evidence.items()}
    repository = getattr(state, "shadow_evidence_repository", None)
    if repository is not None:
        try:
            for row in await repository.list_recent(limit=10000):
                route_id = str(row["route_id"])
                evidence.setdefault(route_id, dict(row))
        except Exception:
            pass
    recent = sorted(
        evidence.values(),
        key=lambda row: float(row.get("at", 0.0)),
        reverse=True,
    )[:50]
    return {"count": len(evidence), "evidence": recent}


@router.post("/governor/experiments/rollback")
async def rollback_experiment(request: Request) -> dict[str, Any]:
    _guard(request)
    state = request.app.state.gov
    old_percent = float(state.experiment_state.get("canary_percent") or 0.0)
    state.experiment_state["mode"] = "task_scores"
    state.experiment_state["canary_percent"] = 0.0
    state.experiment_state["rollback_active"] = True
    await _record_experiment_transition(
        state,
        mode="rollback",
        kind="rollback",
        from_percent=old_percent,
        to_percent=0.0,
        reason="human_or_guardrail_rollback",
    )
    return dict(state.experiment_state)


@router.post("/governor/pricing/import")
async def import_model_price(
    request: Request,
    body: PriceImportRequest,
) -> dict[str, Any]:
    _guard(request)
    state = request.app.state.gov
    now = time.time()
    state.model_prices[body.model_id] = {
        "model_id": body.model_id,
        "input_usd_per_million": body.input_usd_per_million,
        "output_usd_per_million": body.output_usd_per_million,
        "source": body.source,
        "verified_at": now,
    }
    state.cfg.scoring.verified_model_prices[body.model_id] = {
        "input_usd_per_million": body.input_usd_per_million,
        "output_usd_per_million": body.output_usd_per_million,
    }
    repository = getattr(state, "cost_metadata_repository", None)
    if repository is not None:
        await repository.write_price(
            model_id=body.model_id,
            input_usd_per_million=body.input_usd_per_million,
            output_usd_per_million=body.output_usd_per_million,
            source=body.source,
            verified_at=now,
        )
    return {"model_id": body.model_id, "status": "verified"}


@router.get("/governor/pricing/status")
async def pricing_status(request: Request) -> dict[str, Any]:
    _guard(request)
    state = request.app.state.gov
    now = time.time()
    prices: dict[str, dict[str, Any]] = {}
    for model_id, record in state.model_prices.items():
        price = ModelPrice(
            model_id=model_id,
            input_usd_per_million=float(record["input_usd_per_million"]),
            output_usd_per_million=float(record["output_usd_per_million"]),
            source=str(record["source"]),
            verified_at=float(record["verified_at"]),
        )
        fresh = price_is_fresh(
            price,
            now=now,
            max_age_s=state.cfg.cost.price_metadata_max_age_s,
        )
        prices[model_id] = {
            **record,
            "status": "verified" if fresh else "stale",
            "age_s": max(0.0, now - float(record["verified_at"])),
        }
    return {"count": len(prices), "prices": prices}


@router.post("/governor/quota/import")
async def import_account_quota(
    request: Request,
    body: QuotaImportRequest,
) -> dict[str, Any]:
    _guard(request)
    state = request.app.state.gov
    now = time.time()
    state.account_quotas[body.provider] = {
        "provider": body.provider,
        "remaining": body.remaining,
        "limit": body.limit,
        "reset_at": body.reset_at,
        "source": body.source,
        "verified_at": now,
    }
    repository = getattr(state, "cost_metadata_repository", None)
    if repository is not None:
        await repository.write_quota(
            provider=body.provider,
            remaining=body.remaining,
            limit=body.limit,
            reset_at=body.reset_at,
            source=body.source,
            verified_at=now,
        )
    return {"provider": body.provider, "status": "verified"}


@router.get("/governor/quota/status")
async def quota_status(request: Request) -> dict[str, Any]:
    _guard(request)
    state = request.app.state.gov
    now = time.time()
    quotas: dict[str, dict[str, Any]] = {}
    for provider, record in state.account_quotas.items():
        quota = AccountQuota(
            provider=provider,
            remaining=float(record["remaining"]),
            limit=float(record["limit"]),
            reset_at=float(record["reset_at"]),
            source=str(record["source"]),
            verified_at=float(record["verified_at"]),
        )
        fresh = quota_is_fresh(
            quota,
            now=now,
            max_age_s=state.cfg.cost.quota_metadata_max_age_s,
        )
        quotas[provider] = {
            **record,
            "status": "verified" if fresh else "stale",
            "age_s": max(0.0, now - float(record["verified_at"])),
        }
    return {"count": len(quotas), "quotas": quotas}


@router.post("/governor/spend/cap")
async def configure_paid_spend_cap(
    request: Request,
    body: SpendCapRequest,
) -> dict[str, Any]:
    _guard(request)
    state = request.app.state.gov
    if body.approved and (body.daily_usd <= 0 or not body.approved_by.strip()):
        raise HTTPException(
            status_code=400,
            detail="Approved paid spend requires a positive cap and approved_by",
        )
    state.paid_spend_cap = {
        "daily_usd": body.daily_usd,
        "approved": body.approved,
        "approved_by": body.approved_by if body.approved else "",
    }
    repository = getattr(state, "cost_metadata_repository", None)
    if repository is not None:
        await repository.write_spend_cap(
            daily_usd=body.daily_usd,
            approved=body.approved,
            approved_by=body.approved_by if body.approved else "",
            at=time.time(),
        )
    return dict(state.paid_spend_cap)


@router.get("/governor/spend/status")
async def paid_spend_status(request: Request) -> dict[str, Any]:
    _guard(request)
    state = request.app.state.gov
    today = time.strftime("%Y-%m-%d", time.gmtime())
    if state.paid_spend_usage["day"] != today:
        state.paid_spend_usage = {"day": today, "usd": 0.0}
    return {
        "cap": dict(state.paid_spend_cap),
        "usage": dict(state.paid_spend_usage),
    }


@router.get("/governor/control/status")
async def profile_control_status(request: Request) -> dict[str, Any]:
    _guard(request)
    state = request.app.state.gov
    return {
        **dict(state.profile_control),
        "last_good_profiles": state.last_good_profiles,
        "disabled_profiles": sorted(set(state.profile_control["disabled_profiles"])),
        "history": list(reversed(state.profile_control_history[-50:])),
    }


@router.post("/governor/control/maintenance")
async def set_maintenance_control(
    request: Request,
    body: MaintenanceControlRequest,
) -> dict[str, Any]:
    _guard(request)
    state = request.app.state.gov
    state.profile_control["maintenance"] = body.enabled
    state.profile_control["maintenance_reason"] = body.reason if body.enabled else ""
    state.profile_control_history.append(
        {
            "action": "maintenance_enabled" if body.enabled else "maintenance_disabled",
            "reason": body.reason,
            "at": time.time(),
        }
    )
    return dict(state.profile_control)


@router.post("/governor/control/kill-switch")
async def set_kill_switch(
    request: Request,
    body: KillSwitchRequest,
) -> dict[str, Any]:
    _guard(request)
    state = request.app.state.gov
    state.profile_control["kill_switch"] = body.enabled
    state.profile_control["kill_switch_reason"] = body.reason if body.enabled else ""
    state.profile_control_history.append(
        {
            "action": "kill_switch_enabled" if body.enabled else "kill_switch_disabled",
            "reason": body.reason,
            "at": time.time(),
        }
    )
    return dict(state.profile_control)


@router.post("/governor/profiles/{profile}/disable")
async def disable_profile(
    request: Request,
    profile: str,
    body: ProfileDisableRequest,
) -> dict[str, Any]:
    _guard(request)
    state = request.app.state.gov
    if profile not in state.cfg.profiles:
        raise HTTPException(status_code=404, detail=f"Unknown profile: {profile}")
    try:
        disabled = apply_profile_disable(
            disabled_profiles=state.profile_control["disabled_profiles"],
            profile=profile,
            known_profiles=tuple(state.cfg.profiles),
            maximum_disabled=int(state.profile_control["maximum_disabled_profiles"]),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    state.profile_control["disabled_profiles"] = list(disabled)
    state.profile_control_history.append(
        {
            "action": "profile_disabled",
            "profile": profile,
            "reason": body.reason,
            "at": time.time(),
        }
    )
    return {"profile": profile, "disabled": True, "reason": body.reason}


@router.post("/governor/profiles/{profile}/enable")
async def enable_profile(
    request: Request,
    profile: str,
) -> dict[str, Any]:
    _guard(request)
    state = request.app.state.gov
    if profile not in state.cfg.profiles:
        raise HTTPException(status_code=404, detail=f"Unknown profile: {profile}")
    disabled = [item for item in state.profile_control["disabled_profiles"] if item != profile]
    state.profile_control["disabled_profiles"] = disabled
    state.profile_control_history.append(
        {
            "action": "profile_enabled",
            "profile": profile,
            "reason": "manual enable",
            "at": time.time(),
        }
    )
    return {"profile": profile, "disabled": False}


@router.post("/governor/control/rollback")
async def rollback_profile_controls(request: Request) -> dict[str, Any]:
    _guard(request)
    state = request.app.state.gov
    now = time.time()
    cooldown_s = int(state.profile_control["rollback_cooldown_s"])
    last_rollback = float(state.profile_control["last_rollback_at"])
    if now - last_rollback < cooldown_s:
        raise HTTPException(
            status_code=429,
            detail="Profile control rollback cooldown is active",
        )
    state.cfg = state.last_good_config.model_copy(deep=True)
    state.upstream.cfg = state.cfg
    state.decision_client.cfg = state.cfg
    state.profile_control["maintenance"] = False
    state.profile_control["kill_switch"] = False
    state.profile_control["disabled_profiles"] = []
    state.profile_control["maintenance_reason"] = ""
    state.profile_control["kill_switch_reason"] = ""
    state.profile_control["last_rollback_at"] = now
    state.profile_control_history.append(
        {
            "action": "last_known_good_rollback",
            "reason": "manual rollback",
            "at": now,
        }
    )
    return dict(state.profile_control)


@router.get("/governor/secrets/status")
async def secret_lifecycle_status(request: Request) -> dict[str, Any]:
    _guard(request)
    state = request.app.state.gov
    return {
        "count": len(state.secret_lifecycle),
        "secrets": {
            name: {
                key: value for key, value in record.items() if key not in {"value", "secret", "raw"}
            }
            for name, record in state.secret_lifecycle.items()
        },
        "history": list(reversed(state.secret_lifecycle_history[-50:])),
    }


@router.post("/governor/secrets/{name}/test")
async def test_secret_lifecycle(
    request: Request,
    name: str,
) -> dict[str, Any]:
    _guard(request)
    state = request.app.state.gov
    if name not in state.secret_lifecycle:
        raise HTTPException(status_code=404, detail=f"Unknown secret: {name}")
    record = state.secret_lifecycle[name]
    reference = str(record["reference"])
    issues = validate_secret_reference(reference)
    if issues:
        record["test_status"] = "invalid"
        record["last_test_at"] = time.time()
        await _persist_secret_lifecycle(state, name=name)
        return {"name": name, "status": "invalid", "issues": list(issues)}

    field_map = {
        "upstream_api_key": "upstream_api_key",
        "api_keys": "api_keys",
        "database_url": "database_url",
        "database_url_sync": "database_url_sync",
        "redis_url": "redis_url",
        "redis_prefix": "redis_prefix",
        "alert_webhook_url": "alert_webhook_url",
    }
    field = field_map[name]
    env_name = reference.removeprefix("env://")
    value = os.environ.get(env_name)
    if value is None:
        value = str(getattr(state.secrets, field, "") or "")
    credential_status = "configured" if value else "missing"
    if name == "upstream_api_key" and value:
        try:
            await state.upstream.list_models()
            credential_status = "verified"
        except Exception:
            credential_status = "test_failed"
    record["status"] = credential_status
    record["fingerprint"] = secret_fingerprint(value)
    record["test_status"] = credential_status
    record["last_test_at"] = time.time()
    state.secret_lifecycle_history.append(
        {
            "action": "test",
            "name": name,
            "status": credential_status,
            "at": time.time(),
        }
    )
    await _persist_secret_lifecycle(state, name=name)
    return {
        "name": name,
        "status": credential_status,
        "reference": reference,
        "fingerprint": record["fingerprint"],
    }


@router.post("/governor/secrets/{name}/rotate")
async def rotate_secret_lifecycle(
    request: Request,
    name: str,
    body: SecretRotateRequest,
) -> dict[str, Any]:
    _guard(request)
    state = request.app.state.gov
    if name not in state.secret_lifecycle:
        raise HTTPException(status_code=404, detail=f"Unknown secret: {name}")
    if not secret_rotation_allowed(
        new_reference=body.new_reference,
        approved=body.approved,
        approved_by=body.approved_by,
    ):
        raise HTTPException(
            status_code=400,
            detail="Secret rotation requires approval and an env:// reference",
        )
    record = state.secret_lifecycle[name]
    field_map = {
        "upstream_api_key": "upstream_api_key",
        "api_keys": "api_keys",
        "database_url": "database_url",
        "database_url_sync": "database_url_sync",
        "redis_url": "redis_url",
        "redis_prefix": "redis_prefix",
        "alert_webhook_url": "alert_webhook_url",
    }
    field = field_map[name]
    env_name = body.new_reference.removeprefix("env://")
    new_value = os.environ.get(env_name)
    if new_value is None:
        new_value = str(getattr(state.secrets, field, "") or "")
    previous_reference = str(record["reference"])
    record["previous_reference"] = previous_reference
    record["reference"] = body.new_reference
    record["status"] = "configured" if new_value else "missing"
    record["fingerprint"] = secret_fingerprint(new_value)
    record["test_status"] = "untested"
    setattr(state.secrets, field, new_value)
    if name == "upstream_api_key":
        state.upstream.set_api_key(new_value)
    state.secret_lifecycle_history.append(
        {
            "action": "rotate",
            "name": name,
            "approved_by": body.approved_by,
            "reference": body.new_reference,
            "at": time.time(),
        }
    )
    await _persist_secret_lifecycle(
        state,
        name=name,
        approved_by=body.approved_by,
    )
    return {
        "name": name,
        "status": record["status"],
        "reference": body.new_reference,
        "fingerprint": record["fingerprint"],
    }


@router.post("/governor/secrets/{name}/revoke")
async def revoke_secret_lifecycle(
    request: Request,
    name: str,
    body: SecretRevokeRequest,
) -> dict[str, Any]:
    _guard(request)
    state = request.app.state.gov
    if name not in state.secret_lifecycle:
        raise HTTPException(status_code=404, detail=f"Unknown secret: {name}")
    if not body.approved or not body.approved_by.strip():
        raise HTTPException(
            status_code=400,
            detail="Secret revoke requires approval",
        )
    record = state.secret_lifecycle[name]
    record["previous_reference"] = str(record["reference"])
    record["status"] = "revoked"
    record["fingerprint"] = ""
    record["test_status"] = "revoked"
    field_map = {
        "upstream_api_key": "upstream_api_key",
        "api_keys": "api_keys",
        "database_url": "database_url",
        "database_url_sync": "database_url_sync",
        "redis_url": "redis_url",
        "redis_prefix": "redis_prefix",
        "alert_webhook_url": "alert_webhook_url",
    }
    setattr(state.secrets, field_map[name], "")
    if name == "upstream_api_key":
        state.upstream.set_api_key("")
    state.secret_lifecycle_history.append(
        {
            "action": "revoke",
            "name": name,
            "approved_by": body.approved_by,
            "at": time.time(),
        }
    )
    await _persist_secret_lifecycle(
        state,
        name=name,
        approved_by=body.approved_by,
    )
    return {"name": name, "status": "revoked"}


@router.post("/governor/secrets/{name}/rollback")
async def rollback_secret_lifecycle(
    request: Request,
    name: str,
) -> dict[str, Any]:
    _guard(request)
    state = request.app.state.gov
    if name not in state.secret_lifecycle:
        raise HTTPException(status_code=404, detail=f"Unknown secret: {name}")
    record = state.secret_lifecycle[name]
    previous = str(record["previous_reference"])
    if not previous:
        raise HTTPException(status_code=400, detail="No previous secret reference")
    record["reference"] = previous
    record["previous_reference"] = ""
    record["status"] = "rollback_pending_test"
    record["test_status"] = "untested"
    state.secret_lifecycle_history.append(
        {
            "action": "rollback",
            "name": name,
            "reference": previous,
            "at": time.time(),
        }
    )
    await _persist_secret_lifecycle(state, name=name)
    return {
        "name": name,
        "status": record["status"],
        "reference": previous,
    }


@router.get("/governor/events/stream")
async def governor_events_stream(request: Request) -> StreamingResponse:
    _guard(request)
    state = request.app.state.gov

    async def snapshots() -> AsyncIterator[str]:
        while True:
            if await request.is_disconnected():
                break
            payload = {
                "at": time.time(),
                "catalog_size": len(state.catalog),
                "health": {
                    "catalog": len(state.catalog),
                    "excluded": len(state.excluded_models),
                    "quarantined": len(state.quarantined_models),
                },
                "route_count": len(state.route_decisions),
                "replay_count": len(state.replay_runs),
                "experiment": dict(state.experiment_state),
                "profile_control": dict(state.profile_control),
                "disabled_profiles": sorted(set(state.profile_control["disabled_profiles"])),
            }
            yield (
                "event: governor.snapshot\ndata: " + json.dumps(payload, sort_keys=True) + "\n\n"
            )
            await asyncio.sleep(state.cfg.realtime.sse_interval_s)

    return StreamingResponse(
        snapshots(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/governor/evals/replay")
async def start_replay(request: Request, body: ReplayRequest) -> dict[str, Any]:
    _guard(request)
    state = request.app.state.gov
    if body.profile not in state.cfg.profiles:
        raise HTTPException(status_code=400, detail=f"Unknown profile: {body.profile}")
    from governor.evals.runner import (
        calculate_suite_hash,
        load_suite_manifest,
        load_tasks,
        representative_tasks,
        validate_replay_suite,
    )

    manifest = load_suite_manifest()
    suite_issues = validate_replay_suite(load_tasks(), manifest)
    if suite_issues:
        raise HTTPException(
            status_code=503,
            detail="Replay suite validation failed: " + "; ".join(suite_issues),
        )
    tasks = representative_tasks(
        load_tasks(profile=body.profile),
        limit_per_task_type=max(1, body.limit_per_task_type),
    )
    policy = {
        "route": "bounded_representative_replay",
        **dict(manifest["policy"]),
    }
    suite_hash = calculate_suite_hash(
        tasks,
        model_ids=list(body.models),
        policy=policy,
        dataset_version=str(manifest["dataset_version"]),
    )
    replay_max_models = min(
        state.cfg.evals.replay_max_models,
        state.cfg.evals.top_k_per_profile,
    )
    if len(body.models) > replay_max_models:
        raise HTTPException(
            status_code=400,
            detail=f"Replay supports at most {replay_max_models} models",
        )

    from uuid import uuid4

    run_id = str(uuid4())
    state.replay_runs[run_id] = {
        "run_id": run_id,
        "status": "queued",
        "profile": body.profile,
        "models": list(body.models),
        "limit_per_task_type": max(1, body.limit_per_task_type),
        "suite_hash": suite_hash,
        "dataset_version": str(manifest["dataset_version"]),
        "policy_version": str(manifest["policy_version"]),
        "policy": policy,
        "results": [],
    }
    return dict(state.replay_runs[run_id])


@router.get("/governor/evals/replay")
async def replay_status(request: Request) -> dict[str, Any]:
    _guard(request)
    state = request.app.state.gov
    runs = list(reversed(list(state.replay_runs.values())))
    return {"count": len(runs), "runs": [dict(run) for run in runs[:50]]}


async def _execute_replay_background(state: Any, run_id: str) -> None:
    import asyncio

    from governor.evals.runner import (
        ReplayRunner,
        calculate_suite_hash,
        load_tasks,
        representative_tasks,
    )

    run = state.replay_runs.get(run_id)
    if run is None:
        return
    tasks = representative_tasks(
        load_tasks(profile=str(run["profile"])),
        limit_per_task_type=int(run["limit_per_task_type"]),
    )
    models = list(run["models"]) if isinstance(run["models"], list) else []
    runner = ReplayRunner(
        state.cfg.upstream.base_url,
        api_key=state.secrets.upstream_api_key,
        transport=getattr(state, "upstream_transport", None),
    )
    try:
        results = await asyncio.wait_for(
            runner.replay(
                tasks=tasks,
                models=models,
                timeout_s=float(state.cfg.evals.replay_timeout_s),
                concurrency=min(
                    state.cfg.evals.replay_concurrency,
                    len(models),
                ),
            ),
            timeout=float(state.cfg.evals.replay_timeout_s),
        )
        run["status"] = "completed"
        run["results"] = [
            {
                "task_id": result.task_id,
                "model_id": result.model_id,
                "passed": result.passed,
                "score": result.score,
                "detail": result.detail,
            }
            for result in results
        ]
        eval_repository = getattr(state, "eval_repository", None)
        if eval_repository is not None:
            try:
                task_by_id = {task.id: task for task in tasks}
                suite_hash = calculate_suite_hash(
                    tasks,
                    model_ids=models,
                    policy=dict(run["policy"]) if isinstance(run.get("policy"), dict) else {},
                    dataset_version=str(run["dataset_version"]),
                )
                eval_rows = [
                    (
                        result.model_id,
                        result.task_id,
                        str(run["profile"]),
                        str(task_by_id[result.task_id].task_type),
                        result.passed,
                        result.score,
                        result.detail,
                    )
                    for result in results
                    if result.task_id in task_by_id
                ]
                await eval_repository.write_results(
                    suite_hash=suite_hash,
                    results=eval_rows,
                )
            except Exception:
                pass
    except TimeoutError:
        run["status"] = "timeout"
        run["results"] = []
    except asyncio.CancelledError:
        run["status"] = "canceled"
        run["results"] = []
    except Exception:
        run["status"] = "failed"
        run["results"] = []
    finally:
        await runner.aclose()


@router.post("/governor/evals/replay/{run_id}/run")
async def execute_replay(
    request: Request,
    run_id: str,
) -> dict[str, Any]:
    _guard(request)
    state = request.app.state.gov
    run = state.replay_runs.get(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Unknown replay run")
    if run["status"] in {"running", "completed"}:
        return dict(run)

    models = list(run["models"]) if isinstance(run["models"], list) else []
    if not models:
        raise HTTPException(status_code=400, detail="Replay requires at least one model")
    run["status"] = "running"
    task = asyncio.create_task(_execute_replay_background(state, run_id))
    state.replay_tasks[run_id] = task

    def replay_done(completed: asyncio.Task[None]) -> None:
        state.replay_tasks.pop(run_id, None)

    task.add_done_callback(replay_done)
    return dict(run)


@router.post("/governor/evals/replay/{run_id}/cancel")
async def cancel_replay(request: Request, run_id: str) -> dict[str, Any]:
    _guard(request)
    state = request.app.state.gov
    run = state.replay_runs.get(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Unknown replay run")
    task = state.replay_tasks.get(run_id)
    if task is not None and not task.done():
        task.cancel()
    run["status"] = "canceled"
    run["results"] = []
    return dict(run)


@router.get("/governor/scores/status")
async def score_status(request: Request) -> dict[str, Any]:
    _guard(request)
    state = request.app.state.gov
    scores: list[dict[str, Any]] = []
    for (profile, task_type), breakdowns in state.latest_scores.items():
        for breakdown in breakdowns:
            scores.append(
                {
                    "profile": profile,
                    "task_type": task_type,
                    "model_id": breakdown.model_id,
                    "quality": breakdown.quality,
                    "reliability": breakdown.reliability,
                    "latency": breakdown.latency,
                    "cost": breakdown.cost,
                    "total": breakdown.total,
                    "sample_count": breakdown.sample_count,
                    "confidence": breakdown.confidence,
                    "prior_version": breakdown.prior_version,
                    "policy_version": breakdown.policy_version,
                }
            )
    scores.sort(
        key=lambda item: (
            str(item["profile"]),
            str(item["task_type"]),
            -float(item["total"]),
        )
    )
    return {
        "count": len(scores),
        "recompute_at": getattr(state, "score_recompute_at", 0.0),
        "prior_version": getattr(
            state,
            "scoring_prior_version",
            getattr(state.cfg.scoring, "prior_version", "v1"),
        ),
        "policy_version": getattr(
            state,
            "scoring_policy_version",
            getattr(state.cfg.scoring, "policy_version", "v1"),
        ),
        "scores": scores[:500],
    }


@router.get("/governor/calibration")
async def calibration(request: Request) -> dict[str, Any]:
    _guard(request)
    state = request.app.state.gov
    pairs_by_route: dict[str, tuple[float, float]] = {}
    outcome_repository = getattr(state, "route_outcome_repository", None)
    if outcome_repository is not None:
        durable = await outcome_repository.list_recent(limit=10000)
        for row in durable:
            pairs_by_route[str(row["route_id"])] = (
                float(row["confidence"]),
                float(row["outcome"]),
            )
    for route_id, pair in getattr(state, "calibration_pairs_by_route", {}).items():
        pairs_by_route.setdefault(str(route_id), (float(pair[0]), float(pair[1])))
    pairs = list(pairs_by_route.values())
    summary = calibration_summary(pairs)
    return {
        "sample_count": summary.sample_count,
        "mean_confidence": summary.mean_confidence,
        "mean_outcome": summary.mean_outcome,
        "brier_score": summary.brier_score,
        "basis": "labeled_eval_or_verified_human_outcome",
        "http_success_excluded": True,
    }


@router.get("/governor/config/validate")
async def validate_current_config(request: Request) -> dict[str, Any]:
    _guard(request)
    state = request.app.state.gov
    issues = validate_governor_config(state.cfg.model_dump(mode="python"))
    return {
        "valid": not issues,
        "issues": list(issues),
        "version": state.config_version,
    }


@router.post("/governor/config/publish")
async def publish_config(request: Request, body: ConfigPublishRequest) -> dict[str, Any]:
    _guard(request)
    try:
        raw = yaml.safe_load(body.content) or {}
    except yaml.YAMLError as exc:
        raise HTTPException(
            status_code=400,
            detail={"issues": [f"yaml: {exc}"]},
        ) from exc
    if not isinstance(raw, dict):
        raise HTTPException(
            status_code=400,
            detail={"issues": ["root: configuration must be a YAML mapping"]},
        )
    issues = validate_governor_config(raw)
    if issues:
        raise HTTPException(
            status_code=400,
            detail={"issues": list(issues)},
        )
    state = request.app.state.gov
    new_cfg = GovernorConfig.model_validate(raw)
    state.last_good_config = state.cfg.model_copy(deep=True)
    state.last_good_profiles = {
        name: profile.model_dump(mode="python") for name, profile in state.cfg.profiles.items()
    }
    state.cfg = new_cfg
    state.upstream.cfg = new_cfg
    state.decision_client.cfg = new_cfg
    state.config_version += 1
    state.config_published_at = time.time()
    return {
        "published": True,
        "valid": True,
        "version": state.config_version,
        "published_at": state.config_published_at,
    }


@router.get("/governor/storage/status")
async def storage_status(request: Request) -> dict[str, Any]:
    _guard(request)
    state = request.app.state.gov
    cutoffs = retention_cutoffs(state.cfg.storage, datetime.now(UTC))
    return {
        "retention": {
            "request_log_retention_days": state.cfg.storage.request_log_retention_days,
            "route_trace_retention_days": state.cfg.storage.route_trace_retention_days,
            "probe_retention_days": state.cfg.storage.probe_retention_days,
            "health_event_retention_days": state.cfg.storage.health_event_retention_days,
            "score_snapshot_retention_days": state.cfg.storage.score_snapshot_retention_days,
            "route_outcome_retention_days": state.cfg.storage.route_outcome_retention_days,
            "shadow_evidence_retention_days": state.cfg.storage.shadow_evidence_retention_days,
            "experiment_transition_retention_days": state.cfg.storage.experiment_transition_retention_days,
            "eval_retention_days": state.cfg.storage.eval_retention_days,
            "purge_interval_s": state.cfg.storage.purge_interval_s,
        },
        "cutoffs": {
            "request_logs": cutoffs.request_log_at.isoformat(),
            "route_traces": cutoffs.route_trace_at.isoformat(),
            "probes": cutoffs.probe_at.isoformat(),
            "health_events": cutoffs.health_event_at.isoformat(),
            "score_snapshots": cutoffs.score_snapshot_at.isoformat(),
            "route_outcomes": cutoffs.route_outcome_at.isoformat(),
            "shadow_evidence": cutoffs.shadow_evidence_at.isoformat(),
            "experiment_transitions": cutoffs.experiment_transition_at.isoformat(),
            "evals": cutoffs.eval_at.isoformat(),
        },
        "last_purge_at": state.last_retention_purge or None,
        "last_summary": (
            state.last_retention_summary.__dict__
            if state.last_retention_summary is not None
            else None
        ),
    }


@router.post("/governor/storage/purge")
async def purge_storage(request: Request) -> dict[str, Any]:
    _guard(request)
    state = request.app.state.gov
    repository = getattr(state, "retention_repository", None)
    if repository is None:
        raise HTTPException(status_code=503, detail="Retention repository unavailable")
    cutoffs = retention_cutoffs(state.cfg.storage, datetime.now(UTC))
    summary = await repository.purge(cutoffs)
    state.last_retention_purge = time.time()
    state.last_retention_summary = summary
    return {
        "request_logs": summary.request_logs,
        "route_traces": summary.route_traces,
        "probe_results": summary.probe_results,
        "health_events": summary.health_events,
        "score_snapshots": summary.score_snapshots,
        "route_outcomes": summary.route_outcomes,
        "shadow_evidence": summary.shadow_evidence,
        "experiment_transitions": summary.experiment_transitions,
        "eval_results": summary.eval_results,
        "eval_runs": summary.eval_runs,
    }


@router.get("/governor/config")
async def safe_config(request: Request) -> dict[str, Any]:
    _guard(request)
    state = request.app.state.gov
    cfg = state.cfg
    return {
        "server": {
            "host": cfg.server.host,
            "port": cfg.server.port,
            "rewrite_model_field": cfg.server.rewrite_model_field,
        },
        "upstream": {
            "name": cfg.upstream.name,
            "base_url": cfg.upstream.base_url,
            "connect_timeout_s": cfg.upstream.connect_timeout_s,
            "read_timeout_s": cfg.upstream.read_timeout_s,
            "catalog_refresh_s": cfg.upstream.catalog_refresh_s,
        },
        "profiles": {
            name: {
                "description": profile.description,
                "pattern": profile.pattern,
                "allow_paid": profile.allow_paid,
                "reasoning_effort": profile.reasoning_effort,
                "requires": {
                    "tools": profile.requires.tools,
                    "vision": profile.requires.vision,
                    "min_context": profile.requires.min_context,
                    "search": profile.requires.search,
                    "reasoning": profile.requires.reasoning,
                    "pdf": profile.requires.pdf,
                },
            }
            for name, profile in cfg.profiles.items()
        },
        "health": {
            "liveness_interval_s": cfg.health.liveness_interval_s,
            "active_set_size": cfg.health.active_set_size,
            "full_sweep_interval_s": cfg.health.full_sweep_interval_s,
            "sweep_concurrency": cfg.health.sweep_concurrency,
            "full_sweep_batch_size": cfg.health.full_sweep_batch_size,
        },
        "routing": {
            "ttft_deadline_s": cfg.routing.ttft_deadline_s,
            "max_fallbacks": cfg.routing.max_fallbacks,
            "exploration_rate": cfg.routing.exploration_rate,
            "session_pin_ttl_s": cfg.routing.session_pin_ttl_s,
        },
        "decision": {
            "enabled": cfg.decision.enabled,
            "timeout_ms": cfg.decision.timeout_ms,
            "cache_ttl_s": cfg.decision.cache_ttl_s,
            "confidence_threshold": cfg.decision.confidence_threshold,
            "route_integration": cfg.decision.route_integration,
            "task_score_weight": cfg.decision.task_score_weight,
            "canary_percent": cfg.decision.canary_percent,
            "canary_minimum_samples": cfg.decision.canary_minimum_samples,
            "canary_rollback_failure_rate": cfg.decision.canary_rollback_failure_rate,
            "canary_rollback_window_s": cfg.decision.canary_rollback_window_s,
        },
    }


@router.get("/governor/upstream")
async def upstream_status(request: Request) -> dict[str, Any]:
    _guard(request)
    state = request.app.state.gov
    counts = Counter(model.cls for model in state.catalog)
    redis_status = "unknown"
    try:
        await state.raw_redis.ping()
        redis_status = "ok"
    except Exception:
        redis_status = "degraded"
    return {
        "name": state.cfg.upstream.name,
        "base_url": state.cfg.upstream.base_url,
        "catalog_size": len(state.catalog),
        "catalog_loaded_at": state.catalog_loaded_at,
        "class_counts": dict(counts),
        "redis": redis_status,
    }


@router.get("/governor/ui")
async def status_ui(request: Request) -> Response:
    _guard(request)
    state = request.app.state.gov
    catalog_count = len(state.catalog)
    chat_count = sum(model.cls == "chat" for model in state.catalog)
    ranked_initial: list[dict[str, object]] = []
    health_counts = {
        "healthy": 0,
        "degraded": 0,
        "open": 0,
        "cooldown": 0,
        "dead": 0,
        "excluded": 0,
        "unknown": 0,
        "half_open": 0,
    }
    for model in state.catalog[:106]:
        health = await state.health_store.get(model.id)
        health_counts[health.state.value] = health_counts.get(health.state.value, 0) + 1
    for profile_name, profile_cfg in state.cfg.profiles.items():
        for model in candidates_for(state.catalog, profile_cfg)[:4]:
            health = await state.health_store.get(model.id)
            priors = state.cfg.priors.get(profile_name, {"*": 0.5})
            prior_value = prior_for(model.id, dict(priors))
            ranked_initial.append(
                {
                    "id": model.id,
                    "provider": model.provider,
                    "health": health.state.value,
                    "prior": prior_value,
                }
            )
    healthy_initial = health_counts["healthy"]
    total_initial = sum(health_counts.values()) or 1
    degraded_initial = (
        health_counts["degraded"]
        + health_counts["open"]
        + health_counts["half_open"]
        + health_counts["cooldown"]
    )
    failed_initial = health_counts["dead"] + health_counts["excluded"]
    redis_initial = "Online"
    try:
        await state.raw_redis.ping()
    except Exception:
        redis_initial = "Degraded"
    leaderboard_initial = "".join(
        (
            '<tr><td class="model">'
            f"{item['id']}</td><td>{item['provider']}</td>"
            f'<td><span class="badge {item["health"]}">{item["health"]}</span></td>'
            f"<td>{round(float(str(item['prior'])) * 100)}%</td>"
            '<td><div class="bar"><span style="width:'
            f'{round(float(str(item["prior"])) * 100)}%"></span></div></td></tr>'
        )
        for item in ranked_initial[:12]
    )
    html = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Governor Operations</title>
<meta name="description" content="Live Governor model routing, health, throughput, and upstream status dashboard">
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 64 64'%3E%3Crect width='64' height='64' rx='14' fill='%2360a5fa'/%3E%3Ctext x='32' y='43' text-anchor='middle' font-size='36' fill='white'%3EG%3C/text%3E%3C/svg%3E">
<script>
(function(){
  try{
    const saved=localStorage.getItem("governor-theme");
    const theme=saved||(matchMedia("(prefers-color-scheme: light)").matches?"light":"dark");
    document.documentElement.dataset.theme=theme;
  }catch(e){
    document.documentElement.dataset.theme="dark";
  }
})();
</script>
<style>
:root,
:root[data-theme="dark"] {
  color-scheme: dark;
  --z-sidebar:12;
  --z-table-header:2;
  --z-drawer:20;
  --z-toast:80;
  --z-skip:100;
  --transition-fast:150ms;
  --transition-base:180ms;
  --transition-slow:250ms;
  --skeleton-base:rgba(148,163,184,.10);
  --skeleton-highlight:rgba(148,163,184,.22);
  --bg: #090d18;
  --panel: #111827;
  --panel-2: #151d2e;
  --control: #0d1423;
  --sidebar: #0c1220;
  --text: #eef2ff;
  --muted: #a6b1c2;
  --text-subtle: #a6b1c2;
  --nav-label: #a6b1c2;
  --border: #64748b;
  --border-subtle: #29364a;
  --surface-glass: rgba(148,163,184,.06);
  --surface-subtle: rgba(148,163,184,.04);
  --control-soft: rgba(148,163,184,.06);
  --accent: #60a5fa;
  --blue: #60a5fa;
  --accent-strong: #1e3a8a;
  --accent-strong-hover: #172554;
  --accent-contrast: #ffffff;
  --accent-soft: rgba(96,165,250,.12);
  --accent-border: rgba(96,165,250,.42);
  --focus: #93c5fd;
  --green: #34d399;
  --success-soft: rgba(52,211,153,.12);
  --success-border: rgba(52,211,153,.32);
  --amber: #fbbf24;
  --warning-soft: rgba(251,191,36,.12);
  --red: #fb7185;
  --danger-text: #fecdd3;
  --danger-soft: rgba(251,113,133,.10);
  --danger-border: rgba(251,113,133,.32);
  --purple: #a78bfa;
  --shadow: rgba(0,0,0,.38);
  --backdrop: rgba(2,6,23,.72);
  --card-gradient: linear-gradient(180deg,#151d2e,#111827);
  --gridline: rgba(148,163,184,.18);
  --chart-fill-start: rgba(96,165,250,.28);
  --chart-fill-end: rgba(96,165,250,0);
  --danger-text-strong: #fecdd3;
}
:root[data-theme="light"] {
  color-scheme: light;
  --z-sidebar:12;
  --z-table-header:2;
  --z-drawer:20;
  --z-toast:80;
  --z-skip:100;
  --transition-fast:150ms;
  --transition-base:180ms;
  --transition-slow:250ms;
  --skeleton-base:rgba(15,23,42,.08);
  --skeleton-highlight:rgba(15,23,42,.16);
  --bg: #f8fafc;
  --panel: #ffffff;
  --panel-2: #f1f5f9;
  --control: #ffffff;
  --sidebar: #eef2f7;
  --text: #0f172a;
  --muted: #334155;
  --text-subtle: #334155;
  --nav-label: #334155;
  --border: #64748b;
  --border-subtle: #cbd5e1;
  --surface-glass: rgba(15,23,42,.035);
  --surface-subtle: rgba(15,23,42,.025);
  --control-soft: rgba(15,23,42,.055);
  --accent: #2563eb;
  --blue: #2563eb;
  --accent-strong: #1e3a8a;
  --accent-strong-hover: #172554;
  --accent-contrast: #ffffff;
  --accent-soft: rgba(37,99,235,.10);
  --accent-border: rgba(37,99,235,.42);
  --focus: #1d4ed8;
  --green: #166534;
  --success-soft: rgba(22,101,52,.10);
  --success-border: rgba(22,101,52,.32);
  --amber: #92400e;
  --warning-soft: rgba(146,64,14,.10);
  --red: #b91c1c;
  --danger-text: #7f1d1d;
  --danger-soft: rgba(185,28,28,.08);
  --danger-border: rgba(185,28,28,.30);
  --purple: #6d28d9;
  --shadow: rgba(15,23,42,.18);
  --backdrop: rgba(15,23,42,.42);
  --card-gradient: linear-gradient(180deg,#ffffff,#f8fafc);
  --gridline: rgba(71,85,105,.22);
  --chart-fill-start: rgba(37,99,235,.22);
  --chart-fill-end: rgba(37,99,235,0);
  --danger-text-strong: #7f1d1d;
}
* { box-sizing: border-box; }
html { width:100%;max-width:100%;overflow-x:hidden; }
body {
  margin: 0;
  min-height: 100vh;
  width:100%;
  max-width:100%;
  overflow-x:hidden;
  background:
    radial-gradient(circle at 85% 0%, var(--accent-soft), transparent 28rem),
    var(--bg);
  color: var(--text);
  font: 14px/1.5 Inter, ui-sans-serif, system-ui, -apple-system, Segoe UI, sans-serif;
  font-variant-numeric:tabular-nums;
}
h1,h2,h3,h4,h5,h6 { text-wrap:balance; }
p { line-height:1.5;margin:0 0 1.5em; }
body p,.chat-message-content,.chat-empty,.detail-section p { text-wrap:pretty;max-width:75ch; }
.skip-link {
  position:fixed;z-index:var(--z-skip);left:12px;top:12px;transform:translateY(-160%);
  background:var(--text);color:var(--bg);border:2px solid var(--focus);
  border-radius:8px;padding:10px 12px;font-weight:800;text-decoration:none;
}
.skip-link:focus { transform:translateY(0); }
.sr-only {
  position:absolute!important;width:1px!important;height:1px!important;padding:0!important;margin:-1px!important;
  overflow:hidden!important;clip:rect(0,0,0,0)!important;white-space:nowrap!important;border:0!important;
}
.toast-region {
  position:fixed;z-index:var(--z-toast);right:18px;bottom:18px;display:grid;gap:8px;max-width:min(380px,calc(100vw - 36px));
}
.toast {
  border:1px solid var(--border);border-radius:10px;background:var(--panel);color:var(--text);
  box-shadow:0 16px 40px var(--shadow);padding:12px 14px;font-size:13px;
}
.toast.error { border-color:var(--danger-border);color:var(--danger-text); }
.shell { width:100%;max-width:100%;min-height:100vh;min-width:0;display:grid;grid-template-columns:220px minmax(0,1fr); }
.sidebar {
  position: sticky; top: 0; height: 100vh;
  display:flex;flex-direction:column;padding:24px 16px;
  border-right: 1px solid var(--border);
  background: var(--sidebar);
  backdrop-filter: blur(16px);
}
.brand { display:flex; align-items:center; gap:10px; padding:0 8px 22px; }
.brand-mark {
  width:34px;height:34px;border-radius:10px;
  display:grid;place-items:center;
  background:linear-gradient(135deg,var(--accent),var(--purple));
  box-shadow:0 10px 30px var(--accent-soft);
  font-weight:800;
}
.brand strong { display:block; }
.brand span { color:var(--muted); font-size:12px; }
.nav { display:grid; gap:6px; }
.nav button {
  border:0;border-radius:9px;padding:10px 12px;text-align:left;min-height:44px;min-width:44px;
  background:transparent;color:var(--muted);cursor:pointer;font:inherit;
  transition:background-color var(--transition-fast) ease-out,color var(--transition-fast) ease-out,border-color var(--transition-fast) ease-out,transform var(--transition-fast) ease-out;
}
.nav button.active { background:var(--accent-soft); color:var(--text); }
.nav button:hover { background:var(--control-soft);color:var(--text); }
.nav button:active { transform:translateY(1px) scale(.98); }
.nav button[aria-selected="true"] { background:var(--accent-soft);color:var(--text);border:1px solid var(--accent-border); }
.nav button[aria-selected="false"] { border:1px solid transparent; }
:where(a,button,input,select,textarea,[role="button"],[tabindex]):focus-visible {
  outline:3px solid var(--focus);outline-offset:3px;
}
button:disabled,input:disabled,select:disabled,textarea:disabled,[aria-disabled="true"] {
  cursor:not-allowed;
  opacity:.55;
}
.nav-label { margin:14px 8px 6px;color:var(--nav-label);text-transform:uppercase;font-size:10px;font-weight:800;letter-spacing:.12em; }
.nav button .nav-icon { width:18px;display:inline-block;margin-right:6px;color:var(--muted);text-align:center; }
.nav button.active .nav-icon { color:var(--blue); }
.sidebar-foot { margin-top:auto;padding-top:16px; }
.nav { min-height:0;overflow-y:auto;padding-bottom:16px; }
.status-pill {
  display:flex;align-items:center;gap:8px;padding:10px;border:1px solid var(--border);
  border-radius:10px;color:var(--muted);
}
.status-dot { width:8px;height:8px;border-radius:50%;background:var(--green);box-shadow:0 0 12px var(--green); }
.main { min-width:0;max-width:100%;overflow-x:hidden;padding:24px 28px 40px; }
.topbar { display:flex;justify-content:space-between;align-items:center;margin-bottom:22px; }
.topbar h1 { margin:0;font-size:24px;letter-spacing:-.02em; }
.topbar p { margin:4px 0 0;color:var(--muted); }
.view { display:none; }
.view.active { display:block; }
.toolbar {
  display:flex;align-items:center;justify-content:space-between;gap:12px;
  margin-bottom:14px;
}
.toolbar-actions { display:flex;align-items:center;gap:8px; }
.time-window { display:flex;align-items:center;gap:7px;color:var(--muted);font-size:12px; }
.time-window select {
  border:1px solid var(--border);border-radius:8px;background:var(--control);color:var(--text);
  min-height:44px;padding:8px 28px 8px 9px;font:inherit;
}
select.time-window {
  min-width:44px;
  min-height:44px;
  border:1px solid var(--border);
  border-radius:8px;
  background:var(--control);
  color:var(--text);
  padding:8px 28px 8px 9px;
  font:inherit;
}
.filter-button,.icon-button {
  border:1px solid var(--border);border-radius:9px;padding:8px 10px;min-height:44px;
  min-width:44px;
  background:var(--control-soft);color:var(--text);cursor:pointer;font:inherit;
  transition:background-color var(--transition-fast) ease-out,border-color var(--transition-fast) ease-out,color var(--transition-fast) ease-out,transform var(--transition-fast) ease-out;
}
.filter-button.active { color:var(--text);border-color:var(--accent-border);background:var(--accent-soft); }
.filter-button:hover,.icon-button:hover { border-color:var(--accent-border);background:var(--accent-soft); }
.filter-button:active,.icon-button:active,.profile-button:active,.send-button:active,.sort-button:active,.row-link:active {
  transform:translateY(1px) scale(.98);
}
.filter-button[aria-pressed="true"] { color:var(--text);border-color:var(--accent-border);background:var(--accent-soft); }
.icon-button { white-space:nowrap; }
.search {
  width:min(280px,100%);border:1px solid var(--border);border-radius:9px;
  background:var(--control);color:var(--text);min-height:44px;padding:9px 11px;font:inherit;
  transition:border-color var(--transition-fast) ease-out,box-shadow var(--transition-fast) ease-out;
}
.search::placeholder { color:var(--muted); }
.table-wrap { position:relative;overflow-x:auto;overflow-y:visible;min-width:0; }
.table-wrap table { min-width:680px; }
.table-wrap th {
  position:sticky;
  top:0;
  z-index:var(--z-table-header);
  background:var(--panel);
}
.sort-button {
  border:0;padding:0;background:transparent;color:inherit;font:inherit;font-weight:700;min-height:44px;
  min-width:44px;
  cursor:pointer;text-align:left;
}
.sort-button:hover { color:var(--blue); }
.sort-button.active { color:var(--text); }
.sort-indicator { display:inline-block;margin-left:5px;color:var(--muted);font-size:9px; }
.model-filter { max-width:300px;min-width:0;overflow-wrap:anywhere;word-break:break-word;white-space:normal; }
.row-link {
  border:0;padding:0;background:transparent;color:var(--text);font:inherit;font-weight:700;min-height:24px;
  min-width:44px;
  display:inline-flex;align-items:center;
  cursor:pointer;text-align:left;
}
.row-link:hover { color:var(--blue);text-decoration:underline;text-underline-offset:3px; }
.status-ok { color:var(--green); }
.status-failed { color:var(--red); }
.routes-table { min-width:760px; }
.route-id { max-width:220px;min-width:0;overflow-wrap:anywhere;word-break:break-word;white-space:normal;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:11px; }
.config-grid { display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px; }
.config-card { min-height:190px; }
.section-heading { margin:4px 0 10px;font-size:16px; }
.config-card h2 { margin:0 0 12px;font-size:14px; }
.kv-list { display:grid;gap:8px; }
.kv-row {
  display:flex;justify-content:space-between;gap:16px;
  border-bottom:1px solid var(--border-subtle);padding-bottom:7px;
}
.kv-row:last-child { border-bottom:0;padding-bottom:0; }
.kv-row span { color:var(--muted); }
.kv-row strong { text-align:right;font-weight:650;overflow-wrap:anywhere; }
.profile-grid { display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px;margin-top:10px; }
.profile-card { border:1px solid var(--border);border-radius:10px;padding:10px;background:var(--surface-subtle); }
.profile-card strong { display:block;margin-bottom:4px; }
.profile-card span { color:var(--muted);font-size:12px; }
.detail-drawer {
  position:fixed;z-index:var(--z-drawer);top:0;right:0;bottom:0;width:min(520px,92vw);
  height:100vh;margin:0;max-width:none;max-height:none;border:none;
  background:var(--control);border-left:1px solid var(--border);
  box-shadow:-24px 0 80px var(--shadow);padding:20px;
  transform:translateX(102%);transition:transform var(--transition-base) ease-out;overflow-y:auto;
}
.detail-drawer::backdrop { background:var(--backdrop); }
.detail-drawer.open { transform:translateX(0); }
.drawer-head { display:flex;align-items:flex-start;justify-content:space-between;gap:12px;margin-bottom:18px; }
.drawer-head h2 { margin:0;overflow-wrap:anywhere;font-size:18px; }
.drawer-head .icon-button { flex:none; }
.detail-section { border-top:1px solid var(--border);padding:16px 0; }
.detail-section h3 { margin:0 0 10px;font-size:12px;text-transform:uppercase;letter-spacing:.08em;color:var(--muted); }
.detail-grid { display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px; }
.detail-stat { border:1px solid var(--border);border-radius:9px;padding:10px;background:var(--surface-glass); }
.detail-stat span { display:block;color:var(--muted);font-size:11px;margin-bottom:3px; }
.detail-stat strong { font-size:13px;overflow-wrap:anywhere; }
.attempt-list { display:grid;gap:8px; }
.attempt {
  display:grid;grid-template-columns:28px minmax(0,1fr) auto;align-items:center;gap:9px;
  border:1px solid var(--border);border-radius:10px;padding:10px;
}
.attempt-number {
  width:26px;height:26px;border-radius:50%;display:grid;place-items:center;
  background:var(--accent-soft);color:var(--blue);font-size:11px;font-weight:800;
}
.attempt.success { border-color:var(--success-border); }
.attempt.failure { border-color:var(--danger-border); }
.attempt strong { display:block;overflow-wrap:anywhere;font-size:12px; }
.attempt small { color:var(--muted); }
.metric-grid { display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:14px; }
.metric-card { min-height:150px; }
.metric-card h2 { margin:0 0 8px;font-size:13px; }
.metric-value { font-size:26px;font-weight:750;letter-spacing:-.03em;margin:8px 0 4px; }
.metric-sample { color:var(--muted);font-size:11px;overflow-wrap:anywhere; }
.request-toolbar { display:flex;gap:8px;align-items:center;flex-wrap:wrap; }
.request-toolbar .search { flex:1 1 260px; }
.data-freshness { color:var(--muted);font-size:11px; }
.decision-grid { display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:14px;margin-bottom:14px; }
.decision-flow { display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:8px;align-items:center;margin-bottom:14px; }
.decision-node {
  min-height:82px;border:1px solid var(--border);border-radius:10px;padding:10px;
  background:var(--surface-glass);text-align:center;
}
.decision-node strong { display:block;font-size:12px;margin-bottom:5px; }
.decision-node span { color:var(--muted);font-size:11px; }
.decision-arrow { color:var(--muted);text-align:center;font-size:18px; }
.decision-breakdown { display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px; }
.decision-graph { display:grid;gap:10px;min-height:110px; }
.decision-node-row { display:flex;align-items:center;gap:8px;overflow-x:auto;padding:4px 0; }
.decision-node-row .graph-node { min-width:145px;border:1px solid var(--border);border-radius:10px;padding:9px;background:var(--surface-glass); }
.decision-node-row .graph-node strong { display:block;font-size:12px; }
.decision-node-row .graph-node span { display:block;color:var(--muted);font-size:11px;overflow-wrap:anywhere; }
.decision-node-row .graph-arrow { color:var(--blue);font-weight:800; }
.breakdown-list { display:grid;gap:8px; }
.breakdown-row { display:grid;grid-template-columns:minmax(110px,.7fr) minmax(80px,1fr) 42px;gap:8px;align-items:center;font-size:12px; }
.breakdown-row span { color:var(--muted);min-width:0;overflow-wrap:anywhere;word-break:break-word;white-space:normal; }
.breakdown-row strong { text-align:right;font-size:12px; }
.breakdown-bar { height:7px;border-radius:999px;background:var(--border-subtle);overflow:hidden; }
.breakdown-bar i { display:block;height:100%;background:linear-gradient(90deg,var(--blue),var(--purple));border-radius:999px; }
.chat-layout { display:grid;grid-template-columns:minmax(0,1fr) 290px;gap:14px;min-height:calc(100vh - 190px); }
.chat-panel,.chat-meta { min-height:0; }
.chat-panel { display:flex;flex-direction:column;overflow:hidden;height:calc(100vh - 190px); }
.chat-messages { flex:1;overflow-y:auto;padding:4px 2px 18px;display:grid;align-content:start;gap:12px; }
.chat-message {
  max-width:min(75ch,86%);border:1px solid var(--border);border-radius:12px;
  padding:12px 14px;background:var(--surface-glass);white-space:pre-wrap;overflow-wrap:anywhere;
}
.chat-message.user { justify-self:end;background:var(--accent-soft);border-color:var(--accent-border); }
.chat-message.assistant { justify-self:start; }
.chat-message.error { border-color:var(--danger-border);background:var(--danger-soft);color:var(--danger-text); }
.chat-message-meta { display:flex;gap:8px;align-items:center;margin-bottom:7px;color:var(--muted);font-size:11px; }
.chat-message-meta strong { color:var(--text); }
.chat-composer { border-top:1px solid var(--border);padding-top:12px;display:grid;gap:10px; }
.chat-toolbar { display:flex;align-items:center;justify-content:space-between;gap:10px; }
.profile-picker { display:flex;gap:6px;flex-wrap:wrap; }
.profile-button {
  border:1px solid var(--border);border-radius:999px;padding:7px 10px;
  background:var(--control-soft);color:var(--text);min-height:44px;font:inherit;cursor:pointer;
  min-width:44px;
  transition:background-color var(--transition-fast) ease-out,border-color var(--transition-fast) ease-out,color var(--transition-fast) ease-out,transform var(--transition-fast) ease-out;
}
.profile-button.active { color:var(--text);border-color:var(--accent-border);background:var(--accent-soft); }
.profile-button:hover { border-color:var(--accent-border);background:var(--accent-soft); }
.model-select {
  min-width:180px;max-width:min(280px,55vw);border:1px solid var(--border);border-radius:9px;
  background:var(--control);color:var(--text);min-height:44px;padding:8px 34px 8px 10px;font:12px inherit;
}
.stream-control { display:flex;align-items:center;gap:7px;min-height:44px;color:var(--muted);font-size:12px; }
.stream-control input { accent-color:var(--blue); }
.chat-profile-options { display:grid;gap:6px;border:1px solid var(--border);border-radius:9px;padding:8px 10px;background:var(--surface-subtle); }
.chat-profile-options[hidden],.chat-image-preview[hidden] { display:none; }
.chat-profile-options textarea { min-height:74px;resize:vertical;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12px; }
.chat-image-preview { display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:8px; }
.chat-image-preview img { width:100%;max-height:360px;object-fit:contain;border:1px solid var(--border);border-radius:10px;background:var(--bg); }
.chat-input-row { display:grid;grid-template-columns:minmax(0,1fr) auto;gap:8px;align-items:end; }
.chat-textarea {
  min-height:74px;resize:vertical;border:1px solid var(--border);border-radius:10px;
  background:var(--control);color:var(--text);padding:11px 12px;font:14px/1.5 inherit;
}
.chat-textarea::placeholder { color:var(--muted); }
.send-button {
  min-width:88px;height:74px;border:1px solid var(--accent-strong);border-radius:10px;background:var(--accent-strong);
  color:var(--accent-contrast);font:700 13px inherit;cursor:pointer;
  transition:background-color var(--transition-fast) ease-out,border-color var(--transition-fast) ease-out,transform var(--transition-fast) ease-out;
}
.send-button:hover { background:var(--accent-strong-hover);border-color:var(--accent-strong-hover); }
.send-button:disabled { opacity:.55;cursor:not-allowed; }
.chat-meta { height:max-content; }
.chat-meta-card { display:grid;gap:10px; }
.chat-meta-row { border-bottom:1px solid var(--border-subtle);padding-bottom:9px; }
.chat-meta-row:last-child { border:0;padding:0; }
.chat-meta-row span { display:block;color:var(--muted);font-size:11px;margin-bottom:3px; }
.chat-meta-row strong { display:block;font-size:12px;overflow-wrap:anywhere; }
.chat-empty { margin:auto;max-width:min(75ch,440px);text-align:center;color:var(--muted);padding:40px 16px; }
.chat-empty strong { display:block;color:var(--text);font-size:16px;margin-bottom:6px; }
.empty-state { color:var(--muted);text-align:center;padding:48px 16px; }
.hidden { display:none !important; }
.live {
  display:flex;align-items:center;gap:8px;color:var(--green);font-size:12px;
  border:1px solid var(--success-border);border-radius:999px;padding:7px 10px;
  background:var(--success-soft);
}
.grid { display:grid; gap:14px; }
.kpis { grid-template-columns:repeat(4,minmax(0,1fr)); }
.card {
  background:var(--card-gradient);
  border:1px solid var(--border); border-radius:14px; padding:16px;
  box-shadow:0 16px 50px var(--shadow);
  min-width:0;
  max-width:100%;
  overflow:hidden;
}
.kpi { min-height:116px; }
.kpi-head { display:flex;justify-content:space-between;color:var(--muted);font-size:12px; }
.kpi-value { margin-top:10px;font-size:30px;font-weight:750;letter-spacing:-.04em; }
.kpi-sub { margin-top:6px;color:var(--muted);font-size:12px; }
.kpi-icon {
  width:30px;height:30px;border-radius:8px;display:grid;place-items:center;
  background:var(--accent-soft);color:var(--blue);
}
.middle { grid-template-columns:minmax(0,1.7fr) minmax(280px,.7fr); margin-top:14px; }
.card-head { display:flex;justify-content:space-between;align-items:center;margin-bottom:12px; }
.card-head h2 { margin:0;font-size:16px; }
.muted { color:var(--muted); }
.chart-wrap { height:260px; position:relative; }
.health-ring {
  width:150px;height:150px;border-radius:50%;margin:18px auto;
  display:grid;place-items:center;
  background:conic-gradient(var(--green) 0 var(--healthy),var(--amber) var(--healthy) var(--degraded),var(--red) var(--degraded) 100%);
  position:relative;
}
.health-ring:before { content:"";position:absolute;inset:16px;border-radius:50%;background:var(--panel); }
.ring-value { position:relative;text-align:center; }
.ring-value strong { display:block;font-size:24px; }
.legend { display:flex;justify-content:center;gap:16px;font-size:12px;color:var(--muted); }
.legend i { display:inline-block;width:7px;height:7px;border-radius:50%;margin-right:5px; }
.bottom { grid-template-columns:minmax(0,1.25fr) minmax(280px,.75fr); margin-top:14px; }
table { width:100%;border-collapse:collapse;font-size:12px; }
tbody { min-height:260px; }
.bottom .card { min-height:320px; }
th { text-align:left;color:var(--muted);font-weight:600;padding:8px 8px;border-bottom:1px solid var(--border); }
td { padding:10px 8px;border-bottom:1px solid var(--border-subtle); }
.model { max-width:270px;min-width:0;overflow-wrap:anywhere;word-break:break-word;white-space:normal;font-weight:650; }
.badge { display:inline-flex;align-items:center;border-radius:999px;padding:3px 7px;font-size:11px;text-transform:capitalize; }
.badge.healthy { color:var(--green);background:var(--success-soft); }
.badge.degraded,.badge.open { color:var(--amber);background:var(--warning-soft); }
.badge.dead,.badge.cooldown { color:var(--red);background:var(--danger-soft); }
.badge.unknown { color:var(--text-subtle);background:var(--control-soft); }
.bar { height:6px;border-radius:999px;background:var(--border-subtle);overflow:hidden;margin-top:5px; }
.bar span { display:block;height:100%;border-radius:999px;background:linear-gradient(90deg,var(--blue),var(--purple)); }
.failure-list { display:grid;gap:8px;max-height:260px;overflow:auto; }
.failure { border:1px solid var(--border);border-radius:10px;padding:10px;font-size:12px;background:var(--surface-subtle); }
.failure strong { color:var(--red); }
.error-empty { color:var(--muted);text-align:center;padding:24px 8px; }
canvas { width:100%!important;height:100%!important; }
.field-error { display:block;color:var(--red);font-size:12px;line-height:1.5; }
.field-error[hidden] { display:none; }
.skeleton {
  display:block;
  position:relative;
  overflow:hidden;
  min-height:12px;
  border-radius:8px;
  background:var(--skeleton-base);
  color:transparent;
}
.skeleton::after {
  content:"";
  position:absolute;
  inset:0;
  transform:translateX(-100%);
  background:linear-gradient(90deg,transparent,var(--skeleton-highlight),transparent);
  animation:governor-skeleton 1.2s ease-in-out infinite;
}
.skeleton-row { height:44px;width:100%; }
.skeleton-line { height:14px;width:100%;margin:6px 0; }
.advanced-controls {
  margin-bottom:14px;
  border:1px solid var(--border);
  border-radius:14px;
  background:var(--card-gradient);
  box-shadow:0 16px 50px var(--shadow);
  overflow:hidden;
}
.advanced-controls summary {
  min-height:44px;
  display:flex;
  align-items:center;
  gap:10px;
  padding:12px 16px;
  cursor:pointer;
  font-weight:750;
  list-style-position:inside;
}
.advanced-controls summary span { color:var(--muted);font-size:12px;font-weight:600; }
.advanced-controls-body { display:grid;gap:14px;padding:0 14px 14px; }
.advanced-controls-body .card { box-shadow:none; }
@keyframes governor-skeleton {
  100% { transform:translateX(100%); }
}
@media (max-width:1100px){.kpis{grid-template-columns:repeat(2,minmax(0,1fr))}.middle,.bottom{grid-template-columns:1fr}.config-grid{grid-template-columns:1fr}.profile-grid{grid-template-columns:repeat(2,minmax(0,1fr))}.metric-grid{grid-template-columns:repeat(2,minmax(0,1fr))}.decision-grid{grid-template-columns:repeat(2,minmax(0,1fr))}.decision-flow{grid-template-columns:repeat(3,minmax(0,1fr))}.decision-flow .decision-arrow{display:none}}
@media (max-width:900px){.shell{grid-template-columns:1fr}.sidebar{position:relative;height:auto;display:block}.nav{display:grid;grid-template-columns:repeat(3,1fr);max-height:none;overflow:visible;padding-bottom:0}.nav-label{display:none}.sidebar-foot{display:none}.main{min-width:0;padding:18px}.kpis{grid-template-columns:1fr 1fr}.card{overflow:hidden}.toolbar{align-items:flex-start}.toolbar-actions{flex-wrap:wrap}.profile-grid{grid-template-columns:1fr}.metric-grid{grid-template-columns:1fr}.decision-grid{grid-template-columns:1fr 1fr}.decision-flow{grid-template-columns:1fr}.decision-breakdown{grid-template-columns:1fr}.chat-layout{grid-template-columns:1fr}.chat-meta{order:-1}.chat-panel{height:calc(100vh - 280px)}.topbar{gap:12px}.time-window{display:none}.table-wrap table{min-width:680px}}
@media (max-width:480px){.kpis{grid-template-columns:1fr}.topbar{align-items:flex-start}.nav{grid-template-columns:repeat(2,1fr)}.toolbar{flex-direction:column}.search{width:100%}.detail-grid{grid-template-columns:1fr}.detail-drawer{width:100vw}.live{display:none}.chat-layout{min-height:0}.chat-meta{display:none}.chat-panel{height:calc(100vh - 240px)}.chat-input-row{grid-template-columns:minmax(0,1fr) 74px}.send-button{min-width:74px}}
@media (max-width:900px){body.chat-active .sidebar{position:sticky;top:0;z-index:var(--z-sidebar);height:64px;padding:8px 12px;align-items:center}body.chat-active .brand{display:none}body.chat-active .sidebar-foot{display:none}body.chat-active .topbar{display:none}body.chat-active .nav{grid-template-columns:repeat(4,minmax(0,1fr));width:100%;padding:0}body.chat-active .nav button{padding:8px 4px;text-align:center;font-size:11px;white-space:nowrap}body.chat-active .nav button .nav-icon{display:none}body.chat-active .main{padding:8px 12px 12px}body.chat-active .chat-layout{height:calc(100dvh - 84px);min-height:0}body.chat-active .chat-panel{height:100%}body.chat-active .chat-messages{min-height:0}body.chat-active .chat-composer{padding-top:8px}}
@media (max-width:480px){body.chat-active .chat-panel{height:calc(100dvh - 84px)}body.chat-active .chat-profile-options{padding:6px 8px}}
@media (max-width:480px){
  .nav button,.filter-button,.icon-button,.sort-button,.row-link,.profile-button,.search,
  .time-window select,.model-select,.send-button {
    min-height:44px;
  }
  body.chat-active .nav button { min-height:44px; }
  .icon-button:active,.filter-button:active,.nav button:active,.send-button:active {
    transform:translateY(1px);
  }
}
@media (forced-colors: active){
  body,.sidebar,.card,.detail-drawer,.toast,.chat-panel,.chat-meta,.advanced-controls,
  .profile-card,.detail-stat,.decision-node,.graph-node,.attempt,.failure,
  .search,.model-select,.chat-textarea,.time-window select {
    background:Canvas;
    color:CanvasText;
    border:1px solid CanvasText;
  }
  .nav button,.filter-button,.icon-button,.profile-button,.send-button,.row-link,
  .sort-button,.advanced-controls summary {
    background:ButtonFace;
    color:ButtonText;
    border:1px solid ButtonText;
  }
  .nav button.active,.nav button[aria-selected="true"],.filter-button.active,
  .filter-button[aria-pressed="true"],.profile-button.active,
  [aria-current="page"],[aria-selected="true"] {
    background:Highlight;
    color:HighlightText;
    border:2px solid Highlight;
  }
  :where(a,button,input,select,textarea,[role="button"],[tabindex]):focus-visible {
    outline:3px solid Highlight;
    outline-offset:3px;
  }
  button:disabled,input:disabled,select:disabled,textarea:disabled,[aria-disabled="true"] {
    color:GrayText;
    border-color:GrayText;
  }
  .badge,.legend i,.status-dot,.kpi-icon,.brand-mark {
    border:1px solid CanvasText;
  }
  .health-ring {
    background:none;
    border:2px solid CanvasText;
  }
  .health-ring:before { background:Canvas; }
  .bar,.breakdown-bar,.skeleton { border:1px solid CanvasText; }
  .skeleton::after { display:none; }
  .detail-drawer::backdrop { background:Canvas;opacity:.85; }
}
@media (prefers-reduced-motion: reduce){
  *,*::before,*::after{
    scroll-behavior:auto!important;
    animation-duration:.01ms!important;
    animation-iteration-count:1!important;
    transition-duration:.01ms!important;
  }
  .detail-drawer { transition:none; }
  .skeleton::after { animation:none;transform:none; }
}
[data-theme="dark"] .chat-image-preview img {
  filter:brightness(.92);
  border:1px solid var(--border);
}
</style>
</head>
<body>
<a class="skip-link" href="#main-content">Skip to main content</a>
<div class="shell">
<aside class="sidebar">
  <div class="brand"><div class="brand-mark">G</div><div><strong>Governor</strong><span>Model routing</span></div></div>
  <nav class="nav" aria-label="Governor dashboard" role="tablist" aria-orientation="vertical">
    <div class="nav-label">Monitor</div>
    <button class="active" id="tab-overview" role="tab" aria-label="Overview" aria-selected="true" tabindex="0" aria-controls="view-overview" data-tab="overview"><span class="nav-icon" aria-hidden="true">⌂</span>Overview</button>
    <button id="tab-models" role="tab" aria-label="Models" aria-selected="false" tabindex="-1" aria-controls="view-models" data-tab="models"><span class="nav-icon" aria-hidden="true">◫</span>Models</button>
    <button id="tab-routes" role="tab" aria-label="Routes" aria-selected="false" tabindex="-1" aria-controls="view-routes" data-tab="routes"><span class="nav-icon" aria-hidden="true">↗</span>Routes</button>
    <button id="tab-requests" role="tab" aria-label="Requests" aria-selected="false" tabindex="-1" aria-controls="view-requests" data-tab="requests"><span class="nav-icon" aria-hidden="true">≡</span>Requests</button>
    <button id="tab-decisions" role="tab" aria-label="Decisions" aria-selected="false" tabindex="-1" aria-controls="view-decisions" data-tab="decisions"><span class="nav-icon" aria-hidden="true">◇</span>Decisions</button>
    <button id="tab-chat" role="tab" aria-label="Chat" aria-selected="false" tabindex="-1" aria-controls="view-chat" data-tab="chat"><span class="nav-icon" aria-hidden="true">✦</span>Chat</button>
    <div class="nav-label">Manage</div>
    <button id="tab-metrics" role="tab" aria-label="Metrics" aria-selected="false" tabindex="-1" aria-controls="view-metrics" data-tab="metrics"><span class="nav-icon" aria-hidden="true">⌁</span>Metrics</button>
    <button id="tab-settings" role="tab" aria-label="Settings" aria-selected="false" tabindex="-1" aria-controls="view-settings" data-tab="settings"><span class="nav-icon" aria-hidden="true">⚙</span>Settings</button>
  </nav>
  <div class="sidebar-foot"><div class="status-pill"><i class="status-dot"></i><span id="upstream-short">Upstream: checking...</span></div></div>
</aside>
<main class="main" id="main-content" tabindex="-1">
  <header class="topbar">
    <div><h1 id="page-title">System overview</h1><p id="subtitle">Live routing and model health telemetry</p></div>
    <div class="toolbar-actions">
      <button class="icon-button" id="theme-toggle" type="button" aria-label="Switch theme" aria-pressed="false">Theme</button>
      <label class="time-window">Window
        <select id="time-window" aria-label="Telemetry time window">
          <option value="15m">Last 15m</option>
          <option value="1h" selected>Last 1h</option>
          <option value="24h">Last 24h</option>
        </select>
      </label>
      <button class="icon-button" id="refresh-page" type="button">↻ Refresh</button>
      <div class="live"><i class="status-dot"></i><span id="live-label">LIVE · 30s</span></div>
    </div>
  </header>
  <section id="view-overview" class="view active" role="tabpanel" aria-labelledby="tab-overview" aria-hidden="false">
  <section class="grid kpis">
    <article class="card kpi"><div class="kpi-head"><span>Catalog models</span><div class="kpi-icon">◫</div></div><div class="kpi-value" id="catalog-size">{catalog_count}</div><div class="kpi-sub" id="chat-count">{chat_count} chat models</div></article>
    <article class="card kpi"><div class="kpi-head"><span>Healthy models</span><div class="kpi-icon">✓</div></div><div class="kpi-value" id="healthy-count">{healthy_initial}</div><div class="kpi-sub" id="healthy-sub">{healthy_initial} of {total_initial} candidates</div></article>
    <article class="card kpi"><div class="kpi-head"><span>Route decisions</span><div class="kpi-icon">↗</div></div><div class="kpi-value" id="requests-count">—</div><div class="kpi-sub">Prometheus observations</div></article>
    <article class="card kpi"><div class="kpi-head"><span>Redis state</span><div class="kpi-icon">◆</div></div><div class="kpi-value" id="redis-state">{redis_initial}</div><div class="kpi-sub" id="redis-sub">hot state connected</div></article>
  </section>
  <article class="card" id="governor-alert-status" style="margin-top:14px">
    <div class="card-head"><h2>Operational alerts</h2><span class="muted" id="alert-status-count" aria-live="polite">Checking...</span></div>
    <div class="kv-list" id="governor-alert-list" role="status" aria-live="polite" aria-busy="true"><div class="skeleton" aria-hidden="true"></div><div class="skeleton skeleton-line" aria-hidden="true"></div></div>
  </article>
  <section class="grid middle">
    <article class="card"><div class="card-head"><h2>Request activity</h2><span class="muted">prometheus</span></div><div class="chart-wrap"><canvas id="activityChart"></canvas></div></article>
    <article class="card"><div class="card-head"><h2>Model health</h2><span class="muted">current</span></div><div class="health-ring" id="health-ring"><div class="ring-value"><strong id="health-total">{total_initial}</strong><span class="muted">models</span></div></div><div class="legend"><span><i style="background:var(--green)"></i><b id="healthy-pct">{round(healthy_initial/total_initial*100)}%</b> healthy</span><span><i style="background:var(--amber)"></i><b id="degraded-pct">{round(degraded_initial/total_initial*100)}%</b> degraded</span><span><i style="background:var(--red)"></i><b id="failed-pct">{round(failed_initial/total_initial*100)}%</b> failed</span></div></article>
  </section>
  <section class="grid bottom">
    <article class="card"><div class="card-head"><h2>Routing leaderboard</h2><span class="muted">ranked by profile</span></div><div class="table-wrap"><table><thead><tr><th>Model</th><th>Profile</th><th>Health</th><th>Prior</th><th>Signal</th></tr></thead>    <tbody id="leaderboard">{leaderboard_initial}</tbody></table></div></article>
    <article class="card"><div class="card-head"><h2>Recent failures</h2><span class="muted">routes</span></div><div class="failure-list" id="failures"><div class="error-empty">No route failures recorded</div></div></article>
  </section>
  </section>
  <section id="view-models" class="view" role="tabpanel" aria-labelledby="tab-models" aria-label="Model pool" aria-hidden="true" inert>
    <div class="toolbar">
      <input class="search" id="model-search" type="search" autocomplete="off" inputmode="search" enterkeyhint="search" spellcheck="false" placeholder="Search model, provider, or health" aria-label="Search models">
      <div class="toolbar-actions" id="model-filters">
        <button class="filter-button active" type="button" data-health="all" aria-pressed="true">All</button>
        <button class="filter-button" type="button" data-health="healthy" aria-pressed="false">Healthy</button>
        <button class="filter-button" type="button" data-health="open" aria-pressed="false">Degraded</button>
        <button class="filter-button" type="button" data-health="excluded" aria-pressed="false">Excluded</button>
      </div>
    </div>
    <article class="card" id="catalog-reconciliation" style="margin-bottom:14px">
      <div class="card-head"><h2>Catalog reconciliation</h2><span class="muted" id="catalog-reconciliation-updated">Loading...</span></div>
      <div class="kv-list" id="catalog-reconciliation-summary" aria-busy="true"><div class="skeleton skeleton-line" aria-hidden="true"></div><div class="skeleton skeleton-line" aria-hidden="true"></div></div>
    </article>
    <article class="card">
      <div class="card-head"><h2>Routing model pool</h2><span class="muted" id="model-count">Loading...</span></div>
      <div class="table-wrap"><table>
        <thead><tr>
          <th data-sort-header="id" aria-sort="none"><button class="sort-button" type="button" data-sort="id">Model <span class="sort-indicator"></span></button></th>
          <th data-sort-header="provider" aria-sort="none"><button class="sort-button" type="button" data-sort="provider">Provider <span class="sort-indicator"></span></button></th>
          <th data-sort-header="health" aria-sort="none"><button class="sort-button" type="button" data-sort="health">Health <span class="sort-indicator"></span></button></th>
          <th data-sort-header="prior" aria-sort="none"><button class="sort-button" type="button" data-sort="prior">Prior <span class="sort-indicator"></span></button></th>
          <th data-sort-header="tools" aria-sort="none"><button class="sort-button" type="button" data-sort="tools">Tools <span class="sort-indicator"></span></button></th>
          <th data-sort-header="vision" aria-sort="none"><button class="sort-button" type="button" data-sort="vision">Vision <span class="sort-indicator"></span></button></th>
          <th>Actions</th>
        </tr></thead>
        <tbody id="model-table" aria-busy="true">
          <tr><td colspan="7"><div class="skeleton skeleton-row" aria-hidden="true"></div></td></tr>
          <tr><td colspan="7"><div class="skeleton skeleton-row" aria-hidden="true"></div></td></tr>
          <tr><td colspan="7"><div class="skeleton skeleton-row" aria-hidden="true"></div></td></tr>
          <tr><td colspan="7"><div class="skeleton skeleton-row" aria-hidden="true"></div></td></tr>
        </tbody>
      </table></div>
    </article>
  </section>
  <section id="view-routes" class="view" role="tabpanel" aria-labelledby="tab-routes" aria-label="Route history" aria-hidden="true" inert>
    <div class="toolbar">
      <span class="muted" id="route-count">Loading routes...</span>
      <button class="icon-button" id="refresh-routes" type="button">Refresh</button>
    </div>
    <article class="card">
      <div class="card-head"><h2>Recent route decisions</h2><span class="muted">in-memory this process</span></div>
      <div class="table-wrap"><table class="routes-table">
        <thead><tr><th>Route ID</th><th>Profile</th><th>Selected model</th><th>Leg status</th><th>Outcome</th></tr></thead>
        <tbody id="route-table"><tr><td colspan="5" class="empty-state">No route decisions recorded</td></tr></tbody>
      </table></div>
    </article>
  </section>
  <section id="view-requests" class="view" role="tabpanel" aria-labelledby="tab-requests" aria-label="Request logs" aria-hidden="true" inert>
    <div class="request-toolbar toolbar">
      <input class="search" id="request-search" type="search" autocomplete="off" inputmode="search" enterkeyhint="search" spellcheck="false" placeholder="Search route, profile, model, or status" aria-label="Search requests">
      <select class="time-window" id="request-profile" aria-label="Filter request profile">
        <option value="all">All profiles</option>
        <option value="coder">coder</option>
        <option value="coder-high">coder-high</option>
        <option value="vision">vision</option>
      </select>
      <span class="data-freshness" id="request-freshness">Live in-process data</span>
    </div>
    <article class="card">
      <div class="card-head"><h2>Request log</h2><span class="muted" id="request-count">Loading requests...</span></div>
      <div class="table-wrap"><table class="routes-table">
        <thead><tr><th>Time</th><th>Route ID</th><th>Profile</th><th>Selected model</th><th>Attempts</th><th>Outcome</th></tr></thead>
        <tbody id="request-table"><tr><td colspan="6" class="empty-state">No request records in this process</td></tr></tbody>
      </table></div>
    </article>
  </section>
  <section id="view-metrics" class="view" role="tabpanel" aria-labelledby="tab-metrics" aria-label="Prometheus metrics" aria-hidden="true" inert>
    <div class="toolbar">
      <span class="muted">Prometheus-backed route and model telemetry</span>
      <button class="icon-button" id="refresh-metrics" type="button">Refresh</button>
    </div>
    <div class="metric-grid" id="metric-grid">
      <article class="card metric-card"><h2>Requests</h2><div class="metric-value" id="metric-request-total">—</div><div class="metric-sample">Governor request outcomes</div></article>
      <article class="card metric-card"><h2>Fallbacks</h2><div class="metric-value" id="metric-fallback-total">—</div><div class="metric-sample">Fallback count</div></article>
      <article class="card metric-card"><h2>Healthy candidates</h2><div class="metric-value" id="metric-health-total">—</div><div class="metric-sample">Current coder profile</div></article>
    </div>
    <article class="card" style="margin-top:14px">
      <div class="card-head"><h2>Metric breakdown</h2><span class="muted" id="metric-freshness">Waiting for scrape</span></div>
      <div class="table-wrap"><table>
        <thead><tr><th>Metric</th><th>Labels</th><th>Value</th><th>Status</th></tr></thead>
        <tbody id="metric-table" aria-busy="true">
          <tr><td colspan="4"><div class="skeleton skeleton-row" aria-hidden="true"></div></td></tr>
          <tr><td colspan="4"><div class="skeleton skeleton-row" aria-hidden="true"></div></td></tr>
          <tr><td colspan="4"><div class="skeleton skeleton-row" aria-hidden="true"></div></td></tr>
          <tr><td colspan="4"><div class="skeleton skeleton-row" aria-hidden="true"></div></td></tr>
        </tbody>
      </table></div>
    </article>
  </section>
  <section id="view-chat" class="view" role="tabpanel" aria-labelledby="tab-chat" aria-label="Chat test console" aria-hidden="true" inert>
    <div class="chat-layout">
      <article class="card chat-panel">
        <div class="chat-messages" id="chat-messages" aria-live="polite" aria-label="Chat transcript">
          <div class="chat-empty" id="chat-empty"><strong>Test a Governor profile</strong>Choose coder, coder-high, vision, text2image, systemone, agent, research, long-context, reasoning, or document and send a prompt.</div>
        </div>
        <div class="chat-composer">
          <div class="chat-toolbar">
            <label class="profile-picker" id="chat-profile" aria-label="Governor model">
              <span class="muted">Model</span>
              <select class="model-select" id="chat-model-select" aria-label="Governor model">
                <option value="coder" selected>coder</option>
              </select>
            </label>
            <label class="stream-control"><input id="chat-stream-toggle" type="checkbox" checked> Stream</label>
          </div>
          <div class="chat-profile-options" id="chat-systemone-panel" hidden>
            <label for="chat-systemone-questions" class="muted">System One questions (JSON)</label>
            <textarea class="chat-textarea" id="chat-systemone-questions" rows="3" required autocomplete="off" inputmode="text" enterkeyhint="done" spellcheck="false" aria-describedby="chat-systemone-error" aria-label="System One questions JSON">{"sentiment":{"type":"choice","instructions":"Choose the sentiment.","criteria":{"positive":"positive text","negative":"negative text"}}}</textarea>
            <span class="field-error" id="chat-systemone-error" role="alert" hidden>Enter valid JSON for System One questions.</span>
          </div>
          <div class="chat-profile-options" id="chat-text2image-panel" hidden>
            <span class="muted">Text-to-image · image output models · generated previews</span>
          </div>
          <div class="chat-profile-options" id="chat-agent-panel" hidden>
            <span class="muted">Agent · tool-calling chat models · preserve tool state across fallbacks</span>
          </div>
          <div class="chat-profile-options" id="chat-research-panel" hidden>
            <span class="muted">Research · search-capable chat models · source-aware synthesis</span>
          </div>
          <div class="chat-profile-options" id="chat-long-context-panel" hidden>
            <span class="muted">Long context · 1M-token-plus chat models · repositories and transcripts</span>
          </div>
          <div class="chat-profile-options" id="chat-reasoning-panel" hidden>
            <span class="muted">Reasoning · reasoning-capable chat models · math, planning, and analysis</span>
          </div>
          <div class="chat-profile-options" id="chat-document-panel" hidden>
            <span class="muted">Document · PDF-capable chat models · extraction and document analysis</span>
          </div>
          <div class="chat-image-preview" id="chat-image-preview" hidden aria-label="Generated image preview"></div>
          <div class="chat-input-row">
            <label for="chat-prompt" class="sr-only">Chat prompt</label>
            <textarea class="chat-textarea" id="chat-prompt" rows="2" required autocomplete="off" inputmode="text" enterkeyhint="send" spellcheck="true" aria-describedby="chat-prompt-error" aria-label="Chat prompt" placeholder="Message a Governor profile..."></textarea>
            <button class="send-button" id="chat-send" type="button">Send</button>
          </div>
          <span class="field-error" id="chat-prompt-error" role="alert" hidden>Enter a prompt before sending.</span>
        </div>
      </article>
      <aside class="card chat-meta" aria-label="Current upstream response metadata">
        <div class="card-head"><h2>Response route</h2><span class="muted" id="chat-status" role="status" aria-live="polite">Ready</span></div>
        <div class="chat-meta-card">
          <div class="chat-meta-row"><span>Governor profile</span><strong id="chat-profile-value">coder</strong></div>
          <div class="chat-meta-row"><span>Upstream 9Router model</span><strong id="chat-upstream-model">Waiting</strong></div>
          <div class="chat-meta-row"><span>Route ID</span><strong id="chat-route-id">Waiting</strong></div>
          <div class="chat-meta-row"><span>Fallbacks</span><strong id="chat-fallbacks">—</strong></div>
          <div class="chat-meta-row"><span>Reason</span><strong id="chat-reason">—</strong></div>
        </div>
      </aside>
    </div>
  </section>
  <section id="view-decisions" class="view" role="tabpanel" aria-labelledby="tab-decisions" aria-label="System One decisions" aria-hidden="true" inert>
    <div class="toolbar">
      <span class="muted">Live in-process decision telemetry</span>
      <button class="icon-button" id="refresh-decisions" type="button">Refresh</button>
    </div>
    <div class="decision-grid">
      <article class="card kpi"><div class="kpi-head"><span>Decisions</span><div class="kpi-icon">◇</div></div><div class="kpi-value" id="decision-count">0</div><div class="kpi-sub">captured traces</div></article>
      <article class="card kpi"><div class="kpi-head"><span>Cache hit</span><div class="kpi-icon">◫</div></div><div class="kpi-value" id="decision-cache-hit">—</div><div class="kpi-sub">Redis decision cache</div></article>
      <article class="card kpi"><div class="kpi-head"><span>Timeout</span><div class="kpi-icon">◷</div></div><div class="kpi-value" id="decision-timeout">—</div><div class="kpi-sub">1.2s configured budget</div></article>
      <article class="card kpi"><div class="kpi-head"><span>Avg duration</span><div class="kpi-icon">↗</div></div><div class="kpi-value" id="decision-duration">—</div><div class="kpi-sub">recent live decisions</div></article>
    </div>
    <article class="card" style="margin-bottom:14px">
      <div class="card-head"><h2>Decision pipeline</h2><span class="muted">request to upstream</span></div>
      <div class="decision-flow">
        <div class="decision-node"><strong>Request features</strong><span>profile · tools · vision · tokens</span></div>
        <div class="decision-arrow">→</div>
        <div class="decision-node"><strong>Decision cache</strong><span id="decision-flow-cache">Redis cache</span></div>
        <div class="decision-arrow">→</div>
        <div class="decision-node"><strong>System One chain</strong><span id="decision-flow-chain">Jev / Clef / heuristic</span></div>
        <div class="decision-arrow">→</div>
        <div class="decision-node"><strong>Route & upstream</strong><span id="decision-flow-route">rank · pin · fallbacks</span></div>
      </div>
    </article>
    <article class="card" style="margin-bottom:14px">
      <div class="card-head"><h2>Decision call graph</h2><span class="muted">real route traces</span></div>
      <div id="decision-graph" class="decision-graph" aria-live="polite">
        <div class="empty-state">No route graph evidence</div>
      </div>
    </article>
    <article class="card" style="margin-bottom:14px">
      <div class="card-head"><h2>Representative replay</h2><span class="muted">bounded held-out tasks</span></div>
      <div class="toolbar">
        <label for="replay-models" class="sr-only">Replay model IDs</label>
        <input class="search" id="replay-models" type="search" required autocomplete="off" inputmode="text" enterkeyhint="search" spellcheck="false" placeholder="Comma-separated upstream model IDs" aria-label="Replay model IDs">
        <span class="field-error" id="replay-models-error" role="alert" hidden>Enter at least one upstream model ID.</span>
        <button class="icon-button" id="replay-run" type="button">Queue & run</button>
        <button class="icon-button" id="replay-cancel" type="button">Cancel latest</button>
      </div>
      <div id="replay-status" class="kv-list" role="status" aria-live="polite"><div class="empty-state">No replay runs</div></div>
    </article>
    <details class="advanced-controls">
      <summary>Advanced routing controls <span>experiments · controls · secrets · cost</span></summary>
      <div class="advanced-controls-body">
    <article class="card" style="margin-bottom:14px">
      <div class="card-head"><h2>Routing experiment</h2><span class="muted">shadow/canary/rollback</span></div>
      <div class="toolbar">
        <button class="icon-button" id="experiment-shadow" type="button">Enable shadow</button>
        <button class="icon-button" id="experiment-canary" type="button">Enable 10% canary</button>
        <button class="icon-button" id="experiment-canary-approve" type="button">Approve stage</button>
        <button class="icon-button" id="experiment-canary-advance" type="button">Advance stage</button>
        <button class="icon-button" id="experiment-rollback" type="button">Rollback</button>
      </div>
      <div id="experiment-status" class="kv-list" role="status" aria-live="polite"><div class="empty-state">Loading experiment status</div></div>
       <div class="card-head" style="margin-top:14px"><h2>Shadow evidence</h2><span class="muted">off-path candidate calls</span></div>
       <div id="shadow-evidence-status" class="kv-list"><div class="empty-state">No shadow evidence</div></div>
    </article>
    <article class="card" style="margin-bottom:14px">
      <div class="card-head"><h2>Profile controls</h2><span class="muted">maintenance · kill switch · rollback</span></div>
      <div class="toolbar">
        <button class="icon-button" id="control-maintenance" type="button">Enable maintenance</button>
        <button class="icon-button" id="control-kill" type="button">Enable kill switch</button>
        <button class="icon-button" id="control-disable-coder" type="button">Disable coder</button>
        <button class="icon-button" id="control-enable-coder" type="button">Enable coder</button>
        <button class="icon-button" id="control-rollback" type="button">Rollback controls</button>
      </div>
      <div id="profile-control-status" class="kv-list" role="status" aria-live="polite"><div class="empty-state">Loading profile controls</div></div>
    </article>
    <article class="card" style="margin-bottom:14px">
      <div class="card-head"><h2>Secret lifecycle</h2><span class="muted">references · fingerprints · credential tests</span></div>
      <div class="toolbar">
        <button class="icon-button" id="secret-test-upstream" type="button">Test upstream credential</button>
      </div>
      <div id="secret-lifecycle-status" class="kv-list" role="status" aria-live="polite"><div class="empty-state">Loading secret lifecycle</div></div>
    </article>
    <article class="card" style="margin-bottom:14px">
      <div class="card-head"><h2>Decision calibration</h2><span class="muted">labeled evidence only</span></div>
      <div id="calibration-status" class="kv-list"><div class="empty-state">No labeled evidence</div></div>
    </article>
    <article class="card" style="margin-bottom:14px">
      <div class="card-head"><h2>Score recalibration</h2><span class="muted">sample confidence and versions</span></div>
      <div id="score-status" class="kv-list"><div class="empty-state">No recalibration evidence</div></div>
    </article>
    <article class="card" style="margin-bottom:14px">
      <div class="card-head"><h2>Price, quota and spend</h2><span class="muted">verified metadata only</span></div>
      <div id="cost-status" class="kv-list" role="status" aria-live="polite"><div class="empty-state">No cost metadata</div></div>
    </article>
      </div>
    </details>
    <div class="decision-breakdown">
      <article class="card"><div class="card-head"><h2>Sources</h2><span class="muted">Jev · Clef · cache · heuristic</span></div><div class="breakdown-list" id="decision-source-breakdown"><div class="empty-state">No decisions recorded</div></div></article>
      <article class="card"><div class="card-head"><h2>Task types</h2><span class="muted">classified work</span></div><div class="breakdown-list" id="decision-task-breakdown"><div class="empty-state">No decisions recorded</div></div></article>
    </div>
    <article class="card" style="margin-top:14px">
      <div class="card-head"><h2>Recent decision traces</h2><span class="muted">in-process</span></div>
      <div class="table-wrap"><table class="routes-table">
        <thead><tr><th>Route ID</th><th>Mode</th><th>Source</th><th>Task</th><th>Complexity</th><th>Confidence</th><th>Cache</th><th>Duration</th></tr></thead>
        <tbody id="decision-trace-table"><tr><td colspan="8" class="empty-state">No System One decisions recorded</td></tr></tbody>
      </table></div>
    </article>
  </section>
  <section id="view-settings" class="view" role="tabpanel" aria-labelledby="tab-settings" aria-label="Governor settings" aria-hidden="true" inert>
    <div class="toolbar">
      <span class="muted">Read-only runtime configuration</span>
      <button class="icon-button" id="refresh-config" type="button">Refresh</button>
    </div>
    <h2 class="section-heading">Runtime configuration</h2>
    <div class="config-grid" id="config-grid" aria-busy="true"><article class="card"><div class="skeleton skeleton-line" aria-hidden="true"></div><div class="skeleton skeleton-line" aria-hidden="true"></div><div class="skeleton skeleton-line" aria-hidden="true"></div></article></div>
    <article class="card" id="storage-retention-status" style="margin-top:14px">
      <div class="card-head"><h2>Storage retention</h2><span class="muted" id="storage-retention-updated">Loading...</span></div>
      <div class="kv-list" id="storage-retention-summary" aria-busy="true"><div class="skeleton skeleton-line" aria-hidden="true"></div><div class="skeleton skeleton-line" aria-hidden="true"></div></div>
    </article>
  </section>
</main>
<dialog class="detail-drawer" id="detail-drawer" aria-modal="true" aria-label="Model details">
  <div class="drawer-head"><div><h2 id="detail-title">Model details</h2><span class="muted" id="detail-subtitle"></span></div><button class="icon-button" id="close-detail" type="button" aria-label="Close model details">Close</button></div>
  <div id="detail-content"></div>
</dialog>
<dialog class="detail-drawer" id="route-drawer" aria-modal="true" aria-label="Route details">
  <div class="drawer-head"><div><h2 id="route-detail-title">Route details</h2><span class="muted" id="route-detail-subtitle"></span></div><button class="icon-button" id="close-route" type="button" aria-label="Close route details">Close</button></div>
  <div id="route-detail-content"></div>
</dialog>
<div class="toast-region" id="toast-region" role="status" aria-live="polite" aria-atomic="false"></div>
</div>
<script>
const state={chart:null,profile:"coder"};
function applyTheme(theme){
  const next=theme==="light"?"light":"dark";
  document.documentElement.dataset.theme=next;
  document.documentElement.style.colorScheme=next;
  try{localStorage.setItem("governor-theme",next)}catch(e){}
  const toggle=document.getElementById("theme-toggle");
  if(toggle){
    const target=next==="dark"?"light":"dark";
    toggle.textContent=target==="light"?"Light":"Dark";
    toggle.setAttribute("aria-label","Switch to "+target+" theme");
    toggle.setAttribute("aria-pressed",next==="dark"?"true":"false");
  }
}
function initTheme(){
  let saved="";
  try{saved=localStorage.getItem("governor-theme")||""}catch(e){}
  applyTheme(saved||(matchMedia("(prefers-color-scheme: light)").matches?"light":"dark"));
}
function showToast(message,kind){
  const region=document.getElementById("toast-region");
  if(!region)return;
  const toast=document.createElement("div");
  toast.className="toast"+(kind==="error"?" error":"");
  toast.textContent=message;
  region.appendChild(toast);
  setTimeout(()=>toast.remove(),5000);
}
async function getJson(path){const r=await fetch(path,{cache:"no-store"});if(!r.ok)throw new Error(path+" "+r.status);return r.json()}
async function refresh(){
  const refreshButton=document.getElementById("refresh-page");
  if(refreshButton){refreshButton.disabled=true;refreshButton.setAttribute("aria-busy","true");refreshButton.textContent="Refreshing";}
  try{
    const [upstream, ranked, routes, health, alertStatus, capabilityStatus] = await Promise.all([
      getJson("/governor/upstream"),
      getJson("/governor/models?profile=coder&task_type=debug"),
      getJson("/governor/routes"),
      fetch("/metrics",{cache:"no-store"}).then(r=>{
        if(!r.ok) throw new Error("metrics "+r.status);
        return r.text();
      }),
      getJson("/governor/alerts/status"),
      getJson("/governor/capabilities")
    ]);
    document.getElementById("catalog-size").textContent=upstream.catalog_size;
    document.getElementById("chat-count").textContent=(upstream.class_counts.chat||0)+" chat models";
    document.getElementById("redis-state").textContent=upstream.redis==="ok"?"Online":"Degraded";
    document.getElementById("redis-sub").textContent=upstream.redis==="ok"?"hot state connected":"in-memory fallback";
    document.getElementById("upstream-short").textContent=upstream.redis==="ok"?"All systems operational":"Redis degraded";
    const activeAlerts=(alertStatus.alerts||[]).filter(alert=>alert.active);
    document.getElementById("alert-status-count").textContent=activeAlerts.length+" active";
    document.getElementById("governor-alert-list").innerHTML=activeAlerts.length?activeAlerts.map(alert=>`<div class="kv-row"><span>${escapeHtml(alert.name)} · ${escapeHtml(alert.severity)}</span><strong>${escapeHtml(alert.detail)}</strong></div>`).join(""):'<div class="empty-state">No active operational alerts</div>';
    const requestMatch=[...health.matchAll(/governor_requests_total\\{[^}]*\\} ([0-9.]+)/g)];
    const requestTotal=requestMatch.reduce((sum,m)=>sum+Number(m[1]),0);
    document.getElementById("requests-count").textContent=requestTotal>=1000?(requestTotal/1000).toFixed(1)+"k":String(requestTotal);
    const counts={healthy:0,degraded:0,open:0,cooldown:0,dead:0,excluded:0,unknown:0,half_open:0};
    ranked.forEach(m=>{counts[m.health]=(counts[m.health]||0)+1});
    const total=ranked.length||1;
    const healthy=counts.healthy||0;
    const degraded=(counts.degraded||0)+(counts.open||0)+(counts.half_open||0)+(counts.cooldown||0);
    const failed=(counts.dead||0)+(counts.excluded||0);
    document.getElementById("healthy-count").textContent=healthy;
    document.getElementById("healthy-sub").textContent=healthy+" of "+ranked.length+" candidates";
    document.getElementById("health-total").textContent=total;
    document.getElementById("healthy-pct").textContent=Math.round(healthy/total*100)+"%";
    document.getElementById("degraded-pct").textContent=Math.round(degraded/total*100)+"%";
    document.getElementById("failed-pct").textContent=Math.round(failed/total*100)+"%";
    const ring=document.getElementById("health-ring");
    const healthyDeg=Math.round(healthy/total*100);
    const degradedDeg=Math.round(degraded/total*100);
    ring.style.setProperty("--healthy",healthyDeg+"%");
    ring.style.setProperty("--degraded",(healthyDeg+degradedDeg)+"%");
    const tbody=document.getElementById("leaderboard");
    tbody.innerHTML=ranked.slice(0,12).map((m,i)=>{
      const pct=Math.round((m.prior||0)*100);
      return `<tr><td class="model">${m.id}</td><td>${m.provider}</td><td><span class="badge ${m.health}">${m.health}</span></td><td>${pct}%</td><td><div class="bar"><span style="width:${pct}%"></span></div></td></tr>`;
    }).join("");
    const failedRoutes=(routes||[]).filter(route=>(route.legs||[]).some(leg=>leg.ok===false)).slice(0,8);
    const failures=document.getElementById("failures");
    failures.innerHTML=failedRoutes.length?failedRoutes.map(route=>{
      const legs=route.legs||[];
      const failedLeg=legs.find(leg=>leg.ok===false)||{};
      const profile=failedLeg.profile||"unknown";
      const model=failedLeg.model_id||"unknown";
      const reason=failedLeg.status||failedLeg.failure||"failed";
      return `<div class="failure"><strong>${escapeHtml(profile)} · ${escapeHtml(model)}</strong><div>${escapeHtml(reason)} · route ${escapeHtml(route.route_id)}</div></div>`;
    }).join(""):'<div class="error-empty">No route failures recorded</div>';
    drawActivity(routes);
  }catch(e){
    document.getElementById("upstream-short").textContent="Data unavailable";
    showToast("Dashboard refresh failed","error");
  }finally{
    if(refreshButton){refreshButton.disabled=false;refreshButton.removeAttribute("aria-busy");refreshButton.textContent="↻ Refresh";}
  }
}
function drawActivity(routes){
  const canvas=document.getElementById("activityChart");
  const ctx=canvas.getContext("2d");
  const dpr=window.devicePixelRatio||1;
  const rect=canvas.getBoundingClientRect();
  canvas.width=rect.width*dpr;canvas.height=rect.height*dpr;ctx.scale(dpr,dpr);
  ctx.clearRect(0,0,rect.width,rect.height);
  const styles=getComputedStyle(document.documentElement);
  const gridline=styles.getPropertyValue("--gridline").trim();
  const muted=styles.getPropertyValue("--muted").trim();
  const accent=styles.getPropertyValue("--accent").trim();
  ctx.strokeStyle=gridline;
  ctx.fillStyle=muted;ctx.font="11px sans-serif";
  for(let i=0;i<5;i++){const y=20+i*(rect.height-45)/4;ctx.beginPath();ctx.moveTo(38,y);ctx.lineTo(rect.width-12,y);ctx.stroke()}
  const windowSelect=document.getElementById("time-window");
  const windowValue=windowSelect?.value||"1h";
  const windowSeconds={ "15m":900,"1h":3600,"24h":86400 }[windowValue]||3600;
  const nowSeconds=Math.floor(Date.now()/1000);
  const buckets=Array.from({length:12},()=>0);
  (routes||[]).forEach(route=>{
    const decision=route.decision||{};
    const created=Number(decision.created_at||0);
    if(created>0&&created>=nowSeconds-windowSeconds){
      const elapsed=nowSeconds-created;
      const bucket=Math.min(11,Math.max(0,Math.floor((windowSeconds-elapsed)/windowSeconds*12)));
      buckets[11-bucket]++;
    }
  });
  const max=Math.max(...buckets,1);
  const values=buckets.map(value=>value/max);
  const area=rect.width-50;const base=rect.height-26;
  ctx.beginPath();
  values.forEach((v,i)=>{const x=38+i*(area/(values.length-1));const y=base-v*(rect.height-55);i?ctx.lineTo(x,y):ctx.moveTo(x,y)});
  ctx.lineWidth=2;ctx.strokeStyle=accent;ctx.stroke();
  ctx.lineTo(rect.width-12,base);ctx.lineTo(38,base);ctx.closePath();
  const fillStart=styles.getPropertyValue("--chart-fill-start").trim();
  const fillEnd=styles.getPropertyValue("--chart-fill-end").trim();
  const grad=ctx.createLinearGradient(0,20,0,base);grad.addColorStop(0,fillStart);grad.addColorStop(1,fillEnd);
  ctx.fillStyle=grad;ctx.fill();
  ctx.fillStyle=muted;
  ["-5m","-4m","-3m","-2m","-1m","now"].forEach((label,i)=>ctx.fillText(label,38+i*((rect.width-50)/5),rect.height-8));
}
const tabMeta={
  overview:{title:"System overview",subtitle:"Live routing and model health telemetry"},
  models:{title:"Model pool",subtitle:"Catalog coverage, health, priors, and capabilities"},
  routes:{title:"Route decisions",subtitle:"Recent in-process routing decisions and upstream legs"},
  requests:{title:"Request logs",subtitle:"In-process request records and route outcomes"},
  metrics:{title:"Prometheus metrics",subtitle:"Traffic, fallbacks, health and scrape freshness"},
  decisions:{title:"System One decisions",subtitle:"Classifier chain, cache, task, complexity, and routing trace"},
  chat:{title:"Chat test console",subtitle:"Send prompts to Governor routing profiles"},
  settings:{title:"Runtime settings",subtitle:"Non-secret configuration loaded by Governor"}
};
let modelRows=[];
let modelSort={key:"id",direction:"asc"};
function escapeHtml(value){
  return String(value??"").replace(/[&<>"']/g,char=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"})[char]);
}
function skeletonTableRows(columns,count=4){
  return Array.from({length:count},()=>`<tr><td colspan="${columns}"><div class="skeleton skeleton-row" aria-hidden="true"></div></td></tr>`).join("");
}
function skeletonLines(count=3){
  return Array.from({length:count},()=>'<div class="skeleton skeleton-line" aria-hidden="true"></div>').join("");
}
async function renderModels(){
  const table=document.getElementById("model-table");
  table.setAttribute("aria-busy","true");
  table.innerHTML=skeletonTableRows(7,4);
  try{
    modelRows=await getJson("/governor/models?profile=coder&task_type=debug");
    applyModelFilters();
  }catch(e){
    table.innerHTML='<tr><td colspan="7" class="empty-state">Model pool unavailable</td></tr>';
  }finally{
    table.removeAttribute("aria-busy");
  }
}
function modelSortValue(model,key){
  if(key==="provider")return String(model.provider||"").toLowerCase();
  if(key==="health")return {"healthy":0,"degraded":1,"open":2,"half_open":3,"cooldown":4,"unknown":5,"dead":6,"excluded":7}[model.health]??8;
  if(key==="prior")return Number(model.prior||0);
  if(key==="tools")return model.capabilities?.tools?1:0;
  if(key==="vision")return model.capabilities?.vision?1:0;
  return String(model.id||"").toLowerCase();
}
function applyModelSort(filtered){
  const direction=modelSort.direction==="asc"?1:-1;
  return [...filtered].sort((left,right)=>{
    const a=modelSortValue(left,modelSort.key);
    const b=modelSortValue(right,modelSort.key);
    const comparison=typeof a==="number"&&typeof b==="number"?a-b:String(a).localeCompare(String(b));
    if(comparison!==0)return comparison*direction;
    return String(left.id||"").localeCompare(String(right.id||""));
  });
}
function updateModelSortHeaders(){
  document.querySelectorAll("[data-sort]").forEach(button=>{
    const key=button.dataset.sort;
    const active=key===modelSort.key;
    const indicator=button.querySelector(".sort-indicator");
    const header=button.closest("th");
    button.classList.toggle("active",active);
    if(indicator)indicator.textContent=active?(modelSort.direction==="asc"?"▲":"▼"):"";
    if(header)header.setAttribute("aria-sort",active?(modelSort.direction==="asc"?"ascending":"descending"):"none");
  });
}
function applyModelFilters(){
  const query=(document.getElementById("model-search").value||"").trim().toLowerCase();
  const active=document.querySelector("#model-filters .filter-button.active");
  const filter=active?.dataset.health||"all";
  const filtered=modelRows.filter(m=>{
    const health=filter==="all"||(filter==="excluded"?m.excluded:filter==="open"?["open","degraded","half_open","cooldown"].includes(m.health):m.health===filter);
    const haystack=(m.id+" "+m.provider+" "+m.health).toLowerCase();
    return health&&(!query||haystack.includes(query));
  });
  const sorted=applyModelSort(filtered);
  updateModelSortHeaders();
  document.getElementById("model-count").textContent=sorted.length+" of "+modelRows.length+" candidates";
  document.getElementById("model-table").innerHTML=sorted.length?sorted.map(m=>{
    const pct=Math.round((m.prior||0)*100);
    return `<tr data-model="${escapeHtml(m.id)}"><td class="model-filter"><button class="row-link" type="button" data-detail="${escapeHtml(m.id)}" aria-label="Open details for ${escapeHtml(m.id)}">${escapeHtml(m.id)}</button></td><td>${escapeHtml(m.provider)}</td><td><span class="badge ${escapeHtml(m.health)}">${escapeHtml(m.health)}</span></td><td>${pct}%</td><td>${m.capabilities?.tools?"Yes":"No"}</td><td>${m.capabilities?.vision?"Yes":"No"}</td><td><button class="filter-button" type="button" data-probe="${escapeHtml(m.id)}" aria-label="Run liveness probe for ${escapeHtml(m.id)}">Probe</button> <button class="filter-button" type="button" data-ban="${escapeHtml(m.id)}" aria-label="${m.excluded?"Unban":"Ban"} ${escapeHtml(m.id)}">${m.excluded?"Unban":"Ban"}</button></td></tr>`;
  }).join(""):'<tr><td colspan="7" class="empty-state">No models match these filters</td></tr>';
}
async function probeModel(modelId,button){
  if(!modelId)return;
  button.disabled=true;
  button.setAttribute("aria-busy","true");
  button.textContent="Probing...";
  try{
    const path="/governor/probe/"+encodeURIComponent(modelId);
    const response=await fetch(path,{method:"POST"});
    if(!response.ok)throw new Error(path+" "+response.status);
    showToast("Liveness probe completed");
    await renderModels();
  }catch(e){
    button.disabled=false;
    button.textContent="Retry";
    button.removeAttribute("aria-busy");
    showToast("Liveness probe failed","error");
  }
}
async function toggleBan(modelId,button){
  if(!modelId)return;
  const currentlyUnban=button.textContent==="Unban";
  if(!currentlyUnban&&!window.confirm(`Ban ${modelId} from routing?`))return;
  button.disabled=true;
  button.setAttribute("aria-busy","true");
  button.textContent=currentlyUnban?"Unbanning...":"Banning...";
  try{
    const path=currentlyUnban
      ? "/governor/models/"+encodeURIComponent(modelId)+"/unban"
      : "/governor/models/"+encodeURIComponent(modelId)+"/ban";
    const response=await fetch(path,{method:"POST",headers:{"Content-Type":"application/json"},body:currentlyUnban?undefined:JSON.stringify({reason:"Banned from operations dashboard"})});
    if(!response.ok)throw new Error(path+" "+response.status);
    showToast(currentlyUnban?"Model unbanned":"Model banned");
    await renderModels();
  }catch(e){
    button.disabled=false;
    button.textContent=currentlyUnban?"Unban":"Ban";
    button.removeAttribute("aria-busy");
    showToast("Model ban action failed","error");
  }
}
async function openModelDetail(modelId,trigger){
  const drawer=document.getElementById("detail-drawer");
  openDrawer(drawer,trigger||document.activeElement,"close-detail");
  document.getElementById("detail-title").textContent=modelId;
  document.getElementById("detail-subtitle").textContent="Model details";
  document.getElementById("detail-content").innerHTML='<div class="detail-section" aria-busy="true"><div class="skeleton skeleton-line" aria-hidden="true"></div><div class="skeleton skeleton-line" aria-hidden="true"></div><div class="skeleton skeleton-line" aria-hidden="true"></div></div>';
  try{
    const detail=await getJson("/governor/models/"+encodeURIComponent(modelId));
    const ranked=modelRows.find(item=>item.id===modelId);
    document.getElementById("detail-subtitle").textContent=detail.provider+" · "+detail.cls+" · "+detail.tier;
    document.getElementById("detail-content").innerHTML=`
      <div class="detail-section"><h3>Routing state</h3><div class="detail-grid">
        ${detailStat("Health",detail.health)}
        ${detailStat("Priority prior",ranked?Math.round((ranked.prior||0)*100)+"%":"Unavailable")}
        ${detailStat("Excluded",detail.excluded?"Yes":"No")}
        ${detailStat("Provider",detail.provider)}
      </div></div>
      <div class="detail-section"><h3>Model capacity</h3><div class="detail-grid">
        ${detailStat("Context",formatNumber(detail.context_window)+" tokens")}
        ${detailStat("Max output",detail.max_output?formatNumber(detail.max_output)+" tokens":"Not reported")}
        ${detailStat("Tools",detail.verified.tools===null?"Unverified":detail.verified.tools?"Verified":"No")}
        ${detailStat("Vision",detail.verified.vision===null?"Unverified":detail.verified.vision?"Verified":"No")}
      </div></div>
      <div class="detail-section"><h3>Declared capabilities</h3><div class="detail-grid">
        ${detailStat("Tools declared",detail.declared.tools?"Yes":"No")}
        ${detailStat("Vision declared",detail.declared.vision?"Yes":"No")}
        ${detailStat("Family",detail.family)}
        ${detailStat("Owned by",detail.owned_by||"Unknown")}
      </div></div>`;
  }catch(e){
    document.getElementById("detail-content").innerHTML='<div class="empty-state">Model detail unavailable</div>';
  }
}
function detailStat(label,value){
  return `<div class="detail-stat"><span>${escapeHtml(label)}</span><strong>${escapeHtml(value)}</strong></div>`;
}
function formatNumber(value){
  const number=Number(value);
  return Number.isFinite(number)?number.toLocaleString():String(value??"Unknown");
}
let drawerTrigger=null;
let activeDrawer=null;
let drawerTriggerDetail=null;
let drawerTriggerRoute=null;
let drawerRestoreTarget=null;
function openDrawer(drawer,trigger,closeId){
  drawerTrigger=trigger instanceof HTMLElement?trigger:document.activeElement;
  drawerRestoreTarget=drawerTrigger instanceof HTMLElement?drawerTrigger:null;
  drawerTriggerDetail=drawerTrigger?.dataset?.detail||null;
  drawerTriggerRoute=drawerTrigger?.dataset?.route||null;
  activeDrawer=drawer;
  const restoreTarget=drawerTrigger instanceof HTMLElement?drawerTrigger:null;
  drawer.classList.add("open");
  drawer.setAttribute("aria-hidden","false");
  if(typeof drawer.showModal==="function"&&!drawer.open){
    drawer.showModal();
  }else{
    drawer.setAttribute("open","");
  }
  drawer.oncancel=(event)=>{
    event.preventDefault();
    closeDrawers();
  };
  drawer.addEventListener("keydown",event=>{
    if(event.key==="Escape"){
      event.preventDefault();
      event.stopPropagation();
      closeDrawers();
    }
  });
  drawer.addEventListener("close",()=>{
    const stableDetail=restoreTarget?.dataset?.detail||drawerTriggerDetail||null;
    const stableRoute=restoreTarget?.dataset?.route||drawerTriggerRoute||null;
    let restore=restoreTarget?.isConnected?restoreTarget:null;
    if(!restore&&stableDetail){
      restore=[...document.querySelectorAll("[data-detail]")].find(
        item=>item.dataset.detail===stableDetail,
      )||null;
    }
    if(!restore&&stableRoute){
      restore=[...document.querySelectorAll("[data-route]")].find(
        item=>item.dataset.route===stableRoute,
      )||null;
    }
    if(!restore){
      restore=document.querySelector(".nav button.active")
        ||document.querySelector('.nav button[aria-selected="true"]');
    }
    if(restore){
      restore.focus({preventScroll:true});
      requestAnimationFrame(()=>restore?.focus({preventScroll:true}));
      setTimeout(()=>restore?.focus({preventScroll:true}),100);
      setTimeout(()=>restore?.focus({preventScroll:true}),300);
    }
  },{once:true});
  const sidebar=document.querySelector(".sidebar");
  const main=document.querySelector(".main");
  if(sidebar)sidebar.inert=true;
  if(main)main.inert=true;
  requestAnimationFrame(()=>{
    const close=document.getElementById(closeId);
    if(close)close.focus();
  });
}
function trapDrawerFocus(event){
  if(!activeDrawer||event.key!=="Tab")return;
  const focusable=[...activeDrawer.querySelectorAll('button:not([disabled]),a[href],input:not([disabled]),select:not([disabled]),textarea:not([disabled]),[tabindex]:not([tabindex="-1"])')].filter(el=>el.offsetParent!==null);
  if(!focusable.length)return;
  const first=focusable[0];
  const last=focusable[focusable.length-1];
  if(event.shiftKey&&document.activeElement===first){event.preventDefault();last.focus();}
  else if(!event.shiftKey&&document.activeElement===last){event.preventDefault();first.focus();}
}
function closeDrawers(){
  for(const id of ["detail-drawer","route-drawer"]){
    const drawer=document.getElementById(id);
    drawer.classList.remove("open");
    if(typeof drawer.close==="function"&&drawer.open){
      drawer.close();
    }else{
      drawer.removeAttribute("open");
      drawer.setAttribute("aria-hidden","true");
    }
  }
  const sidebar=document.querySelector(".sidebar");
  const main=document.querySelector(".main");
  if(sidebar)sidebar.inert=false;
  if(main)main.inert=false;
  activeDrawer=null;
  let restore=drawerRestoreTarget?.isConnected?drawerRestoreTarget:null;
  if(!restore&&drawerTriggerDetail){
    restore=[...document.querySelectorAll("[data-detail]")].find(
      item=>item.dataset.detail===drawerTriggerDetail,
    )||null;
  }
  if(!restore&&drawerTriggerRoute){
    restore=[...document.querySelectorAll("[data-route]")].find(
      item=>item.dataset.route===drawerTriggerRoute,
    )||null;
  }
  if(!restore){
    restore=document.querySelector(".nav button.active")
      ||document.querySelector('.nav button[aria-selected="true"]');
  }
  if(restore){
    restore.focus({preventScroll:false});
    requestAnimationFrame(()=>{
      restore?.focus({preventScroll:false});
      setTimeout(()=>{if(document.activeElement===document.body)restore?.focus({preventScroll:false})},0);
      setTimeout(()=>{if(document.activeElement===document.body)restore?.focus({preventScroll:false})},100);
      setTimeout(()=>{if(document.activeElement===document.body)restore?.focus({preventScroll:false})},300);
      setTimeout(()=>{if(document.activeElement===document.body)restore?.focus({preventScroll:false})},500);
    });
  }
  const activeNav=document.querySelector(".nav button.active")
    ||document.querySelector('.nav button[aria-selected="true"]');
  if(activeNav){
    activeNav.focus({preventScroll:false});
    requestAnimationFrame(()=>activeNav.focus({preventScroll:false}));
  }
  drawerTrigger=null;
  drawerTriggerDetail=null;
  drawerTriggerRoute=null;
  setTimeout(()=>{drawerRestoreTarget=null},500);
}
async function renderRoutes(){
  const table=document.getElementById("route-table");
  table.setAttribute("aria-busy","true");
  table.innerHTML=skeletonTableRows(5,4);
  try{
    const routes=await getJson("/governor/routes");
    document.getElementById("route-count").textContent=routes.length+" route decision"+(routes.length===1?"":"s");
    table.innerHTML=routes.length?routes.map(route=>{
      const legs=route.legs||[];
      const leg=[...legs].reverse().find(item=>item.leg_role==="primary"||item.leg_role==="fallback")||legs[0]||{};
      const profile=leg.profile||"—";
      const ok=leg.ok===true;
      return `<tr><td class="route-id"><button class="row-link" type="button" data-route="${escapeHtml(route.route_id)}" aria-label="Open route ${escapeHtml(route.route_id)}">${escapeHtml(route.route_id)}</button></td><td>${escapeHtml(profile)}</td><td class="model-filter">${escapeHtml(leg.model_id||"—")}</td><td>${escapeHtml(leg.status||"—")}</td><td class="${ok?"status-ok":"status-failed"}">${ok?"Success":"Failure"}</td></tr>`;
    }).join(""):'<tr><td colspan="5" class="empty-state">No route decisions recorded</td></tr>';
  }catch(e){
    table.innerHTML='<tr><td colspan="5" class="empty-state">Route history unavailable</td></tr>';
  }finally{
    table.removeAttribute("aria-busy");
  }
}
function configRow(label,value){
  return `<div class="kv-row"><span>${escapeHtml(label)}</span><strong>${escapeHtml(value)}</strong></div>`;
}
async function openRouteDetail(routeId,trigger){
  const drawer=document.getElementById("route-drawer");
  openDrawer(drawer,trigger||document.activeElement,"close-route");
  document.getElementById("route-detail-title").textContent=routeId;
  document.getElementById("route-detail-subtitle").textContent="Routing attempt timeline";
  document.getElementById("route-detail-content").innerHTML='<div class="detail-section" aria-busy="true"><div class="skeleton skeleton-line" aria-hidden="true"></div><div class="skeleton skeleton-line" aria-hidden="true"></div><div class="skeleton skeleton-line" aria-hidden="true"></div></div>';
  try{
    const route=await getJson("/governor/routes/"+encodeURIComponent(routeId));
    const legs=route.legs||[];
    const decision=route.decision||{};
    const profile=legs.find(item=>item.profile)?.profile||"Unknown";
    const finalLeg=[...legs].reverse().find(item=>item.leg_role==="primary"||item.leg_role==="fallback")||legs[0]||{};
    const ok=finalLeg.ok===true;
    const attempts=legs.length?legs.map(leg=>{
      const success=leg.ok===true;
      return `<div class="attempt ${success?"success":"failure"}"><div class="attempt-number">${escapeHtml(leg.attempt||1)}</div><div><strong>${escapeHtml(leg.model_id||"No model selected")}</strong><small>${escapeHtml(leg.status||"unknown")}${leg.failure?` · ${escapeHtml(leg.failure)}`:""}</small></div><span class="${success?"status-ok":"status-failed"}">${success?"OK":"Failed"}</span></div>`;
    }).join(""):'<div class="empty-state">No attempts recorded</div>';
    const decisionAttempts=(decision.attempt_outcomes||decision.attempted_models||[]).map((item,index)=>{
      if(typeof item==="string"){
        return `<div class="attempt"><div class="attempt-number">${index+1}</div><div><strong>${escapeHtml(item)}</strong><small>Classifier chain</small></div><span class="muted">Attempted</span></div>`;
      }
      const success=item.outcome==="success";
      return `<div class="attempt ${success?"success":"failure"}"><div class="attempt-number">${index+1}</div><div><strong>${escapeHtml(item.model)}</strong><small>${escapeHtml(item.outcome)}</small></div><span class="${success?"status-ok":"status-failed"}">${success?"OK":escapeHtml(item.outcome)}</span></div>`;
    }).join("");
    document.getElementById("route-detail-content").innerHTML=`
      <div class="detail-section"><h3>Outcome</h3><div class="detail-grid">
        ${detailStat("Profile",profile)}
        ${detailStat("Result",ok?"Success":"Failure")}
        ${detailStat("Leg count",legs.length)}
        ${detailStat("Pattern",legs.length&&legs.some(item=>item.status==="upstream_failed")?"Fallback-capable":"Single/unknown")}
      </div></div>
      <div class="detail-section"><h3>System One decision</h3><div class="detail-grid">
        ${detailStat("Task type",decision.task_type||"Unknown")}
        ${detailStat("Complexity",decision.complexity||"Unknown")}
        ${detailStat("Confidence",decision.confidence!==undefined?Math.round(decision.confidence*100)+"%":"Unknown")}
        ${detailStat("Source",decision.source||"Unknown")}
        ${detailStat("Cache",decision.cache_hit?"Hit":"Miss")}
        ${detailStat("Duration",decision.duration_ms!==undefined?decision.duration_ms+" ms":"Unknown")}
        ${detailStat("Score source",decision.score_source||"prior")}
        ${detailStat("Timeout",decision.timeout?"Yes":"No")}
      </div>${decisionAttempts?`<div class="attempt-list" style="margin-top:10px">${decisionAttempts}</div>`:""}</div>
      <div class="detail-section"><h3>Attempt waterfall</h3><div class="attempt-list">${attempts}</div></div>`;
  }catch(e){
    document.getElementById("route-detail-content").innerHTML='<div class="empty-state">Route detail unavailable</div>';
  }
}
let routeRows=[];
async function renderRequests(){
  const table=document.getElementById("request-table");
  table.setAttribute("aria-busy","true");
  table.innerHTML=skeletonTableRows(6,4);
  try{
    const payload=await getJson("/governor/requests");
    routeRows=(payload.requests||[]).map(request=>({
      route_id:request.route_id,
      decision:request.decision||{},
      legs:request.legs||[],
    }));
  }catch(e){
    routeRows=[];
  }finally{
    table.removeAttribute("aria-busy");
  }
  applyRequestFilters();
}
function applyRequestFilters(){
  const query=(document.getElementById("request-search")?.value||"").trim().toLowerCase();
  const profile=document.getElementById("request-profile")?.value||"all";
  const filtered=routeRows.filter(route=>{
    const legs=route.legs||[];
    const leg=[...legs].reverse().find(item=>item.leg_role==="primary"||item.leg_role==="fallback")||legs[0]||{};
    const routeProfile=leg.profile||"";
    const haystack=(route.route_id+" "+routeProfile+" "+leg.model_id+" "+leg.status).toLowerCase();
    return (profile==="all"||routeProfile===profile)&&(!query||haystack.includes(query));
  });
  document.getElementById("request-count").textContent=filtered.length+" matching request"+(filtered.length===1?"":"s");
  document.getElementById("request-table").innerHTML=filtered.length?filtered.map(route=>{
    const legs=route.legs||[];
    const leg=[...legs].reverse().find(item=>item.leg_role==="primary"||item.leg_role==="fallback")||legs[0]||{};
    const ok=leg.ok===true;
    return `<tr><td>Live</td><td class="route-id"><button class="row-link" type="button" data-route="${escapeHtml(route.route_id)}">${escapeHtml(route.route_id)}</button></td><td>${escapeHtml(leg.profile||"—")}</td><td class="model-filter">${escapeHtml(leg.model_id||"—")}</td><td>${legs.length}</td><td class="${ok?"status-ok":"status-failed"}">${ok?"Success":"Failure"}</td></tr>`;
  }).join(""):'<tr><td colspan="6" class="empty-state">No requests match these filters</td></tr>';
  document.getElementById("request-freshness").textContent="Live in-process data";
}
async function renderConfig(){
  const grid=document.getElementById("config-grid");
  grid.setAttribute("aria-busy","true");
  grid.innerHTML='<article class="card">'+skeletonLines(4)+'</article>';
  try{
    const [cfg,storage]=await Promise.all([
      getJson("/governor/config"),
      getJson("/governor/storage/status")
    ]);
    const profileCards=Object.entries(cfg.profiles||{}).map(([name,p])=>`<div class="profile-card"><strong>${escapeHtml(name)}</strong><span>${escapeHtml(p.pattern)} · paid ${p.allow_paid?"on":"off"} · tools ${p.requires?.tools?"on":"off"} · vision ${p.requires?.vision?"on":"off"}</span></div>`).join("");
    document.getElementById("config-grid").innerHTML=`
      <article class="card config-card"><h2>Server</h2><div class="kv-list">${configRow("Host",cfg.server.host)}${configRow("Port",cfg.server.port)}${configRow("Rewrite model",cfg.server.rewrite_model_field?"enabled":"disabled")}</div></article>
      <article class="card config-card"><h2>Upstream</h2><div class="kv-list">${configRow("Name",cfg.upstream.name)}${configRow("Base URL",cfg.upstream.base_url)}${configRow("Catalog refresh",cfg.upstream.catalog_refresh_s+"s")}</div></article>
      <article class="card config-card"><h2>Routing</h2><div class="kv-list">${configRow("TTFT deadline",cfg.routing.ttft_deadline_s+"s")}${configRow("Max fallbacks",cfg.routing.max_fallbacks)}${configRow("Exploration",Math.round(cfg.routing.exploration_rate*100)+"%")}${configRow("Session pin",cfg.routing.session_pin_ttl_s+"s")}</div></article>
      <article class="card config-card"><h2>Health</h2><div class="kv-list">${configRow("Liveness interval",cfg.health.liveness_interval_s+"s")}${configRow("Active set",cfg.health.active_set_size)}${configRow("Full sweep",cfg.health.full_sweep_interval_s+"s")}${configRow("Sweep concurrency",cfg.health.sweep_concurrency)}</div></article>
      <article class="card config-card"><h2>Decision</h2><div class="kv-list">${configRow("Enabled",cfg.decision.enabled?"yes":"no")}${configRow("Timeout",cfg.decision.timeout_ms+"ms")}${configRow("Cache TTL",cfg.decision.cache_ttl_s+"s")}${configRow("Confidence",cfg.decision.confidence_threshold)}</div></article>
      <article class="card config-card"><h2>Profiles</h2><div class="profile-grid">${profileCards||'<span class="muted">None configured</span>'}</div></article>`;
    document.getElementById("storage-retention-updated").textContent=storage.last_purge_at?"Last purge "+new Date(storage.last_purge_at*1000).toLocaleTimeString(): "Scheduled";
    document.getElementById("storage-retention-summary").innerHTML=[
      configRow("Request logs",storage.retention.request_log_retention_days+"d"),
      configRow("Route traces",storage.retention.route_trace_retention_days+"d"),
      configRow("Probes",storage.retention.probe_retention_days+"d"),
      configRow("Snapshots",storage.retention.score_snapshot_retention_days+"d"),
      configRow("Eval records",storage.retention.eval_retention_days+"d"),
      configRow("Purge interval",storage.retention.purge_interval_s+"s")
    ].join("");
  }catch(e){
    grid.innerHTML='<article class="card empty-state">Configuration unavailable</article>';
  }finally{
    grid.removeAttribute("aria-busy");
  }
}
async function renderMetrics(){
  const table=document.getElementById("metric-table");
  table.setAttribute("aria-busy","true");
  table.innerHTML=skeletonTableRows(4,4);
  try{
    const text=await fetch("/metrics",{cache:"no-store"}).then(r=>{
      if(!r.ok)throw new Error("metrics "+r.status);
      return r.text();
    });
    const lines=text.split(String.fromCharCode(10)).filter(line=>line&&!line.startsWith("#"));
    const parsed=lines.map(line=>{
      const match=line.match(/^([a-zA-Z_:][a-zA-Z0-9_:]*)(?:\\{([^}]*)\\})?\\s+([^\\s]+)/);
      return match?{name:match[1],labels:match[2]||"—",value:match[3]}:null;
    }).filter(Boolean);
    const requestRows=parsed.filter(row=>row.name==="governor_requests_total");
    const fallbackRows=parsed.filter(row=>row.name==="governor_fallbacks_total");
    const requestTotal=requestRows.reduce((sum,row)=>sum+(Number(row.value)||0),0);
    const fallbackTotal=fallbackRows.reduce((sum,row)=>sum+(Number(row.value)||0),0);
    document.getElementById("metric-request-total").textContent=formatNumber(requestTotal);
    document.getElementById("metric-fallback-total").textContent=formatNumber(fallbackTotal);
    const ranked=modelRows.length?modelRows:await getJson("/governor/models?profile=coder&task_type=debug");
    const healthy=ranked.filter(item=>item.health==="healthy").length;
    document.getElementById("metric-health-total").textContent=healthy;
    const important=parsed.filter(row=>["governor_requests_total","governor_fallbacks_total","governor_ttft_seconds","governor_model_state","governor_decision_total","governor_decision_attempts_total","governor_decision_duration_seconds"].some(name=>row.name===name||row.name.startsWith(name+"_"))).slice(0,160);
    document.getElementById("metric-freshness").textContent=new Date().toLocaleTimeString()+" scrape";
    document.getElementById("metric-table").innerHTML=important.length?important.map(row=>{
      const status=row.name.includes("_state")?"Gauge":row.name.includes("_seconds")?"Histogram":row.name.includes("_total")?"Counter":"Metric";
      return `<tr><td>${escapeHtml(row.name)}</td><td>${escapeHtml(row.labels)}</td><td>${escapeHtml(row.value)}</td><td>${status}</td></tr>`;
    }).join(""):'<tr><td colspan="4" class="empty-state">No Governor metrics exposed</td></tr>';
  }catch(e){
    document.getElementById("metric-freshness").textContent="Scrape unavailable";
    table.innerHTML='<tr><td colspan="4" class="empty-state">Metrics unavailable</td></tr>';
  }finally{
    table.removeAttribute("aria-busy");
  }
}
let chatProfile="coder";
let chatHistory=[];
let chatSending=false;
let chatModelsLoaded=false;
let chatPromptTouched=false;
async function loadChatModels(){
  try{
    const payload=await getJson("/v1/models");
    const models=Array.isArray(payload.data)?payload.data:[];
    const select=document.getElementById("chat-model-select");
    if(!select)return;
    const previous=select.value||chatProfile;
    select.innerHTML=models.map(model=>{
      const id=String(model.id||"");
      return id?`<option value="${escapeHtml(id)}">${escapeHtml(id)}</option>`:"";
    }).join("");
    if(!models.some(model=>model.id===previous)){
      chatProfile=models[0]?.id||chatProfile;
    }else{
      chatProfile=previous;
    }
    select.value=chatProfile;
    document.getElementById("chat-profile-value").textContent=chatProfile;
    updateChatProfileUI();
    chatModelsLoaded=true;
  }catch(e){
    chatModelsLoaded=false;
  }
}
function updateChatProfileUI(){
  const systemone=chatProfile==="systemone";
  const text2image=chatProfile==="text2image";
  const agent=chatProfile==="agent";
  const research=chatProfile==="research";
  const longContext=chatProfile==="long-context";
  const reasoning=chatProfile==="reasoning";
  const documentProfile=chatProfile==="document";
  const systemonePanel=document.getElementById("chat-systemone-panel");
  const text2imagePanel=document.getElementById("chat-text2image-panel");
  const agentPanel=document.getElementById("chat-agent-panel");
  const researchPanel=document.getElementById("chat-research-panel");
  const longContextPanel=document.getElementById("chat-long-context-panel");
  const reasoningPanel=document.getElementById("chat-reasoning-panel");
  const documentPanel=document.getElementById("chat-document-panel");
  const stream=document.getElementById("chat-stream-toggle");
  const prompt=document.getElementById("chat-prompt");
  if(systemonePanel)systemonePanel.hidden=!systemone;
  if(text2imagePanel)text2imagePanel.hidden=!text2image;
  if(agentPanel)agentPanel.hidden=!agent;
  if(researchPanel)researchPanel.hidden=!research;
  if(longContextPanel)longContextPanel.hidden=!longContext;
  if(reasoningPanel)reasoningPanel.hidden=!reasoning;
  if(documentPanel)documentPanel.hidden=!documentProfile;
  if(stream){
    stream.checked=false;
    stream.disabled=systemone||text2image;
  }
  if(prompt){
    prompt.placeholder=systemone
      ? "Describe the state/request to classify..."
      : text2image
      ? "Describe the image to generate..."
      : agent
      ? "Describe the task for a tool-calling agent..."
      : research
      ? "Describe the topic or question to research..."
      : longContext
      ? "Paste or describe the large context to analyze..."
      : reasoning
      ? "Describe the problem to solve step by step..."
      : documentProfile
      ? "Describe the document task or paste document context..."
      : "Message a Governor profile...";
  }
  document.getElementById("chat-profile-value").textContent=chatProfile;
}
function chatExtractImages(payload){
  const images=[];
  const seen=new Set();
  const add=(value)=>{
    if(typeof value==="string"&&(/^(data:image|https?:\\/\\/|\\/\\S)/.test(value)||value.includes(".png")||value.includes(".jpg")||value.includes(".jpeg")||value.includes(".webp"))){if(!seen.has(value)){seen.add(value);images.push(value);}}
  };
  const choices=payload?.choices;
  if(Array.isArray(choices)){
    for(const choice of choices){
      const message=choice?.message||{};
      if(Array.isArray(message.images)){
        for(const image of message.images){
          if(typeof image==="string")add(image);
          else if(image?.image_url?.url)add(image.image_url.url);
          else if(image?.url)add(image.url);
        }
      }
      if(Array.isArray(message.content)){
        for(const part of message.content){
          if(typeof part==="string")add(part);
          else if(part?.text)add(part.text);
          else if(part?.image_url?.url)add(part.image_url.url);
        }
      }else if(typeof message.content==="string"){
        add(message.content);
        const markdown=[...message.content.matchAll(/!\\[[^\\]]*\\]\\(([^)]+)\\)/g)];
        for(const match of markdown)add(match[1]);
        const urls=[...message.content.matchAll(/https?:\\/\\/[^\\s"'<>]+/g)];
        for(const match of urls)add(match[0].replace(/[),.;]+$/,""));
      }
    }
  }
  return images;
}
function chatRenderImages(images){
  const preview=document.getElementById("chat-image-preview");
  if(!preview)return;
  preview.hidden=images.length===0;
  preview.innerHTML=images.map(url=>`<img src="${escapeHtml(url)}" alt="Generated image" loading="lazy">`).join("");
}
function chatAppend(role,text,error=false){
  const empty=document.getElementById("chat-empty");
  if(empty)empty.remove();
  const messages=document.getElementById("chat-messages");
  const item=document.createElement("article");
  item.className="chat-message "+role+(error?" error":"");
  if(error){
    item.setAttribute("role","alert");
    item.setAttribute("aria-live","assertive");
  }
  const meta=document.createElement("div");
  meta.className="chat-message-meta";
  const label=document.createElement("strong");
  label.textContent=role==="user"?"You":"Governor";
  const profile=document.createElement("span");
  profile.textContent=role==="assistant"?chatProfile:"";
  meta.append(label,profile);
  item.append(meta);
  const content=document.createElement("div");
  content.className="chat-message-content";
  content.textContent=text;
  item.append(content);
  messages.append(item);
  messages.scrollTop=messages.scrollHeight;
  return content;
}
function chatSetMetadata(response){
  document.getElementById("chat-upstream-model").textContent=response.headers.get("x-governor-model")||"Unavailable";
  document.getElementById("chat-route-id").textContent=response.headers.get("x-governor-route-id")||"Unavailable";
  document.getElementById("chat-fallbacks").textContent=response.headers.get("x-governor-fallbacks")||"0";
  document.getElementById("chat-reason").textContent=response.headers.get("x-governor-reason")||"—";
  document.getElementById("chat-status").textContent=response.ok?"Received":"Error";
}
async function chatSend(){
  if(chatSending)return;
  const prompt=document.getElementById("chat-prompt");
  const text=prompt.value.trim();
  if(!text){
    const error=document.getElementById("chat-prompt-error");
    if(error)error.hidden=false;
    prompt.setAttribute("aria-invalid","true");
    prompt.focus({preventScroll:false});
    return;
  }
  const promptError=document.getElementById("chat-prompt-error");
  if(promptError)promptError.hidden=true;
  prompt.removeAttribute("aria-invalid");
  if(chatProfile==="systemone"){
    const questions=document.getElementById("chat-systemone-questions");
    const questionsError=document.getElementById("chat-systemone-error");
    try{
      const parsed=JSON.parse(questions?.value||"");
      if(!parsed||typeof parsed!=="object"||Array.isArray(parsed))throw new Error("Invalid JSON object");
      questions?.removeAttribute("aria-invalid");
      if(questionsError)questionsError.hidden=true;
    }catch(e){
      questions?.setAttribute("aria-invalid","true");
      if(questionsError)questionsError.hidden=false;
      questions?.focus({preventScroll:false});
      showToast("System One questions must be valid JSON","error");
      return;
    }
  }
  chatSending=true;
  const send=document.getElementById("chat-send");
  send.disabled=true;
  send.setAttribute("aria-busy","true");
  send.textContent="Sending";
  chatAppend("user",text);
  chatHistory.push({role:"user",content:text});
  prompt.value="";
  const stream=(
    document.getElementById("chat-stream-toggle").checked
    && chatProfile!=="text2image"
    && chatProfile!=="systemone"
  );
  const body={model:chatProfile,messages:chatHistory,stream,max_tokens:512};
  if(chatProfile==="text2image"){
    body.modalities=["image","text"];
    body.stream=false;
  }
  if(chatProfile==="systemone"){
    body.stream=false;
    const questionsText=document.getElementById("chat-systemone-questions")?.value||"";
    body.questions=JSON.parse(questionsText);
  }
  document.getElementById("chat-status").textContent="Routing...";
  document.getElementById("chat-upstream-model").textContent="Resolving";
  document.getElementById("chat-route-id").textContent="Resolving";
  try{
    const response=await fetch("/v1/chat/completions",{
      method:"POST",
      headers:{"Content-Type":"application/json"},
      body:JSON.stringify(body)
    });
    chatSetMetadata(response);
    if(!response.ok){
      const payload=await response.json().catch(()=>({error:{message:"Request failed"}}));
      const message=payload.error?.message||"Governor returned "+response.status;
      prompt.value=text;
      if(chatHistory[chatHistory.length-1]?.role==="user")chatHistory.pop();
      chatAppend("assistant",message,true);
      chatSending=false;
      send.disabled=false;
      send.textContent="Send";
      send.removeAttribute("aria-busy");
      showToast("Chat request failed","error");
      return;
    }
    if(!stream){
      const payload=await response.json();
      chatRenderImages(chatExtractImages(payload));
      const message=payload.choices?.[0]?.message?.content??payload.choices?.[0]?.text??"[No text content]";
      chatAppend("assistant",message);
      chatHistory.push({role:"assistant",content:message});
    }else{
      const item=chatAppend("assistant","");
      const reader=response.body?.getReader();
      if(!reader){throw new Error("Streaming is unavailable");}
      const decoder=new TextDecoder();
      let buffer="";
      let streamed="";
      for(;;){
        const {done,value}=await reader.read();
        if(done)break;
        buffer+=decoder.decode(value,{stream:true});
        const parts=buffer.split(String.fromCharCode(10,10));
        buffer=parts.pop()||"";
        for(const part of parts){
          for(const line of part.split(String.fromCharCode(10))){
            if(!line.startsWith("data: "))continue;
            const data=line.slice(6).trim();
            if(!data||data==="[DONE]")continue;
            try{
              const chunk=JSON.parse(data);
              const delta=chunk.choices?.[0]?.delta?.content;
              if(delta){streamed+=delta;item.textContent=streamed;}
            }catch(e){}
          }
        }
      }
      chatHistory.push({role:"assistant",content:streamed||"[No streamed text]"});
    }
    showToast("Governor response received");
  }catch(e){
    prompt.value=text;
    if(chatHistory[chatHistory.length-1]?.role==="user")chatHistory.pop();
    chatAppend("assistant","Chat request failed: "+(e instanceof Error?e.message:String(e)),true);
    showToast("Chat request failed","error");
  }finally{
    chatSending=false;
    send.disabled=false;
    send.textContent="Send";
    send.removeAttribute("aria-busy");
  }
}
async function refreshCalibration(){
  try{
    const status=await getJson("/governor/calibration");
    document.getElementById("calibration-status").innerHTML=[
      configRow("Samples",String(status.sample_count||0)),
      configRow("Mean confidence",status.sample_count?(Math.round(status.mean_confidence*100)+"%"):"—"),
      configRow("Mean labeled outcome",status.sample_count?(Math.round(status.mean_outcome*100)+"%"):"—"),
      configRow("Brier score",status.sample_count?Number(status.brier_score).toFixed(3):"—"),
      configRow("Basis",status.http_success_excluded?"eval / verified human":"—"),
    ].join("");
  }catch(e){
    document.getElementById("calibration-status").innerHTML='<div class="empty-state">Calibration evidence unavailable</div>';
  }
}
async function refreshCost(){
  try{
    const [prices,quotas,spend]=await Promise.all([
      getJson("/governor/pricing/status"),
      getJson("/governor/quota/status"),
      getJson("/governor/spend/status"),
    ]);
    const priceRows=Object.entries(prices.prices||{}).slice(0,6).map(([id,row])=>configRow(
      escapeHtml(id),
      `${row.status||"unknown"} · $${Number(row.input_usd_per_million||0).toFixed(2)} in / $${Number(row.output_usd_per_million||0).toFixed(2)} out`
    ));
    const quotaRows=Object.entries(quotas.quotas||{}).slice(0,4).map(([provider,row])=>configRow(
      escapeHtml(provider),
      `${row.status||"unknown"} · ${row.remaining||0}/${row.limit||0}`
    ));
    document.getElementById("cost-status").innerHTML=[
      configRow("Paid cap",`${spend.cap?.approved?"approved":"blocked"} · $${Number(spend.cap?.daily_usd||0).toFixed(2)}/day`),
      configRow("Paid usage",`$${Number(spend.usage?.usd||0).toFixed(4)} · ${escapeHtml(spend.usage?.day||"")}`),
      ...priceRows,
      ...quotaRows,
    ].join("");
  }catch(e){
    document.getElementById("cost-status").innerHTML='<div class="empty-state">Cost metadata unavailable</div>';
  }
}
async function refreshScores(){
  try{
    const status=await getJson("/governor/scores/status");
    const top=(status.scores||[]).slice(0,8);
    document.getElementById("score-status").innerHTML=[
      configRow("Prior version",status.prior_version||"v1"),
      configRow("Policy version",status.policy_version||"v1"),
      configRow("Ranked rows",String(status.count||0)),
      ...top.map(row=>configRow(
        `${escapeHtml(row.profile)} · ${escapeHtml(row.task_type)} · ${escapeHtml(row.model_id)}`,
        `${row.sample_count||0} samples · ${Math.round((row.confidence||0)*100)}%`
      )),
    ].join("");
  }catch(e){
    document.getElementById("score-status").innerHTML='<div class="empty-state">Score recalibration unavailable</div>';
  }
}
async function refreshSecrets(){
  try{
    const status=await getJson("/governor/secrets/status");
    const rows=Object.entries(status.secrets||{}).map(([name,row])=>configRow(
      escapeHtml(name),
      `${escapeHtml(row.status||"unknown")} · ${escapeHtml(row.test_status||"untested")} · ${escapeHtml(row.fingerprint||"no fingerprint")}`
    ));
    document.getElementById("secret-lifecycle-status").innerHTML=rows.length?rows.join(""):'<div class="empty-state">No secret references</div>';
  }catch(e){
    document.getElementById("secret-lifecycle-status").innerHTML='<div class="empty-state">Secret lifecycle unavailable</div>';
  }
}
async function refreshProfileControls(){
  try{
    const status=await getJson("/governor/control/status");
    document.getElementById("profile-control-status").innerHTML=[
      configRow("Maintenance",status.maintenance?"enabled":"disabled"),
      configRow("Kill switch",status.kill_switch?"enabled":"disabled"),
      configRow("Disabled profiles",(status.disabled_profiles||[]).join(", ")||"none"),
      configRow("Last-good profiles",Object.keys(status.last_good_profiles||{}).join(", ")||"none"),
    ].join("");
  }catch(e){
    document.getElementById("profile-control-status").innerHTML='<div class="empty-state">Profile controls unavailable</div>';
  }
}
async function refreshExperiments(){
  try{
    const status=await getJson("/governor/experiments");
    document.getElementById("experiment-status").innerHTML=[
      configRow("Mode",status.mode||"task_scores"),
      configRow("Canary",`${Math.round((status.canary_percent||0)*100)}%`),
      configRow("Minimum samples",String(status.minimum_samples||100)),
      configRow("Rollback",status.rollback_active?"active":"inactive"),
      configRow("Canary exposure",String(status.canary_exposure_count||0)),
      configRow("Human approval",status.canary_human_approved?"approved":"required"),
      configRow("Recent transition",(status.transitions&&status.transitions[0]?.reason)||"none"),
      configRow("Shadow rate",`${Math.round((status.shadow_sample_rate||0)*100)}%`),
      configRow("Shadow budget",`${status.shadow_budget_used||0}/${status.shadow_budget_per_hour||0}`),
      configRow("Shadow profiles",(status.shadow_allowed_profiles||[]).join(", ")||"none"),
    ].join("");
    try{
      const evidence=await getJson("/governor/experiments/shadow/evidence");
      const rows=(evidence.evidence||[]).slice(0,8).map(row=>configRow(
        `${escapeHtml(row.profile||"unknown")} ${escapeHtml(row.candidate_model_id||"")}`,
        `${escapeHtml(row.status||"unknown")} · ${row.latency_ms||0} ms`
      ));
      document.getElementById("shadow-evidence-status").innerHTML=rows.length?rows.join(""):'<div class="empty-state">No shadow evidence</div>';
    }catch(e){
      document.getElementById("shadow-evidence-status").innerHTML='<div class="empty-state">Shadow evidence unavailable</div>';
    }
  }catch(e){
    document.getElementById("experiment-status").innerHTML='<div class="empty-state">Experiment status unavailable</div>';
  }
}
function startRealtime(){
  if(typeof EventSource==="undefined")return;
  const events=new EventSource("/governor/events/stream");
  events.addEventListener("governor.snapshot",()=>{
    refreshExperiments();
    refreshProfileControls();
    refreshSecrets();
    refreshReplay();
  });
  events.addEventListener("error",()=>{});
}
async function setExperiment(path,body){
  const policyMutation=path.includes("/rollback")||path.includes("/kill-switch")||path.includes("/canary/approve")||path.includes("/secrets/")||path.includes("/disable");
  if(policyMutation&&!window.confirm(`Apply policy mutation: ${path}?`))return;
  const trigger=document.activeElement;
  if(trigger instanceof HTMLElement){trigger.disabled=true;trigger.setAttribute("aria-busy","true");}
  const response=await fetch(path,{method:"POST",headers:body?{"Content-Type":"application/json"}:undefined,body:body?JSON.stringify(body):undefined});
  if(trigger instanceof HTMLElement){trigger.disabled=false;trigger.removeAttribute("aria-busy");}
  if(!response.ok){await refreshExperiments();await refreshProfileControls();await refreshSecrets();showToast("Policy action failed","error");return;}
  showToast("Policy action completed");
  await refreshExperiments();
  await refreshProfileControls();
  await refreshSecrets();
}
let replayLatestRunId="";
async function refreshReplay(){
  try{
    const payload=await getJson("/governor/evals/replay");
    const runs=payload.runs||[];
    replayLatestRunId=runs[0]?.run_id||"";
    document.getElementById("replay-status").innerHTML=runs.length?runs.slice(0,8).map(run=>{
      const results=run.results||[];
      const passed=results.filter(result=>result.passed).length;
      const suite=run.suite_hash?` · ${escapeHtml(run.suite_hash.slice(0,12))}`:"";
      const dataset=run.dataset_version?` · ${escapeHtml(run.dataset_version)}`:"";
      return `<div class="kv-row"><span>${escapeHtml(run.status)} · ${escapeHtml(run.profile)} · ${escapeHtml(run.models?.join(", ")||"no model")}${suite}${dataset}</span><strong>${results.length?`${passed}/${results.length} passed`:"Waiting"}</strong></div>`;
    }).join(""):'<div class="empty-state">No replay runs</div>';
  }catch(e){
    document.getElementById("replay-status").innerHTML='<div class="empty-state">Replay status unavailable</div>';
  }
}
async function cancelReplay(){
  if(!replayLatestRunId)return;
  if(!window.confirm("Cancel the latest replay run?"))return;
  await fetch("/governor/evals/replay/"+encodeURIComponent(replayLatestRunId)+"/cancel",{method:"POST"});
  await refreshReplay();
  showToast("Replay canceled");
}
async function runReplay(){
  const input=document.getElementById("replay-models");
  const button=document.getElementById("replay-run");
  const models=(input?.value||"").split(",").map(value=>value.trim()).filter(Boolean);
  if(!models.length){
    input?.setAttribute("aria-invalid","true");
    const error=document.getElementById("replay-models-error");
    if(error)error.hidden=false;
    input?.focus({preventScroll:false});
    document.getElementById("replay-status").innerHTML='<div class="empty-state">Enter at least one upstream model ID</div>';
    return;
  }
  input?.removeAttribute("aria-invalid");
  const error=document.getElementById("replay-models-error");
  if(error)error.hidden=true;
  button.disabled=true;
  button.setAttribute("aria-busy","true");
  button.textContent="Queuing...";
  document.getElementById("replay-status").setAttribute("aria-busy","true");
  const queued=await fetch("/governor/evals/replay",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({profile:"coder",models,limit_per_task_type:1})});
  if(!queued.ok){
    document.getElementById("replay-status").innerHTML='<div class="empty-state">Replay could not be queued</div>';
    button.disabled=false;
    button.removeAttribute("aria-busy");
    button.textContent="Queue & run";
    document.getElementById("replay-status").removeAttribute("aria-busy");
    showToast("Replay could not be queued","error");
    return;
  }
  const run=await queued.json();
  const executed=await fetch("/governor/evals/replay/"+encodeURIComponent(run.run_id)+"/run",{method:"POST"});
  if(!executed.ok){
    document.getElementById("replay-status").innerHTML='<div class="empty-state">Replay execution failed</div>';
    button.disabled=false;
    button.removeAttribute("aria-busy");
    button.textContent="Queue & run";
    document.getElementById("replay-status").removeAttribute("aria-busy");
    showToast("Replay execution failed","error");
    return;
  }
  await refreshReplay();
  button.disabled=false;
  button.removeAttribute("aria-busy");
  button.textContent="Queue & run";
  document.getElementById("replay-status").removeAttribute("aria-busy");
  showToast("Replay queued and started");
}
function breakdownRows(values){
  const entries=Object.entries(values||{}).filter(([,count])=>Number(count)>0).sort((a,b)=>b[1]-a[1]);
  if(!entries.length)return '<div class="empty-state">No evidence recorded</div>';
  const max=Math.max(...entries.map(([,count])=>Number(count)||0),1);
  return entries.map(([label,count])=>`<div class="breakdown-row"><span>${escapeHtml(label)}</span><div class="breakdown-bar" aria-hidden="true"><i style="width:${Math.round(Number(count)/max*100)}%"></i></div><strong>${escapeHtml(count)}</strong></div>`).join("");
}
async function renderDecisions(){
  try{
    const [summary,graph]=await Promise.all([
      getJson("/governor/decisions"),
      getJson("/governor/decisions/graph")
    ]);
    document.getElementById("decision-count").textContent=summary.count||0;
    const cacheHit=(summary.cache?.hit||0);
    const cacheMiss=(summary.cache?.miss||0);
    const cacheTotal=cacheHit+cacheMiss;
    document.getElementById("decision-cache-hit").textContent=cacheTotal?Math.round(cacheHit/cacheTotal*100)+"%":"—";
    const timeoutCount=(summary.timeouts?.timeout||0);
    document.getElementById("decision-timeout").textContent=summary.count?Math.round(timeoutCount/summary.count*100)+"%":"—";
    const durations=(summary.routes||[]).map(route=>Number(route.duration_ms)||0).filter(value=>value>0);
    const average=durations.length?durations.reduce((sum,value)=>sum+value,0)/durations.length:0;
    document.getElementById("decision-duration").textContent=durations.length?Math.round(average)+" ms":"—";
    document.getElementById("decision-flow-cache").textContent=cacheTotal?`${cacheHit} hit · ${cacheMiss} miss`:"No cache evidence";
    document.getElementById("decision-flow-chain").textContent=summary.count?Object.keys(summary.sources||{}).join(" · "):"No chain evidence";
    document.getElementById("decision-source-breakdown").innerHTML=breakdownRows(summary.sources);
    document.getElementById("decision-task-breakdown").innerHTML=breakdownRows(summary.task_types);
    const graphRows=(graph.nodes||[]).reduce((routes,node)=>{
      const routeId=node.route_id||"unknown";
      if(!routes[routeId])routes[routeId]=[];
      routes[routeId].push(node);
      return routes;
    },{});
    const graphHtml=Object.entries(graphRows).slice(0,8).map(([routeId,nodes])=>{
      const kindOrder=["request","cache","classifier","route","upstream","outcome"];
      const ordered=kindOrder.map(kind=>nodes.find(node=>node.kind===kind)).filter(Boolean);
      return `<div class="decision-node-row" data-route="${escapeHtml(routeId)}">${ordered.map((node,index)=>`${index?'<span class="graph-arrow">→</span>':""}<div class="graph-node"><strong>${escapeHtml(node.kind)}</strong><span>${escapeHtml(node.label||"—")}</span><span>${escapeHtml(routeId)}</span></div>`).join("")}</div>`;
    }).join("");
    document.getElementById("decision-graph").innerHTML=graphHtml||'<div class="empty-state">No route graph evidence</div>';
    const routes=summary.routes||[];
    document.getElementById("decision-trace-table").innerHTML=routes.length?routes.map(route=>{
      const confidence=route.confidence!==undefined?Math.round(Number(route.confidence)*100)+"%":"—";
      return `<tr><td class="route-id"><button class="row-link" type="button" data-route="${escapeHtml(route.route_id)}">${escapeHtml(route.route_id)}</button></td><td>${escapeHtml(route.mode||route.route_integration||"task_scores")}</td><td>${escapeHtml(route.source||"unknown")}</td><td>${escapeHtml(route.task_type||"unknown")}</td><td>${escapeHtml(route.complexity||"unknown")}</td><td>${confidence}</td><td>${route.cache_hit?"Hit":"Miss"}</td><td>${route.duration_ms!==undefined?route.duration_ms+" ms":"—"}</td></tr>`;
    }).join(""):'<tr><td colspan="8" class="empty-state">No System One decisions recorded</td></tr>';
  }catch(e){
    document.getElementById("decision-count").textContent="—";
    document.getElementById("decision-source-breakdown").innerHTML='<div class="empty-state">Decision evidence unavailable</div>';
  }
}
async function refreshCatalogReconciliation(){
 try{
   const status=await getJson("/governor/catalog/reconciliation");
   document.getElementById("catalog-reconciliation-updated").textContent=new Date().toLocaleTimeString();
   document.getElementById("catalog-reconciliation-summary").innerHTML=[
     configRow("Added",String(status.added?.length||0)),
     configRow("Removed",String(status.removed?.length||0)),
     configRow("Changed",String(status.changed?.length||0)),
     configRow("Quarantined",String(status.quarantined?.length||0)),
     configRow("Approved",String(status.approved?.length||0)),
   ].join("");
 }catch(e){
   document.getElementById("catalog-reconciliation-updated").textContent="Unavailable";
   document.getElementById("catalog-reconciliation-summary").innerHTML='<div class="empty-state">Catalog reconciliation unavailable</div>';
 }
}
function activateTab(tab){
  if(!tabMeta[tab])tab="overview";
  document.body.classList.toggle("chat-active", tab === "chat");
  document.querySelectorAll(".nav button").forEach(button=>{
    const active=button.dataset.tab===tab;
    button.classList.toggle("active",active);
    button.setAttribute("aria-current",active?"page":"false");
    button.setAttribute("aria-selected",active?"true":"false");
    button.tabIndex=active?0:-1;
    button.setAttribute("aria-controls","view-"+button.dataset.tab);
  });
  document.querySelectorAll(".view").forEach(view=>{
    const active=view.id==="view-"+tab;
    view.classList.toggle("active",active);
    view.setAttribute("aria-hidden",active?"false":"true");
    if(active)view.removeAttribute("inert");
    else view.setAttribute("inert","");
  });
  document.getElementById("page-title").textContent=tabMeta[tab].title;
  document.getElementById("subtitle").textContent=tabMeta[tab].subtitle;
  if(location.hash!=="#"+tab)history.replaceState(null,"","#"+tab);
  if(tab==="models"){renderModels();refreshCatalogReconciliation();}
  if(tab==="routes")renderRoutes();
  if(tab==="requests")renderRequests();
  if(tab==="metrics")renderMetrics();
  if(tab==="decisions"){renderDecisions();refreshReplay();refreshExperiments();refreshProfileControls();refreshSecrets();refreshCalibration();refreshScores();refreshCost();}
  if(tab==="chat"){
    document.getElementById("chat-profile-value").textContent=chatProfile;
    if(!chatModelsLoaded)loadChatModels();
  }
  if(tab==="settings")renderConfig();
}
document.querySelectorAll(".nav button").forEach(button=>{
  button.addEventListener("click",()=>activateTab(button.dataset.tab));
  button.addEventListener("keydown",event=>{
    const buttons=[...document.querySelectorAll(".nav button")];
    const index=buttons.indexOf(button);
    let next=index;
    if(event.key==="ArrowRight"||event.key==="ArrowDown"){next=(index+1)%buttons.length;}
    else if(event.key==="ArrowLeft"||event.key==="ArrowUp"){next=(index-1+buttons.length)%buttons.length;}
    else if(event.key==="Home"){next=0;}
    else if(event.key==="End"){next=buttons.length-1;}
    else{return;}
    event.preventDefault();
    const target=buttons[next];
    activateTab(target.dataset.tab);
    target.focus({preventScroll:false});
  });
});
document.getElementById("model-search").addEventListener("input",applyModelFilters);
document.querySelectorAll("[data-sort]").forEach(button=>button.addEventListener("click",()=>{
  const key=button.dataset.sort;
  if(modelSort.key===key){
    modelSort.direction=modelSort.direction==="asc"?"desc":"asc";
  }else{
    modelSort={key,direction:"asc"};
  }
  applyModelFilters();
}));
document.querySelectorAll("#model-filters .filter-button").forEach(button=>button.addEventListener("click",()=>{
  document.querySelectorAll("#model-filters .filter-button").forEach(b=>{
    b.classList.remove("active");
    b.setAttribute("aria-pressed","false");
  });
  button.classList.add("active");
  button.setAttribute("aria-pressed","true");
  applyModelFilters();
}));
document.getElementById("model-table").addEventListener("click",event=>{
  const detailButton=event.target.closest("[data-detail]");
  if(detailButton){openModelDetail(detailButton.dataset.detail,detailButton);return;}
  const probeButton=event.target.closest("[data-probe]");
  if(probeButton){probeModel(probeButton.dataset.probe,probeButton);return;}
  const banButton=event.target.closest("[data-ban]");
  if(banButton)toggleBan(banButton.dataset.ban,banButton);
});
document.getElementById("route-table").addEventListener("click",event=>{
  const routeButton=event.target.closest("[data-route]");
  if(routeButton)openRouteDetail(routeButton.dataset.route,routeButton);
});
document.getElementById("request-table").addEventListener("click",event=>{
  const routeButton=event.target.closest("[data-route]");
  if(routeButton)openRouteDetail(routeButton.dataset.route,routeButton);
});
document.getElementById("request-search").addEventListener("input",applyRequestFilters);
document.getElementById("request-profile").addEventListener("change",applyRequestFilters);
document.getElementById("close-detail").addEventListener("click",closeDrawers);
document.getElementById("close-route").addEventListener("click",closeDrawers);
document.addEventListener("keydown",event=>{
  trapDrawerFocus(event);
  if(event.key==="Escape"&&activeDrawer){
    event.preventDefault();
    closeDrawers();
    return;
  }
  const target=event.target;
  const editable=target instanceof HTMLInputElement||target instanceof HTMLTextAreaElement||target instanceof HTMLSelectElement;
  if((event.metaKey||event.ctrlKey)&&event.key.toLowerCase()==="k"){
    event.preventDefault();
    const current=location.hash.slice(1)||"overview";
    const tab=current==="requests"?"requests":"models";
    activateTab(tab);
    requestAnimationFrame(()=>{
      document.getElementById(tab==="requests"?"request-search":"model-search")?.focus({preventScroll:false});
    });
  }else if(event.key==="/"&&!editable){
    event.preventDefault();
    activateTab("models");
    requestAnimationFrame(()=>document.getElementById("model-search")?.focus({preventScroll:false}));
  }
});
document.getElementById("refresh-routes").addEventListener("click",renderRoutes);
document.getElementById("refresh-config").addEventListener("click",renderConfig);
document.getElementById("refresh-metrics").addEventListener("click",renderMetrics);
document.getElementById("refresh-decisions").addEventListener("click",()=>{renderDecisions();refreshReplay();refreshExperiments();refreshProfileControls();refreshSecrets();refreshCalibration();refreshScores();refreshCost();});
document.getElementById("replay-run").addEventListener("click",runReplay);
document.getElementById("replay-cancel").addEventListener("click",cancelReplay);
document.getElementById("experiment-shadow").addEventListener("click",()=>setExperiment("/governor/experiments/shadow"));
document.getElementById("experiment-canary").addEventListener("click",()=>setExperiment("/governor/experiments/canary",{percent:0.10,minimum_samples:100}));
document.getElementById("experiment-canary-approve").addEventListener("click",()=>setExperiment("/governor/experiments/canary/approve",{approved_by:"operations-ui"}));
document.getElementById("experiment-canary-advance").addEventListener("click",()=>setExperiment("/governor/experiments/canary/advance"));
document.getElementById("experiment-rollback").addEventListener("click",()=>setExperiment("/governor/experiments/rollback"));
document.getElementById("control-maintenance").addEventListener("click",()=>setExperiment("/governor/control/maintenance",{enabled:true,reason:"operations-ui"}));
document.getElementById("control-kill").addEventListener("click",()=>setExperiment("/governor/control/kill-switch",{enabled:true,reason:"operations-ui"}));
document.getElementById("control-disable-coder").addEventListener("click",()=>setExperiment("/governor/profiles/coder/disable",{reason:"operations-ui"}));
document.getElementById("control-enable-coder").addEventListener("click",()=>setExperiment("/governor/profiles/coder/enable"));
document.getElementById("control-rollback").addEventListener("click",()=>setExperiment("/governor/control/rollback"));
document.getElementById("secret-test-upstream").addEventListener("click",()=>setExperiment("/governor/secrets/upstream_api_key/test"));
document.getElementById("decision-trace-table").addEventListener("click",event=>{
  const routeButton=event.target.closest("[data-route]");
  if(routeButton)openRouteDetail(routeButton.dataset.route,routeButton);
});
document.getElementById("chat-model-select").addEventListener("change",event=>{
  chatProfile=event.target.value||"coder";
  document.getElementById("chat-profile-value").textContent=chatProfile;
  updateChatProfileUI();
});
document.getElementById("chat-send").addEventListener("click",chatSend);
document.getElementById("chat-prompt").addEventListener("keydown",event=>{
  if(event.key==="Enter"&&!event.shiftKey){
    event.preventDefault();
    chatSend();
  }
});
document.getElementById("chat-prompt").addEventListener("input",event=>{
  chatPromptTouched=true;
  const prompt=event.currentTarget;
  if(prompt.value.trim()){
    prompt.removeAttribute("aria-invalid");
    const error=document.getElementById("chat-prompt-error");
    if(error)error.hidden=true;
  }
});
document.getElementById("chat-prompt").addEventListener("blur",event=>{
  const prompt=event.currentTarget;
  if(chatPromptTouched&&!prompt.value.trim()){
    prompt.setAttribute("aria-invalid","true");
    const error=document.getElementById("chat-prompt-error");
    if(error)error.hidden=false;
  }
});
document.getElementById("chat-systemone-questions").addEventListener("blur",event=>{
  if(chatProfile!=="systemone")return;
  const field=event.currentTarget;
  const error=document.getElementById("chat-systemone-error");
  try{
    const parsed=JSON.parse(field.value||"");
    if(!parsed||typeof parsed!=="object"||Array.isArray(parsed))throw new Error("Invalid JSON object");
    field.removeAttribute("aria-invalid");
    if(error)error.hidden=true;
  }catch(e){
    field.setAttribute("aria-invalid","true");
    if(error)error.hidden=false;
  }
});
document.getElementById("chat-systemone-questions").addEventListener("input",event=>{
  const field=event.currentTarget;
  try{
    const parsed=JSON.parse(field.value||"");
    if(parsed&&typeof parsed==="object"&&!Array.isArray(parsed)){
      field.removeAttribute("aria-invalid");
      const error=document.getElementById("chat-systemone-error");
      if(error)error.hidden=true;
    }
  }catch(e){}
});
document.getElementById("replay-models").addEventListener("input",event=>{
  if(event.currentTarget.value.trim()){
    event.currentTarget.removeAttribute("aria-invalid");
    const error=document.getElementById("replay-models-error");
    if(error)error.hidden=true;
  }
});
document.getElementById("replay-models").addEventListener("blur",event=>{
  if(!event.currentTarget.value.trim()){
    event.currentTarget.setAttribute("aria-invalid","true");
    const error=document.getElementById("replay-models-error");
    if(error)error.hidden=false;
  }
});
document.getElementById("refresh-page").addEventListener("click",()=>{
  refresh();
  const tab=location.hash.slice(1)||"overview";
  activateTab(tab);
});
window.addEventListener("hashchange",()=>activateTab(location.hash.slice(1)||"overview"));
function syncNavOrientation(){
  const nav=document.querySelector(".nav");
  if(nav)nav.setAttribute("aria-orientation",window.matchMedia("(max-width:900px)").matches?"horizontal":"vertical");
}
window.addEventListener("resize",()=>{
  syncNavOrientation();
  refresh();
});
initTheme();
syncNavOrientation();
document.getElementById("theme-toggle").addEventListener("click",()=>{
  const current=document.documentElement.dataset.theme==="light"?"light":"dark";
  applyTheme(current==="dark"?"light":"dark");
  showToast("Theme changed to "+(document.documentElement.dataset.theme||"dark")+" mode");
});
activateTab(location.hash.slice(1)||"overview");
loadChatModels();
startRealtime();
refresh();setInterval(refresh,30000);
</script>
</body></html>"""
    html = html.replace("{catalog_count}", str(catalog_count))
    html = html.replace("{chat_count}", str(chat_count))
    html = html.replace("{healthy_initial}", str(healthy_initial))
    html = html.replace("{total_initial}", str(total_initial))
    html = html.replace("{redis_initial}", redis_initial)
    html = html.replace(
        "{round(healthy_initial/total_initial*100)}%",
        f"{round(healthy_initial / total_initial * 100)}%",
    )
    html = html.replace(
        "{round(degraded_initial/total_initial*100)}%",
        f"{round(degraded_initial / total_initial * 100)}%",
    )
    html = html.replace(
        "{round(failed_initial/total_initial*100)}%",
        f"{round(failed_initial / total_initial * 100)}%",
    )
    html = html.replace("{leaderboard_initial}", leaderboard_initial)
    return Response(content=html, media_type="text/html")


@router.get("/metrics")
async def metrics() -> Response:
    return Response(
        content=generate_latest(),
        media_type=CONTENT_TYPE_LATEST,
    )
