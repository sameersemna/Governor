-- Governor reference schema (PostgreSQL 16). P1-T5 converts this into Alembic revision 0001.
-- Hot/ephemeral state is in Redis; this is the durable record and the source for ranking.

CREATE TABLE upstreams (
    id            SERIAL PRIMARY KEY,
    name          TEXT NOT NULL UNIQUE,              -- '9router'
    base_url      TEXT NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- One row per upstream model id ever seen. Never deleted; disappearance sets removed_at.
CREATE TABLE models (
    id                 TEXT PRIMARY KEY,             -- upstream id, e.g. 'ps/laguna-s-2.1'
    upstream_id        INT  NOT NULL REFERENCES upstreams(id),
    owned_by           TEXT NOT NULL,
    provider           TEXT NOT NULL,                -- first path segment
    family             TEXT NOT NULL,                -- canonical family (catalog.family_of)
    cls                TEXT NOT NULL,                -- chat|decision|combo|router|alias|preset|batch|special
    tier               TEXT NOT NULL,                -- free|paid
    context_window     INT  NOT NULL DEFAULT 0,
    max_output         INT  NOT NULL DEFAULT 0,
    declared_caps      JSONB NOT NULL,               -- 9Router capabilities, verbatim
    thinking_levels    TEXT[],
    verified_tools     BOOLEAN,                      -- NULL = not probed yet
    verified_vision    BOOLEAN,
    verified_search    BOOLEAN,
    verified_reasoning BOOLEAN,
    verified_pdf       BOOLEAN,
    verified_image_output BOOLEAN,
    verified_audio_input BOOLEAN,
    verified_video_input BOOLEAN,
    verified_at        TIMESTAMPTZ,
    excluded           BOOLEAN NOT NULL DEFAULT false,  -- admin ban
    excluded_reason    TEXT,
    first_seen_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    removed_at         TIMESTAMPTZ
);
CREATE INDEX models_family_idx ON models (family);
CREATE INDEX models_cls_idx ON models (cls) WHERE removed_at IS NULL;

CREATE TABLE probe_results (
    id            BIGSERIAL PRIMARY KEY,
    model_id      TEXT NOT NULL REFERENCES models(id),
    kind          TEXT NOT NULL,                     -- liveness|tools|vision
    ok            BOOLEAN NOT NULL,
    failure       TEXT,                              -- errors.FailureClass
    http_status   INT,
    ttft_ms       INT,
    total_ms      INT,
    detail        TEXT,
    at            TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX probe_results_model_at_idx ON probe_results (model_id, at DESC);

-- Health state transitions (audit trail; current state is in Redis gov:health:{model})
CREATE TABLE health_events (
    id            BIGSERIAL PRIMARY KEY,
    model_id      TEXT NOT NULL REFERENCES models(id),
    from_state    TEXT NOT NULL,
    to_state      TEXT NOT NULL,
    failure       TEXT,
    until         TIMESTAMPTZ,
    at            TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- One row per upstream call ("leg"). A client request = 1..n legs sharing route_id.
CREATE TABLE request_log (
    id                 BIGSERIAL PRIMARY KEY,
    route_id           UUID NOT NULL,
    profile            TEXT NOT NULL,
    model_id           TEXT NOT NULL,
    leg_role           TEXT NOT NULL,                -- primary|fallback|draft|gate|critic|revise|escalation
    task_type          TEXT,
    complexity         TEXT,
    decision_source    TEXT,                         -- jev model id | heuristic | cache
    pattern            TEXT NOT NULL,
    session_key        TEXT,
    stream             BOOLEAN NOT NULL,
    ok                 BOOLEAN NOT NULL,
    failure            TEXT,
    http_status        INT,
    ttft_ms            INT,
    total_ms           INT,
    prompt_tokens      INT,
    completion_tokens  INT,
    finish_reason      TEXT,
    tool_json_valid    BOOLEAN,
    truncated          BOOLEAN,
    client_retry       BOOLEAN NOT NULL DEFAULT false,
    at                 TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX request_log_model_at_idx ON request_log (model_id, at DESC);
CREATE INDEX request_log_route_idx ON request_log (route_id);
CREATE INDEX request_log_session_idx ON request_log (session_key, at DESC);

CREATE TABLE eval_runs (
    id            BIGSERIAL PRIMARY KEY,
    started_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at   TIMESTAMPTZ,
    suite_hash    TEXT NOT NULL,                     -- hash of evals/tasks/* content
    note          TEXT
);

CREATE TABLE eval_results (
    id            BIGSERIAL PRIMARY KEY,
    run_id        BIGINT NOT NULL REFERENCES eval_runs(id),
    model_id      TEXT NOT NULL REFERENCES models(id),
    task_id       TEXT NOT NULL,                     -- evals/tasks/<id>.yaml
    profile       TEXT NOT NULL,
    task_type     TEXT NOT NULL,
    passed        BOOLEAN NOT NULL,
    score         REAL NOT NULL,                     -- 0..1 (partial credit allowed)
    ttft_ms       INT,
    total_ms      INT,
    detail        TEXT,
    at            TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX eval_results_model_idx ON eval_results (model_id, profile, task_type, at DESC);

-- Periodic snapshot of computed scores (for dashboards / "why did it pick X" forensics)
CREATE TABLE score_snapshots (
    id            BIGSERIAL PRIMARY KEY,
    profile       TEXT NOT NULL,
    task_type     TEXT NOT NULL,
    model_id      TEXT NOT NULL,
    quality       REAL NOT NULL,
    reliability   REAL NOT NULL,
    latency       REAL NOT NULL,
    cost          REAL NOT NULL,
    total         REAL NOT NULL,
    at            TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX score_snapshots_idx ON score_snapshots (profile, task_type, at DESC);
