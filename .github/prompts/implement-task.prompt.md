---
mode: agent
description: Implement the next (or a named) roadmap task end to end
---
Implement roadmap task ${input:task:Task ID, e.g. P1-T2 (leave empty for the next unchecked one)}.

1. Read `AGENTS.md`, then the task in `docs/ROADMAP.md` and every doc section it links.
2. Read the existing stubs/TODOs referencing this task ID (`grep -rn "<task-id>" src tests`).
3. Write or update tests first that encode the acceptance criteria. Run them; they must fail.
4. Implement until they pass. Keep pure logic free of I/O.
5. Run `make check` in the terminal and fix everything it reports.
6. Update docs if behaviour or config changed; tick the task checkbox in ROADMAP.md.
7. Reply with: what changed (files), how it was verified (test names), and any
   `TODO(question):` you left.
