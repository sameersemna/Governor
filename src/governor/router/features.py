"""Deterministic request features. Must be fast (<1 ms typical) and never call the network."""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from typing import Any

from governor.config import RoutingConfig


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


def extract(
    profile: str,
    body: dict[str, Any],
    headers: dict[str, str],
    routing_config: RoutingConfig | None = None,
) -> RequestFeatures:
    """Extract cheap, deterministic features without network or tokenizer dependencies."""
    cfg = routing_config or RoutingConfig()
    messages = body.get("messages")
    message_list = messages if isinstance(messages, list) else []

    has_images = _contains_image_part(message_list)
    tools = body.get("tools")
    has_tools = isinstance(tools, list) and bool(tools)
    tool_choice = body.get("tool_choice")
    tool_choice_required = tool_choice == "required" or (
        isinstance(tool_choice, dict) and tool_choice.get("type") in {"required", "function"}
    )

    stream = body.get("stream") is True
    max_tokens = body.get("max_tokens")
    if not isinstance(max_tokens, int) or isinstance(max_tokens, bool):
        max_tokens = None

    normalized_headers = {key.lower(): value for key, value in headers.items()}
    effort_value = normalized_headers.get("x-governor-effort")
    if not effort_value:
        effort_value = body.get("reasoning_effort")
    effort = effort_value.lower() if isinstance(effort_value, str) else None

    system_text = ""
    first_user_text = ""
    last_user_text = ""
    for message in message_list:
        if not isinstance(message, dict):
            continue
        role = message.get("role")
        text = _text_from_content(message.get("content"))
        if role == "system" and not system_text:
            system_text = text
        if role == "user":
            if not first_user_text:
                first_user_text = text
            last_user_text = text

    session_value = normalized_headers.get("x-governor-session")
    if session_value:
        session_key = session_value
    else:
        session_key = hashlib.sha256((system_text + first_user_text).encode("utf-8")).hexdigest()[
            : cfg.session_key_chars
        ]

    prompt_chars = sum(
        len(_text_from_content(message.get("content")))
        for message in message_list
        if isinstance(message, dict)
    )
    est_prompt_tokens = math.ceil(prompt_chars / cfg.prompt_chars_per_token)

    return RequestFeatures(
        profile=profile,
        has_images=has_images,
        has_tools=has_tools,
        tool_choice_required=tool_choice_required,
        stream=stream,
        est_prompt_tokens=est_prompt_tokens,
        max_tokens=max_tokens,
        effort=effort,
        session_key=session_key,
        last_user_text=last_user_text[: cfg.decision_prompt_chars],
    )


def _text_from_content(content: Any) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""

    text_parts: list[str] = []
    for part in content:
        if isinstance(part, str):
            text_parts.append(part)
        elif isinstance(part, dict):
            text = part.get("text")
            if isinstance(text, str):
                text_parts.append(text)
    return "".join(text_parts)


def _contains_image_part(value: Any) -> bool:
    if isinstance(value, dict):
        part_type = value.get("type")
        if isinstance(part_type, str) and part_type.lower() in {"image_url", "input_image"}:
            return True
        return any(_contains_image_part(nested) for nested in value.values())
    if isinstance(value, list):
        return any(_contains_image_part(nested) for nested in value)
    return False
