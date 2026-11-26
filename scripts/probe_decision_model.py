"""Discover how 9Router exposes System One decision models (Jev / Clef).

Task P2-T1. Run this BEFORE implementing governor.router.decision.DecisionClient:

    uv run python scripts/probe_decision_model.py
    uv run python scripts/probe_decision_model.py --model ollama/clef-flash

It tries, in order, and prints raw responses for each:
  1. POST {base}/chat/completions with a plain-text typed question
  2. same, with response_format json_schema (enum answer)
  3. POST {base}/decisions and {base}/../api/alpha/decisions (native Decisions API shape)
     in case 9Router passes it through

Paste the findings into docs/ROUTING.md §3 ("Decision model wire format").
"""

from __future__ import annotations

import argparse
import json
import time
from typing import Any

import httpx

from governor.config import Secrets, load_config

PROMPT = (
    "Request from a developer:\n"
    "\"My pytest run fails with KeyError: 'user_id' in auth/session.py line 42. Fix it.\"\n\n"
    "Question: which task type is this?\n"
    "Options: chat, code_gen, code_edit, debug, review, agentic\n"
    "Answer with exactly one option."
)

SCHEMA = {
    "type": "json_schema",
    "json_schema": {
        "name": "decision",
        "schema": {
            "type": "object",
            "properties": {
                "task_type": {
                    "type": "string",
                    "enum": ["chat", "code_gen", "code_edit", "debug", "review", "agentic"],
                },
                "complexity": {"type": "string", "enum": ["trivial", "normal", "hard"]},
            },
            "required": ["task_type", "complexity"],
        },
    },
}


def show(label: str, r: httpx.Response | Exception, dt: float) -> None:
    print(f"\n=== {label}  ({dt * 1000:.0f} ms)")
    if isinstance(r, Exception):
        print("EXCEPTION:", repr(r))
        return
    print("status:", r.status_code)
    try:
        print(json.dumps(r.json(), indent=2)[:3000])
    except ValueError:
        print(r.text[:3000])


def call(client: httpx.Client, label: str, url: str, body: dict[str, Any]) -> None:
    t = time.perf_counter()
    try:
        r: httpx.Response | Exception = client.post(url, json=body)
    except httpx.HTTPError as e:
        r = e
    show(label, r, time.perf_counter() - t)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default=None, help="default: first entry of decision.chain")
    ap.add_argument(
        "--systemone-only",
        action="store_true",
        help="probe only the native /v1/systemone endpoint",
    )
    args = ap.parse_args()
    cfg = load_config()
    model = args.model or cfg.decision.chain[0]
    base = cfg.upstream.base_url.rstrip("/")
    key = Secrets().upstream_api_key
    headers = {"authorization": f"Bearer {key}"} if key else {}

    with httpx.Client(headers=headers, timeout=30) as c:
        msgs = [{"role": "user", "content": PROMPT}]
        systemone_body = {
            "model": model,
            "state": PROMPT,
            "questions": {
                "task_type": {
                    "type": "choice",
                    "instructions": "Which task type best describes the request?",
                    "criteria": {
                        "chat": "explanation or general question",
                        "code_gen": "write new code",
                        "code_edit": "modify or refactor existing code",
                        "debug": "diagnose an error or failing test",
                        "review": "critique a diff or code",
                        "agentic": "use tools or perform a workflow",
                        "vision_ui": "understand UI screenshot",
                        "vision_diagram": "understand architecture or chart",
                        "vision_ocr": "read text in an image",
                    },
                },
                "complexity": {
                    "type": "choice",
                    "instructions": "How complex is the request?",
                    "criteria": {
                        "trivial": "simple or direct",
                        "normal": "moderate implementation",
                        "hard": "hard debugging or deep reasoning",
                    },
                },
            },
        }
        if args.systemone_only:
            call(
                c,
                "4a. /v1/systemone native",
                f"{base}/systemone",
                systemone_body,
            )
            return
        call(
            c,
            "1. chat/completions plain",
            f"{base}/chat/completions",
            {"model": model, "messages": msgs, "max_tokens": 1},
        )
        call(
            c,
            "2. chat/completions json_schema",
            f"{base}/chat/completions",
            {"model": model, "messages": msgs, "response_format": SCHEMA, "max_tokens": 1},
        )
        decisions_body = {
            "model": model,
            "input": PROMPT.split("Question:")[0].strip(),
            "max_tokens": 1,
            "questions": [
                {
                    "id": "task_type",
                    "type": "choice",
                    "options": ["chat", "code_gen", "code_edit", "debug", "review", "agentic"],
                },
                {"id": "complexity", "type": "choice", "options": ["trivial", "normal", "hard"]},
            ],
        }
        call(c, "3a. /v1/decisions", f"{base}/decisions", decisions_body)
        call(
            c,
            "4a. /v1/systemone native",
            f"{base}/systemone",
            systemone_body,
        )
        call(
            c,
            "4b. /v1/systemone retry with minimal state",
            f"{base}/systemone",
            {
                "model": model,
                "state": "Which team should handle this?",
                "questions": {
                    "team": {
                        "type": "choice",
                        "instructions": "Which team is correct?",
                        "criteria": {
                            "billing": "payments",
                            "shipping": "delivery",
                            "technical": "bugs",
                        },
                    }
                },
            },
        )
        root = base.rsplit("/v1", 1)[0]
        call(c, "3b. /api/alpha/decisions", f"{root}/api/alpha/decisions", decisions_body)


if __name__ == "__main__":
    main()
