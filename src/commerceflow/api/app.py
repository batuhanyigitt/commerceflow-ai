"""HTTP layer. Keep it thin: read the request, call the pipeline, map the result to a status code."""

from __future__ import annotations

from fastapi import FastAPI

from commerceflow import __version__
from commerceflow.config import Settings, load_dotenv


def create_app(settings: Settings | None = None) -> FastAPI:
    if settings is None:
        load_dotenv()
        settings = Settings.from_env()

    app = FastAPI(title="CommerceFlow AI", version=__version__)
    app.state.settings = settings

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    return app


app = create_app()
