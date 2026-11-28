"""Catalog classification against the real 9Router snapshot (625 models, 2026-11-26)."""

from __future__ import annotations

from collections import Counter

import pytest

from governor.catalog import (
    DeclaredCapabilities,
    UpstreamModel,
    candidates_for,
    capability_conformance,
    catalog_diff,
    family_of,
    prior_for,
)
from governor.config import GovernorConfig


def by_id(catalog: list[UpstreamModel]) -> dict[str, UpstreamModel]:
    return {m.id: m for m in catalog}


def test_snapshot_size(catalog: list[UpstreamModel]) -> None:
    assert len(catalog) == 625


@pytest.mark.parametrize(
    ("model_id", "expected"),
    [
        ("free-kimi", "combo"),
        ("cl/openai/gpt-6.2-sol:batch", "batch"),
        ("cl/~anthropic/claude-opus-latest", "alias"),
        ("cl/@preset/cline-astra-opus10-20261114-azure-r1", "preset"),
        ("oc/jev-1.13-free", "decision"),
        ("openrouter/typesafe/jev-1.13", "decision"),
        ("ollama/clef-flash", "decision"),
        ("cf/@cf/cloudflare/clef-flash", "decision"),
        ("cl/typesafe/jev-router", "router"),
        ("kimchi/auto", "router"),
        ("cu/default", "router"),
        ("kgw/kilo-auto/free", "router"),
        ("cl/openrouter/fusion", "router"),
        ("nvidia/meta/llama-guard-4-12b", "special"),
        ("nvidia/parakeet-ctc-1.1b-asr", "special"),
        ("cl/openai/gpt-5-image", "chat"),
        ("cl/perplexity/sonar-pro", "special"),
        ("cl/anthropic/claude-opus-5.5", "chat"),
        ("gemini/gemini-3.8-flash", "chat"),
        ("ps/laguna-s-2.1", "chat"),
        ("cl/qwen/qwen3-coder", "chat"),
    ],
)
def test_classification(catalog: list[UpstreamModel], model_id: str, expected: str) -> None:
    assert by_id(catalog)[model_id].cls == expected


def test_class_counts(catalog: list[UpstreamModel]) -> None:
    counts = Counter(m.cls for m in catalog)
    assert counts["decision"] == 6
    assert counts["combo"] == 14
    assert counts["batch"] == 75
    assert counts["chat"] > 400


def test_tiers(catalog: list[UpstreamModel]) -> None:
    ids = by_id(catalog)
    assert ids["cl/anthropic/claude-opus-5.5"].tier == "paid"
    assert ids["cl/cohere/north-mini-code:free"].tier == "free"
    assert ids["gemini/gemini-3.8-flash"].tier == "free"


@pytest.mark.parametrize(
    ("model_id", "family"),
    [
        ("openrouter/nvidia/nemotron-3-ultra-550b-a55b:free", "nemotron-3-ultra-550b-a55b"),
        ("nvidia/nvidia/nemotron-3-ultra-550b-a55b", "nemotron-3-ultra-550b-a55b"),
        ("ollama/nemotron-3-super:cloud", "nemotron-3-super"),
        ("oc/muse-spark-1.3-contributor-free", "muse-spark-1.3"),
    ],
)
def test_family(model_id: str, family: str) -> None:
    assert family_of(model_id) == family


def test_profile_candidates(cfg: GovernorConfig, catalog: list[UpstreamModel]) -> None:
    coder = candidates_for(catalog, cfg.profiles["coder"])
    vision = candidates_for(catalog, cfg.profiles["vision"])
    high = candidates_for(catalog, cfg.profiles["coder-high"])
    text2image = candidates_for(catalog, cfg.profiles["text2image"])
    systemone = candidates_for(catalog, cfg.profiles["systemone"])
    agent = candidates_for(catalog, cfg.profiles["agent"])
    research = candidates_for(catalog, cfg.profiles["research"])
    long_context = candidates_for(catalog, cfg.profiles["long-context"])
    reasoning = candidates_for(catalog, cfg.profiles["reasoning"])
    document = candidates_for(catalog, cfg.profiles["document"])
    assert coder and vision and high
    assert text2image
    assert systemone
    assert agent
    assert research
    assert long_context
    assert reasoning
    assert document
    assert all(m.capabilities.tools and m.tier == "free" for m in coder)
    assert all(m.capabilities.vision for m in vision)
    assert any(m.tier == "paid" for m in high)
    assert all(m.cls == "chat" for m in coder + vision + high)
    assert all(m.capabilities.image_output for m in text2image)
    assert all(m.cls == "decision" for m in systemone)
    assert all(m.cls == "chat" and m.capabilities.tools for m in agent)
    assert all(m.tier == "free" for m in agent)
    assert all(m.cls == "chat" and m.capabilities.search for m in research)
    assert all(m.tier == "free" for m in research)
    assert all(m.cls == "chat" and m.context >= 1048576 for m in long_context)
    assert all(m.tier == "free" for m in long_context)
    assert all(m.cls == "chat" and m.capabilities.reasoning for m in reasoning)
    assert all(m.tier == "free" for m in reasoning)
    assert all(m.cls == "chat" and m.capabilities.pdf for m in document)
    assert all(m.tier == "free" for m in document)


def test_capability_conformance_distinguishes_declared_verified_and_unknown(
    catalog: list[UpstreamModel],
) -> None:
    model = catalog[0].model_copy(
        update={
            "capabilities": DeclaredCapabilities(
                tools=True,
                vision=False,
                search=True,
                reasoning=False,
                pdf=False,
                imageOutput=True,
            ),
            "verified_tools": True,
            "verified_vision": False,
            "verified_search": True,
            "verified_reasoning": None,
            "verified_pdf": None,
            "verified_image_output": True,
            "verified_audio_input": None,
            "verified_video_input": None,
        }
    )
    status = capability_conformance(model)

    assert status["tools"] == "supported"
    assert status["vision"] == "unsupported"
    assert status["search"] == "supported"
    assert status["reasoning"] == "unknown"
    assert status["pdf"] == "unknown"
    assert status["image_output"] == "supported"


def test_catalog_diff_detects_added_removed_and_changed_models(
    catalog: list[UpstreamModel],
) -> None:
    existing = catalog[0]
    changed = existing.model_copy(
        update={
            "cls": "special",
            "capabilities": DeclaredCapabilities(
                tools=False,
                vision=True,
                reasoning=True,
            ),
        }
    )
    new_model = UpstreamModel(
        id="test/new-catalog-model",
        owned_by="test",
        cls="chat",
        tier="free",
        provider="test",
        family="new-catalog-model",
        capabilities=DeclaredCapabilities(tools=True),
        context_length=128000,
    )
    previous = {existing.id: existing}
    diff = catalog_diff(
        previous,
        [changed, new_model],
    )

    assert diff.added == ("test/new-catalog-model",)
    assert diff.removed == ()
    assert diff.changed == (existing.id,)

    removed_diff = catalog_diff(
        previous,
        [new_model],
    )
    assert removed_diff.removed == (existing.id,)


def test_priors_most_specific_wins(cfg: GovernorConfig) -> None:
    pri = cfg.priors["coder"]
    assert prior_for("cl/anthropic/claude-opus-5.5", pri) == 0.95
    assert prior_for("some/unknown-model", pri) == 0.5
