# CommerceFlow AI

![ci](https://github.com/batuhanyigitt/commerceflow-ai/actions/workflows/ci.yml/badge.svg)

Reliable, reviewable AI for e-commerce operations: WooCommerce order events → rules → AI risk review →
human decision → audit trail.

> Work in progress — built in public as part of a 90-day applied AI engineering plan.
> See `docs/architecture.md`.

All data in this repository is synthetic.

## Status

Built in public, one step at a time.

| Done | |
|---|---|
| Architecture | Flow, layer boundaries, key decisions, data model: `docs/architecture.md` |
| Labeled dataset | 40 synthetic WooCommerce orders (PL/DE/TR/CH), expected outcome written by hand for each: `evals/datasets/orders_v1.jsonl` |
| Skeleton | Python package, fail-fast settings, plain-SQL migrations (`orders`, `events` with a unique `event_id`), `/health`, Docker, CI with PostgreSQL |

**Next:** WooCommerce sandbox → signed webhooks (HMAC) → idempotent ingestion → rules → job queue → LLM review → evals.

## Quick start

```bash
python3.12 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
make up && make migrate && make test
```
