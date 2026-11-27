"""P3-T1 eval loader, grader, sandbox, and CLI tests."""

from __future__ import annotations

import httpx
import pytest

from governor.evals.runner import (
    EvalTask,
    ReplayRunner,
    calculate_suite_hash,
    grade_contains,
    grade_regex,
    grade_tool_call,
    load_tasks,
    representative_tasks,
    run_pytest_grader,
)
from tests.fakes.fake_upstream import Behaviour, FakeUpstream


def test_load_tasks_loads_real_suite() -> None:
    tasks = load_tasks()

    assert len(tasks) >= 16
    assert {task.profile for task in tasks} >= {"coder", "coder-high", "vision"}
    assert {task.grader["kind"] for task in tasks} >= {
        "pytest",
        "contains",
        "regex",
        "tool_call",
    }


def test_suite_hash_is_stable_and_changes_with_content() -> None:
    task = EvalTask(
        id="hash-test",
        profile="coder",
        task_type="debug",
        prompt="hello",
        image=None,
        tools=[],
        grader={"kind": "contains", "must_contain": ["hello"]},
    )

    first = calculate_suite_hash([task])
    second = calculate_suite_hash([task])
    changed = calculate_suite_hash(
        [
            EvalTask(
                id=task.id,
                profile=task.profile,
                task_type=task.task_type,
                prompt="changed",
                image=None,
                tools=[],
                grader=task.grader,
            )
        ]
    )

    assert first == second
    assert first != changed
    assert len(first) == 64


@pytest.mark.parametrize(
    ("answer", "required", "passed"),
    [
        ("Sign in Email Password Continue", ["Sign in", "Email"], True),
        ("Sign in Email", ["Password"], False),
    ],
)
def test_contains_grader(answer: str, required: list[str], passed: bool) -> None:
    assert grade_contains(answer, required) is passed


@pytest.mark.parametrize(
    ("answer", "patterns", "passed"),
    [
        ("42", [r"^\s*42\s*\.?\s*$"], True),
        ("The answer is 42", [r"^\\s*42\\s*$"], False),
    ],
)
def test_regex_grader(answer: str, patterns: list[str], passed: bool) -> None:
    assert grade_regex(answer, patterns) is passed


def test_tool_call_grader_parses_arguments_and_matches() -> None:
    call = (
        '{"type":"tool_call","function":{"name":"read_file",'
        '"arguments":{"path":"src/app/config.py"}}}'
    )

    assert grade_tool_call(
        call,
        "read_file",
        {"path": "src/app/config.py"},
    )


def test_pytest_grader_runs_solution_in_temp_sandbox() -> None:
    result = run_pytest_grader(
        answer="```python\ndef add(a, b):\n    return a + b\n```",
        tests="from solution import add\ndef test_add(): assert add(1, 2) == 3",
        timeout_s=10,
    )

    assert result.passed is True


def test_representative_tasks_cover_task_types_without_duplicate_task_type() -> None:
    tasks = load_tasks()
    representative = representative_tasks(tasks, limit_per_task_type=1)
    task_types = [task.task_type for task in representative]
    assert len(task_types) == len(set(task_types))
    assert set(task_types).issubset({task.task_type for task in tasks})


async def test_replay_runner_grades_fake_upstream_answer() -> None:
    fake = FakeUpstream()
    fake.script("free/replay-model", Behaviour.ok("The answer is 42"))
    task = EvalTask(
        id="replay-test",
        profile="coder",
        task_type="chat",
        prompt="Give the answer",
        image=None,
        tools=[],
        grader={"kind": "contains", "must_contain": ["42"]},
    )
    runner = ReplayRunner(
        "http://governor/v1",
        transport=httpx.ASGITransport(app=fake.app),
    )
    try:
        results = await runner.replay(
            tasks=[task],
            models=["free/replay-model"],
            timeout_s=2,
            concurrency=1,
        )
    finally:
        await runner.aclose()

    assert results[0].passed is True
    assert results[0].score == 1.0
    assert fake.calls_for("free/replay-model")


def test_eval_suite_meets_phase_three_profile_minimums() -> None:
    tasks = load_tasks()
    counts: dict[str, int] = {}
    for task in tasks:
        counts[task.profile] = counts.get(task.profile, 0) + 1

    assert counts.get("coder", 0) >= 8
    assert counts.get("coder-high", 0) >= 4
    assert counts.get("vision", 0) >= 4


def test_pytest_grader_rejects_missing_answer() -> None:
    result = run_pytest_grader(
        answer="no code block",
        tests="def test_ok(): assert True",
        timeout_s=10,
    )

    assert result.passed is False
    assert result.score == 0.0


def test_pytest_grader_sandbox_blocks_network() -> None:
    result = run_pytest_grader(
        answer="```python\nimport socket\n\ndef blocked():\n"
        "    socket.create_connection(('127.0.0.1', 1), timeout=0.1)\n```",
        tests=(
            "from solution import blocked\n"
            "def test_network_blocked():\n"
            "    try:\n"
            "        blocked()\n"
            "    except OSError:\n"
            "        assert True\n"
            "    else:\n"
            "        assert False\n"
        ),
        timeout_s=10,
    )

    assert result.passed is True
