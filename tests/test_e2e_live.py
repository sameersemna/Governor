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
    api_key = os.environ.get("GOVERNOR_API_KEY", "")
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    async with httpx.AsyncClient(
        base_url=base_url,
        timeout=180,
        headers=headers,
    ) as client:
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

        systemone = await client.post(
            "/v1/chat/completions",
            json={
                "model": "systemone",
                "messages": [{"role": "user", "content": "The patient is stable and improving."}],
                "questions": {
                    "sentiment": {
                        "type": "choice",
                        "instructions": "Choose the sentiment.",
                        "criteria": {
                            "positive": "positive or improving",
                            "negative": "negative or worsening",
                            "neutral": "neutral",
                        },
                    }
                },
                "stream": False,
                "max_tokens": 64,
            },
        )
        assert systemone.status_code in {200, 503}

        text2image = await client.post(
            "/v1/chat/completions",
            json={
                "model": "text2image",
                "messages": [{"role": "user", "content": "Draw a simple red circle"}],
                "modalities": ["image", "text"],
                "stream": False,
                "max_tokens": 64,
            },
        )
        assert text2image.status_code in {200, 502, 503}
