"""P3-T2 cascade pattern tests."""

from __future__ import annotations

from governor.router.patterns import CascadeResult, cascade
from tests.fakes.fake_upstream import Behaviour, FakeUpstream


async def test_cascade_accepts_complete_draft_without_escalating(
    fake_upstream: FakeUpstream,
) -> None:
    drafter = "ps/laguna-s-2.1"
    top = "cl/anthropic/claude-opus-5.5"
    fake_upstream.script(drafter, Behaviour.ok("complete answer"))
    fake_upstream.script(top, Behaviour.ok("strong answer"))

    result = await cascade(
        fake_upstream.app,
        drafter=drafter,
        escalator=top,
        body={
            "messages": [{"role": "user", "content": "Implement a parser"}],
            "stream": False,
        },
        draft_gate=lambda answer: True,
        now=100,
        ttft_deadline_s=0.5,
    )

    assert result.accepted is True
    assert result.answer == "complete answer"
    assert [call["model"] for call in fake_upstream.calls] == [drafter]


async def test_cascade_escalates_on_decision_gate_no(
    fake_upstream: FakeUpstream,
) -> None:
    drafter = "ps/laguna-s-2.1"
    top = "cl/anthropic/claude-opus-5.5"
    fake_upstream.script(drafter, Behaviour.ok("draft needs work"))
    fake_upstream.script(top, Behaviour.ok("correct answer"))

    result = await cascade(
        fake_upstream.app,
        drafter=drafter,
        escalator=top,
        body={
            "messages": [{"role": "user", "content": "Solve hard bug"}],
            "stream": False,
        },
        draft_gate=lambda answer: False,
        now=100,
        ttft_deadline_s=0.5,
    )

    assert result.accepted is True
    assert result.answer == "correct answer"
    assert [call["model"] for call in fake_upstream.calls] == [drafter, top]


async def test_cascade_rejects_truncated_draft(
    fake_upstream: FakeUpstream,
) -> None:
    drafter = "ps/laguna-s-2.1"
    top = "cl/anthropic/claude-opus-5.5"
    fake_upstream.script(drafter, Behaviour.ok("draft..."))
    fake_upstream.script(top, Behaviour.ok("complete answer"))

    result = await cascade(
        fake_upstream.app,
        drafter=drafter,
        escalator=top,
        body={
            "messages": [{"role": "user", "content": "Solve hard bug"}],
            "stream": False,
        },
        draft_gate=lambda answer: True,
        now=100,
        ttft_deadline_s=0.5,
        hard_checks={
            "non_empty": True,
            "not_truncated": True,
            "tool_json_valid": True,
        },
    )

    assert result.accepted is True
    assert result.answer == "complete answer"
    assert [call["model"] for call in fake_upstream.calls] == [drafter, top]


async def test_cascade_stream_replays_final_answer_as_sse(
    fake_upstream: FakeUpstream,
) -> None:
    drafter = "ps/laguna-s-2.1"
    top = "cl/anthropic/claude-opus-5.5"
    fake_upstream.script(drafter, Behaviour.ok("draft"))
    fake_upstream.script(top, Behaviour.ok("final answer"))

    result = await cascade(
        fake_upstream.app,
        drafter=drafter,
        escalator=top,
        body={
            "messages": [{"role": "user", "content": "Solve"}],
            "stream": True,
        },
        draft_gate=lambda answer: False,
        now=100,
        ttft_deadline_s=0.5,
    )

    assert isinstance(result, CascadeResult)
    assert result.accepted is True
    assert result.sse_text
    assert "final answer" in result.sse_text


async def test_cascade_escalator_failure_uses_ranked_fallback(
    fake_upstream: FakeUpstream,
) -> None:
    drafter = "ps/laguna-s-2.1"
    escalator = "cl/anthropic/claude-opus-5.5"
    fallback_escalator = "nvidia/nemotron-3-ultra-550b-a55b"
    fake_upstream.script(drafter, Behaviour.ok("draft needs work"))
    fake_upstream.script(escalator, Behaviour.status(503))
    fake_upstream.script(fallback_escalator, Behaviour.ok("ranked fallback answer"))

    result = await cascade(
        fake_upstream.app,
        drafter=drafter,
        escalator=escalator,
        fallback_escalators=[fallback_escalator],
        body={
            "messages": [{"role": "user", "content": "Solve hard bug"}],
            "stream": False,
        },
        draft_gate=lambda answer: False,
        now=100,
        ttft_deadline_s=0.5,
    )

    assert result.accepted is True
    assert result.answer == "ranked fallback answer"
    assert [call["model"] for call in fake_upstream.calls] == [
        drafter,
        escalator,
        fallback_escalator,
    ]


async def test_cascade_all_upstream_failures_are_rejected(
    fake_upstream: FakeUpstream,
) -> None:
    drafter = "ps/laguna-s-2.1"
    top = "cl/anthropic/claude-opus-5.5"
    fake_upstream.script(drafter, Behaviour.status(503))
    fake_upstream.script(top, Behaviour.status(503))

    result = await cascade(
        fake_upstream.app,
        drafter=drafter,
        escalator=top,
        body={"messages": [{"role": "user", "content": "Solve"}]},
        draft_gate=lambda answer: True,
        now=100,
        ttft_deadline_s=0.5,
    )

    assert result.accepted is False
