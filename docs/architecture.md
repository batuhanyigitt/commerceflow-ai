# CommerceFlow AI — Architecture

CommerceFlow turns WooCommerce order events into reviewable operations. The guiding rule:
**deterministic code first, AI only where interpretation is needed, humans make the final call.**

## Flow

```mermaid
flowchart LR
    WC[WooCommerce] -- signed webhook --> API[FastAPI /webhooks/woocommerce]
    API -- verify HMAC, normalize,\nstore event + enqueue job\n(one transaction) --> DB[(PostgreSQL)]
    W[Worker] -- claim job\nFOR UPDATE SKIP LOCKED --> DB
    W -- rules --> R{needs review?}
    R -- no --> DONE[route: fulfil / await_payment / closed ...]
    R -- yes --> AIJ[ai_review job]
    AIJ -- redacted order view --> LLM[LLM provider\nOpenAI / Anthropic / Ollama]
    LLM -- structured output --> V[schema + evidence validator]
    V --> Q[Review queue]
    Q --> UI[Next.js dashboard]
    UI -- approve / reject + reason --> AUD[(append-only audit log)]
    UI -- note job, same transaction --> NJ[woo_review_note job]
    NJ -- notes-only user, marker --> WN[private order note in WooCommerce]
```

## Boundaries

| Layer | Responsibility | Must NOT |
|---|---|---|
| `api/` | HTTP: read raw body, map results to status codes | contain business rules |
| `pipeline.py` | Orchestrates ingest and job handlers | talk HTTP or SQL directly |
| `domain/` | Order models, normalization, rules | call the network or the database |
| `store/` | Persistence (Postgres + in-memory for tests) | make decisions |
| `jobs/` | Queue, retry policy, worker loop | know about orders |
| `llm/` | Provider adapters, redaction, usage logging | decide what to do with the answer |
| `review/`, `triage/`, `tools/` | Prompts, schemas, validators, tool authorization | send anything to customers |

## Key decisions

1. **Raw-body HMAC verification** before parsing. Re-serialized JSON changes bytes and breaks the check.
2. **Idempotency at the database**: `events.event_id` is unique; insert uses `ON CONFLICT DO NOTHING`.
   The event and its job are written in the same transaction, so we never have an event without a job.
3. **Out-of-order protection**: an order update is applied only if `date_modified_gmt` is newer than what we stored.
4. **Webhook returns fast (202)**; work happens in a worker. Webhook senders retry on slow responses.
5. **Rules before LLM**: the LLM is only called when rules flag an order. Cost and blast radius stay small.
6. **The LLM never sees personal data** (names, emails, phones, street addresses, IPs). It sees a redacted view.
7. **Structured output + evidence validation**: every piece of evidence must point to a field that exists in the
   view the model was given. Invented evidence → the AI result is rejected, the review still goes to a human.
8. **AI suggests, humans decide**: the system has no code path that cancels, refunds or emails a customer.
   Its one write to WooCommerce records the human's decision as a **private order note**: the job is stored in
   the decision's transaction, the endpoint (`woo/mu-plugins/commerceflow-review-notes.php`) accepts only a note
   that starts with the review's marker and returns the existing note if that marker is already there, and the
   user that writes it holds a single custom capability. WooCommerce's own notes API was not used: it needs
   `publish_shop_orders`, which would also let that user create orders and refunds.
9. **Evals are part of the build**: a labeled dataset runs in CI (mock/baseline) and manually against live models.

## Data model (v0.1)

See `migrations/` for the exact SQL.

- `orders` — latest normalized state per WooCommerce order (`external_id` unique), rule result, route
- `events` — every accepted webhook (`event_id` unique), raw payload, topic
- `jobs` — work queue (`queued → running → done | dead`), attempts, `run_after`, `locked_at`
- `executions` — one row per job attempt (duration, outcome, error)
- `reviews` — one pending review per order, rule flags, AI suggestion, decision, WooCommerce note id
- `audit_log` — append-only (a trigger blocks UPDATE/DELETE); also records each decision note (`review.woo_note`)
- `llm_calls` — provider, model, latency, tokens, estimated cost, outcome
- `tickets` — support tickets and their AI triage (drafts only, never sent)
- `shipments` — demo shipment data for the read-only tools
