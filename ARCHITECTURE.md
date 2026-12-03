# Architecture

## Modules

| Module | Owns |
| --- | --- |
| `adspend.core` | The landing contract (`CampaignDay`), accounts and budgets and their validation, money in micros, date windows, the rules every batch must pass, the pacing rows the job sends the app, and the ports the service needs. No I/O. |
| `adspend.connectors` | One adapter per API: Google Ads, Meta, TikTok and the NBU, plus the Google sign-in and the app's API. Each validates answers at the boundary and maps them to the contract. `http.py` holds the shared retries, exact JSON decoding and raw pages. |
| `adspend.storage` | The raw archive, gzipped JSON Lines on disk or in Cloud Storage in one format; the landing tables in DuckDB or BigQuery, each with numbered migrations; and readers for the models dbt builds there. |
| `adspend.synthetic` | Deterministic campaigns and daily results for any account. |
| `adspend.fakeads` | The fake APIs: the real paths, JSON and error envelopes, serving the synthetic data, with failures that can be injected. |
| `adspend.ingest` | The use case: for each account fetch, archive, check and replace; for each run a report. |
| `adspend.settings` | Configuration from the environment and `.env`, validated before anything runs. |
| `adspend.wiring` | The adapters the settings ask for: connectors, landing tables, raw archive, HTTP clients. |
| `adspend.loading` | The landing steps wired from the settings (accounts, rates, synthetic data), each returning its report. |
| `adspend.transform` | `dbt build`, run from this program's environment against the warehouse in the settings. |
| `adspend.cli` | The `adspend` command: parses the arguments, runs the steps and prints their reports. |
| `transform/` | The dbt project: staging views over the landing tables, money in UAH, the fact table, monthly reports and budget pacing, on DuckDB or BigQuery. |
| `infra/` | Terraform for Google Cloud: the Cloud Run job and its schedule, the datasets and the bucket, the secrets, the three service accounts, the GitHub identity provider and the budget. |

import-linter enforces the layers on every check:

```
adspend.cli
adspend.loading | adspend.transform
adspend.wiring
adspend.settings | adspend.fakeads
adspend.ingest
adspend.connectors | adspend.storage | adspend.synthetic
adspend.core
```

A module may import only from the layers below it. The adapters do not import each other,
the core imports nothing that does I/O (httpx, duckdb, fastapi, uvicorn, pydantic-settings),
and the connectors and the service cannot import the fake platforms, so production code never
depends on test doubles.

## Flow of a run

1. The CLI reads the settings and the accounts file. Any problem stops the run here, with
   the file or variable named.
2. Each account gets its window: its lookback ending today in the account's time zone, or
   the days given on the command line. Up to `ADSPEND_CONCURRENCY` accounts run at once;
   the requests within one account run one after another.
3. The connector asks the platform for the account's currency and time zone. A currency
   that differs from the configuration fails the account, because every amount would be
   labelled wrongly.
4. The connector fetches the window: one Google Ads search stream; Meta insights page by
   page; TikTok reports of at most 30 days, page by page.
5. The raw pages are written to the archive first, so a batch that fails the next step can
   still be inspected and parsed again.
6. The rows are checked: this account, inside the window, the account's currency, each
   campaign and day once. Then the window is deleted and inserted in one transaction.
7. The run prints one line per account and exits with 1 if any account failed.
8. The budgets, read from `ADSPEND_BUDGETS_FILE` and checked before anything lands, replace the
   ones in `landing_budget` as a whole, in one transaction.
9. `make transform` runs dbt on the same warehouse: source tests, the staging views, the
   conversion at each day's NBU rate, the fact table and the reports, each followed by its
   tests. A failed test stops what depends on it.

