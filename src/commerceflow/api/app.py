"""HTTP layer. Keep it thin: read the request, call the pipeline, map the result to a status code."""

from __future__ import annotations

import hmac
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from commerceflow import __version__
from commerceflow.config import Settings, load_dotenv
from commerceflow.pipeline import IngestStatus, ingest_woocommerce_webhook
from commerceflow.store.base import Store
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

    return app


app = create_app()
