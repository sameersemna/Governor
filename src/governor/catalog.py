"""Upstream model catalog: parse 9Router's /v1/models and classify every entry.

9Router returns rich ``capabilities`` per model (vision, tools, reasoning, context window,
thinking levels...). Governor treats these as *declared* capabilities; probes later mark
them *verified* (see ``governor.probes``).

This module is pure (no I/O) so it is trivially testable against
``tests/fixtures/9router_models.json``.
"""

from __future__ import annotations

import fnmatch
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, Field

from governor.config import CatalogConfig, ModelClass, ProfileConfig

Tier = Literal["free", "paid"]


@dataclass(frozen=True)
class CatalogDiff:
    added: tuple[str, ...] = ()
    removed: tuple[str, ...] = ()
    changed: tuple[str, ...] = ()


def _catalog_fingerprint(model: UpstreamModel) -> str:
    return json.dumps(
        {
            "cls": model.cls,
            "provider": model.provider,
            "family": model.family,
            "tier": model.tier,
            "owned_by": model.owned_by,
            "context_window": model.context,
            "max_output": model.max_completion_tokens,
            "capabilities": model.capabilities.model_dump(by_alias=True),
            "thinking_levels": model.thinking_levels,
        },
        sort_keys=True,
        separators=(",", ":"),
    )


def capability_conformance(model: UpstreamModel) -> dict[str, str]:
    """Expose verified, declared and unknown capability states."""

    def state(
        verified: bool | None,
        declared: bool,
    ) -> str:
        if verified is True:
            return "supported"
        if verified is False:
            return "unsupported"
        return "declared" if declared else "unknown"

    return {
        "tools": state(model.verified_tools, model.capabilities.tools),
        "vision": state(model.verified_vision, model.capabilities.vision),
        "search": state(model.verified_search, model.capabilities.search),
        "reasoning": state(model.verified_reasoning, model.capabilities.reasoning),
        "pdf": state(model.verified_pdf, model.capabilities.pdf),
        "image_output": state(
            model.verified_image_output,
            model.capabilities.image_output,
        ),
        "audio_input": state(
            model.verified_audio_input,
            model.capabilities.audio_input,
        ),
        "video_input": state(
            model.verified_video_input,
            model.capabilities.video_input,
        ),
        "structured_output": "unknown",
    }


def catalog_diff(
    previous: dict[str, UpstreamModel],
    current: Iterable[UpstreamModel],
) -> CatalogDiff:
    """Return sorted additions, removals and capability/class drift."""
    current_by_id = {model.id: model for model in current}
    added = tuple(sorted(set(current_by_id) - set(previous)))
    removed = tuple(sorted(set(previous) - set(current_by_id)))
    changed = tuple(
        sorted(
            model_id
            for model_id, model in current_by_id.items()
            if model_id in previous
            and _catalog_fingerprint(model) != _catalog_fingerprint(previous[model_id])
        )
    )
    return CatalogDiff(added=added, removed=removed, changed=changed)


class DeclaredCapabilities(BaseModel):
    model_config = {"extra": "allow", "populate_by_name": True}

    vision: bool = False
    tools: bool = False
    reasoning: bool = False
    pdf: bool = False
    search: bool = False
    audio_input: bool = Field(False, alias="audioInput")
    video_input: bool = Field(False, alias="videoInput")
    image_output: bool = Field(False, alias="imageOutput")
    context_window: int = Field(0, alias="contextWindow")
    max_output: int = Field(0, alias="maxOutput")
    thinking_format: str | None = Field(None, alias="thinkingFormat")


