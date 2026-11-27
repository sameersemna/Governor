"""Cross-module resilience and branch coverage tests."""

from __future__ import annotations

import httpx

from governor.config import GovernorConfig
from governor.db.repositories import (
    EvalRepository,
    ProbeRepository,
    RequestLogRepository,
    RouteTraceRepository,
)
from governor.router.decision import SystemOneDecisionClient
from governor.router.features import extract
from governor.router.scoring import compute_scores
from governor.telemetry import RedisClientRetryTracker
from governor.upstream import UpstreamClient
from tests.fakes.fake_upstream import Behaviour, FakeUpstream


async def test_upstream_stream_chat_completion_yields_first_and_remaining_lines(
    cfg: GovernorConfig,
    fake_upstream: FakeUpstream,
) -> None:
    fake_upstream.script(
        "ps/laguna-s-2.1",
        Behaviour.ok("stream answer"),
    )
    client = UpstreamClient(
        cfg,
        transport=httpx.ASGITransport(app=fake_upstream.app),
    )
    try:
        chunks = [
            chunk
            async for chunk in client.stream_chat_completion(
                {
                    "model": "ps/laguna-s-2.1",
                    "messages": [{"role": "user", "content": "hi"}],
                    "stream": True,
                },
                ttft_deadline_s=1,
            )
        ]
    finally:
        await client.aclose()

    assert chunks
    joined = b"".join(chunks)
    assert b"chatcmpl-fake" in joined
    assert b"[DONE]" in joined


async def test_decision_redis_failure_degrades_to_heuristic(
    cfg: GovernorConfig,
) -> None:
    class BrokenRedis:
        async def get(self, name: str) -> None:
            raise ConnectionError("redis down")

        async def setex(self, name: str, seconds: int, value: str) -> None:
            raise ConnectionError("redis down")

    client = SystemOneDecisionClient(
        cfg,
        redis=BrokenRedis(),
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                400,
                json={"error": "unsupported"},
            )
        ),
    )
    features = extract(
        "coder",
        {"messages": [{"role": "user", "content": "Traceback: failing test"}]},
        {},
    )
    try:
        decision = await client.decide(features)
    finally:
        await client.aclose()

    assert decision.source == "heuristic"
    assert decision.task_type == "debug"


async def test_retry_redis_failure_never_blocks_route() -> None:
    class BrokenRedis:
        async def get(self, name: str) -> None:
            raise ConnectionError("redis down")

        async def set(self, name: str, value: str, ex: int) -> None:
            raise ConnectionError("redis down")

    tracker = RedisClientRetryTracker(BrokenRedis())

    assert await tracker.check("session", "Fix bug") is None
    await tracker.record("session", "Fix bug", "route")


async def test_eval_repository_raises_or_commits_in_offline_db(monkeypatch: object) -> None:
    class BrokenEngine:
        pass

    repository = EvalRepository(BrokenEngine())  # type: ignore[arg-type]
    try:
        await repository.write_results(
            suite_hash="a" * 64,
            results=[],
        )
    except Exception:
        return
    raise AssertionError("offline DB unexpectedly succeeded")


def test_scoring_coercion_handles_mappings_and_decays(
    cfg: GovernorConfig,
) -> None:
    scores = compute_scores(
        models=[],
        profile="coder",
        task_type="debug",
        priors={"*": 0.5},
        weights=cfg.profiles["coder"].weights,
        now=1000,
        request_logs=[
            {
                "model_id": "free/a",
                "profile": "coder",
                "task_type": "debug",
                "at": 900,
                "ok": False,
                "failure": "server",
                "ttft_ms": 100,
                "total_ms": 1000,
                "completion_tokens": 10,
            }
        ],
        probe_results=[
            {
                "model_id": "free/a",
                "at": 950,
                "ok": True,
            }
        ],
        eval_results=[
            {
                "model_id": "free/a",
                "profile": "coder",
                "task_type": "debug",
                "score": True,
                "at": 950,
            }
        ],
        scoring_config=cfg.scoring,
    )

    assert scores == []


async def test_upstream_stream_chat_completion_rejects_http_error(
    cfg: GovernorConfig,
) -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={"error": "quota"})

    client = UpstreamClient(
        cfg,
        transport=httpx.MockTransport(handler),
    )
    try:
        iterator = client.stream_chat_completion(
            {"model": "ps/laguna-s-2.1", "messages": []},
            ttft_deadline_s=1,
        )
        try:
            await anext(iterator)
        except httpx.HTTPStatusError:
            caught = True
        else:
            caught = False
    finally:
        await client.aclose()

    assert caught is True


async def test_history_read_repositories_return_empty_on_offline_db() -> None:
    class BrokenEngine:
        pass

    request_repo = RequestLogRepository(BrokenEngine())  # type: ignore[arg-type]
    probe_repo = ProbeRepository(BrokenEngine())  # type: ignore[arg-type]
    eval_repo = EvalRepository(BrokenEngine())  # type: ignore[arg-type]
    trace_repo = RouteTraceRepository(BrokenEngine())  # type: ignore[arg-type]

    assert await request_repo.list_recent(limit=100) == []
    assert await probe_repo.list_recent(limit=100) == []
    assert await eval_repo.list_recent(limit=100) == []
    assert await trace_repo.list_recent(limit=100) == []
    assert await trace_repo.get("00000000-0000-0000-0000-000000000001") is None


async def test_upstream_stream_chat_completion_timeout(
    cfg: GovernorConfig,
) -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    client = UpstreamClient(
        cfg,
        transport=httpx.MockTransport(handler),
    )
    try:
        iterator = client.stream_chat_completion(
            {"model": "ps/laguna-s-2.1", "messages": []},
            ttft_deadline_s=0.01,
        )
        try:
            await anext(iterator)
        except httpx.ReadTimeout:
            caught = True
        else:
            caught = False
    finally:
        await client.aclose()

    assert caught is True
