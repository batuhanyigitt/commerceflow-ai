"""HTTP layer. Keep it thin: read the request, call the pipeline, map the result to a status code."""

from __future__ import annotations

import hmac
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Path, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from commerceflow import __version__
from commerceflow.config import Settings, load_dotenv
from commerceflow.pipeline import IngestStatus, ingest_woocommerce_webhook
from commerceflow.review.decisions import DecisionError, ReviewConflict, decide
from commerceflow.store.base import ReviewRecord, Store
from commerceflow.triage.service import TicketIn

log = logging.getLogger("commerceflow.api")

# WooCommerce counts 2xx (and 301/302) as delivered. Anything else is a failure: that event is never
# resent, and after more than 5 consecutive failures the webhook is disabled. Keep 4xx for requests we must
# refuse; events lost to an outage are recovered by reconciling over the REST API.
STATUS_CODES = {
    IngestStatus.ACCEPTED: 202,
    IngestStatus.DUPLICATE: 200,
    IngestStatus.PING: 200,
    IngestStatus.IGNORED_TOPIC: 202,
    IngestStatus.INVALID_SIGNATURE: 401,
    IngestStatus.INVALID_PAYLOAD: 400,
}


def require_dashboard(request: Request) -> None:
    settings: Settings = request.app.state.settings
    if not settings.dashboard_api_key:
        raise HTTPException(status_code=503, detail="Dashboard API unavailable")
    supplied = request.headers.get("authorization", "")
    expected = f"Bearer {settings.dashboard_api_key}"
    if not hmac.compare_digest(supplied.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="Invalid dashboard credentials",
                            headers={"WWW-Authenticate": "Bearer"})


def review_summary(review: ReviewRecord) -> dict[str, object]:
    return {
        "review_id": review.id,
        "order_id": review.order_external_id,
        "status": review.status,
        "ai_status": review.ai_status,
        "created_at": review.created_at,
        "decided_at": review.decided_at,
    }


class ReviewDecisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["approve", "reject"]
    reason: str = Field(max_length=1000)


