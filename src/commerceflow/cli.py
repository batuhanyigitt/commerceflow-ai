"""Command line entry points: python -m commerceflow.cli <command>"""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from typing import TYPE_CHECKING

from commerceflow.config import Settings, load_dotenv

if TYPE_CHECKING:
    from commerceflow.integrations.woo_client import WooClient
    from commerceflow.integrations.woo_notes import WooReviewNotes


def cmd_migrate(settings: Settings, _args: argparse.Namespace) -> int:
    from commerceflow.db.migrate import apply

    settings.require("database_url")
    applied = apply(settings.database_url)
    print(f"applied: {applied}" if applied else "database is up to date")
    return 0


def woo_client(settings: Settings) -> WooClient:
    from commerceflow.http import HttpxTransport
    from commerceflow.integrations.woo_client import WooClient

    settings.require("woo_base_url", "woo_auth_user", "woo_auth_password")
    return WooClient(settings.woo_base_url, settings.woo_auth_user, settings.woo_auth_password,
                     HttpxTransport(), timeout=settings.woo_timeout_s)


def cmd_woo_orders(settings: Settings, args: argparse.Namespace) -> int:
    """Smoke test for the read-only connection: print the first N orders."""
    from commerceflow.domain.normalize import normalize_payload

    for i, payload in enumerate(woo_client(settings).iter_orders()):
        if i >= args.limit:
            break
        o = normalize_payload(payload)
        route = f"{o.billing_country}->{o.shipping_country}"
        print(f"#{o.external_id:<6} {o.status:<12} {o.total:>10} {o.currency}  {route}")
    return 0


def cmd_process_orders(settings: Settings, _args: argparse.Namespace) -> int:
    """Run the rules again on every stored order (backfill after adding or changing a rule)."""
    from commerceflow.pipeline import process_order
    from commerceflow.store.postgres import PostgresStore

    settings.require("database_url")
    store = PostgresStore(settings.database_url, max_size=2)
    try:
        routes: Counter[str] = Counter()
        flagged = 0
        ids = store.list_order_ids()
        for external_id in ids:
            result = process_order(store, external_id)
            routes[result.rules.route.value] += 1
            if result.review_id is not None:
                flagged += 1
        print(f"processed {len(ids)} orders: " + ", ".join(f"{r}={n}" for r, n in sorted(routes.items())))
        print(f"need review: {flagged}, open reviews: {len(store.list_reviews('pending', limit=10_000))}")
    finally:
        store.close()
    return 0


def cmd_worker(settings: Settings, _args: argparse.Namespace) -> int:
    """Run the job worker until Ctrl+C (SIGINT) or SIGTERM."""
    import logging
    import signal
    import threading

    from commerceflow.jobs.worker import Worker
    from commerceflow.llm.factory import build_provider
    from commerceflow.llm.metering import MeteredProvider, Pricing
    from commerceflow.pipeline import build_handlers
    from commerceflow.store.postgres import PostgresStore

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    settings.require("database_url")
    store = PostgresStore(settings.database_url, max_size=2)
    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())   # finish the current job, then exit
    signal.signal(signal.SIGTERM, lambda *_: stop.set())  # what `docker stop` sends
    try:
        provider: MeteredProvider | None = None
        if settings.llm_provider != "fake":  # fails fast here if the provider's key is missing
            pricing = Pricing(settings.llm_price_in_per_mtok, settings.llm_price_out_per_mtok)
            provider = MeteredProvider(build_provider(settings), store, "risk_review", pricing)
        logging.getLogger("commerceflow.worker").info(
            "AI suggestions: %s", f"{provider.name}/{provider.model}" if provider else "off (LLM_PROVIDER=fake)")
        notes = _review_notes(settings)
        logging.getLogger("commerceflow.worker").info(
            "Decision notes to WooCommerce: %s",
            f"on ({settings.woo_base_url})" if notes else "off (WOO_NOTES_* not set)")
        Worker(store, build_handlers(store, provider=provider, notes=notes)).run_forever(stop)
    finally:
        store.close()
    return 0


