.DEFAULT_GOAL := help
.PHONY: help install format check test live fake-ads ingest fx accounts totals demo transform up down

# A global PYTHONPATH, such as the one a sourced ROS 2 setup sets, would put its
# packages and pytest plugins ahead of the virtual environment's.
unexport PYTHONPATH

# dbt reads its settings from the environment, so .env is passed on when there is one.
ENV_FILE := $(if $(wildcard .env),--env-file .env)
DBT := uv run $(ENV_FILE) dbt
DBT_PROJECT := --project-dir transform --profiles-dir transform
AS_OF_VAR := $(if $(AS_OF),--vars '{as_of: "$(AS_OF)"}')

help:
	@echo "install    install dependencies from uv.lock, the fake platforms included"
	@echo "format     format and auto-fix lint findings"
	@echo "check      everything CI runs: format, lint, import rules, types, tests, coverage"
	@echo "test       tests only"
	@echo "live       checks against the real sandboxes and the NBU (needs .env, see docs/setup)"
	@echo "fake-ads   serve the fake ad platforms on 127.0.0.1:8070"
	@echo "ingest     fetch every account's lookback window into data/landing.duckdb"
	@echo "fx         fetch the last 7 days of NBU exchange rates"
	@echo "accounts   check each account against its platform"
	@echo "totals     rows, days and spend per account in the landing tables"
	@echo "demo       land 120 days of synthetic data in process, build the models, show pacing"
	@echo "transform  build and test the dbt models on ADSPEND_WAREHOUSE (AS_OF=YYYY-MM-DD optional)"
	@echo "up, down   the same in Docker: the fake platforms and a data volume"

install:
	uv sync --locked

format:
	uv run ruff format .
	uv run ruff check --fix .

check:
	uv run ruff format --check .
	uv run ruff check .
	uv run lint-imports
	uv run mypy
	uv run coverage run -m pytest
	uv run coverage report

test:
	uv run pytest

live:
	uv run pytest -m live -v

fake-ads:
	uv run adspend fake-ads

ingest:
	uv run adspend ingest

fx:
	uv run adspend fx

accounts:
	uv run adspend accounts

totals:
	uv run adspend totals

demo:
	uv run adspend demo --days 120
	uv run adspend totals
	$(MAKE) transform
	$(DBT) show $(DBT_PROJECT) --inline "select client_id, budget_uah, spend_to_date_uah, \
		pacing, projected_spend_uah, status from {{ ref('client_pacing') }} order by client_id"

transform:
	$(DBT) build $(DBT_PROJECT) $(AS_OF_VAR)

up:
	docker compose up --build --detach --wait fake-ads
	docker compose run --rm adspend ingest --days 90
	docker compose run --rm adspend fx --days 90
	docker compose run --rm adspend totals

down:
	docker compose down
