-- 0002: rule results on orders + the review queue

ALTER TABLE orders
    ADD COLUMN route        TEXT,
    ADD COLUMN flags        JSONB   NOT NULL DEFAULT '[]',
    ADD COLUMN needs_review BOOLEAN NOT NULL DEFAULT false;

CREATE INDEX orders_needs_review_idx ON orders (needs_review) WHERE needs_review;

CREATE TABLE reviews (
    id                BIGSERIAL PRIMARY KEY,
    order_external_id BIGINT      NOT NULL REFERENCES orders (external_id),
    status            TEXT        NOT NULL DEFAULT 'pending'
                      CHECK (status IN ('pending', 'approved', 'rejected')),
    flags             JSONB       NOT NULL,
    ai_status         TEXT        NOT NULL DEFAULT 'not_requested'
                      CHECK (ai_status IN ('not_requested', 'pending', 'done', 'failed')),
    ai_result         JSONB,
    ai_error          TEXT,
    decided_by        TEXT,
    decision_reason   TEXT,
    decided_at        TIMESTAMPTZ,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- At most ONE open review per order. Re-processing the same order updates it instead of duplicating it.
CREATE UNIQUE INDEX reviews_one_pending_per_order ON reviews (order_external_id) WHERE status = 'pending';
CREATE INDEX reviews_status_idx ON reviews (status, created_at);
