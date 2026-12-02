#!/usr/bin/env bash
# Shows that the UNIQUE constraint (not Python) makes ingestion idempotent:
# 10 parallel psql sessions insert the same event_id; exactly one row survives.
#
#   bash scripts/sql/idempotency_demo.sh
#
# psql runs inside the Postgres container, so you don't need psql installed on your Mac.
set -euo pipefail

DB="${DB:-commerceflow}"
psql_db() { docker compose exec -T db psql -U commerceflow -d "$DB" -q -t -A "$@"; }

psql_db -c "DELETE FROM events WHERE event_id = 'demo-event-1';"

for i in $(seq 1 10); do
  psql_db -c "
    INSERT INTO events (event_id, topic, external_order_id, payload)
    VALUES ('demo-event-1', 'order.updated', 1001, '{}'::jsonb)
    ON CONFLICT (event_id) DO NOTHING
    RETURNING 'inserted by session $i';" &
done
wait

echo "rows for demo-event-1: $(psql_db -c "SELECT count(*) FROM events WHERE event_id = 'demo-event-1';")"
psql_db -c "DELETE FROM events WHERE event_id = 'demo-event-1';"  # leave the dev database clean