def _review_notes(settings: Settings) -> WooReviewNotes | None:
    if not settings.woo_notes_enabled:
        return None
    from commerceflow.http import HttpxTransport
    from commerceflow.integrations.woo_notes import WooReviewNotes

    return WooReviewNotes(settings.woo_base_url, settings.woo_notes_user, settings.woo_notes_password,
                          HttpxTransport(), timeout=settings.woo_timeout_s)


def cmd_review_notes(settings: Settings, args: argparse.Namespace) -> int:
    """Show the WooCommerce note jobs. --backfill queues notes for earlier decisions that have none;
    --retry-failed queues dead note jobs again (after an outage or a fixed permission)."""
    from commerceflow.review.decisions import queue_missing_notes
    from commerceflow.review.woo_note import NOTE_JOB
    from commerceflow.store.postgres import PostgresStore

    settings.require("database_url")
    state = "on" if settings.woo_notes_enabled else "off (set WOO_NOTES_USER and WOO_NOTES_PASSWORD)"
    print(f"decision notes to WooCommerce: {state}")
    if (args.backfill or args.retry_failed) and not settings.woo_notes_enabled:
        print("turn notes on first, so the worker can write what gets queued")
        return 2
    store = PostgresStore(settings.database_url, max_size=1)
    try:
        if args.backfill:
            queued = queue_missing_notes(store)
            print(f"queued notes for {len(queued)} earlier decision(s): reviews {queued}")
        if args.retry_failed:
            print(f"queued again: {store.requeue_dead_jobs(NOTE_JOB)} job(s); the worker writes the notes")
        jobs = [job for job in store.list_jobs(limit=10_000) if job.kind == NOTE_JOB]
        counts = Counter(job.status for job in jobs)
        print("note jobs: " + (", ".join(f"{status}={n}" for status, n in sorted(counts.items())) or "none"))
        for job in jobs:
            if job.status == "dead":
                print(f"  review {job.payload.get('review_id')}: {job.last_error}")
    finally:
        store.close()
    return 0


def cmd_reconcile(settings: Settings, args: argparse.Namespace) -> int:
    """Pull orders modified since --since from the REST API and ingest them: catches missed webhooks."""
    from datetime import UTC, datetime

    from commerceflow.pipeline import ingest_order_payload
    from commerceflow.store.postgres import PostgresStore

    since = datetime.fromisoformat(args.since)
    if since.tzinfo is None:
        since = since.replace(tzinfo=UTC)
    settings.require("database_url")
    client = woo_client(settings)
    store = PostgresStore(settings.database_url, max_size=2)
    counts: Counter[str] = Counter()
    try:
        for payload in client.iter_orders(modified_after=since):
            # Same topic as the webhook, so a state the webhook already delivered is a duplicate.
            result = ingest_order_payload(store, "order.updated", payload, delivery_id="reconcile")
            counts[result.status.value] += 1
    finally:
        store.close()
    print("reconcile:", ", ".join(f"{k}={v}" for k, v in sorted(counts.items())) or "no orders modified")
    return 0


def cmd_llm_ping(settings: Settings, _args: argparse.Namespace) -> int:
    """Call the configured provider once with a tiny structured request, and record the call."""
    from commerceflow.llm.base import LLMError, LLMTransientError
    from commerceflow.llm.factory import build_provider
    from commerceflow.llm.metering import MeteredProvider, Pricing
    from commerceflow.store.postgres import PostgresStore

    settings.require("database_url")
    store = PostgresStore(settings.database_url, max_size=1)
    try:
        pricing = Pricing(settings.llm_price_in_per_mtok, settings.llm_price_out_per_mtok)
        provider = MeteredProvider(build_provider(settings), store, "ping", pricing)
        schema = {"type": "object", "additionalProperties": False, "required": ["ok", "language"],
                  "properties": {"ok": {"type": "boolean"}, "language": {"type": "string"}}}
        try:
            result = provider.complete_json(
                system="Reply with the requested JSON only.",
                user="Set ok to true and language to the ISO 639-1 code of: 'Dzień dobry, jak się masz?'",
                schema=schema, schema_name="ping")
        except (LLMError, LLMTransientError) as exc:
            print(f"{provider.name}/{provider.model} failed: {type(exc).__name__}: {exc}")
            return 1
        print(f"{result.provider}/{result.model} {result.latency_ms} ms "
              f"in={result.input_tokens} out={result.output_tokens} -> {result.data}")
        last = store.list_llm_calls(limit=1)[0]
        print(f"recorded: llm_calls #{last.id} outcome={last.outcome} cost={last.cost_estimate}")
    finally:
        store.close()
    return 0


