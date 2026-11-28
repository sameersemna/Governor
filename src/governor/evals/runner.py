"""P3-T1 eval task loader and sandboxed grader runner."""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import yaml

ROOT = Path(__file__).resolve().parents[3]
TASKS_DIR = ROOT / "evals" / "tasks"
SUITE_MANIFEST_PATH = ROOT / "evals" / "suite.yaml"


@dataclass(frozen=True)
class EvalTask:
    id: str
    profile: str
    task_type: str
    prompt: str
    image: str | None
    tools: list[dict[str, Any]]
    grader: dict[str, Any]
    dataset_version: str = "v1"
    policy: dict[str, Any] = field(default_factory=dict)
    route: str = "chat_completions"
    questions: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class EvalResult:
    task_id: str
    passed: bool
    score: float
    detail: str


def load_tasks(
    *,
    profile: str | None = None,
    task_dir: Path = TASKS_DIR,
) -> list[EvalTask]:
    tasks: list[EvalTask] = []
    for path in sorted(task_dir.glob("*.yaml")):
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if not isinstance(raw, dict):
            raise ValueError(f"Eval task must be a mapping: {path}")
        task_profile = str(raw.get("profile", ""))
        if profile is not None and task_profile != profile:
            continue
        task = EvalTask(
            id=str(raw.get("id", path.stem)),
            profile=task_profile,
            task_type=str(raw.get("task_type", "chat")),
            prompt=str(raw.get("prompt", "")),
            image=str(raw["image"]) if raw.get("image") else None,
            tools=[tool for tool in raw.get("tools", []) if isinstance(tool, dict)],
            grader={str(key): value for key, value in raw.get("grader", {}).items()}
            if isinstance(raw.get("grader"), dict)
            else {},
            dataset_version=str(raw.get("dataset_version", "v1")),
            policy={str(key): value for key, value in raw.get("policy", {}).items()}
            if isinstance(raw.get("policy"), dict)
            else {},
            route=str(raw.get("route", "chat_completions")),
            questions={str(key): value for key, value in raw.get("questions", {}).items()}
            if isinstance(raw.get("questions"), dict)
            else {},
        )
        tasks.append(task)
    return tasks


