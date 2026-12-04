# adspend-platform

[![CI](https://github.com/lecorrr/adspend-platform/actions/workflows/ci.yml/badge.svg)](https://github.com/lecorrr/adspend-platform/actions/workflows/ci.yml)

Daily ad spend and results from Google Ads, Meta and TikTok in one place, for an agency that
runs many clients' ad accounts. Connectors fetch each account's campaigns by day, keep every
response as received, check the batch against one landing contract and replace the account's
recent days in a single transaction, so a run can be repeated at any time and conversions that
arrive late are picked up. dbt models turn the landed days into spend in hryvnias, monthly
client reports and budget pacing, on a local DuckDB file or on BigQuery.

This is the fifth milestone of a platform on Google Cloud: it runs there every morning, set up
by Terraform and deployed from GitHub Actions without key files; a Django app keeps the clients,
their budgets, their contracts and the pacing alerts; and once a month the spend becomes draft
invoices in ERPNext. An assistant with MCP tools is still to come. The [roadmap](#roadmap) says
what is built and what comes next.

- Google Ads API v26 (GAQL over the REST search stream), Meta Marketing API v26.0 (campaign
  insights with cursor paging) and TikTok API for Business v1.3 (the integrated report).
- Official hryvnia exchange rates from the National Bank of Ukraine.
- One landing row per campaign and day: impressions, clicks, spend, conversions and their
  value, in the account's currency and time zone. Money is kept as integer micros, decoded
  from JSON without passing through floats.
- Every run fetches each account's recent days again (Google Ads 30, Meta and TikTok 7),
  because the platforms keep revising them.
- Retries with backoff and jitter that honour the waits each platform asks for. Errors are
  sorted into transient, access and format errors, and a failed account does not stop the
  others.
- Landing tables in DuckDB or BigQuery, raw responses as gzipped JSON Lines on disk or in Cloud
  Storage. BigQuery is loaded with free load jobs and one `MERGE` per window, never streaming
  inserts, to stay in the free tier.
- dbt models with data tests, unit tests and a check that every micro of spend reaches the
  reports; CI builds them on DuckDB and compiles them for BigQuery.
- A Cloud Run job, started each morning by Cloud Scheduler, that lands the data and builds the
  models. Terraform creates it with everything it uses, a service account per task with the
  least it needs, Secret Manager for the tokens and a budget alert; releases deploy through
  Workload Identity Federation.
- A Django app on Cloud Run, with Postgres at Neon, where account managers keep the clients,
  their ad accounts and monthly budgets. The daily run takes them from it and sends back each
  client's pacing; the app opens an alert when a client spends over or under its budget's pace
  and resolves it when the pace recovers or the month ends.
- Monthly billing in ERPNext v16: each client's statement from its contract (the spend per
  platform if the agency bought the media, and a fee that is a share of the spend with a monthly
  minimum), sent as draft sales invoices for an accountant to submit. The run finds the invoice it
  made before, so it can be repeated, and leaves alone what people have touched.
- A local fake of all four APIs with deterministic synthetic data, because sandbox ad
  accounts report no metrics. It can inject throttling and server errors.
- Checks against the real sandboxes and Google Cloud with `make live`.

## How it works

```mermaid
flowchart LR
    setup[Clients and budgets: the app, or two files] --> ingest
    subgraph apis [APIs: real, sandbox or fake]
        google[Google Ads]
        meta[Meta]
        tiktok[TikTok]
        nbu[NBU rates]
    end
    google --> connectors[Connectors]
    meta --> connectors
    tiktok --> connectors
    nbu --> connectors
    connectors --> ingest[Ingest]
    ingest --> raw[(Raw archive: disk or Cloud Storage)]
    ingest --> checks{Landing contract}
    checks --> landing[(Landing tables: DuckDB or BigQuery)]
    landing --> dbt[dbt models]
    dbt --> reports[(Reports and pacing)]
    reports -- pacing through yesterday --> app[The app: snapshots and alerts]
    reports -- a settled month's spend --> bill[Billing]
    app -- contract terms --> bill
    bill -- draft invoices --> erpnext[(ERPNext)]
```

For each account the ingest service asks the platform for the account's currency and checks
it against the configuration, fetches the campaign results per day, archives the raw pages,
checks the rows (this account, inside the window, one currency, each campaign and day once)
and replaces the window. dbt then converts every day at that day's NBU rate and builds the
reports. With the app, the run starts by asking it for the clients and budgets and ends by
sending it the pacing through yesterday. Once a month has settled, `adspend bill` makes each
client's statement and writes it to ERPNext as a draft. [ARCHITECTURE.md](ARCHITECTURE.md) covers
the modules, the landing contract, the models, the app, billing, the deployment, the decisions
and the threat model.

On Google Cloud the same steps run as one command, `adspend daily`, in a Cloud Run job, and the
app runs as a Cloud Run service:

```mermaid
flowchart LR
    scheduler[Cloud Scheduler, 06:17 Kyiv] --> job[Cloud Run job: adspend daily]
    secrets[(Secret Manager)] -. live mode .-> job
    job --> raw[(Cloud Storage: raw archive)]
    job --> bq[(BigQuery: landing tables, then dbt models)]
    job -- identity token: clients, budgets, pacing --> web[Cloud Run service: the app]
    people[Account managers] --> web
    web --> neon[(Postgres at Neon)]
    release[Release tag on GitHub] -- OIDC, no key --> wif[Workload Identity Federation]
    wif --> registry[(Artifact Registry)]
    wif -- migrations, then the new revision --> web
    wif -- image by digest --> job
```

## Quick start

Needs [uv](https://docs.astral.sh/uv/); it brings Python 3.13 if the machine lacks it.

```sh
make install
make demo         # 120 days of synthetic data for 8 accounts, the models, then budget pacing
```

`adspend demo` runs the fake platforms in process, so nothing else has to be started; with
Docker, `make up` lands the data over HTTP from the fake platforms' container instead. As of
20 November 2026, the pacing looks like this:

```
| client_id   | budget_uah | spend_to_date_uah | pacing | projected_spend_uah | status   |
| ----------- | ---------- | ----------------- | ------ | ------------------- | -------- |
| demo-store  |    480,000 |        247,810.03 |  0.815 |          391,278.99 | under    |
| kvitka      |    500,000 |        311,305.52 |  0.983 |          491,535.03 | on_track |
| nordic-gear |    650,000 |        498,911.36 |  1.212 |          787,754.77 | over     |
```

The landing tables are in `data/landing.duckdb` and the models in `data/analytics.duckdb`
(schema `analytics`); any DuckDB client can query them. The raw responses are under
`data/raw/`.

## Accounts

Clients and their ad accounts live in a TOML file
([config/accounts.synthetic.toml](config/accounts.synthetic.toml) for the fake platforms):

```toml
[[clients]]
id = "kvitka"
name = "Kvitka Flowers"

[[clients.accounts]]
platform = "meta"                    # google_ads, meta or tiktok
account_id = "act_1023456789012341"  # as the platform shows it
name = "Kvitka | Meta"
currency = "UAH"                     # checked against the platform on every run
timezone = "Europe/Kyiv"
lookback_days = 7                    # optional, 1 to 90
conversions = { count = ["omni_purchase"], value = ["omni_purchase"] }  # optional

[clients.billing]                    # optional: the contract, for monthly billing
fee_percent = 12.5
minimum_fee_uah = 15000
invoices_spend = true                # the agency bought the media and invoices it on
payment_days = 10
```

`conversions` names the Meta action types or TikTok metrics that count as conversions and
as their value; Google Ads uses the conversion actions set as primary in the account. A client
without a billing table is not billed; [Billing](#billing) has the rest.

## Models

| Model | Grain | What it holds |
| --- | --- | --- |
| `fct_campaign_days` | campaign, day | Additive measures in the account's currency and in UAH at the day's NBU rate. |
| `client_platform_months` | client, platform, month | Spend, conversions and their value in UAH; CTR, CPC, cost per conversion, ROAS. |
| `client_months` | client, month | The same across platforms. |
| `client_pacing` | client | This month's spend through yesterday against the budget's share, the month-end projection and a status: under, on track, over or no budget. |
| `client_billing_months` | client, platform, month | The spend billing invoices, with the last complete day the data covers. |

Budgets are hryvnias per client and month in
[config/budgets.synthetic.csv](config/budgets.synthetic.csv) (`ADSPEND_BUDGETS_FILE`). They land
in `landing_budget` like any other input: `adspend budgets` replaces them as a whole, and `demo`
and `daily` do it on every run. `make transform` builds and tests the models on the warehouse
`ADSPEND_WAREHOUSE` names; `AS_OF=YYYY-MM-DD` reports as of another day.

## The app

Account managers sign in to the app to keep their clients' budgets and to see each morning who
spends ahead of or behind the budget's pace.

| Page | Who | What it shows |
| --- | --- | --- |
| `/` | everyone with a role | The latest pacing for every client with its open alerts, and active clients the last run did not cover. |
| `/alerts/` | everyone with a role | Open alerts first, then acknowledged ones, and the last resolved; a client's account manager or a lead acknowledges one with a note. |
| `/clients/` | everyone with a role | Clients with their account manager, active accounts, this month's budget and latest status. |
| `/clients/<id>/` | everyone with a role | Ad accounts, the contract in words, budgets from three months back to six ahead, the latest month's pacing day by day, the client's alerts. |
| `/clients/<id>/budgets/<YYYY-MM>/` | the client's account manager, leads | Sets the month's budget; every change is logged with who made it. |
| `/admin/` | leads with staff status | Clients with their contracts, and ad accounts; budgets, pacing and alerts read-only. |

There are three roles, as Django groups that every `migrate` keeps up to date: **Viewers** read
everything, **Account managers** also set budgets and handle alerts for the clients in their care,
and **Leads** do that for every client and keep the clients and ad accounts. An alert opens
when a client's pacing is over, under or without a budget, and resolves itself once the newest
pacing no longer shows it: back on track, changed, without data, or the month ended. Only the
newest day moves alerts, so a repeated or late run changes nothing.

To run it locally, with Docker for Postgres:

```sh
make db                # Postgres 18 on 127.0.0.1:5432
cp .env.example .env   # then set ADSPEND_WEB_SECRET_KEY, as the comment there shows
make web               # the migrations, the demo clients, then the app on http://127.0.0.1:8000
```

`uv run adspend-web createsuperuser` makes a sign-in. To have the daily run use this app, give
`.env` a token of 32 characters or more as `ADSPEND_WEB_API_TOKEN` and the same as
`ADSPEND_APP__TOKEN`, set `ADSPEND_APP__URL=http://127.0.0.1:8000`, restart the app and run
`uv run adspend daily`. `make web-up` runs the app in its own image instead, as Cloud Run does.

The job's API is under `/api/v1/`: `GET clients` and `GET budgets` in the files' shape, `GET
billing-terms` with every client's contract, and `PUT pacing/<day>` with the pacing through that
day. It accepts a Google identity token from the job's service account, or locally the token the
app was given; it sets no cookies.

## Billing

Once a month has settled (the warehouse covers three days past its end, as the platforms revise
recent days), `adspend bill` gives each client with a contract and spend a statement: a line per
platform for the spend when the agency bought the media, then the fee, the share of the month's
spend or the monthly minimum, whichever is more. Each goes to ERPNext as a draft sales invoice,
dated the month's last day, for the customer linked to the client. An accountant checks and
submits the drafts; the billing user can do nothing else.

Locally, with Docker:

```sh
make erpnext-up        # ERPNext v16 on http://localhost:8080, its setup wizard and a key
make erpnext-setup     # the custom fields, items, role and user that billing needs
make bill MONTH=2026-11
```

```
ok   demo-store       created ACC-SINV-2026-00001, 475,004.74 UAH
ok   kvitka           created ACC-SINV-2026-00002, 596,992.83 UAH
ok   nordic-gear      created ACC-SINV-2026-00003, 85,470.03 UAH
November 2026: 3 statements, 3 created; 0 clients skipped
```

Running it again prints `unchanged` for each. A draft the run saved last follows a changed
statement; a draft someone else saved, a submitted invoice and a cancelled one are left as they
are, and for a submitted one the run says whether its amounts still match.
[docs/setup/erpnext.md](docs/setup/erpnext.md) connects a real ERPNext and covers what each
outcome means.

## Commands

| Command | What it does |
| --- | --- |
| `adspend ingest` | Fetches every account's lookback window into the landing tables. `--platform`, `--client`, `--days N` or `--since` and `--until` narrow it. |
| `adspend fx` | Fetches the NBU rates for the accounts' currencies, USD and EUR. |
| `adspend budgets` | Replaces the budgets in the landing tables with the budgets file. |
| `adspend demo` | Lands synthetic data from the fake platforms in process: `--as-of` and `--days`. |
| `adspend daily` | The scheduled run: lands the latest data (synthetic: 120 days; live: the rates and every account's lookback) and the budgets, then `dbt build` as of the same Kyiv day. |
| `adspend accounts` | Checks each account against its platform: access, currency, time zone. |
| `adspend totals` | Rows, days and spend per account in the landing tables. |
| `adspend fake-ads` | Serves the fake platforms over HTTP. `--failure-rate 0.2` throttles a fifth of the requests. |
| `adspend erpnext setup` | With an administrator's key, makes what billing needs in ERPNext, and a key for the billing user in `data/erpnext-billing.env`. `--new-key` replaces that key. |
| `adspend bill` | Last month's drafts in ERPNext, from the warehouse's spend and the clients' contracts: `--month YYYY-MM`, `--dry-run`. |
| `adspend auth google-ads` | Signs in to Google once and prints the refresh token for `.env`. |
| `adspend-web migrate` | Brings the app's database up to date, and the three roles with it. |
| `adspend-web seed_demo` | Loads the clients, ad accounts and budgets from the two files into the app: `--accounts` and `--budgets`. |
| `adspend-web createsuperuser` | Makes a sign-in with every permission. Other Django commands work too. |

`ingest`, `fx`, `budgets`, `demo`, `daily` and `bill` exit with 1 when an account, the rates,
the budgets, a model or a client's invoice failed, and with 2 when the configuration is wrong or
the month has not settled; the message names the file or the variable.

## Sandboxes, live mode and Google Cloud

[docs/setup/accounts.md](docs/setup/accounts.md) walks through the Google Ads test accounts,
the Meta sandbox ad account and the TikTok sandbox, and where each value in `.env` comes from.
Then:

```sh
cp .env.example .env              # set ADSPEND_MODE=live and the credentials
cp config/accounts.example.toml config/accounts.toml
uv run adspend accounts           # every account should print ok
make live                         # the checks against the real APIs
```

[docs/setup/google-cloud.md](docs/setup/google-cloud.md) sets up the Google Cloud side with
Terraform, within the free tier: the project, the deploys from GitHub, local runs against
BigQuery, and live mode with the tokens in Secret Manager.

## Configuration

Settings come from the environment or `.env` ([.env.example](.env.example) lists them all).

| Variable | Default | Meaning |
| --- | --- | --- |
| `ADSPEND_MODE` | `synthetic` | `synthetic` uses the fake platforms; `live` calls the real APIs. |
| `ADSPEND_WAREHOUSE` | `duckdb` | Where the landing tables and the models live: `duckdb` or `bigquery`. |
| `ADSPEND_ARCHIVE` | `local` | Where raw responses go: `local` or `gcs`. |
| `ADSPEND_ACCOUNTS_FILE` | `config/accounts.synthetic.toml` | The clients and accounts. |
| `ADSPEND_BUDGETS_FILE` | `config/budgets.synthetic.csv` | Each client's budget per month in UAH. |
| `ADSPEND_APP__URL` |  | The app's address. When set, the clients and budgets come from the app instead of the two files, and `daily` sends it the day's pacing. |
| `ADSPEND_APP__TOKEN` |  | The token a local app accepts. Empty on Google Cloud, where the job sends its service account's identity token. |
| `ADSPEND_APP__AUDIENCE` | the app's address | Whom that identity token is for. |
| `ADSPEND_ERPNEXT__URL` |  | ERPNext's address, `https://`, or `http://localhost` with a port. |
| `ADSPEND_ERPNEXT__COMPANY` |  | The company the invoices are for, as ERPNext names it. |
| `ADSPEND_ERPNEXT__API_KEY`, `__API_SECRET` |  | The billing user's key, which `adspend erpnext setup` writes to a file. |
| `ADSPEND_ERPNEXT__ADMIN_API_KEY`, `__ADMIN_API_SECRET` |  | A System Manager's key, for `adspend erpnext setup` alone. |
| `ADSPEND_ERPNEXT__BILLING_USER` | `adspend-billing@example.com` | The user the billing run signs in as. |
| `ADSPEND_BILLING__SETTLE_DAYS` | `3` | Days past a month's end the warehouse has to cover before the month is billed. |
| `ADSPEND_DATA_DIR` | `data` | The local DuckDB files and raw archive. |
| `ADSPEND_TRANSFORM_DIR` | `transform` | The dbt project that `adspend daily` builds. |
| `ADSPEND_ENV_FILE` |  | A file to read settings from instead of `.env`; it has to exist. The Cloud Run job mounts its secrets as one. |
| `ADSPEND_BIGQUERY__PROJECT` |  | The Google Cloud project, for BigQuery and Cloud Storage. |
| `ADSPEND_GCS__BUCKET` |  | The bucket for the raw archive. |
| `ADSPEND_FAKE_ADS_URL` | `http://127.0.0.1:8070` | The fake platforms, in synthetic mode. |
| `ADSPEND_CONCURRENCY` | `4` | Accounts fetched at the same time. |
| `ADSPEND_RETRY_ATTEMPTS` | `5` | Tries per request for transient errors. |
| `ADSPEND_HTTP_TIMEOUT_S` | `60` | Timeout per request. |

The app reads its own settings, which the pipeline never sees:

| Variable | Default | Meaning |
| --- | --- | --- |
| `ADSPEND_WEB_SECRET_KEY` |  | Django's key: 50 random characters or more. Required. |
| `ADSPEND_WEB_DATABASE_URL` |  | `postgresql://user:password@host/name`; the query string passes libpq options such as `sslmode=require`. Required. |
| `ADSPEND_WEB_ALLOWED_HOSTS` | `localhost,127.0.0.1` | The host names the app answers to. |
| `ADSPEND_WEB_HTTPS` | `true` | HTTPS-only cookies, HSTS and the redirect to HTTPS. `false` for a local server. |
| `ADSPEND_WEB_PROXIES` | `0` | How many proxies in front add to `X-Forwarded-For`: 1 on Cloud Run. |
| `ADSPEND_WEB_API_AUDIENCE` |  | The app's own address, which identity tokens must be issued for. |
| `ADSPEND_WEB_API_CALLERS` |  | The service accounts whose identity tokens the API accepts, separated by commas. |
| `ADSPEND_WEB_API_TOKEN` |  | A token of 32 characters or more that a local job may send instead; never set on Cloud Run. |
| `ADSPEND_WEB_STATIC_MANIFEST` | `true` | Serve the static files collected at build time; `false` serves them from the source. |
| `ADSPEND_WEB_DEBUG` | `false` | Django's debug pages. Never on a server. |

## Development

```sh
make db           # Postgres for the app's tests, which are skipped without it
make check        # format, lint, import rules, strict types, missing migrations, tests with coverage
make transform    # the dbt models with their data and unit tests
make erpnext-test # the billing tests against the local ERPNext as well as its fake
```

The app's tests find Postgres through `ADSPEND_TEST_DATABASE_URL` in `.env`. CI also checks the
Terraform (`fmt`, `validate`, checkov), audits the dependencies of the images, runs
`adspend daily` against the real app under gunicorn, builds the Cloud Run images and runs
`adspend daily` in the job's image as far as it gets without Google credentials, starts the
app's image on a read-only root after its migrations, and creates a new ERPNext v16 site in
Docker to set up, bill a month twice and run the billing tests against.

The core has no I/O, and import-linter keeps it that way: connectors, storage and the fake
platforms are adapters, put together only by the layers above them (wiring, loading, the CLI).
The app imports nothing of the pipeline but the core, and the pipeline knows the app only by its
API. The tests run every connector against the fake platforms in process and against canned
answers for the failures the fake does not produce; the BigQuery and Cloud Storage adapters run
against recording fakes of their clients, and the job's client of the app against the app
itself. The billing tests run against a fake of ERPNext's API, and in CI the same tests run
against a real ERPNext, so the fake cannot drift from it unnoticed. One test ingests 45 days for
all 8 accounts and checks that every micro of spend lands.
Each rule of the code, the models and the app was checked by planting a bug and watching a test
fail. [CONTRIBUTING.md](CONTRIBUTING.md) has the conventions.

## Roadmap

| Milestone | Scope | Status |
| --- | --- | --- |
| 1 | Connectors, fake platforms, local landing tables, CI | Done in 0.1.0 |
| 2 | BigQuery and Cloud Storage adapters; dbt models: spend in UAH, client reports, pacing | Done in 0.2.0 |
| 3 | Terraform for Google Cloud: BigQuery, a Cloud Run job, Scheduler, Secret Manager, budget alerts; deploys without keys | Done in 0.3.0 |
| 4 | Django app on Cloud Run: clients, budgets, pacing alerts | Done in 0.4.0 |
| 5 | Monthly billing in ERPNext from the warehouse | Done in 0.5.0 |
| 6 | An assistant with an MCP server over the warehouse, n8n alerts, evaluations | Next |
| 7 | Team standards: decision records, review checklists, runbooks | Planned |

Everything is planned to run within the Google Cloud free tier, and the app's database within
Neon's free plan.

## License

[MIT](LICENSE)
