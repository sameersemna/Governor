"""A scriptable fake 9Router for tests.

Serves the real model list snapshot from ``tests/fixtures/9router_models.json`` and lets a
test decide, per model id, how chat completions behave::

    fake = FakeUpstream()
    fake.script("nvidia/openai/gpt-oss-20b", Behaviour.ok("hello"))
    fake.script("groq/openai/gpt-oss-120b", Behaviour.status(429, retry_after=60))
    fake.script("ps/laguna-s-2.1", Behaviour.slow(ttft_s=30))
    app = fake.app            # mount with httpx.ASGITransport(app=fake.app)

Every received request is recorded in ``fake.calls`` so tests can assert on routing.
Unscripted models answer ``Behaviour.ok()``.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "9router_models.json"


@dataclass
class Behaviour:
    # ok | status | slow | tool_call | garbage | cut_stream |
    # invalid_completion | midstream_error | stream_error
    kind: str = "ok"
    text: str = "OK"
    status_code: int = 200
    retry_after: int | None = None
    ttft_s: float = 0.0
    tool_name: str = "noop"
    tool_args: dict[str, Any] = field(default_factory=dict)

    @staticmethod
    def ok(text: str = "OK") -> Behaviour:
        return Behaviour("ok", text=text)

    @staticmethod
    def status(code: int, retry_after: int | None = None) -> Behaviour:
        return Behaviour("status", status_code=code, retry_after=retry_after)

    @staticmethod
    def slow(ttft_s: float, text: str = "OK") -> Behaviour:
        return Behaviour("slow", text=text, ttft_s=ttft_s)

    @staticmethod
    def tool_call(name: str, args: dict[str, Any]) -> Behaviour:
        return Behaviour("tool_call", tool_name=name, tool_args=args)

    @staticmethod
    def garbage() -> Behaviour:
        """200 OK but a body that is not valid chat-completion JSON."""
        return Behaviour("garbage")

    @staticmethod
    def cut_stream(text: str = "partial ") -> Behaviour:
        """Streams some chunks, then drops the connection without [DONE]."""
        return Behaviour("cut_stream", text=text)

    @staticmethod
    def invalid_completion() -> Behaviour:
        """200 OK with a JSON body that is not a usable chat completion."""
        return Behaviour("invalid_completion")

    @staticmethod
    def midstream_error(text: str = "partial ") -> Behaviour:
        """Streams a first chunk, then drops the connection with an HTTP read error."""
        return Behaviour("midstream_error", text=text)

    @staticmethod
    def stream_error() -> Behaviour:
        """Returns HTTP 200 with an SSE error before any content."""
        return Behaviour("stream_error")


class FakeUpstream:
    def __init__(self, models_payload: dict[str, Any] | None = None) -> None:
        self.models_payload = models_payload or json.loads(FIXTURE.read_text())
        self.behaviours: dict[str, Behaviour] = {}
        self.calls: list[dict[str, Any]] = []
        self.systemone_calls: list[dict[str, Any]] = []
        self.app = self._build()

    def script(self, model_id: str, behaviour: Behaviour) -> None:
        self.behaviours[model_id] = behaviour

    def calls_for(self, model_id: str) -> list[dict[str, Any]]:
        return [c for c in self.calls if c.get("model") == model_id]

    # ------------------------------------------------------------------ app
    def _build(self) -> FastAPI:
        app = FastAPI()

        @app.get("/v1/models")
        async def models() -> dict[str, Any]:
            return self.models_payload

        @app.post("/v1/chat/completions")
        async def chat(request: Request) -> Response:
            body = await request.json()
            self.calls.append(body)
            model = body.get("model", "")
            b = self.behaviours.get(model, Behaviour.ok())
            if b.kind == "status":
                headers = {"retry-after": str(b.retry_after)} if b.retry_after else {}
                return JSONResponse(
                    {"error": {"message": f"fake {b.status_code}", "code": b.status_code}},
                    status_code=b.status_code,
                    headers=headers,
                )
            if b.kind == "garbage":
                return Response("<html>upstream proxy error</html>", media_type="text/html")
            if b.kind == "invalid_completion":
                return JSONResponse(
                    {"id": "chatcmpl-invalid", "object": "chat.completion", "choices": []}
                )
            if b.ttft_s:
                await asyncio.sleep(b.ttft_s)
            if body.get("stream"):
                return StreamingResponse(_stream(model, b), media_type="text/event-stream")
            return JSONResponse(_completion(model, b))

        @app.post("/v1/systemone")
        async def systemone(request: Request) -> Response:
            body = await request.json()
            self.systemone_calls.append(body)
            model = str(body.get("model") or "")
            questions = body.get("questions") if isinstance(body.get("questions"), dict) else {}
            answers: dict[str, Any] = {}
            for name in questions:
                answers[name] = {
                    "choice": "positive" if name == "sentiment" else "normal",
                    "confidence": 0.9,
                    "probabilities": {},
                }
            if not answers:
                answers = {
                    "task_type": {
                        "choice": "chat",
                        "confidence": 0.9,
                        "probabilities": {"chat": 0.9},
                    },
                    "complexity": {
                        "choice": "normal",
                        "confidence": 0.9,
                        "probabilities": {"normal": 0.9},
                    },
                }
            return JSONResponse(
                {
                    "model": model,
                    "answers": answers,
                    "usage": {"input_tokens": 10, "output_tokens": 1},
                }
            )

        return app


def _completion(model: str, b: Behaviour) -> dict[str, Any]:
    msg: dict[str, Any] = {"role": "assistant", "content": b.text}
    finish = "stop"
    if b.kind == "tool_call":
        msg = {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": b.tool_name, "arguments": json.dumps(b.tool_args)},
                }
            ],
        }
        finish = "tool_calls"
    return {
        "id": "chatcmpl-fake",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [{"index": 0, "message": msg, "finish_reason": finish}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12},
    }


async def _stream(model: str, b: Behaviour) -> AsyncIterator[bytes]:
    if b.kind == "stream_error":
        yield b'data: {"error":{"message":"upstream stream error","code":"503"}}\n\n'
        return
    words = b.text.split(" ")
    for i, w in enumerate(words):
        chunk = {
            "id": "chatcmpl-fake",
            "object": "chat.completion.chunk",
            "model": model,
            "choices": [
                {"index": 0, "delta": {"content": w + (" " if i < len(words) - 1 else "")}}
            ],
        }
        yield f"data: {json.dumps(chunk)}\n\n".encode()
        await asyncio.sleep(0)
    if b.kind in {"cut_stream", "midstream_error"}:
        return
    final = {
        "id": "chatcmpl-fake",
        "object": "chat.completion.chunk",
        "model": model,
        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
    }
    yield f"data: {json.dumps(final)}\n\n".encode()
    yield b"data: [DONE]\n\n"
