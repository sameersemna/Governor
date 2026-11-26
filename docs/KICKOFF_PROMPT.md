# Kickoff prompt for GitHub Copilot (agent mode)

Paste this into Copilot Chat in **Agent** mode with the repo open in VS Code.

---

You are the lead engineer on **Governor**, an OpenAI-compatible model-routing service that
sits on top of 9Router (http://zidan:20122/v1). It serves virtual models `coder`,
`coder-high` and `vision` and, per request, picks the best working upstream model from a
pool of ~625, using health tracking, measured scores and System One decision models
(Jev/Clef).

Before writing any code:

1. Read `AGENTS.md` fully. It is the contract for this repo.
2. Read `docs/ARCHITECTURE.md`, `docs/ROUTING.md`, `docs/DATA_MODEL.md`, `docs/API.md`,
   `docs/MODEL_POOL.md`, `docs/ROADMAP.md` and the ADRs in `docs/adr/`.
3. Run `uv sync` and `make check` in the terminal and confirm the baseline is green
   (41 tests).
4. Reply with a short summary: (a) your understanding of the request path in 5 bullet
   points, (b) anything in the docs that looks contradictory or underspecified, and (c) your
   plan for P1-T1. Then wait for my go.

After I say go, work through Phase 1 in order (P1-T1 → P1-T7), one task at a time:

- Tests first, encoding the task's acceptance criteria from ROADMAP.md. Use
  `tests/fakes/fake_upstream.py` and the `catalog` fixture (the real 9Router snapshot).
  Never call the real 9Router from unit tests.
- Implement, then run `make check` yourself. A task is done only when it is green.
- Tick the task's checkbox in `docs/ROADMAP.md`, update any doc whose behaviour changed,
  and commit with a conventional message (`feat(health): ...`).
- After each task, stop and give me: files changed, test names that prove it, and any
  `TODO(question):` you left. Wait for my OK before starting the next task.

Hard rules (from AGENTS.md, repeated because they matter):
- Only catalog class `chat` is routable. No combos, auto-routers, aliases, presets, batch or
  special models.
- No fallback after the first streamed byte.
- Postgres, Redis or decision-model failures must never fail a client request.
- Every threshold/interval/weight comes from `config/governor.yaml`, never hard-coded.
- Probes must be tiny (`max_tokens: 1`) — the pool is mostly free-tier with quotas.
- Don't guess the "Open questions" in ROADMAP.md; leave `TODO(question):` and ask me.

Start now with steps 1–4.
