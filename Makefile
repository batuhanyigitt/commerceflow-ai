.PHONY: install up down migrate api test lint test-db worker eval eval-live qa

qa:  ## run the local Chromium storefront scan
	python -m commerceflow.cli qa run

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

woo-up:  ## start the WooCommerce sandbox on http://localhost:8080
	docker compose -f woo/docker-compose.woo.yml up -d

woo-down:
	docker compose -f woo/docker-compose.woo.yml down

test-db:  ## DB tests on a separate *_test database (its tables get truncated)
	docker compose exec -T db createdb -U commerceflow commerceflow_test 2>/dev/null || true
	TEST_DATABASE_URL=postgresql://commerceflow:commerceflow@localhost:5432/commerceflow_test python -m pytest -m db -v

worker:  ## process the job queue (Ctrl+C stops after the current job)
	python -m commerceflow.cli worker

eval:  ## baseline eval: no API key, no cost (the same gate CI runs)
	python -m commerceflow.cli eval orders --min-rules-accuracy 1.0 --min-schema-validity 1.0

eval-live:  ## eval with the provider in .env (costs money)
	python -m commerceflow.cli eval orders --live
