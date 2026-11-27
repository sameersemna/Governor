"""Focused tests for low-coverage resilience and adapter branches."""

from __future__ import annotations

import httpx

from governor.config import GovernorConfig
from governor.evals.runner import (
    EvalTask,
    grade_task,
)
from governor.evals.runner import main as eval_main
from governor.router.decision import SystemOneDecisionClient
from governor.router.features import extract
from tests.fakes.fake_upstream import FakeUpstream


def test_unknown_eval_grader_is_rejected() -> None:
    task = EvalTask(
        id="unknown",
        profile="coder",
        task_type="chat",
        prompt="test",
        image=None,
        tools=[],
        grader={"kind": "unknown"},
    )

    result = grade_task(task, "answer", 1)

    assert result.passed is False
    assert "Unknown grader" in result.detail


def test_eval_cli_main_lists_tasks(monkeypatch: object) -> None:
    args = [
        "governor-eval",
        "--profile",
        "coder",
    ]
    monkeypatch.setattr("sys.argv", args)  # type: ignore[attr-defined]

    eval_main()


async def test_decision_malformed_native_payload_falls_back(
    cfg: GovernorConfig,
) -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"unexpected": "payload"})

    client = SystemOneDecisionClient(
        cfg,
        transport=httpx.MockTransport(handler),
    )
    features = extract(
        "coder",
        {"messages": [{"role": "user", "content": "Explain HTTP caching"}]},
        {},
    )
    try:
        decision = await client.decide(features)
    finally:
        await client.aclose()

    assert decision.source == "heuristic"


async def test_decision_native_cloudflare_result_is_parsed(
    cfg: GovernorConfig,
) -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "result": {
                    "answers": {
                        "task_type": {
                            "choice": "debug",
                            "probabilities": {"debug": 0.9},
                            "confidence": 0.9,
                        },
                        "complexity": {
                            "choice": "normal",
                            "probabilities": {"normal": 0.8},
                            "confidence": 0.8,
                        },
                    }
                }
            },
        )

    client = SystemOneDecisionClient(
        cfg,
        transport=httpx.MockTransport(handler),
    )
    features = extract(
        "coder",
        {"messages": [{"role": "user", "content": "Fix traceback"}]},
        {},
    )
    try:
        decision = await client.decide(features)
    finally:
        await client.aclose()

    assert decision.task_type == "debug"


async def test_fake_upstream_catalog_branch_is_live(
    cfg: GovernorConfig,
    fake_upstream: FakeUpstream,
) -> None:
    transport = httpx.ASGITransport(app=fake_upstream.app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://upstream",
    ) as client:
        response = await client.get("/v1/models")

    assert response.status_code == 200
