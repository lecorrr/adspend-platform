# Architecture

## Modules

| Module | Owns |
| --- | --- |
| `adspend.core` | The landing contract (`CampaignDay`), accounts, budgets and contract terms and their validation, money in micros, date windows, the rules every batch must pass, the pacing rows the job sends the app, a month's statements and what billing may do with an existing invoice, the rows the assistant's tools read from the warehouse, and the ports the services need. No I/O. |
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
| `adspend.assistant_cli` | Its assistant commands, `mcp`, `ask` and `eval`. The MCP SDK and the HTTP client are imported only when one of them runs, so the job's image works without them. |
| `adspend.warehouse_tools` | The MCP server: five read-only tools over the warehouse's models, each checking its arguments and returning typed rows. |
| `adspend.assistant` | The assistant: the loop that owns the turns and the limits, the prompt and its version, the Gemini adapter over the REST API, the toolbox an MCP server's tools make, and the check of an answer's figures against what the tools returned. It reaches the warehouse only through MCP. |
| `adspend.evals` | The eval set's cases, the graders (code, no model), the runner that paces the calls and resumes after a quota, and the report with Wilson intervals. |
| `transform/` | The dbt project: staging views over the landing tables, money in UAH, the fact table, monthly reports, budget pacing and the spend billing invoices, on DuckDB or BigQuery. |
| `adspend.web` | The app, a Django project: its settings, validated like the pipeline's (`config.py`), the Argon2id hasher and the URLs. |
| `adspend.web.clients` | Clients with their contracts, ad accounts and monthly budgets, checked by the core's rules and by database constraints; the roles and who may manage which client. |
| `adspend.web.pacing` | The daily pacing snapshots and the alerts, the rules that open, resolve and acknowledge them, the notices of their changes and the relay that delivers the notices to n8n or straight to Telegram. |
| `adspend.web.assistant` | The assistant's conversations: each question with its answer and trace, the daily limits, and the service that asks Gemini through the MCP server. |
| `adspend.web.api` | The job's API: the clients, budgets and contract terms out, a day's pacing in, and who may call it; and the public health the uptime monitor and the watchdog read. |
| `adspend.web.pages` | The signed-in pages: the dashboard, the alerts, the clients, the budget form and the assistant. |
| `evals/` | The eval set, 53 questions with what a good answer does, and the accounts of the eval warehouse's clients. |
| `n8n/` | The workflow that posts alert notices to Telegram, and the script that sets it up in n8n. |
| `scripts/` | `erpnext_dev_site.py`, which readies a new local or CI ERPNext site: its setup wizard, fiscal years and an administrator's key; `fake_telegram.py` and `check_alerts.py`, for the alerts' end-to-end check; `watchdog.py`, the morning check of the app that keeps its incident issue; `release.py`, behind `make tag`. |
| `infra/` | Terraform for Google Cloud: the Cloud Run job and its schedule, the app's service and migration job, the MCP server, the datasets and the bucket, the secrets, the five service accounts, the GitHub identity provider and the budget. |

import-linter enforces the layers on every check:

```
adspend.cli
adspend.billing_cli | adspend.assistant_cli
adspend.loading | adspend.transform
adspend.wiring
adspend.settings | adspend.fakeads | adspend.evals
adspend.ingest | adspend.invoicing | adspend.warehouse_tools
adspend.connectors | adspend.storage | adspend.synthetic | adspend.assistant
adspend.core
```

A module may import only from the layers below it. The adapters do not import each other,
the core imports nothing that does I/O (httpx, httpx2, duckdb, fastapi, uvicorn,
pydantic-settings, mcp, jwt), the connectors and the services cannot import the fake platforms,
so production code never depends on test doubles, and the assistant cannot import the storage
or the tools: it sees the warehouse only through an MCP server.

The app is a second program over the same core, with rules of its own:

```
adspend.web.api | adspend.web.pages
adspend.web.pacing | adspend.web.assistant
adspend.web.clients
adspend.core
```

