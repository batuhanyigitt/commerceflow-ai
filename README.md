# CommerceFlow AI

![ci](https://github.com/batuhanyigitt/commerceflow-ai/actions/workflows/ci.yml/badge.svg)

Reliable, reviewable AI for e-commerce operations: WooCommerce order events → rules → AI risk review →
human decision → audit trail.

> Work in progress, built in public as part of a 90-day applied AI engineering plan.
> All data in this repository is synthetic.

**Guiding rule:** deterministic code first, AI only where interpretation is needed, humans make the final call.
See [`docs/architecture.md`](docs/architecture.md).

## Status

| Area | What exists today |
|---|---|
| Architecture | Flow, layer boundaries, key decisions, data model |
| Labeled dataset | 40 synthetic WooCommerce orders (PL/DE/TR/CH). The expected outcome of each was written by hand before any rule or prompt, including two prompt-injection attempts hidden in customer notes |
| Foundation | Python package, fail-fast settings, plain-SQL migrations (`orders`, `events` with a unique `event_id`), FastAPI `/health`, Docker, CI with PostgreSQL |
| WooCommerce | Local sandbox. The app uses a **read-only** role (verified: listing orders works, creating one returns 403). REST client with safe pagination. WooCommerce payload → `NormalizedOrder`, with all personal data isolated in one `customer` object |
| Webhooks | `POST /webhooks/woocommerce` receives order events from the sandbox. **Signatures are not verified yet** (next step) |

**Next:** HMAC signature verification → idempotent ingestion → rules with reason codes → Postgres job queue →
LLM review with evidence validation → evals.

## Quick start

```bash
python3.12 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
make up          # PostgreSQL in Docker
make migrate
make test
make api         # http://localhost:8000/health, API docs at /docs
```

## WooCommerce sandbox (local only)

```bash
make woo-up      # WordPress + WooCommerce on http://localhost:8080
```

1. Install WordPress, activate WooCommerce, set **Settings → Permalinks** to "Post name".
2. Create a user with the **CommerceFlow reader** role and an application password for it:
   `WOO_AUTH_USER` / `WOO_AUTH_PASSWORD` in `.env`. This is the only WooCommerce identity the app uses.
3. Create an application password for your admin: `WOO_SEED_USER` / `WOO_SEED_PASSWORD`. Used only by the seed script.
4. Seed the sandbox and read it back with the read-only identity:

   ```bash
   python scripts/seed_woocommerce.py --limit 20
   python -m commerceflow.cli woo-orders
   ```

5. Webhook: **WooCommerce → Settings → Advanced → Webhooks**, topic "Order updated",
   delivery URL `http://host.docker.internal:8000/webhooks/woocommerce`.
   Run the API so the container can reach it:

   ```bash
   uvicorn commerceflow.api.app:app --reload --host 0.0.0.0 --port 8000
   ```

The sandbox runs with `WP_ENVIRONMENT_TYPE=local` and dev-only plugins (`woo/mu-plugins/`) that relax
WordPress's outbound-request protections. Never expose it publicly.

## Project layout

```
src/commerceflow/
  api/            FastAPI app (health, webhook)
  domain/         order models and normalization (no network, no database)
  integrations/   read-only WooCommerce REST client
  db/             migration runner
  http.py         HTTP transport abstraction (scripted fakes in tests)
  config.py       settings from environment / .env
migrations/       numbered SQL files
scripts/          fixture generator, sandbox seeding
fixtures/orders/  40 synthetic WooCommerce orders
evals/datasets/   hand-written expected outcomes
woo/              WooCommerce sandbox (Docker) and dev-only mu-plugins
tests/
```

## Webhook ingestion (day 8)

`POST /webhooks/woocommerce` → verify the HMAC signature over the raw body → normalize → store once.

| Result | HTTP | Meaning |
|---|---|---|
| accepted | 202 | new event, stored |
| duplicate | 200 | same order state seen before (retry, replay) |
| ping | 200 | WooCommerce connection test |
| ignored_topic | 202 | not an order topic |
| invalid_signature | 401 | missing or wrong `X-WC-Webhook-Signature` |
| invalid_payload | 400 | signed, but not a valid order |

Guarantees, each covered by tests:

- **Idempotent:** the event id is a hash of topic + order + normalized state, enforced by a `UNIQUE`
  constraint. 10 concurrent copies → 1 row (`tests/db/test_postgres_store.py`).
- **Out-of-order safe:** an older `date_modified` never overwrites a newer order state.
- **Atomic:** the event and the order change are written in one transaction.
- **Fail fast:** the API refuses to start without `WOO_WEBHOOK_SECRET` / `DATABASE_URL`;
  `/health/ready` returns 503 when PostgreSQL is down.

Try it locally:

```bash
python scripts/send_test_webhook.py --order 1002 --concurrency 10   # one 202, nine 200
python scripts/send_test_webhook.py --order 1002 --tamper            # 401
bash scripts/sql/idempotency_demo.sh                                 # 10 psql sessions, 1 row
make test-db                                                         # DB tests on a separate *_test database
```
