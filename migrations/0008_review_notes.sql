-- 0008: the private WooCommerce order note that records a decision (written by the woo_review_note job)

ALTER TABLE reviews
    ADD COLUMN woo_note_id BIGINT,
    ADD COLUMN woo_note_at TIMESTAMPTZ,
    ADD CONSTRAINT reviews_note_only_after_decision
        CHECK (woo_note_id IS NULL OR status IN ('approved', 'rejected'));

-- the dashboard looks up a review's note job by its dedupe key
CREATE INDEX jobs_kind_status_idx ON jobs (kind, status);
