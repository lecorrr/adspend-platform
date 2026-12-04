# Architecture

## Modules

| Module | Owns |
| --- | --- |
| `adspend.core` | The landing contract (`CampaignDay`), accounts, budgets and contract terms and their validation, money in micros, date windows, the rules every batch must pass, the pacing rows the job sends the app, a month's statements and what billing may do with an existing invoice, and the ports the services need. No I/O. |
| `adspend.connectors` | One adapter per API: Google Ads, Meta, TikTok and the NBU, plus the Google sign-in, the app's API and ERPNext, with ERPNext's setup for billing. Each validates answers at the boundary and maps them to the core's types. `http.py` holds the shared retries, exact JSON decoding and raw pages. |
| `adspend.storage` | The raw archive, gzipped JSON Lines on disk or in Cloud Storage in one format; the landing tables in DuckDB or BigQuery, each with numbered migrations; and readers for the models dbt builds there. |
| `adspend.synthetic` | Deterministic campaigns and daily results for any account. |
| `adspend.fakeads` | The fake APIs: the real paths, JSON and error envelopes, serving the synthetic data, with failures that can be injected. |
| `adspend.ingest` | The use case: for each account fetch, archive, check and replace; for each run a report. |
| `adspend.invoicing` | Billing's use case: for each statement find or make the customer, then make, update or leave the month's invoice, through the `InvoiceBook` port. |
| `adspend.settings` | Configuration from the environment and `.env`, validated before anything runs. |
| `adspend.wiring` | The adapters the settings ask for: connectors, landing tables, raw archive, HTTP clients. |
| `adspend.loading` | The steps wired from the settings (clients, budgets and contract terms from the files or the app, accounts, rates, synthetic data, the month's statements, the invoices, ERPNext's setup) and sending the pacing to the app, each returning its report. |
| `adspend.transform` | `dbt build`, run from this program's environment against the warehouse in the settings. |
| `adspend.cli` | The `adspend` command: parses the arguments, runs the steps and prints their reports. |
| `adspend.billing_cli` | Its billing commands, `erpnext setup` and `bill`. |
| `transform/` | The dbt project: staging views over the landing tables, money in UAH, the fact table, monthly reports, budget pacing and the spend billing invoices, on DuckDB or BigQuery. |
| `adspend.web` | The app, a Django project: its settings, validated like the pipeline's (`config.py`), the Argon2id hasher and the URLs. |
| `adspend.web.clients` | Clients with their contracts, ad accounts and monthly budgets, checked by the core's rules and by database constraints; the roles and who may manage which client. |
| `adspend.web.pacing` | The daily pacing snapshots and the alerts, and the rules that open, resolve and acknowledge them. |
| `adspend.web.api` | The job's API: the clients, budgets and contract terms out, a day's pacing in, and who may call it. |
| `adspend.web.pages` | The signed-in pages: the dashboard, the alerts, the clients and the budget form. |
| `scripts/` | `erpnext_dev_site.py`, which readies a new local or CI ERPNext site: its setup wizard, fiscal years and an administrator's key. |
| `infra/` | Terraform for Google Cloud: the Cloud Run job and its schedule, the app's service and migration job, the datasets and the bucket, the secrets, the four service accounts, the GitHub identity provider and the budget. |

import-linter enforces the layers on every check:

```
adspend.cli
adspend.billing_cli
adspend.loading | adspend.transform
adspend.wiring
adspend.settings | adspend.fakeads
adspend.ingest | adspend.invoicing
adspend.connectors | adspend.storage | adspend.synthetic
adspend.core
```

A module may import only from the layers below it. The adapters do not import each other,
the core imports nothing that does I/O (httpx, duckdb, fastapi, uvicorn, pydantic-settings),
and the connectors and the services cannot import the fake platforms, so production code never
depends on test doubles.

The app is a second program over the same core, with rules of its own:

```
adspend.web.api | adspend.web.pages
adspend.web.pacing
adspend.web.clients
adspend.core
```

The app imports nothing of the pipeline but `adspend.core`, and nothing of the pipeline imports
the app or Django; the two meet only in the HTTP API, whose documents are the core's pydantic
models on both sides.

## Flow of a run

1. The CLI reads the settings and the accounts file, or with `ADSPEND_APP__URL` asks the app
   for the clients and their active accounts. Either is checked by the same rules, and any
   problem stops the run here, with the file, the variable or the app's answer named.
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
8. The budgets, read from `ADSPEND_BUDGETS_FILE` or the app and checked before anything lands,
   replace the ones in `landing_budget` as a whole, in one transaction.
9. `make transform` runs dbt on the same warehouse: source tests, the staging views, the
   conversion at each day's NBU rate, the fact table and the reports, each followed by its
   tests. A failed test stops what depends on it.

`adspend daily`, the command the Cloud Run job runs, does all of this in one go: it checks that
dbt and the project are there and reads the accounts and the budgets, lands the data (in
synthetic mode 120 days from the fake platforms in process; in live mode the rates and every
account's lookback) and the budgets, then runs `dbt build` as of the same Kyiv day, passing dbt
the warehouse settings even when they came from a file. With the app, it then reads
`client_pacing` back from the warehouse, refuses it unless it runs through yesterday, and sends it
to the app. Each step runs even when the one before it failed, except that pacing from models that
failed is not sent, and the exit status says whether anything did.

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
    cpm --> bill[client_billing_months]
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
- `client_billing_months` is `client_platform_months` with the last complete day the build
  covers, `through_day`. Billing reads both from the model, so how settled a month is comes from
  the data, not from the clock of whoever runs the bill.
- A singular test checks that every micro of landed spend reaches the fact table, so a join
  can neither drop nor duplicate a row. dbt unit tests pin the conversion, the metrics and the
  pacing with hand-made inputs.

## The app

```mermaid
flowchart LR
    job[adspend daily] -- GET clients, budgets --> api[API]
    job -- PUT pacing/day --> api
    api --> receive[receive_pacing]
    receive --> snapshots[(Pacing snapshots)]
    receive --> alerts[(Alerts)]
    people[Account managers] --> pages[Pages]
    pages --> clients[(Clients, accounts, budgets)]
    pages --> alerts
    clients --> api
```

| Endpoint | Body | Answers |
| --- | --- | --- |
| `GET /api/v1/clients` | | The active clients with their active ad accounts, in the accounts file's shape. 409 while none has an active account. |
| `GET /api/v1/budgets` | | The active clients' budgets, in the budgets file's shape. |
| `GET /api/v1/billing-terms` | | Every client with a fee, inactive ones included, with its contract terms. |
| `PUT /api/v1/pacing/<YYYY-MM-DD>` | The pacing rows through that day | The clients stored, the ones the app does not know, and the alerts opened, resolved and still open. 400 for rows that break the core's rules, repeat a client or belong to another day. |

Every endpoint answers 401 without a credential the app can check, 403 for a caller that may
not use the API, and 503 when Google's signing keys cannot be fetched, which the job retries.

**Alerts.** A day's pacing replaces that day's snapshots. Then, only if no later day is stored,
every active alert is compared with the client's new row: one that still holds is kept and
updated, one that does not is resolved with its reason (the month ended, no data, back on track,
or changed). A client that is over, under or without a budget and has no active alert of that
kind for that month gets one. A partial unique index allows one active alert per client, month
and kind, and an advisory lock lets one evaluation run at a time. Inactive clients keep their
snapshots but raise nothing. Acknowledging an alert records who, when and a note; it still
resolves itself.

**Roles.** Three Django groups, set to exactly their permissions after every `migrate`:

| Group | May |
| --- | --- |
| Viewers | read clients, accounts, budgets, pacing and alerts |
| Account managers | that, and set budgets and acknowledge alerts for the clients whose account manager they are |
| Leads | that for every client, and add and change clients and ad accounts in the admin, which also needs staff status |

Every page but the sign-in and `/healthz` needs a sign-in and a permission. Whether a user may
change a given client is decided in one function, `can_manage`, that the views call, so a second
way in cannot skip it.

**Data rules.** A client, an ad account or a budget is checked in its model's `clean()` by the
core's pydantic models, the same rules the files pass, so the form shows the message: account
ids are normalized as each platform writes them, and conversions are checked per platform. The
rules that need no platform knowledge are also named database constraints, for anything that
skips the form: a client id of the right form, one account per platform and id, a known
platform, a currency code, a lookback of 1 to 90 days, conversions that name something to count
and none set on Google Ads, which counts its own, one budget per client and month, on the first
of the month and never negative, and a contract's fee from 0 to 100 %, its minimum never
negative and its payment within 120 days. The contract's columns that may not be empty also keep
their defaults in the database, so the previous release can still add clients while a deploy
migrates ahead of it.

## Billing

```mermaid
flowchart LR
    terms[Contract terms: the app or the accounts file] --> statements
    mart[(client_billing_months)] --> settled{Settled?}
    settled -- yes --> statements[Statements]
    statements --> invoicing[invoicing]
    invoicing -- the billing user's key --> erpnext[(ERPNext: customers and draft invoices)]
    accountant[Accountant] -- checks, submits --> erpnext
```

1. `adspend bill` takes the month (by default the one before today in Kyiv) and reads its spend
   and `through_day` from `client_billing_months`. Unless the data covers
   `ADSPEND_BILLING__SETTLE_DAYS` days past the month's end, it stops and says when it will.
2. The contract terms come from the app's `GET billing-terms`, or from the accounts file's billing
   tables. `core.billing.statements` makes a statement for each client with terms and spend:
   a line per platform for the spend when the agency bought the media, then the fee, the share of
   the month's spend rounded half up to kopecks or the minimum, whichever is more. The others are
   listed as skipped with the reason.
3. For each statement, one after another, `invoicing` finds the customer whose
   `adspend_client_id` is the client's id. Without one it creates one, unless a customer of that
   name exists that is linked to no client: that may be the client entered by hand, so the
   statement fails with a message for the accountant instead.
4. It finds the invoice whose `adspend_billing_key` is the client and month. None: it makes the
   draft. Otherwise `core.invoices.plan` decides: a draft the billing user saved last is updated
   when it differs from the statement, sending the version it read so that a save in between is
   refused rather than overwritten; a draft someone else saved, a submitted and a cancelled
   invoice are left, and a submitted one is compared by its amounts per kind of line.
5. A failed statement is reported and the others go on; only a key ERPNext refuses stops the run.
   The exit status is 1 when any statement failed.

The invoice is dated the month's last day with its posting date set, so the revenue falls in that
month, and is due the contract's payment days after it. Amounts go to ERPNext as decimal strings,
exactly as the statement has them.

`adspend erpnext setup` runs once with a System Manager's key and makes what this needs: the two
unique custom fields, the items `ADSPEND-SPEND` and `ADSPEND-FEE`, the role `Adspend Billing`
with exactly its rights (read, write and create sales invoices and customers, read items and
accounts) and the billing user with that role alone. It reads each thing first, so a second run
changes nothing; it sets back rights and field flags that drifted, and stops at what it would
have to break: a field of the same name of another type, a disabled item, a role or a user given
more. The billing user's key, made when the user has none or with `--new-key`, goes to a file only
its owner can read and is never printed.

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
        job -- identity token --> web[Cloud Run service: the app]
        secrets --> web
        migrate[Migration job] --> neon
        budget[Budget] -. e-mail .-> admins[Billing admins]
    end
    web --> neon[(Postgres at Neon)]
    workflow -- OIDC token --> wif
    wif -- an hour as adspend-deploy --> registry
    wif -- new image: migrations first --> migrate
    wif -- then the new revision --> web
    wif -- image by digest, one run --> job
```

| Identity | May | Granted on |
| --- | --- | --- |
| `adspend-job` | run queries; read and write tables; add objects; read the two secrets in live mode | the project for queries; each dataset, the bucket and each secret otherwise |
| `adspend-scheduler` | start the job | the job |
| `adspend-web` | read the app's two secrets: the database URL and Django's key | each secret |
| `adspend-deploy` | push images; update and run the daily job and the migration job; update the app; act as `adspend-job` and `adspend-web` | the image registry, the two jobs, the service and those accounts |
| GitHub release workflows | act as `adspend-deploy` | that account, through the provider's condition on owner id, repository id and tag |

- The job runs the release's image by digest, as user 10001, with the dbt project read-only
  and dbt's files under `/tmp`. Terraform sets its environment: the mode, BigQuery and the
  bucket, and in live mode the paths of the two mounted secrets.
- Terraform creates the job with Google's sample image and then ignores the image; the
  deploy workflow points the job at each release and runs it once, so a broken release fails
  its workflow.
- The app runs as `adspend-web`, as user 10001 under gunicorn, with the static files collected
  into the image. It scales from zero to two instances of 1 vCPU and 512 MiB, billed per request.
  Its invoker check is off, because Django signs people in and the API checks identity tokens
  itself; the job needs no role on the service.
- A release migrates first: the deploy points the migration job at the new image and runs it,
  then deploys the service, whose new revision must start before traffic moves to it, then runs
  the daily job. A failed migration stops the release with the app untouched.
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
- **A Django app on Neon, reached over HTTP.** The app owns the clients and budgets, the
  warehouse owns the spend, and the job carries each to the other through a small API that
  checks Google identity tokens, so no secret is shared. Postgres runs on Neon's free plan rather
  than Cloud SQL, which bills an instance all month.
  [ADR 5](docs/adr/0005-django-app-on-neon-and-the-job-api.md) has the reasons.
- **Billing as ERPNext drafts from settled months.** The warehouse decides the amounts, the
  contract in the app decides the terms, and an accountant decides what reaches the ledger. A
  unique key per client and month makes a repeated run safe, and the run's user can write
  nothing but customers and drafts.
  [ADR 6](docs/adr/0006-billing-in-erpnext-as-drafts.md) has the reasons.

## Errors and retries

| Kind | Examples | What happens |
| --- | --- | --- |
| Transient | timeouts, HTTP 408, 429 and 5xx; Google `RESOURCE_EXHAUSTED`; Meta codes 1, 2, 4, 17, 32, 613 and 80000 to 80014; TikTok 40100 and 5xxxx | Retried with exponential backoff and full jitter, up to `ADSPEND_RETRY_ATTEMPTS` tries. A wait the platform asks for (Google's `retryDelay`, Meta's `x-business-use-case-usage`, `Retry-After`) is honoured; a wait over 60 s fails the account instead of stalling the run. |
| Too much data | Meta code 1 "reduce the amount of data" | The window is split in halves, up to 7 times. |
| Access | HTTP 401 and 403; Meta 10, 102, 190 and 200 to 299; TikTok 40001, 40104 and 40105; a revoked Google refresh token | Fails the account at once with the platform's message. A Google access token refused before it expires is refreshed and the call repeated once. |
| Format | anything that does not parse into the expected models | Fails the account: usually an API change, which a retry would not fix. |
| Contract | wrong currency, rows outside the window, repeated campaign days | Fails the account after archiving the raw pages; nothing is written. |
| Storage | BigQuery or Cloud Storage refuses a write, after the client library's own retries | Fails the account; the staging table is dropped, and a window is never half replaced. |

ERPNext answers its refusals with the exception's class, which the connector keeps as the error's
kind. 429, the 5xx of a gateway and Frappe's deadlocks (508) are retried; an exception Frappe
names with a 500 is a bug or bad data and is not; 401 stops the billing run, since every
statement would fail the same way; anything else fails that statement with ERPNext's message.

Anything else is a bug and stops the run with a traceback.

## Threat model

What we protect: the platform credentials (each can read every client's ad data, and a
Meta or Google token can do more than read if its scopes allow), the clients' spend and budgets,
and the staff's sign-ins to the app.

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
- **The app's sign-in:** Django's own, with passwords hashed by Argon2id (19 MiB, 2 passes),
  at least 15 characters and not a common one, as NIST SP 800-63B-4 asks. Five failures for one
  username from one address lock that pair out for 15 minutes; the address is taken from the
  right of `X-Forwarded-For`, past exactly the proxies configured, so a client cannot choose it.
  Sessions last 12 hours; cookies are HTTPS-only, and the CSRF cookie is not readable by scripts.
- **The app's pages:** deny by default: every page but the sign-in and `/healthz` needs a
  sign-in and a permission, and every change to a client's budgets or alerts passes `can_manage`. Budget changes are logged with
  their author. Forms are CSRF-protected, templates escape everything, and the responses carry
  a Content Security Policy without inline scripts, HSTS, `X-Frame-Options: DENY`,
  `X-Content-Type-Options: nosniff` and `Referrer-Policy: same-origin`. Debug pages are off unless a variable turns them on.
- **The app's API** sets no cookies and has no CSRF exemption to abuse: it accepts only a Google
  identity token, checked for Google's signature, the app's own address as audience and a
  verified e-mail from its list of callers, or locally a static token of 32 characters or more,
  compared in constant time and never set on Cloud Run. Its input is parsed by the core's
  models, and a day's pacing must match the day in the URL.
- **The app's secrets:** the database URL and Django's key live in Secret Manager, readable only
  by `adspend-web`, and reach the service as environment variables when an instance starts. The
  connection to Neon requires TLS.
- **ERPNext keys:** the billing run signs in as a user whose only role reads and writes customers
  and draft invoices; it cannot submit, cancel, delete or export, so its key cannot touch the
  ledger. The administrator's key is needed only for the setup. Keys go over HTTPS, or plain HTTP
  to this machine alone; the billing user's key is written to a file of mode 0600 and never
  printed, since command output ends up in tickets and chats. The local ERPNext publishes its
  port on loopback only.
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
- **A new page:** a view in `adspend.web.pages` with `login_required` and a permission, a
  `can_manage` check before any change to a client, and tests for a visitor who is not signed
  in, a user without the permission and a manager of another client.
- **A new field on a client, account or budget:** the field and its rule in the core's model,
  the Django field with a named constraint, a migration, and a test that breaks the constraint
  in the database.
- **Another accounting system:** an adapter for `InvoiceBook` with its setup; the statements and
  `invoicing` stay as they are. Its tests run the billing scenarios against its fake and the
  real one, as `tests/test_invoicing.py` does for ERPNext.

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
- The app's logs are the service's (Cloud Run, Services, `adspend-web`), gunicorn's access log
  included. `/healthz` answers without touching the database.
- Rolling the app back: send the traffic to the previous revision, `gcloud run services
  update-traffic adspend-web --region=us-central1 --to-revisions=<revision>=100`. Migrations are
  not undone; they only added what the old revision ignores. The next release moves the traffic
  to its own revision again.
- Billing a month: `adspend bill --dry-run` shows the statements, `adspend bill` writes the drafts.
  Running it again is safe. A month whose spend changed after its invoices were submitted shows
  `differs` for them; the difference is settled in ERPNext.
- A new billing key, if the old one may have leaked: `adspend erpnext setup --new-key` with the
  administrator's key; the old secret stops working at once.
- A new database password or Django key: add a secret version, then deploy a new revision
  (`gcloud run services update adspend-web --region=us-central1`) so instances read it. A new
  Django key signs everyone out.
