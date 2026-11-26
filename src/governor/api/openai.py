"""OpenAI-compatible chat-completions API."""

from __future__ import annotations

import uuid
from typing import Any

import httpx
from fastapi import APIRouter, Header, Request
from fastapi.responses import JSONResponse, StreamingResponse

from governor.catalog import UpstreamModel
from governor.errors import classify_status
from governor.router.features import extract
from governor.router.select import select_route
from governor.telemetry import RequestLeg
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
    catalog: list[UpstreamModel] = state.catalog
    route = select_route(
        catalog,
        cfg.profiles[profile],
        features,
        priors=cfg.priors.get(profile, {}),
        now=uuid.uuid4().time,
    )
    route_id = str(uuid.uuid4())

    if not route.primary:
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

    chosen = x_governor_model or route.primary
    upstream_body = dict(body)
    upstream_body["model"] = chosen
    upstream: UpstreamClient = state.upstream

    try:
        if upstream_body.get("stream") is True:
            response = await upstream._http.send(
                upstream._http.build_request(
                    "POST",
                    "chat/completions",
                    json=upstream_body,
                ),
                stream=True,
            )
        else:
            response = await upstream.chat_completion(upstream_body)
    except httpx.HTTPError:
        return JSONResponse(
            status_code=502,
            content={
                "error": {
                    "message": "Upstream request failed",
                    "type": "upstream_failed",
                    "code": "upstream_failed",
                }
            },
            headers={
                "x-governor-route-id": route_id,
                "x-governor-fallbacks": "0",
                "x-governor-reason": route.reason,
            },
        )

    if response.status_code >= 400:
        failure = classify_status(response.status_code, response.text)
        await response.aread()
        await state.telemetry.enqueue(
            RequestLeg(
                route_id=route_id,
                profile=profile,
                model_id=chosen,
                leg_role="primary",
                pattern=route.pattern,
                stream=bool(upstream_body.get("stream")),
                ok=False,
                failure=failure.value if failure else "upstream_failed",
            )
        )
        return JSONResponse(
            status_code=response.status_code,
            content=response.json()
            if response.headers.get("content-type", "").startswith("application/json")
            else {
                "error": {
                    "message": "Upstream error",
                    "type": failure.value if failure else "upstream_failed",
                }
            },
            headers={
                "x-governor-model": chosen,
                "x-governor-route-id": route_id,
                "x-governor-fallbacks": "0",
                "x-governor-reason": route.reason,
            },
        )

    if upstream_body.get("stream") is True:

        async def stream() -> Any:
            async for chunk in response.aiter_bytes():
                yield chunk

        rewritten = response.headers.copy()
        await state.telemetry.enqueue(
            RequestLeg(
                route_id=route_id,
                profile=profile,
                model_id=chosen,
                leg_role="primary",
                pattern=route.pattern,
                stream=True,
                ok=True,
            )
        )
        return StreamingResponse(
            stream(),
            status_code=response.status_code,
            media_type="text/event-stream",
            headers={
                **dict(rewritten),
                "x-governor-model": chosen,
                "x-governor-route-id": route_id,
                "x-governor-fallbacks": "0",
                "x-governor-reason": route.reason,
            },
        )

    payload = response.json()
    if cfg.server.rewrite_model_field and isinstance(payload, dict):
        payload["model"] = profile
    await state.telemetry.enqueue(
        RequestLeg(
            route_id=route_id,
            profile=profile,
            model_id=chosen,
            leg_role="primary",
            pattern=route.pattern,
            stream=False,
            ok=True,
        )
    )
    return JSONResponse(
        status_code=response.status_code,
        content=payload,
        headers={
            "x-governor-model": chosen,
            "x-governor-route-id": route_id,
            "x-governor-fallbacks": "0",
            "x-governor-reason": route.reason,
        },
    )
