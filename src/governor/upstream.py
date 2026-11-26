"""HTTP client for the upstream OpenAI-compatible router (9Router)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import httpx

from governor.catalog import UpstreamModel, parse_models
from governor.config import GovernorConfig


class UpstreamClient:
    def __init__(
        self,
        cfg: GovernorConfig,
        api_key: str = "",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.cfg = cfg
        headers = {"authorization": f"Bearer {api_key}"} if api_key else {}
        self._http = httpx.AsyncClient(
            base_url=cfg.upstream.base_url.rstrip("/") + "/",
            headers=headers,
            timeout=httpx.Timeout(
                cfg.upstream.read_timeout_s, connect=cfg.upstream.connect_timeout_s
            ),
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def list_models(self) -> list[UpstreamModel]:
        r = await self._http.get("models")
        r.raise_for_status()
        return parse_models(r.json(), self.cfg.catalog)

    async def chat_completion(
        self,
        body: dict[str, Any],
        request_timeout: float | httpx.Timeout | None = None,
    ) -> httpx.Response:
        """Non-streaming call. Caller classifies failures (governor.errors)."""
        # TODO(P1-T5): add telemetry hooks
        return await self._http.post(
            "chat/completions",
            json=body,
            timeout=request_timeout,
        )

    async def stream_chat_completion(self, body: dict[str, Any]) -> AsyncIterator[bytes]:
        """Streaming call yielding raw SSE bytes.

        TODO(P1-T4): enforce routing.ttft_deadline_s on the *first* chunk so the router can
        fall back before anything is sent to the client. After the first byte: no fallback.
        """
        raise NotImplementedError
        yield b""  # pragma: no cover
