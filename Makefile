.PHONY: install up down migrate api test lint test-db worker eval eval-live qa demo setup

setup:  ## create .env (or fill its empty secrets) with random values; never changes a value you set
	python3 scripts/init_env.py

demo: setup  ## the whole stack in Docker, offline (no API key), with 40 synthetic orders and 6 tickets
	COMPOSE_LLM_PROVIDER=baseline docker compose up -d --build
	python3 scripts/send_test_webhook.py --all | grep '^order_1026\.json: \(200\|202\) '
	python3 scripts/send_test_tickets.py
	@echo "Dashboard: http://localhost:3000 (sign in with DASHBOARD_OPERATOR_USER / DASHBOARD_OPERATOR_PASSWORD from .env)"

qa:  ## run the local Chromium storefront scan
	python -m commerceflow.cli qa run

install:  ## create venv and install the package with dev tools
	python3.12 -m venv .venv && . .venv/bin/activate && pip install -e ".[dev]"

up: setup  ## start PostgreSQL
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

woo-up: setup  ## start the WooCommerce sandbox on http://localhost:8080
	docker compose --env-file .env -f woo/docker-compose.woo.yml up -d

woo-down:
	docker compose --env-file .env -f woo/docker-compose.woo.yml down

test-db: setup  ## DB tests on a separate *_test database (its tables get truncated)
	docker compose exec -T db createdb -U commerceflow commerceflow_test 2>/dev/null || true
	python -c 'import os, sys; from urllib.parse import urlsplit; from dotenv import load_dotenv; \
		load_dotenv(); \
		os.environ["TEST_DATABASE_URL"] = os.getenv("TEST_DATABASE_URL") or \
		urlsplit(os.environ["DATABASE_URL"])._replace(path="/commerceflow_test").geturl(); \
		os.execv(sys.executable, [sys.executable, "-m", "pytest", "-m", "db", "-v"])'

worker:  ## process the job queue (Ctrl+C stops after the current job)
	python -m commerceflow.cli worker

eval:  ## baseline evals: no API key, no cost (the same gates CI runs)
	python -m commerceflow.cli eval orders --min-rules-accuracy 1.0 --min-schema-validity 1.0
	python -m commerceflow.cli eval triage --min-schema-validity 1.0
	python -m commerceflow.cli eval tools

eval-live:  ## evals with the provider in .env (costs money)
	python -m commerceflow.cli eval orders --live
	python -m commerceflow.cli eval triage --live
	python -m commerceflow.cli eval tools --live
