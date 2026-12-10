# Every common task in one place. Run `make help` to list them.
# Tools and versions come from uv.lock; nothing here pins a version.
# Heavy targets run under `nice`/`ionice` so a laptop stays responsive while they work.

.DEFAULT_GOAL := help
SHELL := /bin/bash

APP := app.main:app
IMAGE := civic-backend:local
# ionice is Linux only; on macOS the heavy targets run under nice alone.
LOW_PRIORITY := nice -n 19 $(shell command -v ionice >/dev/null 2>&1 && echo ionice -c3)
RUN := uv run --frozen
# Accepted pip-audit findings. Each needs a reason in docs/PRODUCTION-READINESS.md
# ("Accepted dependency findings") and leaves this list as soon as a fix can be installed.
ACCEPTED_VULNERABILITIES :=
AUDIT_REQUIREMENTS_FILE := $(shell mktemp -u /tmp/civic-backend-audit-XXXXXX.txt)
# CI provides Postgres as a service container, so the targets below skip starting their own.
# GitHub Actions sets CI=true.
TEST_DB_TARGET := $(if $(CI),,test-db)
DEV_DB_TARGET := $(if $(CI),,db-up)

.PHONY: help install add upgrade lint format typecheck db-up test-db test test-fast migrate \
        migration migrations-check run run-jobs seed audit check docker-build docker-up \
        docker-down clean loadtest-smoke loadtest

help: ## Show this list
	@grep -E '^[a-z-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-18s %s\n", $$1, $$2}'

# Dependencies
install: ## Create .venv from uv.lock (with dev tools) and install the git hooks
	$(LOW_PRIORITY) uv sync --frozen
	$(RUN) pre-commit install

add: ## Add a dependency by name, no version: make add pkg=httpx  (dev tool: make add pkg=ruff group=dev)
	@test -n "$(pkg)" || (echo "usage: make add pkg=<name> [group=dev]" && exit 1)
	# --raw writes the bare name: versions live in uv.lock, never in pyproject.toml.
	uv add --raw $(if $(group),--group $(group),) $(pkg)

upgrade: ## Move every dependency to the newest compatible version, then run all checks
	$(LOW_PRIORITY) uv lock --upgrade
	$(LOW_PRIORITY) uv sync --frozen
	$(MAKE) check

# Quality
lint: ## Lint (ruff) and check formatting
	$(RUN) ruff check .
	$(RUN) ruff format --check .

format: ## Format and auto-fix lint findings
	$(RUN) ruff format .
	$(RUN) ruff check --fix .

typecheck: ## Type-check app/ with mypy (legacy modules are listed in pyproject.toml)
	$(LOW_PRIORITY) $(RUN) mypy

# Databases (Docker). Never `docker compose down -v`: it deletes the dev database volume.
db-up: ## Start the dev Postgres on 127.0.0.1:5434
	docker compose up -d --wait db

test-db: ## Start the throwaway test Postgres (127.0.0.1:5435) and Redis (6384), in memory
	docker compose --profile test up -d --wait testdb testredis

test: $(TEST_DB_TARGET) ## All tests with coverage, against the throwaway test Postgres
	$(LOW_PRIORITY) $(RUN) pytest --cov --cov-report=term-missing:skip-covered --cov-report=xml

test-fast: $(TEST_DB_TARGET) ## Tests without coverage, stop at the first failure
	$(LOW_PRIORITY) $(RUN) pytest -x -q

migrate: db-up ## Apply migrations to the dev database
	$(RUN) alembic upgrade head

migration: db-up ## New migration from model changes: make migration m="add issue index"
	@test -n "$(m)" || (echo 'usage: make migration m="<message>"' && exit 1)
	$(RUN) alembic revision --autogenerate -m "$(m)"

migrations-check: $(DEV_DB_TARGET) ## Exactly one head, and the models match the migrations
	@heads=$$($(RUN) alembic heads 2>/dev/null | grep -c '(head)'); \
		test "$$heads" -eq 1 || (echo "expected 1 alembic head, found $$heads" && exit 1)
	$(RUN) alembic check

# Run
run: ## API with auto-reload on 127.0.0.1:8000 (uses .env; jobs run separately via run-jobs)
	RUN_BACKGROUND_JOBS=false $(RUN) uvicorn $(APP) --host 127.0.0.1 --port 8000 --reload --reload-dir app

run-jobs: ## The background jobs process (escalation, reclaim, announcement push, cleanup)
	RUN_BACKGROUND_JOBS=true $(RUN) python -m app.jobs

seed: db-up ## Seed districts, talukas and wards (safe to re-run)
	$(RUN) python scripts/seed_locations.py

# Load test (k6 in Docker; scripts/loadtest/README.md)
loadtest-smoke: ## 20 users for 1.5 min against a throwaway API on 127.0.0.1:8100 (never the dev database)
	$(LOW_PRIORITY) scripts/loadtest/run-local-smoke.sh

loadtest: ## k6 against BASE_URL with seeded tokens: make loadtest BASE_URL=https://staging... VUS=500
	@test -n "$(BASE_URL)" || { echo "Set BASE_URL"; exit 1; }
	docker run --rm -i -v "$(CURDIR)/scripts/loadtest:/scripts:ro" -w /scripts \
	  -e BASE_URL="$(BASE_URL)" -e VUS="$(or $(VUS),500)" -e RAMP="$(or $(RAMP),2m)" \
	  -e HOLD="$(or $(HOLD),5m)" $(or $(K6_IMAGE),grafana/k6) run civic-load.js

# Security
audit: ## Known-vulnerability scan of the locked dependencies, and a secret scan
	uv export --frozen --quiet --no-hashes --no-emit-project --all-groups --output-file $(AUDIT_REQUIREMENTS_FILE)
	$(LOW_PRIORITY) $(RUN) pip-audit --requirement $(AUDIT_REQUIREMENTS_FILE) --disable-pip --no-deps \
		--progress-spinner off $(foreach id,$(ACCEPTED_VULNERABILITIES),--ignore-vuln $(id))
	@rm -f $(AUDIT_REQUIREMENTS_FILE)
	$(RUN) detect-secrets-hook --baseline .secrets.baseline $$(git ls-files | grep -v '^uv.lock$$')

check: lint typecheck test migrations-check audit ## Everything CI runs
	uv lock --check

# Docker
docker-build: ## Build the production image
	$(LOW_PRIORITY) docker build -t $(IMAGE) .

docker-up: ## Full stack in Docker: db, migrations, api, jobs
	docker compose up -d --build

docker-down: ## Stop the Docker stack (keeps the database volume)
	docker compose down

clean: ## Remove caches and coverage output
	rm -rf .pytest_cache .mypy_cache .ruff_cache .coverage coverage.xml htmlcov
