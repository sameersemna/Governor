"""P2-T5 admin API and Prometheus metrics."""

from __future__ import annotations

from collections import Counter
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel

from governor.catalog import candidates_for, prior_for
from governor.health import HealthState, ModelHealth
from governor.probes import run_liveness_probe

router = APIRouter()


class BanRequest(BaseModel):
    reason: str = ""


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
    state.excluded_models.add(model_id)
    await state.health_store.set(
        ModelHealth(
            model_id=model_id,
            state=HealthState.EXCLUDED,
            last_failure=None,
        )
    )
    return {"id": model_id, "excluded": True, "reason": body.reason}


@router.post("/governor/models/{model_id:path}/unban")
async def unban_model(request: Request, model_id: str) -> dict[str, Any]:
    _guard(request)
    state = request.app.state.gov
    model = next((item for item in state.catalog if item.id == model_id), None)
    if model is None:
        raise HTTPException(status_code=404, detail=f"Unknown model: {model_id}")
    state.excluded_models.discard(model_id)
    await state.health_store.set(
        ModelHealth(
            model_id=model_id,
            state=HealthState.UNKNOWN,
        )
    )
    return {"id": model_id, "excluded": False}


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
        raise HTTPException(status_code=404, detail=f"Unknown route: {route_id}")
    return {"route_id": route_id, "legs": legs}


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
    state = request.app.state.gov
    ranked = []
    for profile_name, profile_cfg in state.cfg.profiles.items():
        for model in candidates_for(state.catalog, profile_cfg)[:10]:
            health = await state.health_store.get(model.id)
            priors = state.cfg.priors.get(profile_name, {"*": 0.5})
            prior_value = prior_for(model.id, dict(priors))
            ranked.append(
                f"<li><strong>{model.id}</strong> &middot; {profile_name} &middot; "
                f"{health.state.value} &middot; prior "
                f"{prior_value:.2f}"
                "</li>"
            )
    ranking_html = "<br>".join(ranked)
    health_states = {
        model.id: (await state.health_store.get(model.id)).state.value
        for model in state.catalog[:100]
    }
    health_html = "<br>".join(
        f"<li>{model_id}: {state_name}</li>" for model_id, state_name in health_states.items()
    )
    recent_failures = [
        route
        for route in state.route_legs.values()
        if any(leg.get("status") != "ok" for leg in route)
    ][-20:]
    failures_html = (
        "<br>".join(f"<li>{route}</li>" for route in recent_failures)
        or "<li>No recent failures</li>"
    )
    html = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width">
<title>Governor Status</title>
<style>
body{{font-family:sans-serif;max-width:1000px;margin:auto;padding:1rem}}
section{{border:1px solid #ddd;border-radius:.5rem;padding:1rem;margin:.75rem 0}}
ul{{padding-left:1.2rem}}
</style>
<meta http-equiv=\"refresh\" content=\"30\"></head><body>
<h1>Governor Status</h1>
<section><h2>Rankings</h2><ul>{ranking_html or "<li>No candidates</li>"}</ul></section>
<section><h2>Health</h2><ul>{health_html or "<li>No models</li>"}</ul></section>
<section><h2>Recent failures</h2><ul>{failures_html}</ul></section>
<section><h2>Upstream</h2><p>{state.cfg.upstream.name}: {state.cfg.upstream.base_url}</p>
<p>Catalog size: {len(state.catalog)}</p></section>
</body></html>"""
    return Response(content=html, media_type="text/html")


@router.get("/metrics")
async def metrics() -> Response:
    return Response(
        content=generate_latest(),
        media_type=CONTENT_TYPE_LATEST,
    )
