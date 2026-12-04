-- 0003: a PostgreSQL-backed job queue + one execution row per attempt

CREATE TABLE jobs (
    id           BIGSERIAL PRIMARY KEY,
    kind         TEXT        NOT NULL,
    payload      JSONB       NOT NULL DEFAULT '{}',
    status       TEXT        NOT NULL DEFAULT 'queued'
                 CHECK (status IN ('queued', 'running', 'done', 'dead')),
    attempts     INT         NOT NULL DEFAULT 0,
    max_attempts INT         NOT NULL DEFAULT 5 CHECK (max_attempts > 0),
    run_after    TIMESTAMPTZ NOT NULL DEFAULT now(),
    dedupe_key   TEXT UNIQUE,                 -- same logical job enqueued twice -> stored once
    locked_by    TEXT,
    locked_at    TIMESTAMPTZ,
    last_error   TEXT,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- the worker's hot path: "next queued job that is due"
CREATE INDEX jobs_ready_idx ON jobs (run_after, id) WHERE status = 'queued';
CREATE INDEX jobs_status_idx ON jobs (status);

CREATE TABLE executions (
    id          BIGSERIAL PRIMARY KEY,
    job_id      BIGINT      NOT NULL REFERENCES jobs (id),
    attempt     INT         NOT NULL,
    outcome     TEXT        NOT NULL CHECK (outcome IN ('succeeded', 'retry', 'dead')),
    duration_ms INT         NOT NULL,
    error       TEXT,
    finished_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX executions_job_idx ON executions (job_id);
