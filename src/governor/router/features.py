"""Deterministic request features. Must be fast (<1 ms typical) and never call the network."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class RequestFeatures:
    profile: str
    has_images: bool
    has_tools: bool
    tool_choice_required: bool
    stream: bool
    est_prompt_tokens: int
    max_tokens: int | None
    effort: str | None  # from reasoning_effort / x-governor-effort
    session_key: str  # x-governor-session header, else hash(system + first user msg)
    last_user_text: str  # truncated, for the decision model


def extract(profile: str, body: dict[str, Any], headers: dict[str, str]) -> RequestFeatures:
    """TODO(P1-T1): implement.

    - images: any content part with type "image_url" (or "input_image")
    - token estimate: chars/3.5 is fine for v0.1 (no tokenizer dependency); document it
    - session key: sha256 of system prompt + first user message, first 16 hex chars
    """
    raise NotImplementedError