`adspend daily`, the command the Cloud Run job runs, does all of this in one go: it checks that
dbt and the project are there and reads the accounts and the budgets, lands the data (in
synthetic mode 120 days from the fake platforms in process; in live mode the rates and every
account's lookback) and the budgets, then runs `dbt build` as of the same Kyiv day, passing dbt
the warehouse settings even when they came from a file. Each step runs even when the one before
it failed, and the exit status says whether anything did.

## The landing contract

One row per platform, account, campaign and day.

| Column | Google Ads | Meta | TikTok |
| --- | --- | --- | --- |
| `impressions` | `metrics.impressions` | `impressions` | `impressions` |
| `clicks` | `metrics.clicks` | `inline_link_clicks` | `clicks` |
| `spend_micros` | `metrics.cost_micros` | `spend` | `spend` |
| `conversions` | `metrics.conversions` | sum of the configured `actions` | sum of the configured metrics |
| `conversion_value_micros` | `metrics.conversions_value` | sum of the configured `action_values` | sum of the configured metrics |
| `extra` | channel type | all clicks, every action and value | |

- Clicks are link clicks on every platform. Meta's `clicks` also counts likes, comments and
  shares, so it goes to `extra.clicks_all`.
- Google Ads counts the conversion actions marked primary in the account, in fractions when
  attribution is data driven. Meta defaults to `omni_purchase` with the account's unified
  attribution setting; TikTok to `complete_payment` and `total_complete_payment_rate`,
  which is the purchase value despite its name. Both can be set per account.
- Days are the account's own calendar days, as every platform reports them.

## The models

```mermaid
flowchart LR
    lcd[(landing_campaign_day)] --> scd[stg_campaign_days]
    lfx[(landing_fx_rate)] --> sfx[stg_fx_rates]
    scd --> conv[int_campaign_days_in_uah]
    sfx --> conv
    conv --> fct[fct_campaign_days]
    fct --> cpm[client_platform_months]
    fct --> cm[client_months]
    fct --> pace[client_pacing]
    lb[(landing_budget)] --> sb[stg_budgets]
    sb --> pace
```

- The staging views convert integer micros to currency units by multiplying by a decimal, so
  the amounts stay exact; a test checks that each one converts back to its micros.
- Each day converts at the NBU rate of its own day and currency, through a left join: a
  missing rate leaves the amount in hryvnias empty, and the not-null test on the fact table
  reports it instead of the spend vanishing.
- The fact table holds additive measures, unrounded. The reports sum them, round at the end,
  and compute ratios of sums: CTR, CPC, cost per conversion and ROAS are defined once, in
  `macros/report_metrics.sql`.
- Pacing compares spend through the last complete day with the budget's share for the days
  elapsed. Within 10 % either way is on track; the projection extends the daily average to
  the month. On the first of a month it reports how the previous month ended.
- A singular test checks that every micro of landed spend reaches the fact table, so a join
  can neither drop nor duplicate a row. dbt unit tests pin the conversion, the metrics and the
  pacing with hand-made inputs.

## Deployment

```mermaid
flowchart LR
    subgraph github [GitHub]
        tag[Release tag v*] --> workflow[Deploy workflow]
    end
    subgraph gcp [Google Cloud project]
        wif[Workload Identity Federation]
        registry[(Artifact Registry)]
        scheduler[Cloud Scheduler] --> job[Cloud Run job]
        secrets[(Secret Manager)] -. live mode .-> job
        job --> bq[(BigQuery)]
        job --> raw[(Cloud Storage)]
        budget[Budget] -. e-mail .-> admins[Billing admins]
    end
    workflow -- OIDC token --> wif
    wif -- an hour as adspend-deploy --> registry
    wif -- image by digest, one run --> job
```

| Identity | May | Granted on |
| --- | --- | --- |
| `adspend-job` | run queries; read and write tables; add objects; read the two secrets in live mode | the project for queries; each dataset, the bucket and each secret otherwise |
| `adspend-scheduler` | start the job | the job |
| `adspend-deploy` | push images; update and run the job; act as `adspend-job` | the image registry, the job and that account |
| GitHub release workflows | act as `adspend-deploy` | that account, through the provider's condition on owner id, repository id and tag |

- The job runs the release's image by digest, as user 10001, with the dbt project read-only
  and dbt's files under `/tmp`. Terraform sets its environment: the mode, BigQuery and the
  bucket, and in live mode the paths of the two mounted secrets.
- Terraform creates the job with Google's sample image and then ignores the image; the
  deploy workflow points the job at each release and runs it once, so a broken release fails
  its workflow.
- The state is in a versioned bucket made by hand, and the provider is pinned by the committed
  lock file. CI runs `terraform fmt`, `validate` and checkov; the first apply happens on a real
  project.

## Decisions

- **Extract and load, then model.** The connectors only normalize into the contract; the
  joins, currency conversion and business rules belong in the warehouse (dbt, milestone 2),
  where they can be changed and tested without calling the platforms again.
- **Replace recent windows.** Platforms revise recent days for a while: conversions arrive
  after the click and Meta attributes up to 7 days later. Deleting and inserting an
  account's window in one transaction makes each run idempotent and catches the
  revisions. Rows outside the window are never touched.
- **Money in integer micros.** Google reports cost in micros; Meta and TikTok send decimal
  strings. JSON is decoded with `Decimal` for every number with a fraction, and amounts
  become integers with half-even rounding, so sums across days and accounts are exact.
- **A fake of the platforms.** Sandbox accounts never deliver ads and report zeros, so they
  prove access and the format of the answers but cannot show volume, pagination, splits
  or throttling. The fake serves deterministic synthetic data in each platform's own
  format and errors. The sandboxes and the live checks remain the reference for formats.
- **DuckDB locally, BigQuery in the cloud.** Both implement the `LandingSink` port with the
  same schema, and `ADSPEND_WAREHOUSE` picks one for ingest and dbt alike. BigQuery is loaded
  with free load jobs into an expiring staging table, then one `MERGE ... ON FALSE` per
  account replaces the window atomically; the `MERGE` statements of a process run one at a
  time, because BigQuery cancels concurrent writes to a table.
  [ADR 3](docs/adr/0003-bigquery-and-dbt.md) has the reasons.
- **Explicit SQL migrations.** The schema is created by numbered migrations recorded in
  `schema_migrations`, not at startup with `IF NOT EXISTS`.
- **A scheduled Cloud Run job, deployed without keys.** A batch of a few minutes a day fits a
  job, inside its free tier, better than a service. Terraform owns the infrastructure and the
  release workflow the image; GitHub proves itself through OIDC, so no key exists to leak.
  [ADR 4](docs/adr/0004-cloud-run-job-terraform-keyless-deploys.md) has the reasons.

## Errors and retries

| Kind | Examples | What happens |
| --- | --- | --- |
| Transient | timeouts, HTTP 408, 429 and 5xx; Google `RESOURCE_EXHAUSTED`; Meta codes 1, 2, 4, 17, 32, 613 and 80000 to 80014; TikTok 40100 and 5xxxx | Retried with exponential backoff and full jitter, up to `ADSPEND_RETRY_ATTEMPTS` tries. A wait the platform asks for (Google's `retryDelay`, Meta's `x-business-use-case-usage`, `Retry-After`) is honoured; a wait over 60 s fails the account instead of stalling the run. |
| Too much data | Meta code 1 "reduce the amount of data" | The window is split in halves, up to 7 times. |
| Access | HTTP 401 and 403; Meta 10, 102, 190 and 200 to 299; TikTok 40001, 40104 and 40105; a revoked Google refresh token | Fails the account at once with the platform's message. A Google access token refused before it expires is refreshed and the call repeated once. |
| Format | anything that does not parse into the expected models | Fails the account: usually an API change, which a retry would not fix. |
| Contract | wrong currency, rows outside the window, repeated campaign days | Fails the account after archiving the raw pages; nothing is written. |
| Storage | BigQuery or Cloud Storage refuses a write, after the client library's own retries | Fails the account; the staging table is dropped, and a window is never half replaced. |

Anything else is a bug and stops the run with a traceback.

## Threat model

What we protect: the platform credentials (each can read every client's ad data, and a
Meta or Google token can do more than read if its scopes allow), and the clients' spend.

- **Credentials** live only in `.env` or the environment, and in the cloud in Secret Manager,
  mounted into the job as a file; their values never pass through Terraform or its state.
  Settings hold them as `SecretStr`, and the connector configs leave them out of `repr`.
  Archived pages keep no headers and drop an `access_token` query parameter. httpx's own
  request log is silenced, because Meta's paging URLs carry the token.
- **Meta paging** follows `paging.next` only to the configured host, so a forged or proxied
  answer cannot send the token elsewhere.
- **Google sign-in** uses the loopback flow with PKCE (S256) and a state check on
  127.0.0.1; the authorization code is never logged. The refresh token is printed once,
  for the user to put in `.env`.
- **Least privilege:** Meta needs `ads_read` and TikTok reporting access only. Google Ads has
  a single scope, so the Google account used should have read-only access to the client
  accounts.
- **Input:** every answer is parsed into strict models, numbers stay exact, and data that
  breaks the contract is refused before it reaches the landing tables.
- **The fake platforms** accept any credential, so they listen on 127.0.0.1 by default and
  Compose publishes them on loopback only.
- **Google Cloud** is reached with Application Default Credentials, never a key file. Project,
  dataset and bucket names are checked against Google's rules before they are written into
  SQL or object paths, the bucket blocks public access, archive objects are created and
  never overwritten, and the dbt profile refuses any query over 1 GB.
- **Google Cloud identities:** no service account has a key. GitHub reaches the project only
  through Workload Identity Federation, for this repository's release tags, checked by numeric
  ids that GitHub never reuses. Each identity holds the least it needs (the Deployment table);
  the job can add objects to the archive but not replace or delete them.
- **The bill:** a budget alert counts costs before credits, and the dbt profile caps each query
  at 1 GB; cleanup policies bound the images and the raw archive.
- **Supply chain:** dependencies install from `uv.lock`, the Terraform provider from its lock
  file, CI actions are pinned to commit SHAs, `pip-audit` checks everything the images install,
  and checkov checks the Terraform and the workflows on every push.

## Extending

- **A new platform:** a `Platform` value, a connector implementing `CampaignSource`, its
  defaults in `DEFAULT_CONVERSIONS` and `DEFAULT_LOOKBACK_DAYS`, its id rule in
  `normalize_account_id`, an entry in `build_sources`, routes and formats in the fake, and
  tests against both.
- **A new metric:** a new migration, a field in `CampaignDay`, its mapping in each
  connector and the fake, and a test per connector.
- **Another warehouse:** an adapter for `LandingSink` and one for `RawArchive`, a dbt target,
  and a dispatch for any macro whose SQL differs; nothing else changes.
- **A new report:** a model under `transform/models/marts` built from `fct_campaign_days`,
  its tests in `_marts.yml`, and a unit test for any logic beyond a sum.

## Operations

- Re-running a window is always safe. For a backfill, give `--since` and `--until`: Meta
  splits long windows itself and TikTok is asked in 30-day parts.
- The archive layout is `data/raw/<platform>/<account>/<start>_<end>/<run id>.jsonl.gz`;
  run ids sort by start time.
- Exit codes: 0 when everything loaded, 1 when an account or the rates failed (each is
  listed), 2 for a configuration problem.
- `dbt source freshness` warns when nothing has landed for 26 hours and fails after 50.
- Staging tables in BigQuery are named `_stage_<run id>_<account>` and expire after six hours
  if a run dies before dropping them.
- In the cloud, each run's output is in the job's logs (Cloud Run, Jobs, `adspend-daily`).
  `gcloud run jobs execute adspend-daily --region=us-central1 --wait` runs it now; a failed run
  needs no repair, because the next one lands the same days again. With `alert_email` set, a
  failed run sends an e-mail.
- Rollback: run the deploy workflow on the previous tag, or point the job at the previous image,
  which the registry keeps: `gcloud run jobs update adspend-daily --region=us-central1
  --image=<registry>/adspend@<digest>`.
- A new token: add a secret version and destroy the old one (docs/setup/google-cloud.md, Live
  mode). The next run reads the latest version.