class UpstreamModel(BaseModel):
    """One entry from the upstream /v1/models, plus Governor's classification."""

    id: str
    owned_by: str = ""
    capabilities: DeclaredCapabilities = Field(default_factory=DeclaredCapabilities)
    context_length: int = 0
    max_completion_tokens: int = 0
    thinking_levels: list[str] | None = None
    verified_tools: bool | None = None
    verified_vision: bool | None = None
    verified_search: bool | None = None
    verified_reasoning: bool | None = None
    verified_pdf: bool | None = None
    verified_image_output: bool | None = None
    verified_audio_input: bool | None = None
    verified_video_input: bool | None = None
    verified_at: str | None = None

    # derived
    cls: ModelClass = "chat"
    tier: Tier = "free"
    provider: str = ""
    family: str = ""

    @property
    def context(self) -> int:
        return self.context_length or self.capabilities.context_window

    def supports_effort(self, effort: str) -> bool:
        return bool(self.thinking_levels) and effort in (self.thinking_levels or [])


_SUFFIX_RE = re.compile(r"(:free|-free|:cloud|-cloud|:batch|-contributor-free|-contributor)$")


def provider_of(model_id: str) -> str:
    return model_id.split("/", 1)[0] if "/" in model_id else ""


def family_of(model_id: str) -> str:
    """Canonical model family, used to spot the *same* model offered by several providers.

    ``openrouter/nvidia/nemotron-3-ultra-550b-a55b:free`` and
    ``nvidia/nvidia/nemotron-3-ultra-550b-a55b`` -> ``nemotron-3-ultra-550b-a55b``.
    Providers add the same model under different vendor paths, so the family is the last
    path segment with provider-specific suffixes removed.
    """
    last = model_id.rsplit("/", 1)[-1].lower()
    prev = None
    while prev != last:
        prev = last
        last = _SUFFIX_RE.sub("", last)
    return last


def classify(raw: dict[str, Any], cfg: CatalogConfig) -> ModelClass:
    mid = str(raw.get("id", ""))
    owned = str(raw.get("owned_by", ""))
    for rule in cfg.rules:
        if rule.owned_by is not None and rule.owned_by != owned:
            continue
        if rule.id_regex is not None and not re.search(rule.id_regex, mid):
            continue
        return rule.cls
    return "chat"


def tier_of(model_id: str, cfg: CatalogConfig) -> Tier:
    if any(model_id.endswith(s) for s in cfg.free_suffixes):
        return "free"
    if provider_of(model_id) in cfg.tiers.paid_prefixes:
        return "paid"
    return cfg.tiers.default


def parse_models(payload: dict[str, Any], cfg: CatalogConfig) -> list[UpstreamModel]:
    out: list[UpstreamModel] = []
    for raw in payload.get("data", []):
        m = UpstreamModel.model_validate(raw)
        m.cls = classify(raw, cfg)
        capabilities = raw.get("capabilities")
        if (
            isinstance(capabilities, dict)
            and capabilities.get("imageOutput") is True
            and m.cls == "special"
        ):
            m.cls = "chat"
        m.tier = tier_of(m.id, cfg)
        m.provider = provider_of(m.id) or m.owned_by
        m.family = family_of(m.id)
        out.append(m)
    return out


def candidates_for(models: Iterable[UpstreamModel], profile: ProfileConfig) -> list[UpstreamModel]:
    """Static (capability/tier) filter. Health and request-specific filters come later."""
    req = profile.requires
    res = []
    for m in models:
        if getattr(req, "systemone", False):
            if m.cls == "decision":
                res.append(m)
            continue
        if m.cls != "chat":
            continue
        if not profile.allow_paid and m.tier == "paid":
            continue
        if req.tools and not m.capabilities.tools:
            continue
        if req.vision and not m.capabilities.vision:
            continue
        if req.search and not m.capabilities.search:
            continue
        if req.reasoning and not m.capabilities.reasoning:
            continue
        if req.pdf and not m.capabilities.pdf:
            continue
        if getattr(req, "text2image", False) and not m.capabilities.image_output:
            continue
        if m.context < req.min_context:
            continue
        res.append(m)
    return res


def prior_for(model_id: str, priors: dict[str, float]) -> float:
    """Most specific matching glob wins (longest pattern); '*' is the fallback."""
    best: tuple[int, float] | None = None
    for pattern, value in priors.items():
        if fnmatch.fnmatch(model_id, pattern) and (best is None or len(pattern) > best[0]):
            best = (len(pattern), value)
    return best[1] if best else 0.5
