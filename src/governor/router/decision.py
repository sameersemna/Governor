"""Task classification with System One decision models (Jev / Clef) via 9Router.

The decision model answers *typed questions* about the request; deterministic code turns the
answers into a route. If every decision model fails or exceeds ``decision.timeout_ms``,
``heuristic_decide`` is used. Routing must never block on the decision model.

9Router exposes Jev/Clef through the native ``POST /v1/systemone`` surface. The wire format
and fallback behavior are documented in docs/ROUTING.md §3.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from dataclasses import dataclass
from typing import Any, Literal, Protocol

import httpx

from governor.config import DecisionConfig, GovernorConfig, Secrets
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
    cache_hit: bool = False
    duration_ms: int = 0
    attempted_models: tuple[str, ...] = ()
    attempt_outcomes: tuple[tuple[str, str], ...] = ()
    timeout: bool = False


@dataclass(frozen=True)
class NativeSystemOneResult:
    model_id: str
    payload: dict[str, Any] | None = None
    attempted_models: tuple[str, ...] = ()
    attempt_outcomes: tuple[tuple[str, str], ...] = ()
    duration_ms: int = 0
    timeout: bool = False


# The typed questions sent to the decision model (one prefill, one answer each).
QUESTIONS: dict[str, list[str]] = {
    "task_type": list(TaskType.__args__),  # type: ignore[attr-defined]
    "complexity": list(Complexity.__args__),  # type: ignore[attr-defined]
}


class DecisionClient(Protocol):
    async def decide(self, f: RequestFeatures) -> Decision: ...


class RedisDecisionCache(Protocol):
    async def get(self, name: str) -> str | bytes | None: ...

    async def setex(self, name: str, seconds: int, value: str) -> Any: ...


class RedisDecisionAdapter:
    """Typed adapter around redis-py's generic cache methods."""

    def __init__(self, redis: Any) -> None:
        self._redis = redis

    async def get(self, name: str) -> str | bytes | None:
        value = await self._redis.get(name)
        if isinstance(value, (str, bytes)):
            return value
        return None

    async def setex(self, name: str, seconds: int, value: str) -> Any:
        return await self._redis.setex(name, seconds, value)


