-- 0001: orders (latest state per WooCommerce order) and events (every accepted webhook)

CREATE TABLE orders (
    id               BIGSERIAL PRIMARY KEY,
    external_id      BIGINT       NOT NULL UNIQUE,          -- WooCommerce order id
    number           TEXT         NOT NULL,
    status           TEXT         NOT NULL,
    currency         CHAR(3)      NOT NULL,
    total            NUMERIC(14,2) NOT NULL CHECK (total >= 0),
    billing_country  TEXT         NOT NULL DEFAULT '',
    shipping_country TEXT         NOT NULL DEFAULT '',
    modified_at      TIMESTAMPTZ  NOT NULL,                  -- WooCommerce date_modified_gmt
    data             JSONB        NOT NULL,                  -- normalized order (contains PII)
    created_at       TIMESTAMPTZ  NOT NULL DEFAULT now(),
    updated_at       TIMESTAMPTZ  NOT NULL DEFAULT now()
);

CREATE INDEX orders_status_idx ON orders (status);

CREATE TABLE events (
    id                BIGSERIAL PRIMARY KEY,
    event_id          TEXT        NOT NULL UNIQUE,           -- idempotency key
    source            TEXT        NOT NULL DEFAULT 'woocommerce',
    topic             TEXT        NOT NULL,                  -- e.g. order.updated
    external_order_id BIGINT,
    delivery_id       TEXT,
    payload           JSONB       NOT NULL,
    received_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX events_order_idx ON events (external_order_id);