def cmd_ai_review(settings: Settings, args: argparse.Namespace) -> int:
    """Queue AI suggestions for pending reviews that have none. A backfill: reviews opened before AI existed,
    or (with --retry-failed) after fixing a key or the prompt. The worker makes the actual calls."""
    from commerceflow.pipeline import request_ai_review
    from commerceflow.store.postgres import PostgresStore

    if not args.order and not args.all:
        print("choose orders with --order N (repeatable), or use --all")
        return 2
    if settings.llm_provider == "fake":
        print("LLM_PROVIDER=fake: the worker would not run AI reviews. Set a real provider in .env first.")
        return 2
    settings.require("database_url")
    store = PostgresStore(settings.database_url, max_size=1)
    try:
        reviews = store.list_reviews("pending", limit=10_000)
        if args.order:
            missing = sorted(set(args.order) - {r.order_external_id for r in reviews})
            if missing:
                print(f"no pending review for order(s): {missing}")
            reviews = [r for r in reviews if r.order_external_id in set(args.order)]
        queued = [r.order_external_id for r in reviews
                  if request_ai_review(store, r.id, retry_failed=args.retry_failed)]
        print(f"queued {len(queued)} AI review job(s): {queued}")
        if len(queued) < len(reviews):
            print(f"skipped {len(reviews) - len(queued)}: already suggested, already queued, "
                  "or failed (use --retry-failed)")
        if queued:
            print("the worker makes the calls: python -m commerceflow.cli worker")
    finally:
        store.close()
    return 0


def _eval_mode(args: argparse.Namespace) -> str:
    """Part of the report's file name: a 2-order trial must never be mistaken for the full run."""
    mode = "live" if args.live else "baseline"
    if args.order or args.limit is not None:
        mode += "-subset"
    if args.repeat > 1:
        mode += f"-x{args.repeat}"
    return mode


def cmd_eval(settings: Settings, args: argparse.Namespace) -> int:
    """Run an eval suite and write a report. Baseline by default (free, what CI runs); --live costs money."""
    from commerceflow.evals.baselines import RiskBaselineProvider
    from commerceflow.evals.orders import run_orders_eval, write_report
    from commerceflow.llm.base import LLMError, LLMProvider
    from commerceflow.llm.factory import build_provider
    from commerceflow.llm.metering import Pricing

    if args.suite == "tools":
        from commerceflow.evals.tools import run_tool_eval
        from commerceflow.llm.providers import OpenAIProvider

        if (
            args.repeat != 1 or args.order or args.min_rules_accuracy is not None
            or args.min_schema_validity is not None or args.min_action_accuracy is not None
        ):
            print("tools supports --live and --limit")
            return 2
        if args.limit is not None and args.limit < 1:
            print("--limit must be 1 or more")
            return 2
        if not args.live:
            return run_tool_eval(limit=args.limit)
        if settings.llm_provider != "openai":
            print("Live tools eval currently requires LLM_PROVIDER=openai")
            return 2
        try:
            tool_provider = build_provider(settings)
        except RuntimeError as exc:
            print(f"tools eval: {exc}")
            return 2
        if not isinstance(tool_provider, OpenAIProvider):
            return 2
        return run_tool_eval(live_model=tool_provider, limit=args.limit)

    if args.suite == "triage":
        from commerceflow.evals.triage import run_triage_eval

        if (
            args.repeat != 1
            or args.order
            or args.min_rules_accuracy is not None
            or args.min_action_accuracy is not None
        ):
            print("triage supports --live, --limit and --min-schema-validity")
            return 2
        if args.limit is not None and args.limit < 1:
            print("--limit must be 1 or more")
            return 2
        if args.live and settings.llm_provider in {"fake", "baseline"}:
            print("--live needs a configured LLM provider")
            return 2
        return run_triage_eval(
            args.min_schema_validity,
            live_provider=build_provider(settings) if args.live else None,
            limit=args.limit,
            pricing=Pricing(settings.llm_price_in_per_mtok, settings.llm_price_out_per_mtok) if args.live else None,
        )

    if args.repeat < 1:
        print("--repeat must be 1 or more")
        return 2
    provider: LLMProvider
    pricing: Pricing | None = None
    if args.live:
        if settings.llm_provider in {"fake", "baseline"}:
            print("--live needs a real provider: set LLM_PROVIDER and LLM_MODEL in .env")
            return 2
        provider = build_provider(settings)
        pricing = Pricing(settings.llm_price_in_per_mtok, settings.llm_price_out_per_mtok)
    else:
        provider = RiskBaselineProvider()
    try:
        report = run_orders_eval(provider, mode=_eval_mode(args), repeat=args.repeat,
                                 limit=args.limit, orders=set(args.order or []), pricing=pricing)
    except LLMError as exc:  # bad key, no credit, unknown model: nothing was measured
        print(f"eval stopped, no report written: {type(exc).__name__}: {exc}")
        return 2
    json_path, md_path = write_report(report)
    print(md_path.read_text(encoding="utf-8"))
    print(f"report: {json_path}")

    s = report["summary"]
    gates = [("rules_accuracy", args.min_rules_accuracy), ("schema_valid_rate", args.min_schema_validity),
             ("action_accuracy", args.min_action_accuracy)]
    failed = [f"{name}={s[name]} < {minimum}" for name, minimum in gates if minimum is not None and s[name] < minimum]
    if failed:
        print("EVAL GATE FAILED: " + "; ".join(failed))
        return 1
    return 0