def create_app(settings: Settings | None = None, store: Store | None = None) -> FastAPI:
    if settings is None:
        load_dotenv()
        settings = Settings.from_env()
        logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # Runs once at startup (before yield) and once at shutdown (after yield).
        # Fail fast here: a missing secret should stop the server, not surface on the first webhook.
        settings.require("woo_webhook_secret")
        if store is not None:  # tests inject an InMemoryStore
            app.state.store = store
            yield
        else:
            settings.require("database_url")
            from commerceflow.store.postgres import PostgresStore  # only the real server needs psycopg

            pg = PostgresStore(settings.database_url)
            app.state.store = pg
            try:
                yield
            finally:
                pg.close()  # return every connection to PostgreSQL on shutdown

    app = FastAPI(title="CommerceFlow AI", version=__version__, lifespan=lifespan)
    app.state.settings = settings

    @app.get("/health")
    def health() -> dict[str, str]:
        """Liveness: the process is up. The Docker HEALTHCHECK uses this."""
        return {"status": "ok", "version": __version__}

    @app.get("/health/ready")
    def ready(request: Request) -> JSONResponse:
        """Readiness: we can actually do work, i.e. the database answers."""
        try:
            request.app.state.store.ping()
        except Exception as exc:  # report, don't crash
            return JSONResponse({"status": "unavailable", "error": type(exc).__name__}, status_code=503)
        return JSONResponse({"status": "ready"})

    @app.post("/webhooks/woocommerce")
    async def woocommerce_webhook(request: Request) -> JSONResponse:
        body = await request.body()  # raw bytes: the signature is computed over exactly these
        # The pipeline is synchronous (psycopg, locks). Run it in a worker thread so it doesn't block the event loop.
        result = await run_in_threadpool(
            ingest_woocommerce_webhook,
            request.app.state.store,
            settings.woo_webhook_secret,
            body,
            dict(request.headers),
        )
        log.info("webhook %s order=%s event=%s %s", result.status, result.order_id, result.event_id, result.detail)
        content: dict[str, object] = {"status": result.status.value}
        if result.event_id:
            content["event_id"] = result.event_id
        return JSONResponse(content, status_code=STATUS_CODES[result.status])

    @app.post("/tickets", status_code=202)
    def create_ticket(ticket: TicketIn, request: Request) -> dict[str, object]:
        if not settings.tickets_api_key or settings.llm_provider == "fake":
            raise HTTPException(status_code=503, detail="Ticket triage unavailable")
        supplied = request.headers.get("authorization", "")
        expected = f"Bearer {settings.tickets_api_key}"
        if not hmac.compare_digest(supplied.encode(), expected.encode()):
            raise HTTPException(status_code=401, detail="Invalid ticket credentials",
                                headers={"WWW-Authenticate": "Bearer"})
        ticket_id = request.app.state.store.add_ticket(ticket.subject, ticket.body, ticket.order_id)
        return {"ticket_id": ticket_id, "status": "new"}

    @app.get("/api/reviews")
    def list_dashboard_reviews(
        request: Request,
        status: Literal["pending", "approved", "rejected"] | None = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 25,
        after_id: Annotated[int, Query(ge=0, le=2**63 - 1)] = 0,
    ) -> dict[str, object]:
        require_dashboard(request)
        review_store: Store = request.app.state.store
        records = review_store.list_reviews(status=status, limit=limit + 1, after_id=after_id)
        page = records[:limit]
        return {
            "items": [review_summary(review) for review in page],
            "next_after_id": page[-1].id if len(records) > limit else None,
        }

    @app.get("/api/reviews/{review_id}")
    def get_dashboard_review(
        review_id: Annotated[int, Path(gt=0, le=2**63 - 1)],
        request: Request,
    ) -> dict[str, object]:
        require_dashboard(request)
        review_store: Store = request.app.state.store
        review = review_store.get_review(review_id)
        if review is None:
            raise HTTPException(status_code=404, detail="Review not found")
        order = review_store.get_order(review.order_external_id)
        if order is None:
            raise HTTPException(status_code=404, detail="Order not found")

        customer = order.data.get("customer") or {}
        return {
            **review_summary(review),
            "flags": review.flags,
            "ai_result": review.ai_result,
            "decided_by": review.decided_by,
            "decision_reason": review.decision_reason,
            "order": {
                "status": order.status,
                "currency": order.currency,
                "total": order.total,
                "billing_country": order.data.get("billing_country"),
                "shipping_country": order.data.get("shipping_country"),
                "customer": {"name": customer.get("name"), "email": customer.get("email")},
            },
        }

    @app.post("/api/reviews/{review_id}/decision")
    def create_review_decision(
        review_id: Annotated[int, Path(gt=0, le=2**63 - 1)],
        body: ReviewDecisionIn,
        request: Request,
    ) -> JSONResponse:
        require_dashboard(request)

        decision_store = request.app.state.store

        decision_store = request.app.state.store
        if not callable(getattr(decision_store, "decide_review", None)):
            raise HTTPException(status_code=503, detail="Review decisions unavailable")

        reviewer = request.headers.get("x-reviewer", "")
        request_id = uuid4().hex
        headers = {"X-Request-ID": request_id}
        try:
            review = decide(decision_store, review_id, body.decision, reviewer, body.reason, request_id)
        except DecisionError as exc:
            raise HTTPException(status_code=422, detail=str(exc), headers=headers) from exc
        except ReviewConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc), headers=headers) from exc

        return JSONResponse({"review_id": review.id, "status": review.status}, headers=headers)

    @app.get("/api/audit")
    def list_dashboard_audit(
        request: Request,
        limit: Annotated[int, Query(ge=1, le=100)] = 25,
        before_id: Annotated[int | None, Query(ge=1, le=2**63 - 1)] = None,
    ) -> dict[str, object]:
        require_dashboard(request)
        list_audit = getattr(request.app.state.store, "list_review_audit", None)
        if not callable(list_audit):
            raise HTTPException(status_code=503, detail="Audit history unavailable")

        rows = list_audit(before_id=before_id, limit=limit + 1)
        items = rows[:limit]
        return {
            "items": items,
            "next_before_id": items[-1]["id"] if len(rows) > limit else None,
        }

    @app.get("/api/stats")
    def get_dashboard_stats(request: Request) -> dict[str, object]:
        require_dashboard(request)
        get_counts = getattr(request.app.state.store, "review_agreement_counts", None)
        if not callable(get_counts):
            raise HTTPException(status_code=503, detail="Review statistics unavailable")

        decisions, comparable, agreed = get_counts()
        return {
            "decision_count": decisions,
            "comparable_count": comparable,
            "agreed_count": agreed,
            "agreement_rate": agreed / comparable if comparable else None,
        }

    return app


app = create_app()
