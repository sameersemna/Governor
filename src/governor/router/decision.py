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


def heuristic_decide(f: RequestFeatures) -> Decision:
    """TODO(P1-T1): keyword + feature rules. Examples:
    has_images -> vision_*; has_tools -> agentic; 'Traceback'/'error' -> debug;
    est_prompt_tokens > 30k or effort == high -> complexity hard.
    """
    raise NotImplementedError