def cmd_ask(settings: Settings, args: argparse.Namespace) -> int:
    from commerceflow.llm.base import LLMError, LLMTransientError
    from commerceflow.llm.factory import build_provider
    from commerceflow.llm.providers import OpenAIProvider
    from commerceflow.tools.assistant import run_assistant
    from commerceflow.tools.demo import build_demo_executor, run_demo

    if not 0 < args.order < 10**9:
        print("--order must be between 1 and 999999999")
        return 2
    scopes = frozenset(args.scope)
    if not args.live:
        if args.tool is None or args.question is not None:
            print("Offline ask requires --tool and no question")
            return 2
        try:
            return run_demo(args.tool, args.order, scopes)
        except (OSError, ValueError):
            print("ask: could not load demo data. Run from the project directory.")
            return 2

    question = (args.question or "").strip()
    if not question or len(question) > 1000 or args.tool is not None or not scopes:
        print("Live ask requires a question (1–1000 characters) and --scope, without --tool")
        return 2
    if settings.llm_provider != "openai":
        print("Live ask currently requires LLM_PROVIDER=openai")
        return 2

    try:
        executor = build_demo_executor(args.order, scopes)
    except (OSError, ValueError):
        print("ask: could not load demo data. Run from the project directory.")
        return 2

    try:
        provider = build_provider(settings)
    except RuntimeError as exc:
        print(f"ask: {exc}")
        return 2
    if not isinstance(provider, OpenAIProvider):
        print("ask: tool calling provider unavailable")
        return 2

    try:
        result = run_assistant(provider, executor, question)
    except (LLMError, LLMTransientError) as exc:
        print(f"ask stopped: {type(exc).__name__}")
        return 2
    print(result.text or result.stopped_reason)
    return 0 if result.stopped_reason == "answered" else 1


def cmd_qa_run(_settings: Settings, args: argparse.Namespace) -> int:
    from commerceflow.qa.checks import run_qa

    return run_qa(args.bug)


