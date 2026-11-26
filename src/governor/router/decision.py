"""Task classification with System One decision models (Jev / Clef) via 9Router.

The decision model answers *typed questions* about the request; deterministic code turns the
answers into a route. If every decision model fails or exceeds ``decision.timeout_ms``,
``heuristic_decide`` is used. Routing must never block on the decision model.

IMPORTANT: 9Router exposes Jev/Clef through its OpenAI chat-completions surface. The exact
request/response shape they accept there is not yet verified. Run
``scripts/probe_decision_model.py`` first (task P2-T1) and record the findings in
docs/ROUTING.md §3 before implementing ``DecisionClient``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol

from governor.config import DecisionConfig
from governor.router.features import RequestFeatures

TaskType = Literal[
    "chat",  # explanation, Q&A about code
    "code_gen",  # write new code
    "code_edit",  # modify existing code / refactor
    "debug",  # error, stack trace, failing test
    "review",  # critique a diff / code
    "agentic",  # tool loop: the request carries tools / tool results
    "vision_ui",  # screenshot of UI -> code / critique
    "vision_diagram",  # architecture / chart / diagram
    "vision_ocr",  # read text in image
]
Complexity = Literal["trivial", "normal", "hard"]


@dataclass(frozen=True)
class Decision:
    task_type: TaskType
    complexity: Complexity
    confidence: float  # 0..1; below ~0.6 the router treats complexity one level higher
    source: str  # model id that decided, or "heuristic" / "cache"


# The typed questions sent to the decision model (one prefill, one answer each).
QUESTIONS: dict[str, list[str]] = {
    "task_type": list(TaskType.__args__),  # type: ignore[attr-defined]
    "complexity": list(Complexity.__args__),  # type: ignore[attr-defined]
}


class DecisionClient(Protocol):
    async def decide(self, f: RequestFeatures) -> Decision: ...


def heuristic_decide(f: RequestFeatures, decision_config: DecisionConfig | None = None) -> Decision:
    """Classify a request from deterministic features and keywords."""
    cfg = decision_config or DecisionConfig()
    text = f.last_user_text.lower()

    if f.has_images:
        task_type: TaskType
        if any(term in text for term in ("ocr", "read the text", "transcribe", "extract text")):
            task_type = "vision_ocr"
        elif any(term in text for term in ("diagram", "architecture", "chart", "graph", "flow")):
            task_type = "vision_diagram"
        else:
            task_type = "vision_ui"
        confidence = cfg.heuristic_confidence.vision
    elif f.has_tools or f.tool_choice_required:
        task_type = "agentic"
        confidence = cfg.heuristic_confidence.agentic
    elif any(
        term in text
        for term in (
            "traceback",
            "stack trace",
            "failing test",
            "error",
            "exception",
            "bug",
            "crash",
            "panic",
        )
    ):
        task_type = "debug"
        confidence = cfg.heuristic_confidence.debug
    elif any(term in text for term in ("review", "critique", "defect", "diff", "pull request")):
        task_type = "review"
        confidence = cfg.heuristic_confidence.review
    elif any(
        term in text
        for term in (
            "refactor",
            "modify",
            "update",
            "change",
            "patch",
            "fix",
            "edit",
        )
    ):
        task_type = "code_edit"
        confidence = cfg.heuristic_confidence.code_edit
    elif any(
        term in text
        for term in (
            "implement",
            "create",
            "write",
            "build",
            "generate",
            "add",
            "function",
            "class",
            "snippet",
        )
    ):
        task_type = "code_gen"
        confidence = cfg.heuristic_confidence.code_gen
    else:
        task_type = "chat"
        confidence = cfg.heuristic_confidence.chat

    if f.effort == "high" or f.est_prompt_tokens > cfg.hard_prompt_tokens:
        complexity: Complexity = "hard"
    elif task_type == "chat" and text.strip() in {"hi", "hello", "hey", "thanks", "thank you"}:
        complexity = "trivial"
    else:
        complexity = "normal"

    if confidence < cfg.confidence_threshold:
        if complexity == "trivial":
            complexity = "normal"
        elif complexity == "normal":
            complexity = "hard"

    return Decision(
        task_type=task_type,
        complexity=complexity,
        confidence=confidence,
        source="heuristic",
    )
