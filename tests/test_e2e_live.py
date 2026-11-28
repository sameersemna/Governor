"""Live E2E smoke tests against a running Governor service."""

from __future__ import annotations

import os

import httpx
import pytest


@pytest.mark.live
async def test_live_governor_models_and_chat_smoke() -> None:
    base_url = os.environ.get(
        "GOVERNOR_E2E_BASE_URL",
        "http://127.0.0.1:20140",
    )
    async with httpx.AsyncClient(base_url=base_url, timeout=180) as client:
        models = await client.get("/v1/models")
        assert models.status_code == 200
        ids = {item["id"] for item in models.json()["data"]}
        assert {
            "coder",
            "coder-high",
            "vision",
            "text2image",
            "systemone",
            "agent",
            "research",
            "long-context",
            "reasoning",
            "document",
        } <= ids

        response = await client.post(
            "/v1/chat/completions",
            json={
                "model": "coder",
                "messages": [{"role": "user", "content": "Reply with exactly: ready"}],
                "stream": False,
                "max_tokens": 1,
            },
        )
        assert response.status_code == 200
        assert response.headers.get("x-governor-model")
