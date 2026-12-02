.PHONY: install up down migrate api test lint

install:  ## create venv and install the package with dev tools
	python3.12 -m venv .venv && . .venv/bin/activate && pip install -e ".[dev]"

up:  ## start PostgreSQL
	docker compose up -d db

down:
	docker compose down

migrate:
	python -m commerceflow.cli migrate

api:  ## run the API with auto-reload on http://localhost:8000
	uvicorn commerceflow.api.app:app --reload --port 8000

test:
	python -m pytest

lint:
	ruff check . && mypy src
