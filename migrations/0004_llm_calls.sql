-- 0004: every LLM call is recorded: what it cost, how long it took, whether it worked

CREATE TABLE llm_calls (
    id             BIGSERIAL PRIMARY KEY,
    provider       TEXT        NOT NULL,
    model          TEXT        NOT NULL,
    purpose        TEXT        NOT NULL,          -- risk_review | triage | tools | qa_summary | ping
    outcome        TEXT        NOT NULL,          -- ok | LLMRefusal | LLMInvalidOutput | LLMTransientError ...
    latency_ms     INT         NOT NULL DEFAULT 0,
    input_tokens   INT,
    output_tokens  INT,
    cost_estimate  NUMERIC(12,6),                 -- NULL when prices are not configured
    error          TEXT,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX llm_calls_created_idx ON llm_calls (created_at);
