"""HTTP layer. Keep it thin: read the request, call the pipeline, map the result to a status code."""

from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from commerceflow import __version__
from commerceflow.config import Settings, load_dotenv

log = logging.getLogger("commerceflow.api")


def create_app(settings: Settings | None = None) -> FastAPI:
    if settings is None:
        load_dotenv()
        settings = Settings.from_env()
        logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    app = FastAPI(title="CommerceFlow AI", version=__version__)
    app.state.settings = settings

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    @app.post("/webhooks/woocommerce")
    async def woocommerce_webhook(request: Request) -> JSONResponse:
        # Day 7: just prove that WooCommerce reaches us. Day 8 adds signature checks and storage.
        body = await request.body()
        if body.startswith(b"webhook_id="):
            # WooCommerce sends this "ping" when a webhook is saved and accepts exactly 200, not 202.
            log.info("webhook ping: %s", body.decode("utf-8", errors="replace"))
            return JSONResponse({"status": "ping"}, status_code=200)
        log.info("webhook topic=%s bytes=%d", request.headers.get("x-wc-webhook-topic"), len(body))
        return JSONResponse({"status": "received"}, status_code=202)

    return app


app = create_app()