def load_suite_manifest(
    *,
    manifest_path: Path = SUITE_MANIFEST_PATH,
) -> dict[str, Any]:
    raw = yaml.safe_load(manifest_path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ValueError(f"Eval suite manifest must be a mapping: {manifest_path}")
    profiles = raw.get("profiles")
    if not isinstance(profiles, dict):
        raise ValueError("Eval suite manifest must contain profiles")
    dataset_version = str(raw.get("dataset_version", ""))
    policy_version = str(raw.get("policy_version", ""))
    policy_raw = raw.get("policy")
    policy = policy_raw if isinstance(policy_raw, dict) else {}
    routes_raw = raw.get("routes")
    routes = routes_raw if isinstance(routes_raw, list) else []
    return {
        "dataset_version": dataset_version,
        "policy_version": policy_version,
        "policy": {str(key): value for key, value in policy.items()},
        "profiles": profiles,
        "routes": [str(route) for route in routes],
    }


def validate_replay_suite(
    tasks: list[EvalTask],
    manifest: dict[str, Any],
) -> tuple[str, ...]:
    issues: list[str] = []
    ids: set[str] = set()
    profiles = manifest.get("profiles")
    if not isinstance(profiles, dict):
        return ("manifest: profiles is required",)

    for task in tasks:
        if task.id in ids:
            issues.append(f"duplicate task id: {task.id}")
        ids.add(task.id)
        if not task.profile:
            issues.append(f"task {task.id}: profile is required")
        if not task.task_type:
            issues.append(f"task {task.id}: task_type is required")
        if not task.prompt:
            issues.append(f"task {task.id}: prompt is required")
        if str(task.grader.get("kind", "")) not in {
            "contains",
            "regex",
            "tool_call",
            "pytest",
        }:
            issues.append(f"task {task.id}: unknown grader kind")

    for profile, requirements in profiles.items():
        profile_name = str(profile)
        if not isinstance(requirements, dict):
            issues.append(f"manifest: profile {profile_name} requirements must be a mapping")
            continue
        profile_tasks = [task for task in tasks if task.profile == profile_name]
        minimum = requirements.get("minimum_tasks", 1)
        if not isinstance(minimum, int) or minimum < 1:
            issues.append(f"manifest: {profile_name} minimum_tasks is invalid")
            continue
        if len(profile_tasks) < minimum:
            issues.append(
                f"profile {profile_name}: has {len(profile_tasks)} tasks; requires {minimum}",
            )
        required_task_types = requirements.get("task_types", [])
        if not isinstance(required_task_types, list):
            issues.append(f"manifest: {profile_name} task_types must be a list")
            continue
        available_task_types = {task.task_type for task in profile_tasks}
        for task_type in required_task_types:
            if str(task_type) not in available_task_types:
                issues.append(
                    f"profile {profile_name}: missing task_type {task_type!s}",
                )

    route_types = manifest.get("routes")
    if isinstance(route_types, list):
        available_routes = {task.task_type for task in tasks}
        for route_type in route_types:
            if str(route_type) not in available_routes:
                issues.append(f"missing route task type: {route_type!s}")

    dataset_version = str(manifest.get("dataset_version", ""))
    if not dataset_version:
        issues.append("manifest: dataset_version is required")
    policy_version = str(manifest.get("policy_version", ""))
    if not policy_version:
        issues.append("manifest: policy_version is required")
    return tuple(sorted(set(issues)))


def representative_tasks(
    tasks: list[EvalTask],
    *,
    limit_per_task_type: int = 1,
) -> list[EvalTask]:
    """Choose a bounded, deterministic cross-section of held-out tasks."""
    limit = max(1, limit_per_task_type)
    counts: dict[str, int] = {}
    selected: list[EvalTask] = []
    for task in tasks:
        count = counts.get(task.task_type, 0)
        if count >= limit:
            continue
        counts[task.task_type] = count + 1
        selected.append(task)
    return selected


def calculate_suite_hash(
    tasks: list[EvalTask],
    *,
    model_ids: list[str] | None = None,
    policy: dict[str, Any] | None = None,
    dataset_version: str | None = None,
) -> str:
    payload = [
        {
            "id": task.id,
            "profile": task.profile,
            "task_type": task.task_type,
            "prompt": task.prompt,
            "image": task.image,
            "tools": task.tools,
            "grader": task.grader,
            "dataset_version": task.dataset_version,
            "policy": task.policy,
            "route": task.route,
            "questions": task.questions,
        }
        for task in tasks
    ]
    metadata = {
        "tasks": payload,
        "model_ids": sorted(set(model_ids or [])),
        "policy": policy or {},
        "dataset_version": dataset_version or "",
    }
    canonical = json.dumps(metadata, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def grade_contains(answer: str, required: list[str]) -> bool:
    lowered = answer.lower()
    return all(item.lower() in lowered for item in required)


def grade_regex(answer: str, patterns: list[str]) -> bool:
    return all(re.search(pattern, answer, re.DOTALL) is not None for pattern in patterns)


def grade_tool_call(answer: str, expect_function: str, expect_args: dict[str, Any]) -> bool:
    stripped = answer.strip()
    if stripped.startswith("```"):
        stripped = "\n".join(
            line for line in stripped.splitlines() if not line.lstrip().startswith("```")
        )
    try:
        call = json.loads(stripped)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", stripped, re.DOTALL)
        if match is None:
            return False
        try:
            call = json.loads(match.group(0))
        except json.JSONDecodeError:
            return False
    if not isinstance(call, dict):
        return False
    function = call.get("function")
    if not isinstance(function, dict):
        return False
    if function.get("name") != expect_function:
        return False
    arguments = function.get("arguments")
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except json.JSONDecodeError:
            return False
    return arguments == expect_args


def _extract_python(answer: str) -> str | None:
    match = re.search(r"```(?:python)?\s*\n(.*?)```", answer, re.DOTALL | re.IGNORECASE)
    if match is not None:
        return match.group(1).strip()
    if answer.strip().startswith("def ") or answer.strip().startswith("class "):
        return answer.strip()
    return None


def run_pytest_grader(answer: str, tests: str, timeout_s: float) -> EvalResult:
    solution = _extract_python(answer)
    if solution is None:
        return EvalResult(
            task_id="",
            passed=False,
            score=0.0,
            detail="No Python code block found",
        )

    with tempfile.TemporaryDirectory(prefix="governor-eval-") as temp_dir:
        temp = Path(temp_dir)
        (temp / "solution.py").write_text(solution, encoding="utf-8")
        (temp / "test_solution.py").write_text(tests, encoding="utf-8")
        network_guard = (
            "import socket\n\n"
            "def _network_disabled(*args, **kwargs):\n"
            "    raise OSError('network disabled')\n\n"
            "socket.create_connection = _network_disabled\n"
            "socket.socket.connect = _network_disabled\n"
        )
        (temp / "conftest.py").write_text(network_guard, encoding="utf-8")

        try:
            completed = subprocess.run(
                [sys.executable, "-I", "-m", "pytest", "-q", "test_solution.py"],
                cwd=temp,
                capture_output=True,
                text=True,
                timeout=timeout_s,
                env={"PATH": "/usr/bin:/bin", "PYTHONPATH": ""},
            )
        except subprocess.TimeoutExpired:
            return EvalResult(
                task_id="",
                passed=False,
                score=0.0,
                detail="Sandbox timed out",
            )
        except OSError as exc:
            return EvalResult(
                task_id="",
                passed=False,
                score=0.0,
                detail=f"Sandbox could not start: {type(exc).__name__}",
            )

    return EvalResult(
        task_id="",
        passed=completed.returncode == 0,
        score=1.0 if completed.returncode == 0 else 0.0,
        detail=(completed.stdout + completed.stderr)[-4000:],
    )


def grade_task(task: EvalTask, answer: str, timeout_s: float) -> EvalResult:
    kind = str(task.grader.get("kind", ""))
    if kind == "contains":
        passed = grade_contains(
            answer,
            [str(item) for item in task.grader.get("must_contain", [])],
        )
        return EvalResult(task.id, passed, 1.0 if passed else 0.0, "")
    if kind == "regex":
        passed = grade_regex(
            answer,
            [str(item) for item in task.grader.get("patterns", [])],
        )
        return EvalResult(task.id, passed, 1.0 if passed else 0.0, "")
    if kind == "tool_call":
        passed = grade_tool_call(
            answer,
            str(task.grader.get("expect_function", "")),
            task.grader.get("expect_args", {}),
        )
        return EvalResult(task.id, passed, 1.0 if passed else 0.0, "")
    if kind == "pytest":
        result = run_pytest_grader(
            answer,
            str(task.grader.get("tests", "")),
            timeout_s,
        )
        return EvalResult(
            task.id,
            result.passed,
            result.score,
            result.detail,
        )
    return EvalResult(task.id, False, 0.0, f"Unknown grader kind: {kind}")


@dataclass(frozen=True)
class ReplayResult:
    task_id: str
    model_id: str
    passed: bool
    score: float
    detail: str


class ReplayRunner:
    def __init__(
        self,
        base_url: str,
        *,
        api_key: str = "",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        headers = {"authorization": f"Bearer {api_key}"} if api_key else {}
        self._http = httpx.AsyncClient(
            base_url=base_url.rstrip("/") + "/",
            headers=headers,
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def replay(
        self,
        *,
        tasks: list[EvalTask],
        models: list[str],
        timeout_s: float,
        concurrency: int = 2,
    ) -> list[ReplayResult]:
        semaphore = asyncio.Semaphore(max(1, concurrency))

        async def one(task: EvalTask, model_id: str) -> ReplayResult:
            async with semaphore:
                content: Any = task.prompt
                if task.image:
                    image_path = Path(task.image)
                    if not image_path.is_absolute():
                        image_path = ROOT / image_path
                    if image_path.is_file():
                        media_type = (
                            "image/jpeg"
                            if image_path.suffix.lower() in {".jpg", ".jpeg"}
                            else "image/png"
                        )
                        content = [
                            {"type": "text", "text": task.prompt},
                            {
                                "type": "image_url",
                                "image_url": {
                                    "url": (
                                        f"data:{media_type};base64,"
                                        f"{base64.b64encode(image_path.read_bytes()).decode('ascii')}"
                                    )
                                },
                            },
                        ]
                body: dict[str, Any] = {
                    "model": model_id,
                    "messages": [{"role": "user", "content": content}],
                    "stream": False,
                    "max_tokens": 512,
                }
                if task.tools:
                    body["tools"] = task.tools
                if task.profile == "text2image":
                    body["modalities"] = ["text", "image"]
                try:
                    if task.profile == "systemone" or task.route == "native_systemone":
                        response = await self._http.post(
                            "systemone",
                            json={
                                "model": model_id,
                                "questions": task.questions
                                or {
                                    "sentiment": {
                                        "type": "choice",
                                        "instructions": "Choose positive or negative.",
                                        "criteria": {
                                            "positive": "Positive text",
                                            "negative": "Negative text",
                                        },
                                    }
                                },
                            },
                            timeout=timeout_s,
                        )
                    else:
                        response = await self._http.post(
                            "chat/completions",
                            json=body,
                            timeout=timeout_s,
                        )
                    payload = response.json()
                    if task.profile == "systemone" or task.route == "native_systemone":
                        if not isinstance(payload, dict):
                            return ReplayResult(
                                task.id,
                                model_id,
                                False,
                                0.0,
                                f"HTTP {response.status_code}: invalid System One payload",
                            )
                        answer = json.dumps(payload, sort_keys=True)
                        graded = grade_task(task, answer, timeout_s)
                        return ReplayResult(
                            task.id,
                            model_id,
                            graded.passed,
                            graded.score,
                            graded.detail,
                        )
                    choices = payload.get("choices") if isinstance(payload, dict) else None
                    if not isinstance(choices, list) or not choices:
                        return ReplayResult(
                            task.id,
                            model_id,
                            False,
                            0.0,
                            f"HTTP {response.status_code}: no choices",
                        )
                    message = choices[0].get("message") if isinstance(choices[0], dict) else None
                    if not isinstance(message, dict):
                        return ReplayResult(task.id, model_id, False, 0.0, "No message")
                    content = message.get("content")
                    tool_calls = message.get("tool_calls")
                    if content is not None:
                        answer = str(content)
                    elif isinstance(tool_calls, list) and tool_calls:
                        first = tool_calls[0]
                        answer = json.dumps(first)
                    else:
                        answer = ""
                    graded = grade_task(task, answer, timeout_s)
                    return ReplayResult(
                        task.id,
                        model_id,
                        graded.passed,
                        graded.score,
                        graded.detail,
                    )
                except (httpx.HTTPError, ValueError, TimeoutError) as exc:
                    return ReplayResult(
                        task.id,
                        model_id,
                        False,
                        0.0,
                        f"{type(exc).__name__}: replay call failed",
                    )

        output = await asyncio.gather(
            *(one(task, model_id) for task in tasks for model_id in models)
        )
        return list(output)


def main() -> None:
    parser = argparse.ArgumentParser(prog="governor-eval")
    parser.add_argument(
        "--profile",
        choices=[
            "coder",
            "coder-high",
            "vision",
            "text2image",
            "systemone",
            "agent",
            "research",
            "long-context",
            "reasoning",
            "document",
        ],
    )
    parser.add_argument("--models", nargs="*", default=None)
    parser.add_argument("--timeout-s", type=float)
    parser.add_argument("--answer-file", type=Path)
    parser.add_argument("--base-url", default="http://zidan:20122/v1")
    parser.add_argument("--api-key", default="")
    args = parser.parse_args()

    tasks = load_tasks(profile=args.profile)
    manifest = load_suite_manifest()
    replay_policy = {
        "route": "bounded_representative_replay",
        **dict(manifest["policy"]),
    }
    timeout_s = args.timeout_s or 60.0
    answer = args.answer_file.read_text(encoding="utf-8") if args.answer_file is not None else ""
    output: list[dict[str, Any]] = []
    if args.models and not answer:
        runner = ReplayRunner(
            args.base_url,
            api_key=args.api_key,
        )

        async def run_live_replay() -> list[ReplayResult]:
            try:
                return await runner.replay(
                    tasks=representative_tasks(tasks),
                    models=args.models,
                    timeout_s=timeout_s,
                    concurrency=2,
                )
            finally:
                await runner.aclose()

        replay_results = asyncio.run(run_live_replay())
        output = [
            {
                "task_id": result.task_id,
                "model_id": result.model_id,
                "passed": result.passed,
                "score": result.score,
                "detail": result.detail,
            }
            for result in replay_results
        ]
    for task in tasks:
        if args.models and not answer:
            continue
        if answer:
            result = grade_task(task, answer, timeout_s)
        else:
            result = EvalResult(
                task_id=task.id,
                passed=False,
                score=0.0,
                detail="No model execution in P3-T1; provide --answer-file for local grading",
            )
        output.append(
            {
                "task_id": result.task_id,
                "passed": result.passed,
                "score": result.score,
                "detail": result.detail,
            }
        )
    print(
        json.dumps(
            {
                "suite_hash": calculate_suite_hash(
                    tasks,
                    model_ids=args.models,
                    policy=replay_policy,
                    dataset_version=str(manifest["dataset_version"]),
                ),
                "task_count": len(tasks),
                "profiles": sorted({task.profile for task in tasks}),
                "models": args.models or [],
                "timeout_s": timeout_s,
                "results": output,
            },
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
