.DEFAULT_GOAL := help
.PHONY: help install format check test live fake-ads ingest fx accounts totals demo transform up down \
	db web web-up erpnext-up erpnext-down erpnext-setup erpnext-test bill mcp ask eval-data eval \
	n8n-up relay alerts-up restore-drill tag

# A global PYTHONPATH, such as the one a sourced ROS 2 setup sets, would put its
# packages and pytest plugins ahead of the virtual environment's.
unexport PYTHONPATH

# dbt reads its settings from the environment, so .env is passed on when there is one.
ENV_FILE := $(if $(wildcard .env),--env-file .env)
DBT := uv run $(ENV_FILE) dbt
# The app's checks and commands read their settings, and the tests their database, from .env too.
RUN := uv run $(ENV_FILE)
DBT_PROJECT := --project-dir transform --profiles-dir transform
AS_OF_VAR := $(if $(AS_OF),--vars '{as_of: "$(AS_OF)"}')
# The local ERPNext, and the folder its two key files go to: ADSPEND_DATA_DIR's default.
ERPNEXT_URL := http://localhost:$(or $(ERPNEXT_PORT),8080)
KEYS_DIR ?= data
# The assistant's eval warehouse: the eval clients' synthetic data as of the eval set's day, in a
# folder of its own. Set here, these win over .env, and the clients come from the file.
EVAL_AS_OF := 2026-12-04
EVAL := ADSPEND_WAREHOUSE=duckdb ADSPEND_DATA_DIR=data/eval ADSPEND_APP__URL= \
	ADSPEND_BUDGETS_FILE=config/budgets.synthetic.csv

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
	@echo "db         Postgres 18 in Docker on 127.0.0.1:5432 (POSTGRES_PORT in .env), for the app's tests"
	@echo "web        the app on http://127.0.0.1:8000 with the demo clients (needs make db)"
	@echo "web-up     the app in its own image, with Postgres and the migration, in Docker"
	@echo "erpnext-up ERPNext v16 in Docker on 127.0.0.1:8080, set up with an administrator's key"
	@echo "erpnext-setup  the fields, items, role and user billing needs, and the user's key"
	@echo "bill       last month's invoices as drafts in ERPNext (MONTH=YYYY-MM optional)"
	@echo "erpnext-test   the billing tests against the local ERPNext as well as the fake"
	@echo "erpnext-down   stop ERPNext; its data stays in its volumes"
	@echo "mcp        the warehouse's MCP tools on http://127.0.0.1:8090/mcp"
	@echo "ask        a question to the assistant: make ask Q=\"How much did Kvitka spend?\""
	@echo "eval-data  the eval warehouse in data/eval, as of the eval set's day"
	@echo "eval       the assistant's eval set (SPLIT=dev|test|all, TRIALS=n optional)"
	@echo "n8n-up     n8n in Docker on 127.0.0.1:5678, posting alerts to the Telegram chat in .env"
	@echo "relay      send the app's alerts to n8n as they open and resolve (beside make web)"
	@echo "alerts-up  the app, n8n and the relay in Docker, as web-up with alerts"
	@echo "restore-drill  restore the app's database at Neon into a branch, compare it and delete it"
	@echo "tag        tag the release on main after its pull request is merged (CONTRIBUTING.md)"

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
	DJANGO_SETTINGS_MODULE=tests.web.settings $(RUN) python -m adspend.web.manage \
		makemigrations --check --dry-run
	$(RUN) coverage run -m pytest
	uv run coverage report

test:
	$(RUN) pytest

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

db:
	docker compose --profile app up --detach --wait postgres

web:
	$(RUN) adspend-web migrate --no-input
	$(RUN) adspend-web seed_demo
	$(RUN) adspend-web runserver 127.0.0.1:8000

web-up:
	docker compose --profile app up --build --detach --wait web

erpnext-up:
	docker compose --profile erpnext up --detach --wait erpnext
	uv run python scripts/erpnext_dev_site.py --url $(ERPNEXT_URL) --key-file $(KEYS_DIR)/erpnext-admin.env

erpnext-down:
	docker compose --profile erpnext down

erpnext-setup:
	$(RUN) --env-file $(KEYS_DIR)/erpnext-admin.env adspend erpnext setup

bill:
	$(RUN) --env-file $(KEYS_DIR)/erpnext-billing.env adspend bill $(if $(MONTH),--month $(MONTH))

# The tests make their own billing user's key, so they run after any billing of the same site.
erpnext-test:
	set -a && . $(KEYS_DIR)/erpnext-admin.env && set +a \
		&& ADSPEND_TEST_ERPNEXT_URL=$(ERPNEXT_URL) ADSPEND_TEST_ERPNEXT_COMPANY="Adspend Agency" \
		ADSPEND_TEST_ERPNEXT_ADMIN_API_KEY="$$ADSPEND_ERPNEXT__ADMIN_API_KEY" \
		ADSPEND_TEST_ERPNEXT_ADMIN_API_SECRET="$$ADSPEND_ERPNEXT__ADMIN_API_SECRET" \
		uv run pytest -m erpnext -v

mcp:
	$(RUN) adspend mcp --http

ask:
	$(RUN) adspend ask "$(Q)"

eval-data:
	$(EVAL) $(RUN) adspend --accounts evals/accounts.toml demo --as-of $(EVAL_AS_OF) --days 126
	$(EVAL) $(DBT) build $(DBT_PROJECT) --vars '{as_of: "$(EVAL_AS_OF)"}'

eval:
	$(EVAL) $(RUN) adspend eval --split $(or $(SPLIT),dev) $(if $(TRIALS),--trials $(TRIALS))

n8n-up:
	docker compose --profile alerts up --detach --wait n8n

relay:
	$(RUN) adspend-web relay_alerts

alerts-up:
	docker compose --profile app --profile alerts up --build --detach --wait web notifier

# NEON_API_KEY from the shell, NEON_PROJECT_ID from .env: docs/runbooks/restore.md.
restore-drill:
	$(RUN) python scripts/restore_drill.py

tag:
	uv run python scripts/release.py
