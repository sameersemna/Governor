"""P1-T1 acceptance tests for request features and heuristic decisions."""

from __future__ import annotations

import hashlib

import pytest

from governor.router.decision import heuristic_decide
from governor.router.features import extract


def test_extract_detects_image_url_parts() -> None:
    features = extract(
        "vision",
        {
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "Describe this"},
                        {"type": "image_url", "image_url": {"url": "data:image/png;base64,x"}},
                    ],
                }
            ]
        },
        {},
    )

    assert features.has_images is True


def test_extract_detects_input_image_parts() -> None:
    features = extract(
        "vision",
        {
            "messages": [
                {
                    "role": "user",
                    "content": [{"type": "input_image", "image_url": "data:image/png;base64,x"}],
                }
            ]
        },
        {},
    )

    assert features.has_images is True


def test_extract_detects_tools_and_required_tool_choice() -> None:
    features = extract(
        "coder",
        {
            "messages": [{"role": "user", "content": "Use the terminal"}],
            "tools": [
                {
                    "type": "function",
                    "function": {"name": "run", "parameters": {"type": "object"}},
                }
            ],
            "tool_choice": "required",
        },
        {},
    )

    assert features.has_tools is True
    assert features.tool_choice_required is True


def test_extract_estimates_prompt_tokens_at_chars_per_3_5() -> None:
    features = extract(
        "coder",
        {
            "messages": [
                {"role": "system", "content": "s" * 175},
                {"role": "user", "content": "u" * 175},
            ]
        },
        {},
    )

    assert features.est_prompt_tokens == 100


def test_extract_uses_stable_derived_session_key() -> None:
    body = {
        "messages": [
            {"role": "system", "content": "You are a code assistant."},
            {"role": "user", "content": "Fix this bug"},
        ]
    }

    first = extract("coder", body, {})
    second = extract("coder", body, {})
    expected = hashlib.sha256(("You are a code assistant." + "Fix this bug").encode()).hexdigest()[
        :16
    ]

    assert first.session_key == expected
    assert second.session_key == expected


def test_extract_prefers_explicit_session_and_effort_headers() -> None:
    features = extract(
        "coder",
        {
            "messages": [{"role": "user", "content": "Implement a parser"}],
            "reasoning_effort": "medium",
        },
        {"x-governor-session": "session-42", "x-governor-effort": "high"},
    )

    assert features.session_key == "session-42"
    assert features.effort == "high"


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (
            {
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": "Show the screenshot"},
                            {"type": "image_url", "image_url": {"url": "https://example.test/ui"}},
                        ],
                    }
                ]
            },
            "vision_ui",
        ),
        (
            {
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": "Explain this architecture diagram"},
                            {"type": "input_image", "image_url": "diagram"},
                        ],
                    }
                ]
            },
            "vision_diagram",
        ),
        (
            {
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": "OCR the text in this image"},
                            {"type": "image_url", "image_url": {"url": "image"}},
                        ],
                    }
                ]
            },
            "vision_ocr",
        ),
        (
            {
                "messages": [{"role": "user", "content": "Run the test command"}],
                "tools": [{"type": "function", "function": {"name": "run"}}],
            },
            "agentic",
        ),
        (
            {"messages": [{"role": "user", "content": "Traceback: failing test in parser.py"}]},
            "debug",
        ),
        (
            {"messages": [{"role": "user", "content": "Review this diff for defects"}]},
            "review",
        ),
        (
            {"messages": [{"role": "user", "content": "Refactor the login handler"}]},
            "code_edit",
        ),
        (
            {"messages": [{"role": "user", "content": "Implement a binary search function"}]},
            "code_gen",
        ),
        (
            {"messages": [{"role": "user", "content": "Explain how HTTP caching works"}]},
            "chat",
        ),
    ],
)
def test_heuristic_decide_covers_every_task_type(body: dict[str, object], expected: str) -> None:
    features = extract("coder", body, {})

    decision = heuristic_decide(features)

    assert decision.task_type == expected
    assert decision.source == "heuristic"
    assert 0.0 <= decision.confidence <= 1.0


@pytest.mark.parametrize(
    ("body", "headers", "expected"),
    [
        (
            {
                "messages": [{"role": "user", "content": "Modify this function"}],
            },
            {"x-governor-effort": "high"},
            "hard",
        ),
        (
            {"messages": [{"role": "user", "content": "x" * 105001}]},
            {},
            "hard",
        ),
        (
            {"messages": [{"role": "user", "content": "hello"}]},
            {},
            "trivial",
        ),
        (
            {"messages": [{"role": "user", "content": "Explain this function"}]},
            {},
            "normal",
        ),
    ],
)
def test_heuristic_decide_complexity(
    body: dict[str, object], headers: dict[str, str], expected: str
) -> None:
    features = extract("coder", body, headers)

    decision = heuristic_decide(features)

    assert decision.complexity == expected
