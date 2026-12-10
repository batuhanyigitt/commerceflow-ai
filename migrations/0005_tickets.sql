-- 0005: support tickets and their triage results
CREATE TABLE tickets (
    id                BIGSERIAL PRIMARY KEY,
    subject           TEXT        NOT NULL CHECK (char_length(btrim(subject)) BETWEEN 1 AND 200),
    body              TEXT        NOT NULL CHECK (char_length(btrim(body)) BETWEEN 1 AND 5000),
    order_external_id BIGINT      CHECK (order_external_id > 0),
    status            TEXT        NOT NULL DEFAULT 'new'
                      CHECK (status IN ('new', 'triaged', 'failed')),
    triage            JSONB,
    triage_error      TEXT,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);
