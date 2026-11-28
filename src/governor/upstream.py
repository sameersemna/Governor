"""HTTP client for the upstream OpenAI-compatible router (9Router)."""

from __future__ import annotations

import asyncio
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

    def set_api_key(self, api_key: str) -> None:
        if api_key:
            self._http.headers["authorization"] = f"Bearer {api_key}"
        else:
            self._http.headers.pop("authorization", None)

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
        return await self._http.post(
            "chat/completions",
            json=body,
            timeout=request_timeout,
        )

    async def stream_chat_completion(
        self,
        body: dict[str, Any],
        *,
        ttft_deadline_s: float,
    ) -> AsyncIterator[bytes]:
        """Streaming call yielding raw SSE bytes.

        The deadline applies only to the first chunk. Once the first chunk is returned,
        this iterator owns the remaining stream and never switches models.
        """
        async with self._http.stream(
            "POST",
            "chat/completions",
            json=body,
            timeout=ttft_deadline_s,
        ) as response:
            if response.status_code >= 400:
                await response.aread()
                raise httpx.HTTPStatusError(
                    f"upstream returned {response.status_code}",
                    request=response.request,
                    response=response,
                )
            lines = response.aiter_lines()
            async with asyncio.timeout(ttft_deadline_s):
                try:
                    first_line = await anext(lines)
                except StopAsyncIteration:
                    return
            if first_line:
                yield (first_line + "\n").encode()
            async for line in lines:
                if line:
                    yield (line + "\n").encode()