\
def cmd_qa_summarize(settings: Settings, args: argparse.Namespace) -> int:
    import re
    from pathlib import Path

    from pydantic import ValidationError

    from commerceflow.llm.base import LLMError, LLMInvalidOutput, LLMTransientError
    from commerceflow.llm.factory import build_provider
    from commerceflow.qa.summarize import summarize_file

    provider = None
    if args.live:
        if settings.llm_provider in {"fake", "baseline"}:
            print("Configure a model provider for live summaries.")
            return 2
        try:
            provider = build_provider(settings)
        except RuntimeError as exc:
            print(f"Could not configure the QA summary provider: {exc}")
            return 2

    try:
        summary = summarize_file(Path(args.report), provider=provider)
    except (OSError, ValidationError, LLMInvalidOutput):
        print("Could not read the QA report or validate the summary.")
        return 2
    except (LLMError, LLMTransientError) as exc:
        status = re.match(r"HTTP (\d{3})\b", str(exc))
        code = f"HTTP {status.group(1)}" if status else type(exc).__name__
        print(f"QA summary stopped ({code}).")
        return 2
    print(summary.model_dump_json(indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    settings = Settings.from_env()
    parser = argparse.ArgumentParser(prog="commerceflow")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("migrate", help="apply pending SQL migrations").set_defaults(func=cmd_migrate)
    p = sub.add_parser("woo-orders", help="list orders from the WooCommerce sandbox (read-only)")
    p.add_argument("--limit", type=int, default=10)
    p.set_defaults(func=cmd_woo_orders)
    sub.add_parser("process-orders", help="re-run the rules on every stored order").set_defaults(
        func=cmd_process_orders)
    sub.add_parser("worker", help="run the job worker until Ctrl+C").set_defaults(func=cmd_worker)
    p = sub.add_parser("review-notes", help="status of the decision notes written to WooCommerce")
    p.add_argument("--backfill", action="store_true", help="queue notes for earlier decisions that have none")
    p.add_argument("--retry-failed", action="store_true", help="queue failed note jobs again")
    p.set_defaults(func=cmd_review_notes)
    p = sub.add_parser("reconcile", help="ingest orders modified since a UTC time (missed webhooks)")
    p.add_argument("--since", required=True, help="UTC, e.g. 2026-12-01T00:00:00")
    p.set_defaults(func=cmd_reconcile)
    sub.add_parser("llm-ping", help="call the configured LLM provider once").set_defaults(func=cmd_llm_ping)
    p = sub.add_parser("ai-review", help="queue AI suggestions for pending reviews that have none")
    p.add_argument("--order", type=int, action="append", help="an order id (repeatable)")
    p.add_argument("--all", action="store_true", help="every pending review without a suggestion")
    p.add_argument("--retry-failed", action="store_true", help="also re-queue reviews whose AI step failed")
    p.set_defaults(func=cmd_ai_review)
    p = sub.add_parser("eval", help="run an eval suite and write a report to evals/results/")
    p.add_argument("suite", choices=["orders", "triage", "tools"])
    p.add_argument("--live", action="store_true", help="use the configured LLM provider (costs money)")
    p.add_argument("--repeat", type=int, default=1, help="run every flagged order N times")
    p.add_argument("--limit", type=int, default=None, help="only the first N flagged orders")
    p.add_argument("--order", type=int, action="append", help="only this order id (repeatable)")
    p.add_argument("--min-rules-accuracy", type=float, default=None)
    p.add_argument("--min-schema-validity", type=float, default=None)
    p.add_argument("--min-action-accuracy", type=float, default=None)
    p.set_defaults(func=cmd_eval)
    p = sub.add_parser("ask", help="query synthetic order data with read-only tools")
    p.add_argument("question", nargs="?", help="natural-language question for --live")
    p.add_argument("--live", action="store_true", help="use OpenAI (costs money)")
    p.add_argument("--tool", choices=["get_order", "get_shipment"], help="offline demo tool")
    p.add_argument("--order", type=int, required=True)
    p.add_argument("--scope", choices=["orders:read", "shipments:read"], action="append", default=[])
    p.set_defaults(func=cmd_ask)
    qa = sub.add_parser("qa", help="run storefront quality checks")
    qa_actions = qa.add_subparsers(dest="qa_command", required=True)
    qa_run = qa_actions.add_parser("run", help="check the synthetic storefront with Chromium")
    qa_run.add_argument("--bug", default="none", help="inject a synthetic storefront failure")
    qa_run.set_defaults(func=cmd_qa_run)
    qa_summary = qa_actions.add_parser("summarize", help="summarize a QA report")
    qa_summary.add_argument("report", help="path to the QA report.json")
    qa_summary.add_argument("--live", action="store_true", help="use the configured model provider (costs money)")
    qa_summary.set_defaults(func=cmd_qa_summarize)
    args = parser.parse_args(argv)
    return int(args.func(settings, args))


if __name__ == "__main__":
    sys.exit(main())