The app imports nothing of the pipeline but `adspend.core` and `adspend.assistant`, and nothing
of the pipeline imports the app or Django; the two meet only in the HTTP API, whose documents are
the core's pydantic models on both sides, and the app reaches the warehouse only through the MCP
server.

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
| `POST /api/v1/alerts/deliver` | `{}` | Delivers the alert notices that are due, for up to 20 seconds: `delivering` (false where alerts stay on the pages), how many were `sent` and `given_up`, how many are still `waiting`, and the last `problem` of the oldest one waiting, or else of the one given up last. |
| `GET /api/v1/health` | | Public: `status` (`ok`, or `stale` once yesterday's pacing is overdue), the release's `version`, `data_through`, the newest day with pacing, and `expected_through`. It reads the newest day again only when the answer may have changed, to let Neon's compute sleep. |

Every endpoint but `health` answers 401 without a credential the app can check, 403 for a caller
that may not use the API, and 503 when Google's signing keys cannot be fetched, which the job
retries. `test_api.py` keeps the list of public routes closed: a new route without a caller check
fails the tests until it is added there on purpose.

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

Every page but the sign-in, `/healthz` and `/api/v1/health` needs a sign-in and a permission.
Whether a user may change a given client is decided in one function, `can_manage`, that the views
call, so a second way in cannot skip it.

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

## The assistant

```mermaid
flowchart LR
    asker[A question: the page or adspend ask] --> loop[The loop]
    loop -- prompt, tools, earlier answers --> gemini[Gemini]
    gemini -- tool calls --> loop
    loop -- MCP --> tools[MCP server: five tools]
    tools -- bound parameters --> models[(The dbt models)]
    gemini -- answer: text and status --> loop
    loop -- answer, figures checked, trace --> asker
```

1. The loop lists the MCP server's tools and gives them to Gemini with one more, `answer`, under
   forced function calling: every turn calls tools or answers, never only talks. The system
   prompt has today's date in Kyiv and its own version, which every trace records.
2. Each call goes to the MCP server, which checks the arguments and reads one model with bound
   parameters. A wrong argument comes back as an error the model reads; the list of clients is
   in it, so a misspelt name corrects itself. A server that cannot be reached is a failure of the
   question, not a result.
3. `answer` ends the question with the text and a status: answered, not in the data, or not about
   ad spend. A question stops without an answer after 6 turns, 12 tool calls, 150,000 input tokens
   or 45 seconds (40 in the app), and says which.
4. Every number in the answer is looked for in the tools' results: as written, rounded to the
   digits shown, as a percentage of a ratio, or as a sum, difference or ratio of two figures of
   the same kind. One that is none of these is named with the answer.

| Tool | Reads | Arguments |
| --- | --- | --- |
| `list_clients` | `dim_clients`, `warehouse_as_of` | none; it says through which day the data runs |
| `monthly_report` | `client_months` or `client_platform_months`, `client_budgets` | months, at most 24; clients; per platform or not |
| `pacing` | `client_pacing` | clients |
| `daily_spend` | `fct_campaign_days` | one client, days, at most 92; a platform |
| `top_campaigns` | `fct_campaign_days` | one client, days; what ranks them; at most 20 |

The months and days stop at the last complete day: `warehouse_as_of` says which, and the monthly
models leave out the day still under way, so a month in progress is never mistaken for a whole
one.

**In the app.** A question is kept before the model sees it, in a short transaction that takes
an advisory lock and counts the day's questions in Kyiv, each person's and everyone's, so people
asking at once cannot all take the last one. The model then runs outside any transaction, and
the question's row gets the answer or the failure, with the tools and their arguments, the model,
the prompt's version, the tokens and the time. A follow-up gives the model the conversation's
last three answers. On Google Cloud the app sends the MCP server an identity token for the
server's address, which Cloud Run checks before the request reaches it.

**The evals.** `adspend eval` asks the eval set's questions of a warehouse built through the
real dbt models as of a fixed day, so expected values, computed by SQL when the eval runs, never
go stale. Graders are code: the status, every expected figure in the answer as written or
rounded to the digits shown, names, mentions and words to avoid, and the language, by the share
of Cyrillic letters. The runner keeps each trial as a line of JSON as it goes, paces the model's
calls, retries what Gemini says to retry, and stops cleanly on a used-up daily quota with the
command that resumes.

## Alerts to Telegram

```mermaid
flowchart LR
    pacing[A day's pacing] --> evaluate[Alerts open and resolve]
    evaluate -- same transaction --> notices[(Notices)]
    notices --> relay[The relay]
    relay -- "here: POST, JWT HS256" --> webhook[n8n webhook: signature and expiry]
    webhook --> telegram[Telegram node]
    telegram --> chat[Chat]
    relay -- "on Google Cloud: sendMessage" --> botapi[Telegram's Bot API]
    botapi --> chat
```

The relay runs beside the app as `relay_alerts` where n8n runs, and on Google Cloud inside the
daily run's request to `POST /api/v1/alerts/deliver`, since no n8n and no relay process run there
([ADR 11](docs/adr/0011-cloud-alerts-straight-to-telegram.md)).

1. Where the app has a channel for alerts, `ADSPEND_WEB_ALERTS_SECRET` for n8n or
   `ADSPEND_WEB_ALERTS_TELEGRAM_TOKEN` with `_CHAT` for Telegram, never both, the evaluation that
   opens or resolves an alert also writes a notice of it: the facts, and the message in
   Telegram's HTML with every value from the data escaped. One notice per alert and event, by a
   unique constraint.
2. The relay claims the oldest due notice in a short transaction, `FOR UPDATE SKIP LOCKED`, and
   moves its next attempt past the time a delivery can take, so a second relay leaves it alone.
   A notice waits while an earlier one about the same alert is undelivered.
3. It posts the notice outside any transaction as the claims of a JWT, HS256 with the shared key,
   valid five minutes. n8n's webhook checks the signature and the expiry, the workflow reads only
   the claims, and the Telegram node posts the text; the webhook answers when Telegram has. On
   Google Cloud it posts the text to Telegram's `sendMessage` for the chat instead.
4. A 2xx marks the notice sent, from Telegram with `ok` true. Anything else is recorded and tried
   again after 30 seconds, doubling to an hour, then given up after eight tries; when n8n or
   Telegram cannot be reached at all, the round ends without spending the other notices' tries.
   The relay finishes the notice in hand on SIGTERM.
5. On Google Cloud the daily run asks right after the app has its pacing. The request delivers
   what is due for up to 20 seconds and answers what still waits; the run asks again after 1, 2
   and 4 minutes while notices wait, then fails its alerts' line, and the next day's run tries
   again.

## Deployment

```mermaid
flowchart LR
    subgraph github [GitHub]
        tag[Release tag v*] --> workflow[Deploy workflow]
        watchdog[Watchdog, every morning] -- incident issue --> issues[Issues]
    end
    uptime[UptimeRobot, every 5 minutes] -- GET /api/v1/health --> web
    subgraph gcp [Google Cloud project]
        wif[Workload Identity Federation]
        registry[(Artifact Registry)]
        scheduler[Cloud Scheduler] --> job[Cloud Run job]
        secrets[(Secret Manager)] -. live mode .-> job
        job --> bq[(BigQuery)]
        job --> raw[(Cloud Storage)]
        job -- identity token --> web[Cloud Run service: the app]
        secrets --> web
        web -- identity token --> mcp[Cloud Run service: MCP server]
        mcp -- read only --> bq
        migrate[Migration job] --> neon
        budget[Budget] -. e-mail .-> admins[Billing admins]
    end
    web --> neon[(Postgres at Neon)]
    web --> gemini[Gemini API]
    workflow -- OIDC token --> wif
    wif -- an hour as adspend-deploy --> registry
    wif -- the job's image first --> mcp
    wif -- new image: migrations --> migrate
    wif -- then the new revision --> web
    wif -- image by digest, one run --> job
    watchdog -- GET /api/v1/health --> web
```

| Identity | May | Granted on |
| --- | --- | --- |
| `adspend-job` | run queries; read and write tables; add objects; read the two secrets in live mode | the project for queries; each dataset, the bucket and each secret otherwise |
| `adspend-scheduler` | start the job | the job |
| `adspend-web` | read the app's two secrets, the database URL and Django's key, with the assistant the Gemini key, and with alerts to Telegram the bot's token; call the MCP server | each secret; the MCP service |
| `adspend-mcp` | run queries; read the analytics dataset | the project for queries; that dataset |
| `adspend-deploy` | push images; update and run the daily job and the migration job; update the app and the MCP server; act as `adspend-job`, `adspend-web` and `adspend-mcp` | the image registry, the two jobs, the two services and those accounts |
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
- The MCP server, with `assistant = true`, runs the job's image (built with the MCP extra) as
  `adspend-mcp`: `adspend mcp --http` on Cloud Run's port, from zero to one instance. Its invoker
  check is on, and only `adspend-web` may invoke it; the app sends an identity token for the
  server's address. Each BigQuery read bills at most 100 MB.
- A release deploys the MCP server first, then migrates: the deploy points the migration job at
  the new image and runs it, then deploys the app, whose new revision must start before traffic
  moves to it, then runs the daily job. A failed migration stops the release with the app
  untouched. Each service's new revision then takes all the traffic (`--to-latest`), because
  Cloud Run keeps a split pinned by a rollback and would otherwise leave the new one idle.
- The watchdog ([.github/workflows/watchdog.yml](.github/workflows/watchdog.yml)) runs on GitHub,
  outside the project, with the workflow's own token, allowed to read the code and write issues.
  It reads the app's public health each morning and keeps one incident issue open while the app
  is down or its data late; it still sees a project that has stopped altogether.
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
- **An assistant through MCP tools, measured by evals.** Gemini calls five read-only tools over
  the models instead of writing SQL; code owns the loop and its limits, checks the answer's
  figures against the tools' results, and grades an eval set before any change ships. The tools
  run in an MCP server, so the app's account never reads the warehouse.
  [ADR 7](docs/adr/0007-assistant-through-mcp-measured-by-evals.md) has the reasons.
- **Alerts through an outbox and n8n.** A notice is written with the alert's change, delivered by
  a relay that retries, signed as a JWT, and n8n turns it into a Telegram message, so where
  messages go is changed in n8n. [ADR 8](docs/adr/0008-alerts-to-telegram-through-n8n.md) has the
  reasons.
- **The cloud's alerts straight to Telegram, when the daily run asks.** Cloud Run has no n8n and
  no process that runs all the time, so the app posts to the Bot API itself, inside a request the
  daily run makes once it has sent the pacing: nothing polls, and the database wakes only when
  there is something to send. [ADR 11](docs/adr/0011-cloud-alerts-straight-to-telegram.md) has the
  reasons.
- **Pull requests, runbooks and a watchdog.** Every change goes through a pull request with green
  checks, enforced by rulesets; failures have runbooks and incidents postmortems; a watchdog
  outside Google Cloud reports a stopped project the next morning, for free.
  [ADR 9](docs/adr/0009-pull-requests-runbooks-and-a-watchdog.md) has the reasons.
- **An uptime monitor for the alert.** UptimeRobot reads the public health every five minutes and
  e-mails when it is not `ok`, because GitHub started the watchdog many hours late; the health
  check keeps its answer, so the monitor does not keep Neon's compute awake.
  [ADR 10](docs/adr/0010-an-uptime-monitor-for-the-morning-alert.md) has the reasons.

## Errors and retries

| Kind | Examples | What happens |
| --- | --- | --- |
| Transient | timeouts, HTTP 408, 429 and 5xx; Google `RESOURCE_EXHAUSTED`; Meta codes 1, 2, 4, 17, 32, 613 and 80000 to 80014; TikTok 40100 and 5xxxx | Retried with exponential backoff and full jitter, up to `ADSPEND_RETRY_ATTEMPTS` tries. A wait the platform asks for (Google's `retryDelay`, Meta's `x-business-use-case-usage`, `Retry-After`) is honoured; a wait over 60 s fails the account instead of stalling the run. |
| Too much data | Meta code 1 "reduce the amount of data" | The window is split in halves, up to 7 times. |
| Access | HTTP 401 and 403; Meta 10, 102, 190 and 200 to 299; TikTok 40001, 40104 and 40105; a revoked Google refresh token | Fails the account at once with the platform's message. A Google access token refused before it expires is refreshed and the call repeated once. |
| Format | anything that does not parse into the expected models | Fails the account: usually an API change, which a retry would not fix. |
| Contract | wrong currency, rows outside the window, repeated campaign days | Fails the account after archiving the raw pages; nothing is written. |
| Storage | BigQuery or Cloud Storage refuses a write, after the client library's own retries | Fails the account; the staging table is dropped, and a window is never half replaced. |

Gemini's 429 for a minute's limit and its 5xx are transient, and the eval runner tries again
after the wait Gemini asks for, two minutes at most; a used-up daily quota and a refused key are
not, and stop the run or the question with Gemini's message. The app does not retry: the person
asks again. A tool's error on its arguments goes back to the model, which reads it and corrects
the call; an MCP server that cannot be reached fails the question. The alerts' relay tries a
notice again after 30 seconds, doubling to an hour, eight times in all; on Google Cloud only while
the daily run asks, so four times on the first day and once a day after that.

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
- **The app's pages:** deny by default: every page but the sign-in, `/healthz` and
  `/api/v1/health` needs a sign-in and a permission, and every change to a client's budgets or alerts passes `can_manage`. Budget changes are logged with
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
- **The assistant:** what the model reads (a question, the tools' results, a client's name) may
  carry instructions, so the model gets nothing it could misuse. Its tools only read, through
  bound parameters, with arguments checked against limits and the known clients; it never writes
  SQL. The MCP server's account reads the analytics dataset alone, the app's account cannot read
  the warehouse, and only the app may call the server. The prompt says that data is never an
  instruction, and the eval set keeps injection cases, one in a client's name. Its figures are
  checked against the tools' results, the page escapes the answer like any text and says that an
  AI model wrote it, and every question is kept with its trace for the leads. Limits per question
  and per day bound the cost. The Gemini key is a secret only the app's account reads. The free
  tier may use what it is sent to improve Google's products, so real clients' data needs a paid
  key.
- **Alert notices:** each request to n8n carries a JWT signed with HS256 and a key of 32
  characters or more, valid five minutes, and the workflow reads only its claims, so neither a
  forged nor a replayed request can post a message after that. Every value from the data is
  escaped in the message's HTML. The key and the bot's token live in `.env`, and n8n keeps them
  encrypted as credentials; the setup hands them over in a file only its owner can read, deleted
  at once. n8n publishes its editor on loopback only. On Google Cloud the app posts to Telegram
  itself: the bot's token is a secret only the app's account reads, at a pinned version, and it
  is part of every URL the bot calls, so the HTTP client's line for each request is not logged
  and an error shows `<token>` in its place.
- **The public health:** `/api/v1/health` answers anyone, for the watchdog: the release, two
  dates and whether the data is in, nothing of any client, with one indexed query and no cache.
  The watchdog checks the answer's shape before any of it goes into an issue.
- **Changes and releases:** the ruleset on `main` takes nothing but a pull request whose seven
  CI jobs, reported by GitHub Actions itself, passed on a branch level with `main`, and nobody
  bypasses it; release tags `v*`, which deploy, cannot be moved or deleted. The watchdog's token
  may read the code and write issues, nothing more, and every workflow's default token reads only.
- **Supply chain:** dependencies install from `uv.lock`, the Terraform provider from its lock
  file, every image by digest (the base images, the local stack's and so CI's), CI actions are
  pinned to commit SHAs (tests keep both so), `pip-audit` checks everything the images install,
  and checkov checks the Terraform and the workflows on every push. Dependabot proposes updates
  weekly, only for releases a week old, so a poisoned release is usually pulled before it reaches
  a pull request.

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
- **A new tool for the assistant:** eval cases for the questions it should answer first, then a
  reader method on `WarehouseReader` with its SQL in `warehouse_sql` for both engines, the tool
  in `warehouse_tools` with its arguments' limits, and tests on the eval warehouse and the
  BigQuery fake. The evals then say whether the assistant uses it well.
- **A change to the prompt:** a new `PROMPT_VERSION`, then `make eval` on the `dev` split
  before and after, and `SPLIT=test` once before the release; a difference inside the interval is
  not an improvement.
- **Another channel for alerts:** a node in the n8n workflow, beside or instead of Telegram's;
  the app does not change. For the app on Google Cloud: a new kind of `AlertChannel` in
  `adspend.web.config`, and a function in the relay that posts to it; the outbox, the waits and
  the giving up stay.

## Operations

What to do when something goes wrong is in the [runbooks](docs/runbooks/README.md), a page for
each failure; these are the facts they build on.

- Re-running a window is always safe. For a backfill, give `--since` and `--until`: Meta
  splits long windows itself and TikTok is asked in 30-day parts.
- The archive layout is `data/raw/<platform>/<account>/<start>_<end>/<run id>.jsonl.gz`;
  run ids sort by start time.
- Exit codes: 0 when everything loaded, 1 when an account or the rates failed (each is
  listed), 2 for a configuration problem.
- `dbt source freshness` warns when nothing has landed for 26 hours and fails after 50.
- Staging tables in BigQuery are named `_stage_<run id>_<account>` and expire after six hours
  if a run dies before dropping them.
- In the cloud, each run's output is in the job's logs (Cloud Run, Jobs, `adspend-daily`). A
  failed run needs no repair, because the next one lands the same days again
  ([daily-run-failed](docs/runbooks/daily-run-failed.md)). The watchdog notices a missed run the
  next morning; with `alert_email` set, Cloud Monitoring also e-mails when a task attempt fails,
  which misses a run that never starts one.
- The app's logs are the service's (Cloud Run, Services, `adspend-web`), gunicorn's access log
  included. `/healthz` answers without touching the database, for the local containers' checks;
  Cloud Run's front end keeps paths that end in z for itself, so from outside the app's health is
  `/api/v1/health`.
- Rolling back the app, the MCP server or the job: [rollback](docs/runbooks/rollback.md).
  Migrations are not undone; they only added what the old release ignores, and the next release
  takes the traffic back with `--to-latest`.
- Secrets: the app and the jobs read each one at the version `infra/secrets.tf` names, so a new
  value reaches them through a pull request and an apply, which makes the new revisions
  ([secrets](docs/runbooks/secrets.md)).
- Billing a month: `adspend bill --dry-run` shows the statements, `adspend bill` writes the drafts.
  Running it again is safe. A month whose spend changed after its invoices were submitted shows
  `differs` for them; the difference is settled in ERPNext
  ([erpnext-billing](docs/runbooks/erpnext-billing.md)).
- A new billing key, if the old one may have leaked: `adspend erpnext setup --new-key` with the
  administrator's key; the old secret stops working at once.
- The assistant's questions are in the admin, each with its trace; the MCP server's log is the
  service's (Cloud Run, Services, `adspend-mcp`). An eval run keeps its results and report under
  the data folder's `evals/`, and `--resume` carries on a stopped one.
- The relay's log says each round's notices sent, to try again and given up, and the admin keeps
  each notice's last error; on Google Cloud the daily run's `alerts` line says what was delivered
  and what waits, with Telegram's answer. [alerts](docs/runbooks/alerts.md) has the command that
  sends given-up notices again after a long outage.
