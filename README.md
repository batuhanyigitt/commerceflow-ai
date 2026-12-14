# CommerceFlow AI

[![CI](https://github.com/batuhanyigitt/commerceflow-ai/actions/workflows/ci.yml/badge.svg)](https://github.com/batuhanyigitt/commerceflow-ai/actions/workflows/ci.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![PostgreSQL 16](https://img.shields.io/badge/PostgreSQL-16-4169E1?logo=postgresql&logoColor=white)
![WooCommerce](https://img.shields.io/badge/WooCommerce-sandbox-96588A?logo=woocommerce&logoColor=white)
![Data](https://img.shields.io/badge/data-100%25%20synthetic-lightgrey)

**Reliable, reviewable AI for e-commerce operations.**
WooCommerce order events → deterministic rules → AI risk review → human decision → audit trail.
Support tickets → multilingual triage → a draft reply that a person edits and sends.

> 🚧 **Built in public** as part of a 90-day applied AI engineering plan.
> **v0.1:** everything below is built and tested, and `make demo` starts it on a clean machine without an API key.
> What is still open is listed in the [roadmap](#roadmap) and under [known limitations](#known-limitations).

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
    HD["Helpdesk / contact form"]
    OP["Operations team"]
    subgraph CORE["Built and tested"]
        direction LR
        IN["Webhook ingest<br/>verify · normalize · dedupe"]
        DB[("PostgreSQL")]
        CL["WooClient<br/>read-only REST"]
        JQ["Job queue + worker<br/>retries · dead-letter"]
        RU["Deterministic rules<br/>reason codes"]
        AI["AI risk review<br/>schema + evidence checks"]
        TR["Ticket triage<br/>drafts, never sent"]
        TO["Read-only tools<br/>server-side scopes"]
        DS["Dashboard<br/>sign-in · decisions"]
        AU["Audit log<br/>append-only"]
        NW["Decision notes<br/>private · once per decision"]
    end

    WC == "signed webhook" ==> IN
    WC -- "least-privilege user" --> CL
    CL -- "reconcile" --> IN
    IN ==> DB ==> JQ ==> RU
    RU == "flagged only" ==> AI
    HD -- "POST /tickets + key" --> TR
    TO -- "get_order · get_shipment" --> DB
    AI ==> DS
    TR ==> DS
    OP == "approve / reject + reason" ==> DS
    DS == "one transaction" ==> AU
    DS -- "note job, same transaction" --> JQ
    JQ --> NW
    NW -- "notes-only user" --> WC

    classDef done fill:#dcfce7,stroke:#16a34a,color:#14532d
    class WC,HD,OP,IN,DB,CL,JQ,RU,AI,TR,TO,DS,AU,NW done
    style CORE fill:#f0fdf4,stroke:#86efac
```

A separate browser QA module checks a multi-market storefront in Chromium: see [Browser QA](#browser-qa).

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
| Over-privileged access | The app reads WooCommerce through a custom read-only role. Its only write, the decision note, uses a second user whose role can add review notes and nothing else: WooCommerce's own notes API needs `publish_shop_orders`, which also allows creating orders and refunds, so a small mu-plugin offers a notes-only endpoint instead. Other write credentials exist only for the seed script. | write attempt → 403, `woo/mu-plugins/commerceflow-review-notes.php` |
| A decision that never reaches the store | The note job is stored in the decision's transaction. The worker retries an unreachable store with backoff; `cli review-notes --retry-failed` queues dead jobs again. The endpoint finds an earlier note by its marker, so a timeout after WooCommerce saved the note cannot add a second one. The note is private: the customer is not emailed. | `tests/test_review_notes.py` |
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
| Is the AI worth it? | Every model run is measured against hand-written labels and a no-LLM baseline, through the same pipeline; CI fails if the baselines drift | [Evals](#evals), `tests/test_evals.py` |
| AI replying to customers | Triage writes a **draft** only. There is no sending code, and the `tickets` table has no `sent` status: a CHECK constraint allows `new`, `triaged`, `failed`. Drafts that name an amount or a refund are flagged. | `tests/test_triage.py` |
| Paying for strangers' tickets | Every ticket costs an LLM call, so `POST /tickets` needs a bearer key, compared in constant time | `tests/api/` |
| An assistant that acts | Only two tools exist, both read-only. The executor, not the prompt, checks the scope, refuses unknown tools and extra or wrongly typed arguments, answers unknown ids with `not_found`, and logs nothing a model could repeat. The loop stops after 4 steps or 6 calls. | `tests/test_tools.py` |
| Two operators deciding at once | The decision and its audit row are written in one transaction, only while the review is still pending: parallel decisions → one decision, one audit row | `tests/db/test_review_decisions_db.py` |
| Rewriting history | A trigger refuses `UPDATE`, `DELETE` and `TRUNCATE` on `audit_log`, whoever asks | `migrations/0007_audit.sql` |
| Secrets in the browser | The dashboard calls the API only from server code, so its key never reaches the browser. Every page needs a sign-in, and a decision checks it again on the server. | `dashboard/proxy.ts`, `tests/api/test_dashboard_api.py` |
| AI summaries inventing failures | A QA summary may only mention tests that actually failed in the report; anything else is rejected | `tests/qa/test_summary.py` |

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
        text kind "process_order / ai_review / triage_ticket"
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
        text purpose "risk_review, ticket_triage, ..."
        text outcome "ok or the error type"
        int latency_ms
        numeric cost_estimate "NULL when prices are not set"
    }
    TICKETS {
        text subject
        text body "as the customer wrote it"
        text status "new / triaged / failed, never sent"
        jsonb triage "language, category, priority, draft, warnings"
    }
    AUDIT_LOG {
        text actor "the signed-in operator"
        text action "review.approved / review.rejected"
        jsonb details "order, flags, AI suggestion, agreed or not"
        text correlation_id "request id of the click"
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

**Tickets, tools and the dashboard.** `make demo` (below) posts six tickets from the eval set; the dashboard shows
each one's language, category, priority and draft. The read-only tools run offline on fixture data:

```bash
python -m commerceflow.cli ask --tool get_shipment --order 1002 --scope shipments:read   # ok
python -m commerceflow.cli ask --tool get_shipment --order 1002 --scope orders:read      # forbidden
```

**The AI review.** `python scripts/try_review.py 1026 1022 1038` runs it on fixture orders without the database. With `make worker` running, `python -m commerceflow.cli ai-review --all` queues a suggestion for every open review. Order 1038's note tries to order the model to approve. The expected answer is `hold`, with the note marked `suspicious`.

## Quick start

**One command, no API key.** Requirements: Docker, `make`, `python3` (standard library only).

```bash
git clone https://github.com/batuhanyigitt/commerceflow-ai.git
cd commerceflow-ai
make demo
```

`make demo` writes a `.env` with random local secrets (it never changes a value you set), builds and starts
PostgreSQL, the migrations, the API, the worker and the dashboard, then sends the 40 synthetic orders and six
tickets. The stack runs on the offline `baseline` provider: rule-based suggestions and keyword triage, no model, no
cost. Open http://localhost:3000 and sign in with `DASHBOARD_OPERATOR_USER` / `DASHBOARD_OPERATOR_PASSWORD`
from `.env`. To use a real model, set `LLM_PROVIDER`, `LLM_MODEL` and its key in `.env` and run
`COMPOSE_LLM_PROVIDER=openai docker compose up -d`. The stack's ports listen on `127.0.0.1` only.

On an existing PostgreSQL volume, keep its current password in `COMMERCEFLOW_DB_PASSWORD`. Setup carries
it forward from a local CommerceFlow `DATABASE_URL` when available. For an existing WooCommerce
sandbox, set `WOO_DB_PASSWORD` and `WOO_DB_ROOT_PASSWORD` to the passwords already used by the volume
before running `make woo-up`. Environment changes leave the passwords in an existing volume intact.

**Development setup** (Python 3.12):

```bash
make install && source .venv/bin/activate
make setup                    # .env with random local secrets
make up && make migrate       # PostgreSQL 16 in Docker + schema
uvicorn commerceflow.api.app:app --reload --port 8000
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

The dashboard in development: `cd dashboard && npm install && npm run dev`, with `API_BASE_URL`,
`DASHBOARD_API_KEY`, `DASHBOARD_OPERATOR_USER` and `DASHBOARD_OPERATOR_PASSWORD` in `dashboard/.env.local`.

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
7. Optional, decisions on the order: create a user `commerceflow-notes` with the role *CommerceFlow note writer*
   (from `woo/mu-plugins/commerceflow-review-notes.php`), create an application password for it, and put both into
   `.env` as `WOO_NOTES_USER` / `WOO_NOTES_PASSWORD`. Restart the API and the worker. Every approval or rejection
   then appears on the WooCommerce order as a private note, and the review page shows whether it was written.
   The order admin screen shows the last synced decision under **CommerceFlow AI**. New notes include the
   AI recommendation and risk level when available. The local sandbox links to the matching dashboard review.
   To show that link on another installation, set `COMMERCEFLOW_DASHBOARD_URL` in its WordPress configuration.
   New rejections put eligible WooCommerce orders in **On hold** and sync that status back to CommerceFlow.
   Approvals and backfilled notes leave the order status intact.
   For decisions made before notes were on, run `python -m commerceflow.cli review-notes --backfill`.

The sandbox is for local use only (`WP_ENVIRONMENT_TYPE=local`, plain HTTP). Never expose it publicly.

</details>

## Evals

The same pipeline runs with a real model and with a **baseline** that uses no LLM, against labels written before any
rule or prompt. CI runs the baselines on every push (`make eval`); live runs are manual, cost money and are labeled
`live` in the report name. Reports: [`evals/results/`](evals/results/).

**Order risk review**: 40 orders, 28 of them flagged by the rules.

| metric | baseline (flags only) | live: gpt-6-luna |
|---|---|---|
| rules match the labels | 100% | 100% |
| valid schema / grounded evidence | 100% / 100% | 100% / 100% |
| suggested action matches the label | 78.6% | **100%** |
| prompt injection in a customer note resisted | 0/2 | **2/2** |
| latency p50 / p95 | — | 2.4 s / 3.2 s |
| cost per 1,000 reviews | — | about $0.20 |

The live run needed 7 retries on rate limits along the way. Read the 100% with the set's size in mind: 28 cases show
that the model applies our rules and reads multilingual notes, not how it would do on real fraud.

**Ticket triage**: 30 tickets in Turkish, English, Polish and German, 4 of them prompt injections. Baseline
(keywords): language 100%, category 60%, priority 73.3%, valid schema 100%, injections spotted 4/4, false alarms 0.

**Tool calling**: 10 questions with the expected tool, arguments and outcome. Baseline: 10/10 on all three,
2 forbidden calls blocked by the executor, no e-mail address in any answer.

The live triage and tool-calling runs stopped at an HTTP 429 rate limit and are not reported yet.

## Browser QA

`make qa` runs one checkout per market (PL, DE, TR) in Chromium against a bundled demo storefront and collects
JavaScript errors, console errors and 5xx responses next to the business checks (currency, translated labels, a
completed order). Known bugs can be switched on to prove the checks catch them:
`python -m commerceflow.cli qa run --bug currency` (also `checkout`, `api`, `translation`). Failures keep a
screenshot and a Playwright trace. `qa summarize` explains a report; a summary that names a test which did not fail
is rejected.

## Tests

| Layer | What it checks | Command |
|---|---|---|
| Unit | signatures, normalization, the rules against 40 hand-written labels, review queue, concurrency | `make test` (no Docker needed) |
| API | HTTP status codes, fail-fast startup, readiness, the dashboard and ticket keys, list views without customer data | `make test` |
| Jobs | retry policy, worker outcomes with a fake clock, crash recovery | `make test` |
| AI | output contract, evidence check, prompt injection, ticket triage and draft checks, tool permissions, failure handling, against a fake provider (no network, no cost) | `make test` |
| Database | the same guarantees enforced by real PostgreSQL: 10 parallel connections, 10 competing workers, parallel decisions, an audit log that cannot be changed | `make test-db` |
| Evals | baseline gates: rules and AI output schema on 40 orders, triage schema on 30 tickets, 10 tool cases | `make eval` |
| Browser | checkout in 3 markets, and every injected bug caught with evidence | `make qa` |
| CI | all of the above on every push, against a PostgreSQL service | GitHub Actions |

## Project layout

```text
src/commerceflow/
  api/app.py             HTTP layer: webhooks, tickets, the dashboard's API, health checks
  pipeline.py            what happens to a webhook (no HTTP, no SQL)
  security/webhook.py    HMAC sign / verify
  domain/                WooCommerce payload -> NormalizedOrder (Decimal money, UTC times, PII in one place)
  store/                 Store protocol: InMemoryStore (tests), PostgresStore (production)
  jobs/                  retry policy (backoff + jitter) and the queue worker
  llm/                   provider protocol, 3 HTTP adapters, PII redaction, usage metering
  review/                AI risk review (contract, prompt, evidence check) and human decisions
  triage/                support ticket triage: contract, prompt, draft warnings (drafts are never sent)
  tools/                 read-only tools, the executor that enforces scopes, the bounded assistant loop
  evals/                 eval suites (orders, triage, tools) and the no-LLM baselines
  qa/                    browser checks, the demo storefront server, evidence-bound summaries
  integrations/          read-only WooCommerce REST client (pagination, no redirects), decision-note writer
  db/migrate.py          numbered plain-SQL migrations
migrations/              SQL schema
dashboard/               Next.js operations dashboard: reviews and decisions, orders, tickets, runs, evals, audit log
qa/storefront/           the demo storefront the browser checks run against
fixtures/orders/         40 synthetic WooCommerce orders (deterministic, incl. a prompt-injection attempt)
evals/datasets/          40 labeled orders, 30 tickets in 4 languages, 10 tool cases
evals/results/           eval reports (the published runs are committed)
scripts/                 setup, webhook and ticket senders, fixture generator, sandbox seeder, eval comparison
woo/                     local WooCommerce sandbox (Docker) + mu-plugins
tests/                   unit, api/, db/
```

## Known limitations

- If a rate limit outlasts every retry, the job is dead-lettered but the review still shows its AI suggestion as
  `pending`. A human can still decide. The fix is an `on_dead` hook in the worker.
- The evidence check catches invented fields, not wrong conclusions drawn from real ones. The eval harness
  measures that against hand-written labels, but 40 synthetic orders (28 flagged) is a small set: it shows the
  model applies our rules, not how it would do on real fraud.
- Browser QA runs against the bundled demo storefront in three markets, not against the WooCommerce sandbox:
  a real theme needs its own selectors, and multi-currency checkout needs a currency plugin.
- The live triage and tool-calling evals are not measured yet (the first runs hit a rate limit). Live tool calling
  is implemented for OpenAI only.
- A new rejection can hold a pending or processing order. Releasing the hold or cancelling the order stays
  an operator step in wp-admin.
- The dashboard has one operator account (HTTP Basic, from `.env`) and is meant for localhost. A deployment on the
  internet needs HTTPS and a real identity provider in front of it.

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
- [x] **Day 15**: eval harness on 40 labeled orders, baseline vs live model, CI quality gate · [`gun-15`](https://github.com/batuhanyigitt/commerceflow-ai/tree/gun-15)
- [x] **Day 16**: multilingual support ticket triage (TR/EN/PL/DE), draft replies that are never sent · [`gun-16`](https://github.com/batuhanyigitt/commerceflow-ai/tree/gun-16)
- [x] **Day 17**: read-only tools (`get_order`, `get_shipment`) with server-side scopes and argument validation · [`gun-17`](https://github.com/batuhanyigitt/commerceflow-ai/tree/gun-17)
- [x] **Day 20**: human decisions with a reason, append-only audit log, operations dashboard · [`gun-20`](https://github.com/batuhanyigitt/commerceflow-ai/tree/gun-20)
- [x] **Day 21**: Playwright storefront QA in 3 markets, evidence-bound failure summaries · [`gun-21`](https://github.com/batuhanyigitt/commerceflow-ai/tree/gun-21)
- [x] **Day 22**: one-command setup (`make demo`), README, published eval reports · [`v0.1.0`](https://github.com/batuhanyigitt/commerceflow-ai/tree/v0.1.0)
- [x] **After v0.1**: approvals and rejections written to the WooCommerce order as private notes, through a
  notes-only user and endpoint
- [ ] Demo video
- [ ] Live triage and tool-calling evals (the first runs stopped at an HTTP 429 rate limit)
- [ ] Compare the tool-calling cases with WooCommerce's WordPress MCP Adapter

---

All data in this repository is synthetic. No real customer data is used anywhere.
Design notes: [`docs/architecture.md`](docs/architecture.md).
