# Governor eval suite

Small, **verifiable** tasks that run nightly against the top-K candidates per profile
(`evals.top_k_per_profile`). Results go to `eval_results` and feed the quality score.

Rules for tasks:

- **Machine-checkable only.** Coding tasks are graded by running hidden tests in a sandbox
  subprocess (`python -I`, temp dir, `evals.sandbox_timeout_s`, no network). Vision tasks are
  graded by required keywords/regex. No LLM-as-judge in v1.
- **Cheap.** Each task should fit in < 2k prompt tokens and < 1.5k output tokens. The pool is
  mostly free-tier and quota matters.
- **Stable.** Changing a task changes `suite_hash`; scores across different hashes are not
  compared directly.
- One YAML per task in `tasks/`. Binary assets in `assets/`.

P4-T8 adds `evals/suite.yaml`, a versioned manifest that defines public-profile coverage,
minimum task counts, route task types, dataset/policy versions and external-action boundaries.
Replay run hashes include the manifest dataset/policy, selected model identities and task
prompts/graders, so results with different identities or policy are not compared as identical.

## Task schema

```yaml
id: py-fix-keyerror            # unique, equals filename stem
profile: coder                 # any public profile listed in /v1/models
task_type: debug               # see governor.router.decision.TaskType
prompt: |                      # user message; system prompt is the shared one in runner
  ...
image: assets/x.png            # vision only (sent as data URL)
grader:
  kind: pytest                 # pytest | contains | regex | tool_call
  # pytest: the model's first ```python block is written to solution.py, then `tests` runs
  tests: |
    from solution import f
    def test_x(): assert f(1) == 2
  # contains: all strings must appear (case-insensitive)
  must_contain: ["42"]
  # regex: all patterns must match
  patterns: []
  # tool_call: first tool call must name expect_function with args equal to expect_args
  expect_function: read_file
  expect_args: { path: x.py }
```

Runner: `governor/evals/runner.py` (task P3-T1). CLI: `uv run governor-eval --profile coder --models ps/laguna-s-2.1`.

P3-T1 also supports local grading from an answer file:
`uv run governor-eval --profile coder --answer-file /tmp/answer.txt`.

P3-T5 suite floor: at least 8 coder, 4 coder-high, and 4 vision tasks. The current suite
contains 16 task YAMLs across the three public profiles.
