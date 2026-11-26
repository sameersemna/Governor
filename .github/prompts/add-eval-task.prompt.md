---
mode: agent
description: Add a new verifiable eval task to evals/tasks
---
Add an eval task for: ${input:what:What should the task test? e.g. "async Python bug with a race condition"}

Follow `evals/README.md` exactly: machine-checkable grader (pytest / contains / regex /
tool_call), < 2k prompt tokens, deterministic. For pytest graders include at least one edge
case a sloppy solution would miss. Validate the YAML loads with the eval runner's loader
(`uv run python -c "from governor.evals.tasks import load_all; load_all()"`) once P3-T1 exists.