class SystemOneDecisionClient:
    """Native System One decision client with Redis cache and heuristic fallback."""

    def __init__(
        self,
        cfg: GovernorConfig,
        *,
        redis: RedisDecisionCache | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        prefix: str = "gov",
        secrets: Secrets | None = None,
    ) -> None:
        self.cfg = cfg
        secrets = secrets or Secrets()
        headers = (
            {"authorization": f"Bearer {secrets.upstream_api_key}"}
            if secrets.upstream_api_key
            else {}
        )
        timeout_s = cfg.decision.timeout_ms / 1000
        self._http = httpx.AsyncClient(
            base_url=cfg.upstream.base_url.rstrip("/") + "/",
            headers=headers,
            timeout=timeout_s,
            transport=transport,
        )
        self.redis = redis
        self.prefix = prefix.strip().strip(":")

    async def aclose(self) -> None:
        await self._http.aclose()

    def _cache_key(self, features: RequestFeatures) -> str:
        digest = hashlib.sha256(
            (features.profile + features.last_user_text[:2000]).encode("utf-8")
        ).hexdigest()
        return f"{self.prefix}:decision:{digest}"

    async def _cache_get(self, features: RequestFeatures) -> Decision | None:
        if self.redis is None:
            return None
        try:
            value = await self.redis.get(self._cache_key(features))
        except Exception:
            return None
        if value is None:
            return None
        if isinstance(value, bytes):
            value = value.decode("utf-8")
        try:
            payload = json.loads(value)
            task_type = payload["task_type"]
            complexity = payload["complexity"]
            confidence = float(payload["confidence"])
            cached = Decision(
                task_type=task_type,
                complexity=complexity,
                confidence=confidence,
                source="cache",
            )
            overridden = self._apply_overrides(features, cached)
            return Decision(
                task_type=overridden.task_type,
                complexity=overridden.complexity,
                confidence=overridden.confidence,
                source="cache",
                cache_hit=True,
            )
        except (KeyError, TypeError, ValueError, json.JSONDecodeError):
            return None

    async def _cache_set(self, features: RequestFeatures, decision: Decision) -> None:
        if self.redis is None:
            return
        payload = json.dumps(
            {
                "task_type": decision.task_type,
                "complexity": decision.complexity,
                "confidence": decision.confidence,
            }
        )
        try:
            await self.redis.setex(
                self._cache_key(features),
                self.cfg.decision.cache_ttl_s,
                payload,
            )
        except Exception:
            return

    @staticmethod
    def _systemone_body(features: RequestFeatures, model: str) -> dict[str, Any]:
        return {
            "model": model,
            "state": features.last_user_text,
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

    @staticmethod
    def _parse_native(
        payload: dict[str, Any],
        model: str,
    ) -> Decision | None:
        result = payload.get("result")
        if isinstance(result, dict):
            payload = result
        answers = payload.get("answers")
        if not isinstance(answers, dict):
            return None
        if not answers:
            return None
        task_answer = answers.get("task_type")
        complexity_answer = answers.get("complexity")
        if not isinstance(task_answer, dict) or not isinstance(complexity_answer, dict):
            return None
        task_type = task_answer.get("choice")
        complexity = complexity_answer.get("choice")
        if task_type not in {
            "chat",
            "code_gen",
            "code_edit",
            "debug",
            "review",
            "agentic",
            "vision_ui",
            "vision_diagram",
            "vision_ocr",
        }:
            return None
        if complexity not in {"trivial", "normal", "hard"}:
            return None
        try:
            confidence = float(
                task_answer.get(
                    "confidence",
                    0.0,
                )
            )
        except (TypeError, ValueError):
            confidence = 0.0
        return Decision(
            task_type=task_type,
            complexity=complexity,
            confidence=confidence,
            source=model,
        )

    def _apply_overrides(
        self,
        features: RequestFeatures,
        native: Decision,
    ) -> Decision:
        task_type = native.task_type
        complexity = native.complexity
        if features.has_images:
            task_type = heuristic_decide(features, self.cfg.decision).task_type
        elif features.has_tools or features.tool_choice_required:
            task_type = "agentic"

        if native.confidence < self.cfg.decision.confidence_threshold:
            if complexity == "trivial":
                complexity = "normal"
            elif complexity == "normal":
                complexity = "hard"

        return Decision(
            task_type=task_type,
            complexity=complexity,
            confidence=native.confidence,
            source=native.source,
        )

    async def run_native(
        self,
        *,
        state: str,
        questions: dict[str, Any],
        models: list[str] | None = None,
    ) -> NativeSystemOneResult:
        """Run native typed questions across the configured/available System One chain."""
        deadline_s = self.cfg.decision.timeout_ms / 1000
        started = time.monotonic()
        attempted_models: list[str] = []
        attempt_outcomes: list[tuple[str, str]] = []
        timed_out = False
        chain = list(models or self.cfg.decision.chain)
        try:
            async with asyncio.timeout(deadline_s):
                for model in chain:
                    elapsed = time.monotonic() - started
                    remaining = deadline_s - elapsed
                    if remaining <= 0:
                        break
                    attempted_models.append(model)
                    try:
                        response = await self._http.post(
                            "systemone",
                            json={
                                "model": model,
                                "state": state,
                                "questions": questions,
                            },
                            timeout=remaining,
                        )
                    except (TimeoutError, httpx.TimeoutException):
                        attempt_outcomes.append((model, "timeout"))
                        timed_out = True
                        continue
                    except httpx.HTTPError:
                        attempt_outcomes.append((model, "network"))
                        continue
                    if response.status_code >= 400:
                        attempt_outcomes.append((model, f"http_{response.status_code}"))
                        continue
                    try:
                        payload = response.json()
                    except (ValueError, json.JSONDecodeError):
                        attempt_outcomes.append((model, "parse_error"))
                        continue
                    if not isinstance(payload, dict):
                        attempt_outcomes.append((model, "invalid_payload"))
                        continue
                    result_payload = payload.get("result")
                    if isinstance(result_payload, dict):
                        payload = result_payload
                    answers = payload.get("answers")
                    if not isinstance(answers, dict) or not answers:
                        attempt_outcomes.append((model, "invalid_decision"))
                        continue
                    attempt_outcomes.append((model, "success"))
                    return NativeSystemOneResult(
                        model_id=model,
                        payload=payload,
                        attempted_models=tuple(attempted_models),
                        attempt_outcomes=tuple(attempt_outcomes),
                        duration_ms=int((time.monotonic() - started) * 1000),
                        timeout=False,
                    )
        except TimeoutError:
            timed_out = True
            for model in attempted_models:
                if not any(attempt_model == model for attempt_model, _ in attempt_outcomes):
                    attempt_outcomes.append((model, "timeout"))

        return NativeSystemOneResult(
            model_id="",
            payload=None,
            attempted_models=tuple(attempted_models),
            attempt_outcomes=tuple(attempt_outcomes),
            duration_ms=int((time.monotonic() - started) * 1000),
            timeout=timed_out,
        )

    async def decide(self, features: RequestFeatures) -> Decision:
        cached = await self._cache_get(features)
        if cached is not None:
            return cached

        deadline_s = self.cfg.decision.timeout_ms / 1000
        started = time.monotonic()
        attempted_models: list[str] = []
        attempt_outcomes: list[tuple[str, str]] = []
        timed_out = False
        try:
            async with asyncio.timeout(deadline_s):
                for model in self.cfg.decision.chain:
                    elapsed = time.monotonic() - started
                    remaining = deadline_s - elapsed
                    if remaining <= 0:
                        break
                    attempted_models.append(model)
                    try:
                        response = await self._http.post(
                            "systemone",
                            json=self._systemone_body(features, model),
                            timeout=remaining,
                        )
                    except TimeoutError:
                        attempt_outcomes.append((model, "timeout"))
                        timed_out = True
                        continue
                    except httpx.TimeoutException:
                        attempt_outcomes.append((model, "timeout"))
                        timed_out = True
                        continue
                    except httpx.HTTPError:
                        attempt_outcomes.append((model, "network"))
                        continue
                    if response.status_code >= 400:
                        attempt_outcomes.append((model, f"http_{response.status_code}"))
                        continue
                    try:
                        payload = response.json()
                    except (ValueError, json.JSONDecodeError):
                        attempt_outcomes.append((model, "parse_error"))
                        continue
                    if not isinstance(payload, dict):
                        attempt_outcomes.append((model, "invalid_payload"))
                        continue
                    native = self._parse_native(payload, model)
                    if native is None:
                        attempt_outcomes.append((model, "invalid_decision"))
                        continue
                    decision = self._apply_overrides(features, native)
                    await self._cache_set(features, decision)
                    attempt_outcomes.append((model, "success"))
                    decision = Decision(
                        task_type=decision.task_type,
                        complexity=decision.complexity,
                        confidence=decision.confidence,
                        source=decision.source,
                        cache_hit=False,
                        duration_ms=int((time.monotonic() - started) * 1000),
                        attempted_models=tuple(attempted_models),
                        attempt_outcomes=tuple(attempt_outcomes),
                        timeout=False,
                    )
                    return decision
        except TimeoutError:
            timed_out = True
            for model in attempted_models:
                if not any(attempt_model == model for attempt_model, _ in attempt_outcomes):
                    attempt_outcomes.append((model, "timeout"))

        heuristic = heuristic_decide(features, self.cfg.decision)
        return Decision(
            task_type=heuristic.task_type,
            complexity=heuristic.complexity,
            confidence=heuristic.confidence,
            source="heuristic",
            cache_hit=False,
            duration_ms=int((time.monotonic() - started) * 1000),
            attempted_models=tuple(attempted_models),
            attempt_outcomes=tuple(attempt_outcomes),
            timeout=timed_out,
        )


DecisionClientImpl = SystemOneDecisionClient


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
