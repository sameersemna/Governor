"""P3-T3 critique pattern tests."""

from __future__ import annotations

from governor.router.patterns import CritiqueResult, critique
from tests.fakes.fake_upstream import Behaviour, FakeUpstream


async def test_critique_runs_drafter_critic_revision_once(
    fake_upstream: FakeUpstream,
) -> None:
    drafter = "cl/anthropic/claude-opus-5.5"
    critic = "gemini/gemini-4-argon"
    fake_upstream.script(drafter, Behaviour.ok("draft answer"))
    fake_upstream.script(critic, Behaviour.ok("Found defect: missing null check"))

    result = await critique(
        fake_upstream.app,
        drafter=drafter,
        critic=critic,
        body={
            "messages": [{"role": "user", "content": "Review this diff"}],
            "stream": False,
        },
        now=100,
        ttft_deadline_s=0.5,
    )

    assert isinstance(result, CritiqueResult)
    assert result.answer
    assert len(fake_upstream.calls) == 3


async def test_critique_rejects_same_family_critic(
    fake_upstream: FakeUpstream,
) -> None:
    drafter = "cl/anthropic/claude-opus-5.5"
    critic = "cl/anthropic/claude-sonnet-5.5"

    result = await critique(
        fake_upstream.app,
        drafter=drafter,
        critic=critic,
        body={"messages": [{"role": "user", "content": "Review"}]},
        now=100,
        ttft_deadline_s=0.5,
        drafter_family="anthropic",
        critic_family="anthropic",
    )

    assert result.accepted is False
    assert result.error == "critic_must_use_different_family"
    assert fake_upstream.calls == []


async def test_critique_without_concrete_defects_accepts_draft(
    fake_upstream: FakeUpstream,
) -> None:
    drafter = "cl/anthropic/claude-opus-5.5"
    critic = "gemini/gemini-4-argon"
    fake_upstream.script(drafter, Behaviour.ok("final clean answer"))
    fake_upstream.script(critic, Behaviour.ok("No concrete defects"))

    result = await critique(
        fake_upstream.app,
        drafter=drafter,
        critic=critic,
        body={"messages": [{"role": "user", "content": "Review"}]},
        now=100,
        ttft_deadline_s=0.5,
    )

    assert result.accepted is True
    assert result.answer == "final clean answer"
    assert len(fake_upstream.calls) == 2


async def test_critique_critic_failure_uses_ranked_fallback(
    fake_upstream: FakeUpstream,
) -> None:
    drafter = "cl/anthropic/claude-opus-5.5"
    critic = "gemini/gemini-4-argon"
    fallback_critic = "nvidia/nemotron-3-ultra-550b-a55b"
    fake_upstream.script(drafter, Behaviour.ok("draft answer"))
    fake_upstream.script(critic, Behaviour.status(503))
    fake_upstream.script(fallback_critic, Behaviour.ok("No concrete defects"))

    result = await critique(
        fake_upstream.app,
        drafter=drafter,
        critic=critic,
        fallback_critics=[fallback_critic],
        body={
            "messages": [{"role": "user", "content": "Review this diff"}],
            "stream": False,
        },
        now=100,
        ttft_deadline_s=0.5,
    )

    assert result.accepted is True
    assert result.answer == "draft answer"
    assert result.critic == fallback_critic
    assert [call["model"] for call in fake_upstream.calls] == [
        drafter,
        critic,
        fallback_critic,
    ]


async def test_critique_upstream_failures_are_rejected(
    fake_upstream: FakeUpstream,
) -> None:
    drafter = "cl/anthropic/claude-opus-5.5"
    critic = "gemini/gemini-4-argon"
    fake_upstream.script(drafter, Behaviour.status(503))
    fake_upstream.script(critic, Behaviour.status(503))

    result = await critique(
        fake_upstream.app,
        drafter=drafter,
        critic=critic,
        body={"messages": [{"role": "user", "content": "Review"}]},
        now=100,
        ttft_deadline_s=0.5,
    )

    assert result.accepted is False
