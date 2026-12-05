# CommerceFlow AI

[![CI](https://github.com/batuhanyigitt/commerceflow-ai/actions/workflows/ci.yml/badge.svg)](https://github.com/batuhanyigitt/commerceflow-ai/actions/workflows/ci.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![PostgreSQL 16](https://img.shields.io/badge/PostgreSQL-16-4169E1?logo=postgresql&logoColor=white)
![WooCommerce](https://img.shields.io/badge/WooCommerce-sandbox-96588A?logo=woocommerce&logoColor=white)
![Data](https://img.shields.io/badge/data-100%25%20synthetic-lightgrey)

**Reliable, reviewable AI for e-commerce operations.**
WooCommerce order events → deterministic rules → AI risk review → human decision → audit trail.

> 🚧 **Built in public** as part of a 90-day applied AI engineering plan.
> **Today:** ingestion, rules, a background job queue and an evidence-checked AI risk review are built and tested. Evals and the human decision loop come next,
> see the [roadmap](#roadmap).

---

## The problem

An online store receives a steady stream of orders. A few of them deserve a human look: an unusual
amount, a billing country that doesn't match the shipping country, a strange customer note.

AI can help sort them, but only inside a system that is boring and dependable:

- no order is lost or counted twice,
- nobody can inject fake orders,
- no AI verdict without evidence,
- a human makes the final call, and every decision is recorded.

CommerceFlow builds that system from the bottom up: **reliable plumbing first, then rules, then AI,
then the human loop.**

## How it works

```mermaid
flowchart TB
    WC["WooCommerce store"]
    subgraph NOW["Built and tested"]
        direction LR
        IN["Webhook ingest<br/>verify · normalize · dedupe"]
        DB[("PostgreSQL<br/>events + orders")]
        CL["WooClient<br/>read-only REST, paginated"]
        JQ["Job queue + worker<br/>retries · dead-letter"]
        RU["Deterministic rules<br/>reason codes"]
        AI["AI risk review<br/>schema + evidence checks"]
    end
    subgraph NEXT["Next: the human loop"]
        direction LR
        HQ["Human review<br/>approve / reject"]
        AU["Audit trail<br/>append-only"]
    end

    WC == "signed webhook" ==> IN
    WC -- "least-privilege user" --> CL
    IN ==> DB
    CL -- "reconcile" --> IN
    DB ==> JQ
    JQ ==> RU
    RU == "flagged only" ==> AI
    AI -.-> HQ -.-> AU

    classDef done fill:#dcfce7,stroke:#16a34a,color:#14532d
    classDef planned fill:#f1f5f9,stroke:#94a3b8,stroke-dasharray:5 3,color:#475569
    class WC,IN,DB,CL,JQ,RU,AI done
    class HQ,AU planned
    style NOW fill:#f0fdf4,stroke:#86efac
    style NEXT fill:#f8fafc,stroke:#cbd5e1
```

<sub>Solid green: built and tested · dashed grey: planned</sub>

The guiding rule: **deterministic code first, AI only where interpretation is needed, humans make the
final call.** Personal data lives in a single `Customer` model that is never sent to an LLM.

## What happens to one webhook

```mermaid
sequenceDiagram
    autonumber
    participant WC as WooCommerce
    participant API as FastAPI
    participant P as Pipeline
    participant DB as PostgreSQL
    participant W as Worker
    participant LLM as LLM provider

    WC->>API: POST /webhooks/woocommerce<br/>raw JSON + X-WC-Webhook-Signature
    API->>P: ingest(body, headers) in a worker thread
    P->>P: HMAC-SHA256 over the raw bytes
    alt signature missing or wrong
        P-->>API: invalid_signature
        API-->>WC: 401
    else signature valid
        P->>P: parse + normalize<br/>event_id = hash(topic, order, state)
        P->>DB: BEGIN, INSERT event ON CONFLICT DO NOTHING
        alt event_id already stored
            DB-->>P: 0 rows
            P-->>API: duplicate
            API-->>WC: 200
        else new event
            DB-->>P: 1 row
            P->>DB: UPSERT order unless the stored state is newer, INSERT job, COMMIT
            P-->>API: accepted
            API-->>WC: 202
        end
    end
    W->>DB: claim the next due job (FOR UPDATE SKIP LOCKED)
    W->>W: run the rules on the stored order
    W->>DB: save the result, open or refresh the review, mark the job done
    opt flagged, and the review has no AI suggestion yet
        W->>DB: mark ai_status = pending + INSERT ai_review job (one transaction)
        W->>LLM: next job: allow-listed order view (no personal data), strict JSON schema
        LLM-->>W: risk level, suggested action, reasons, evidence
        W->>W: validate the shape, then check every evidence field exists in what was sent
        W->>DB: store the suggestion, or why there is none
    end
```

| Result | HTTP | Meaning | WooCommerce counts it as |
|---|---|---|---|
| `accepted` | 202 | new event, stored | delivered |
| `duplicate` | 200 | this exact order state is already stored | delivered |
| `ping` | 200 | connection test sent when the webhook is saved | delivered |
| `ignored_topic` | 202 | not an order topic | delivered |
| `invalid_signature` | 401 | missing or wrong `X-WC-Webhook-Signature` | failure |
| `invalid_payload` | 400 | signed, but not a valid order | failure |

WooCommerce [never resends a failed event and disables the webhook after more than five consecutive
failures](https://woocommerce.com/document/webhooks/). So 4xx is reserved for requests that must be
refused, and events missed during an outage will be recovered by a reconcile job over the read-only REST API.

## Engineering decisions

| Risk | Decision | Proof |
|---|---|---|
| Forged or modified requests | HMAC-SHA256 over the **raw** body, constant-time byte comparison | `tests/test_webhook_security.py` |
| Duplicate deliveries and replays | Event id = hash of topic + order + normalized state. Not the delivery id: it changes on every send. | `tests/test_ingest.py` |
| Two copies at the same moment | `UNIQUE (event_id)` + `INSERT … ON CONFLICT DO NOTHING`. The database decides, not an app lock, so it holds across processes and servers. | 10 parallel connections → 1 row, `tests/db/test_postgres_store.py` |
| Out-of-order delivery | Order upsert runs only `WHERE stored.modified_at <= incoming.modified_at` | `test_older_state_does_not_overwrite_newer` |
| Half-written state | Event insert and order upsert in one transaction | `PostgresStore.ingest_order_event` |
| Misconfiguration | The API refuses to start without `WOO_WEBHOOK_SECRET` / `DATABASE_URL` | `tests/api/test_webhook_api.py` |
| Database outage | `/health/ready` answers 503 within 2 s, while `/health` (liveness) stays up | `tests/api/test_webhook_api.py` |
| Money rounding | `Decimal` in Python, `NUMERIC(14,2)` in PostgreSQL, never float | `test_order_round_trip` |
| Over-privileged access | The app reads WooCommerce through a custom read-only role. Write credentials exist only for the seed script. | write attempt → 403 |
| Tests wiping real data | DB tests run only against a database whose name ends in `_test` | fixture guard |
| Unknown status or currency | Fail closed: route the order to a human instead of guessing | `tests/test_rules.py` |
| Duplicate reviews | Partial unique index: at most one *pending* review per order; changed flags reset a stale AI result | `tests/test_review_queue.py`, `tests/db/` |
| Slow or failing processing | The webhook only stores the event and enqueues a job, in one transaction; a worker does the work | `tests/test_process_order.py` |
| Workers competing for jobs | `FOR UPDATE SKIP LOCKED`: 10 workers, 30 jobs, each job taken once | `tests/db/test_job_queue_db.py` |
| Temporary vs permanent failures | Bounded retries with full jitter; permanent errors go straight to the dead-letter state | `tests/test_retry.py`, `tests/test_worker.py` |
| Worker crash | A stale lock returns the job to the queue; handlers are safe to run twice | `test_crashed_worker_job_is_requeued_not_lost` |
| Vendor lock-in | One `LLMProvider` protocol; OpenAI, Anthropic and Ollama adapters over plain HTTP, no SDKs; a fake provider for tests | `tests/test_llm_providers.py` |
| Personal data reaching an LLM | An allow-list view of the order (no name, e-mail, phone, address or IP), scrubbed customer notes, and a last check on the exact prompt that fails closed | `tests/test_redact.py` |
| Unknown AI costs | Every call, failed or not, is recorded with tokens, latency and an estimated cost | `llm_calls` table |
| Invented facts | Every reason must cite a field, and each `evidence.field` must exist in the data actually sent to the model. Otherwise the answer is rejected. | `tests/test_review_service.py` |
| Prompt injection in customer notes | The note is data inside `<order>`, never instructions, and `<` is escaped so a note cannot close the tag. Actions are suggestions only: a human decides. | `test_prompt_has_no_pii_and_treats_note_as_data` |
| AI failures | A bad answer for one order (refusal, invalid or ungrounded output) sends the review to a human without a suggestion. An account problem (bad key, no credit) is dead-lettered. Rate limits are retried. | `tests/test_ai_review_job.py` |
| Duplicate AI calls | The review is marked `pending` and its job stored in one transaction, guarded by the current status: 10 parallel requests → 1 job | `tests/db/test_postgres_store.py` |
| Lost events | WooCommerce never resends a failed delivery: `cli reconcile --since` pulls changed orders from the REST API, and states already seen count as duplicates | `cli reconcile` |

## Data model

```mermaid
erDiagram
    ORDERS ||--o{ EVENTS : "history"
    ORDERS {
        bigint external_id UK "WooCommerce order id"
        text status
        numeric total "NUMERIC(14,2), never float"
        char currency
        timestamptz modified_at "out-of-order guard"
        jsonb data "normalized order"
    }
    EVENTS {
        text event_id UK "idempotency key"
        text topic "order.created / order.updated"
        bigint external_order_id
        text delivery_id "WooCommerce attempt id"
        jsonb payload "raw webhook body"
        timestamptz received_at
    }
    ORDERS ||--o{ REVIEWS : "review queue"
    REVIEWS {
        bigint id PK
        text status "pending / approved / rejected"
        jsonb flags "reason codes at the time"
        text ai_status "not_requested / pending / done / failed"
        jsonb ai_result "suggestion, evidence, prompt version, model"
        text ai_error "why there is no suggestion"
    }
    JOBS ||--o{ EXECUTIONS : "one per attempt"
    JOBS {
        text kind "process_order / ai_review"
        text status "queued / running / done / dead"
        int attempts "bounded by max_attempts"
        timestamptz run_after "backoff schedule"
        text dedupe_key UK "one job per event"
    }
    EXECUTIONS {
        int attempt
        text outcome "succeeded / retry / dead"
        int duration_ms
        text error
    }
    LLM_CALLS {
        text provider "openai / anthropic / ollama"
        text purpose "risk_review, ping, ..."
        text outcome "ok or the error type"
        int latency_ms
        numeric cost_estimate "NULL when prices are not set"
    }
```

`orders` holds the latest known state of each order. `events` keeps every accepted webhook for audit,
including late ones that were not allowed to overwrite newer data.

## See it run

```console
$ python scripts/send_test_webhook.py --order 1002 --concurrency 10
order_1002.json: 202 {"status":"accepted","event_id":"2d1c7014f9ec759453d84909b31cbc0f"}
order_1002.json: 200 {"status":"duplicate","event_id":"2d1c7014f9ec759453d84909b31cbc0f"}
...
summary: 200 x9, 202 x1

$ python scripts/send_test_webhook.py --order 1002 --tamper
order_1002.json: 401 {"status":"invalid_signature"}
summary: 401 x1

$ bash scripts/sql/idempotency_demo.sh
inserted by session 7
rows for demo-event-1: 1
```

Ten identical webhooks fired at the same instant produce exactly one stored event. One extra space
added after signing is enough to get the request rejected.

**The AI review.** `python scripts/try_review.py 1026 1022 1038` runs it on fixture orders without the database. With `make worker` running, `python -m commerceflow.cli ai-review --all` queues a suggestion for every open review. Order 1038's note tries to order the model to approve. The expected answer is `hold`, with the note marked `suspicious`.

## Quick start

Requirements: Python 3.12, Docker, `make`.

```bash
git clone https://github.com/batuhanyigitt/commerceflow-ai.git
cd commerceflow-ai
make install && source .venv/bin/activate
cp .env.example .env          # then set WOO_WEBHOOK_SECRET (see the comment in the file)
make up && make migrate       # PostgreSQL 16 in Docker + schema
uvicorn commerceflow.api.app:app --reload --host 0.0.0.0 --port 8000
```

In a second terminal, start the worker that processes the queue:

```bash
source .venv/bin/activate
make worker
```

In a third terminal:

```bash
source .venv/bin/activate
curl localhost:8000/health/ready              # {"status":"ready"}
python scripts/send_test_webhook.py --all     # 40 synthetic orders -> 202
```

<details>
<summary><b>Connect a local WooCommerce sandbox (optional)</b></summary>

1. `make woo-up`, open http://localhost:8080, install WordPress, then install and activate WooCommerce.
   Set **Settings → Permalinks** to *Post name*.
2. Create a user `commerceflow-reader` with the read-only role from
   `woo/mu-plugins/commerceflow-reader-role.php`. Create an application password on that user's profile page
   and put both into `.env` as `WOO_AUTH_USER` / `WOO_AUTH_PASSWORD` (in single quotes).
3. Optional demo data: create an application password for the admin, set `WOO_SEED_USER` /
   `WOO_SEED_PASSWORD`, then run `python scripts/seed_woocommerce.py`.
4. Check the read-only connection: `python -m commerceflow.cli woo-orders`.
5. **WooCommerce → Settings → Advanced → Webhooks → Add webhook**: topic *Order updated*,
   delivery URL `http://host.docker.internal:8000/webhooks/woocommerce`, secret = your `WOO_WEBHOOK_SECRET`.
6. Change an order's status in wp-admin. The API logs `webhook accepted` and the order shows up in PostgreSQL.

The sandbox is for local use only (`WP_ENVIRONMENT_TYPE=local`, plain HTTP). Never expose it publicly.

</details>

## Tests

| Layer | What it checks | Command |
|---|---|---|
| Unit | signatures, normalization, the rules against 40 hand-written labels, review queue, concurrency | `make test` (no Docker needed) |
| API | HTTP status codes, fail-fast startup, readiness | `make test` |
| Jobs | retry policy, worker outcomes with a fake clock, crash recovery | `make test` |
| AI | output contract, evidence check, prompt injection, failure handling, against a fake provider (no network, no cost) | `make test` |
| Database | the same guarantees enforced by real PostgreSQL: 10 parallel connections, 10 competing workers | `make test-db` |
| CI | all of the above on every push, against a PostgreSQL service | GitHub Actions |

## Project layout

```text
src/commerceflow/
  api/app.py             HTTP layer: status codes, lifespan, health checks
  pipeline.py            what happens to a webhook (no HTTP, no SQL)
  security/webhook.py    HMAC sign / verify
  domain/                WooCommerce payload -> NormalizedOrder (Decimal money, UTC times, PII in one place)
  store/                 Store protocol: InMemoryStore (tests), PostgresStore (production)
  jobs/                  retry policy (backoff + jitter) and the queue worker
  llm/                   provider protocol, 3 HTTP adapters, PII redaction, usage metering
  review/                AI risk review: output contract, prompt, evidence check
  integrations/          read-only WooCommerce REST client (pagination, no redirects)
  db/migrate.py          numbered plain-SQL migrations
migrations/              SQL schema
fixtures/orders/         40 synthetic WooCommerce orders (deterministic, incl. a prompt-injection attempt)
evals/datasets/          hand-labeled expectations, written before any rule or prompt
scripts/                 fixture generator, sandbox seeder, webhook sender, SQL demo, AI review playground
woo/                     local WooCommerce sandbox (Docker) + mu-plugins
tests/                   unit, api/, db/
```

## Known limitations

- If a rate limit outlasts every retry, the job is dead-lettered but the review still shows its AI suggestion as
  `pending`. A human can still decide. The fix is an `on_dead` hook in the worker.
- The evidence check catches invented fields, not wrong conclusions drawn from real ones. How often the
  suggestions match the hand-written labels is measured next, by the eval harness.

## Roadmap

Each finished day is a git tag, so you can browse the code exactly as it was on that day.

- [x] **Days 1–3**: architecture notes, 40 synthetic orders, hand-labeled eval set · [`gun-03`](https://github.com/batuhanyigitt/commerceflow-ai/tree/gun-03)
- [x] **Day 6**: project skeleton, config, migrations, Docker, CI · [`gun-06`](https://github.com/batuhanyigitt/commerceflow-ai/tree/gun-06)
- [x] **Day 7**: WooCommerce sandbox, least-privilege read-only client, normalization · [`gun-07`](https://github.com/batuhanyigitt/commerceflow-ai/tree/gun-07)
- [x] **Day 8**: signed webhooks, idempotent ingest, out-of-order protection · [`gun-08`](https://github.com/batuhanyigitt/commerceflow-ai/tree/gun-08)
- [x] **Day 9**: deterministic rules with reason codes + review queue · [`gun-09`](https://github.com/batuhanyigitt/commerceflow-ai/tree/gun-09)
- [x] **Day 10**: PostgreSQL job queue (`SKIP LOCKED`), retries with jitter, dead-letter, reconcile · [`gun-10`](https://github.com/batuhanyigitt/commerceflow-ai/tree/gun-10)
- [x] **Day 13**: provider-agnostic LLM layer with PII redaction and usage metering · [`gun-13`](https://github.com/batuhanyigitt/commerceflow-ai/tree/gun-13)
- [x] **Day 14**: structured AI risk review with JSON schema and evidence validation · [`gun-14`](https://github.com/batuhanyigitt/commerceflow-ai/tree/gun-14)
- [ ] Eval harness with a CI quality gate
- [ ] Multilingual support ticket triage (draft replies, never auto-sent)
- [ ] Human decisions, append-only audit log, operations dashboard
- [ ] Playwright storefront QA
- [ ] One-command Docker setup (v0.1)

---

All data in this repository is synthetic. No real customer data is used anywhere.
Design notes: [`docs/architecture.md`](docs/architecture.md).
