"""FastAPI application factory and entrypoint."""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
import uvicorn
from fastapi import FastAPI

from governor.api.openai import router as openai_router
from governor.catalog import UpstreamModel
from governor.config import GovernorConfig, Secrets, load_config
from governor.upstream import UpstreamClient


class AppState:
    """Process-wide state. Real persistence lives in Postgres/Redis (see docs/DATA_MODEL.md)."""

    def __init__(
        self,
        cfg: GovernorConfig,
        upstream: UpstreamClient,
        secrets: Secrets,
    ) -> None:
        self.cfg = cfg
        self.upstream = upstream
        self.secrets = secrets
        self.catalog: list[UpstreamModel] = []
        self.catalog_loaded_at: float = 0.0

    async def refresh_catalog(self) -> None:
        self.catalog = await self.upstream.list_models()
        self.catalog_loaded_at = time.time()


def create_app(
    cfg: GovernorConfig | None = None,
    secrets: Secrets | None = None,
    upstream_transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    cfg = cfg or load_config()
    secrets = secrets or Secrets()
    state = AppState(
        cfg,
        UpstreamClient(cfg, secrets.upstream_api_key, upstream_transport),
        secrets,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        await state.refresh_catalog()
        # TODO(P1-T6): start scheduler (catalog refresh, liveness probes, sweeps, evals)
        yield
        await state.upstream.aclose()

    app = FastAPI(title="Governor", version="0.0.1", lifespan=lifespan)
    app.state.gov = state

    @app.get("/healthz")
    async def healthz() -> dict[str, Any]:
        return {"ok": True, "catalog_size": len(state.catalog)}

    @app.get("/v1/models")
    async def models() -> dict[str, Any]:
        created = int(state.catalog_loaded_at)
        return {
            "object": "list",
            "data": [
                {
                    "id": name,
                    "object": "model",
                    "created": created,
                    "owned_by": "governor",
                    "description": p.description,
                }
                for name, p in cfg.profiles.items()
            ],
        }

    app.include_router(openai_router, prefix="/v1")
    # TODO(P2-T5): include governor.api.admin router (/governor/*) and /metrics
    return app


def run() -> None:
    cfg = load_config()
    uvicorn.run(create_app(cfg), host=cfg.server.host, port=cfg.server.port)


if __name__ == "__main__":
    run()
