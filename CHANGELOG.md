# Changelog

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project
uses [semantic versioning](https://semver.org/).

## [Unreleased]

## [0.9.0] - 2026-12-16

Four items off the tech-debt list. The app on Google Cloud sends its alerts to Telegram itself,
when the daily run asks. Its database has a restore drill, whose first run had a copy of
production ready to read in seven seconds. The app and the jobs read their secrets at pinned
versions, and every image is pinned by digest, while the registry keeps only the two newest of
each kind. n8n moves to 3.5.

### Added

- Alerts from the app on Google Cloud. Given a chat (`alerts_telegram_chat` in Terraform) and a
  bot's token in Secret Manager, the app posts each alert that opens or resolves straight to
  Telegram, since no n8n runs there ([decision record 11](docs/adr/0011-cloud-alerts-straight-to-telegram.md)).
  The daily run asks for the delivery through `POST /api/v1/alerts/deliver` right after it sends
  the day's pacing, asks again after 1, 2 and 4 minutes while notices wait, and fails when some
  still do. The bot's token is kept out of every log line and error.
- A restore drill for the app's database, `make restore-drill`. It reads every table of
  production in one snapshot, has Neon's API make a branch of production as it was at that
  moment, checks that the branch holds the same tables and rows, times each step and deletes the
  branch. [restore](docs/runbooks/restore.md) is the runbook for a real restore and for the
  drill, once a quarter. The first drill, on 16 December, had its branch ready after 2.1 seconds
  and read it 5 seconds later: 22 tables and 259 rows, every one the same as production's.

### Changed

- The app and the jobs read each secret at the version `infra/secrets.tf` names, no longer
  `latest`. A new value reaches them through a pull request and an apply, which makes the new
  revisions, instead of a forced revision that was easy to forget; a revision rolled back to
  keeps the version it had. Each service and job checks at plan time that its secrets have a
  version there.
- n8n 3.5, from 2.50, for the alerts to Telegram. n8n 3 encrypts credentials with a data key that
  only its server makes, the first time it starts, and its one-off commands never make it, so
  the setup's import of the signing key and the bot stopped with "No active encryption key
  found" on a new volume. There the setup now starts n8n once, where only its own container
  reaches it, waits until it is ready and stops it, then imports again.
- Artifact Registry deletes an image once it is a day old unless it is one of the two newest of
  its kind, the one that runs and the one before it. Waiting a week kept five of each after a busy
  week.
- The local stack's images are pinned by digest under their tags, and CI takes its Postgres from
  `compose.yaml` with `make db` instead of a service container, so an image that changes under
  its tag reaches neither without a pull request. Dependabot moves the tag and the digest
  together, a rebuilt image of the same tag included.

## [0.8.0] - 2026-12-16

The first week of running 0.7.0. GitHub started the watchdog's scheduled runs many hours late, so
an uptime monitor outside GitHub and Google Cloud now gives the morning alert, and the health
check keeps its answer so that the monitor does not keep Neon's compute awake. The local warehouse
moves to DuckDB 2, and Dependabot's first runs brought fixes to its own configuration, to the
release notes and to this file's links.

### Added

- An uptime monitor at UptimeRobot reads `/api/v1/health` every five minutes and e-mails when
  `"status": "ok"` is missing, because from 12 to 15 December GitHub started the watchdog's
  scheduled runs 14 to 20 hours late
  ([decision record 10](docs/adr/0010-an-uptime-monitor-for-the-morning-alert.md)). The runbooks
  say how to set it up; the watchdog keeps the incident issue.

### Changed

- `/api/v1/health` keeps the newest pacing day it read, six hours while it is in time and half an
  hour while it is late, and reads it again when the due date moves on. A check every five
  minutes would otherwise keep Neon's compute awake and use up its 100 free hours a month in about
  four days.
- The watchdog runs again two hours after its morning check, because GitHub may start a scheduled
  run late or drop it when it is busy. A second run that finds the same problem comments on the
  same incident, and one that finds the app healthy again closes it.
- DuckDB 2.0, from 1.5, for the local warehouse, CI and the evals. dbt's models move from
  `analytics.analytics` to the file's main schema, `analytics.main`, as the landing file's tables
  are in `landing.main`: DuckDB 2 finds a schema named like its file ambiguous inside views, and
  dbt could not build the warehouse. A warehouse built before keeps its old copy in
  `analytics.analytics`; delete `data/analytics.duckdb`, and `make transform` builds it again.

### Fixed

- `make tag` left the section's "Added", "Changed" and "Fixed" headings out of the tag, and so
  out of the release notes: git drops a message's lines that start with "#" unless it is told to
  keep the message as it is. Release tags cannot be changed, so v0.7.0's tag stays as it was, and
  its release notes on GitHub were restored from this file.
- Dependabot's update of the local stack failed on n8n: it cannot reach n8n's own registry,
  docker.n8n.io, so compose takes the image from Docker Hub, where n8n publishes it too.
- Dependabot proposed MariaDB 13.1 and Redis 8.0 for ERPNext, which runs the versions
  frappe_docker does. It now leaves alone the majors decided outside this repository: Postgres's,
  by Neon; ERPNext's, and its MariaDB's and Redis's, by frappe_docker; and Python's version, by
  `.python-version`.
- uv was pinned in the Dockerfile, which Dependabot updates, and in the workflows, which it does
  not. A person now moves it in both at once, and a test fails while they differ.
- This file did not link the 0.7.0 release, and its unreleased changes compared from 0.6.0; a test
  now checks the links of every release.
- Dependabot still could not update n8n: it edits image lines as text, and compose.yaml named n8n
  and ERPNext through YAML anchors. Each image is now written out in full wherever it is used, and
  tests check that, and that every image has one version.

## [0.7.0] - 2026-12-11

The seventh and last milestone: the way the platform is changed and run, written down and
enforced. Every change reaches `main` through a pull request with green checks, releases are
tagged from this file, failures have runbooks and incidents postmortems, and a watchdog outside
Google Cloud reports a stopped project the next morning.

### Added

- `GET /api/v1/health`, public, for the watchdog: `status` (`ok`, or `stale` once yesterday's
  pacing is overdue at 07:30 in Kyiv, `ADSPEND_WEB_DATA_DUE`), the release's `version`, the newest
  day with pacing and the day expected by now. One query, never cached, nothing of any client; a
  test keeps the API's list of public routes closed.
- The watchdog: `.github/workflows/watchdog.yml` runs `scripts/watchdog.py` every morning at 05:47
  UTC against the app's address (`GCP_WEB_URL`), from outside Google Cloud. A problem fails the
  workflow, so GitHub e-mails its owner, and opens an issue labelled `incident` and `watchdog` that
  links the runbook to start from; it comments there while the problem lasts and closes the issue
  on the first healthy morning. `--check-only` only asks, and CI runs it against the real app after
  the daily run.
- Pull requests: a template with the review checklist, `docs/review.md` on what a review looks at
  first and how to comment, `CODEOWNERS`, and rulesets in `.github/rulesets`: `main` takes only a
  pull request whose seven CI jobs passed on a branch level with it, with every thread resolved,
  merged with a merge commit; release tags cannot be moved or deleted.
- `make tag` (`scripts/release.py`): after a release's merge, it checks the version in
  `pyproject.toml`, `src/adspend/__init__.py`, `transform/dbt_project.yml` and `uv.lock`, this
  file's section for it, and that `main` is clean and level with GitHub, then tags `vX.Y.Z` with
  the section, each item on one line, as the release notes.
- Runbooks in `docs/runbooks`, a page for each failure: the daily run, the app, blocked billing, a
  failed deploy or migration, rolling back, replacing a secret, alerts, the assistant and ERPNext
  billing; and the monthly cost review.
- The postmortem of 10 December, when a suspended billing account stopped the daily run and the
  app for most of a day without anyone knowing, and `docs/postmortems` on how to write one.
- Decision record 9, on pull requests, runbooks and the watchdog; an index of the records with
  their status, checked by a test, and a template.
- `docs/onboarding.md` for a new developer's first day, `docs/tech-debt.md` with the known
  shortcuts and their cost, issue forms for bugs, features and incidents with an estimate in sizes,
  and sections in `CONTRIBUTING.md` on pull requests, the definition of done, releases and
  incidents.
- Dependabot: updates every Monday for the Python packages, the actions, the base images, the
  local stack and the Terraform providers, only for releases at least a week old.
- Tests of the repository's own rules: actions pinned to commits with their version beside them,
  read-only default tokens, every deploy of a service taking its traffic, the ruleset requiring
  exactly CI's jobs, the watchdog running after the data is due in winter and in summer, every
  relative link and anchor in the docs resolving, and complete indexes of the records, runbooks
  and postmortems.

### Changed

- The Dockerfile's base images are pinned by digest.
- The `github_variables` output includes `GCP_WEB_URL`, for the watchdog.
- `POSTGRES_PORT` is in `.env.example`, the README and `make help`, for a machine whose port 5432
  is taken.
- Decision records 6 to 8 state their date and status, like the others.
- ARCHITECTURE's Operations section points to the runbooks.

### Fixed

- Every deploy now sends all of a service's traffic to its new revision. Cloud Run keeps a split
  that a rollback pinned, so the next release used to deploy a revision that served nothing.
- The documented way to make the app read a new secret version, a `gcloud run services update`
  without any change, made no new revision; the secrets runbook forces one.
- `/healthz` was documented as the cloud app's health check, but Cloud Run's front end answers
  paths that end in z itself; from outside, the app's health is `/api/v1/health`.

## [0.6.0] - 2026-12-04

### Added

- An assistant that answers questions about spend, results, budgets and pacing in Ukrainian or
  English: `adspend ask "<question>"` (`make ask Q=...`), and the app's Assistant page. Gemini
  (`gemini-3.5-flash-lite` by default, over its REST API) calls read-only tools and ends each
  question with an answer and its status: answered, not in the data, or not about ad spend. Code
  owns the loop, with forced function calling and limits of 6 turns, 12 tool calls, 150,000 input
  tokens and 45 seconds a question. Every figure of an answer is looked for in what the tools
  returned, and the ones found nowhere are named with it. `ADSPEND_GEMINI__API_KEY` and its
  neighbours configure it.
- `adspend mcp` (`make mcp`): the warehouse's MCP server, over stdio or Streamable HTTP, with five
  read-only tools over the dbt models on DuckDB or BigQuery: `list_clients`, `monthly_report`,
  `pacing`, `daily_spend` and `top_campaigns`. Each checks its arguments, and a mistake comes back
  as an error that says how to fix it. On BigQuery each read bills at most 100 MB.
- The eval set: 53 questions in both languages over a warehouse built for it as of 4 December
  2026 (`make eval-data`), 16 held out for releases. `adspend eval` (`make eval`) grades each
  answer by code against figures the warehouse computes as it runs, paces the calls for the free
  tier, and resumes after a used-up quota; its report gives pass rates with 95% intervals by
  category, language and origin, what a question took, and every failure.
- The app's Assistant page for every role: each person's conversations, follow-ups that read the
  last three answers, 30 questions a day each and 150 for everyone (`ADSPEND_WEB_ASSISTANT_DAILY_*`),
  and every question kept with its answer, tools, model, prompt version, tokens and time, for the
  leads to read in the admin. It reaches the MCP server at `ADSPEND_WEB_ASSISTANT_MCP_URL`, with an
  identity token on Google Cloud.
- Alerts in Telegram through n8n. With `ADSPEND_WEB_ALERTS_SECRET` set, an alert that opens or
  resolves leaves a notice in the same transaction, and `adspend-web relay_alerts` posts it to an
  n8n webhook as a JWT (HS256, five minutes) that carries it, trying again for a while when n8n or
  Telegram fails. The workflow (`n8n/pacing-alerts.json`) checks the token and posts the message;
  `n8n/setup.mjs` stores the key and the bot and publishes it. `make alerts-up`, `make n8n-up` and
  `make relay` run it locally; leads see each notice in the admin.
- The warehouse names each client: `landing_client` holds the clients' names from the app or the
  accounts file, and the models `dim_clients`, `warehouse_as_of` and `client_budgets` say who the
  clients are, through which day the data runs, and each month's budget.
- Terraform for the assistant on Google Cloud, with `assistant = true`: the MCP server as a Cloud
  Run service only the app may call, its account that reads the analytics dataset alone, and the
  Gemini key's secret. The deploy workflow builds the job's image with the MCP server in it and
  deploys the server before the app.
- CI's alerts job runs the app, the real n8n, the relay and a fake Telegram, and checks that an
  alert's opening and its resolution arrive word for word, in order; the docker job starts the MCP
  server in the job's image.
- Decision records 7 (the assistant) and 8 (the alerts), and guides for both:
  [docs/setup/assistant.md](docs/setup/assistant.md) and [docs/setup/alerts.md](docs/setup/alerts.md).

### Changed

- The monthly models leave out the as-of day, which is still under way, so a month in progress
  agrees with the pacing; `warehouse_as_of` says how far they run.
- `adspend demo`, `daily` and `budgets` land the clients' names beside the budgets.
- The app's image carries the assistant's packages (the MCP SDK and its HTTP client) and PyJWT;
  the job's image, built for Cloud Run, the MCP SDK.

### Fixed

- CI's billing job stopped before its tests: the app's tests demanded their database in CI even
  when `-m erpnext` had left them out. They now ask for it only when they are selected.

## [0.5.0] - 2026-12-04

### Added

- Monthly billing: `adspend bill` turns a settled month's spend into a statement per client
  from its contract (a line per platform for the spend when the agency bought the media, then
  the fee: a share of the month's spend rounded half up to kopecks, at least the monthly
  minimum) and writes each to ERPNext v16 as a draft sales invoice dated the month's last day.
  `--dry-run` shows the statements, `--month` bills another month than the last.
- A month is billed once the warehouse covers `ADSPEND_BILLING__SETTLE_DAYS` (3) days past its
  end; the new model `client_billing_months` carries the spend with the last day the data
  covers. Readers for it on DuckDB and BigQuery.
- Running a month again is safe: the run finds the invoice it made by a unique billing key,
  updates a draft it saved last, refusing to overwrite a save in between, and leaves alone a
  draft someone else saved, a submitted invoice and a cancelled one. For a submitted invoice it
  says whether the amounts still match. Customers are linked by client id, and one of the
  client's name that is linked to no client is not taken over.
- `adspend erpnext setup`, with a System Manager's key: two unique custom fields, the items for
  spend and fee, the role `Adspend Billing` (read, write and create customers and sales invoices,
  read items and accounts, nothing else) and the billing user with that role alone. A second run
  changes nothing; the billing user's key goes to a file only its owner can read and is never
  printed. `--new-key` replaces it.
- Contract terms per client: the fee in per cent, a monthly minimum, whether the spend is
  invoiced on, and the days to pay. In the app they are fields of the client with database
  constraints, edited in the admin and shown on the client's page, and `GET
  /api/v1/billing-terms` serves them; in the accounts file, an optional `[clients.billing]`
  table, which `seed_demo` loads. The synthetic clients have one each.
- ERPNext v16 in Docker under the `erpnext` profile, as frappe_docker runs it, with
  `scripts/erpnext_dev_site.py` for its setup wizard, fiscal years and an administrator's key;
  `make erpnext-up`, `erpnext-setup`, `bill`, `erpnext-test` and `erpnext-down`.
- CI creates a new ERPNext site, sets it up, bills November 2026 from synthetic data twice and
  runs the billing tests against it. The same tests run against a fake of ERPNext's API on every
  check, so the fake cannot drift from the real one unnoticed.
- Decision record 6 and the ERPNext guide, `docs/setup/erpnext.md`.

### Changed

- The accounts file reads numbers with a fraction as exact decimals.
- The platforms' names for people (Google Ads, Meta, TikTok) are defined once, in the core.

## [0.4.0] - 2026-12-03

### Added

- Budgets land in the warehouse like any other input: `landing_budget` holds each client's
  budget per month, replaced as a whole from `ADSPEND_BUDGETS_FILE` by `adspend budgets` and on
  every `demo` and `daily` run, with a migration for DuckDB and BigQuery.
- `ADSPEND_APP__URL`: the clients and budgets come from the app's API instead of the two files,
  parsed by the same rules, and `daily` ends by reading `client_pacing` back from the warehouse
  and sending it to the app for the day it covers. The job proves itself with its service
  account's Google identity token, or with a token a local app was given.
- The app, `adspend.web`: Django 6.1 on Postgres, for the agency's clients, their ad accounts
  and monthly budgets. It keeps the pacing each daily run sends as a snapshot per day, opens an
  alert when a client goes over or under its budget's pace or has no budget, and resolves it
  when the pacing comes back or the month ends; an alert can be acknowledged with a note.
- Three roles: viewers read; account managers set budgets and handle alerts for their own
  clients; leads do that for every client and keep clients and ad accounts in the admin.
- The app's API for the job: the clients with their active accounts and the budgets out, a
  day's pacing in. It accepts a Google identity token from the listed service accounts, or the
  token a local job was given, and nothing else.
- Sign-in protections: Argon2id at OWASP's minimum cost, passwords of 15 characters or more
  that are not common, a 15-minute lockout after five failures per username and address,
  HTTPS-only cookies, HSTS and a Content Security Policy.
- Terraform for the app, behind `web = true`: a Cloud Run service that scales to zero, a job
  that migrates its database, and the `adspend-web` account, which may read the app's two
  secrets and nothing else. `clients_from_app = true` points the daily job at the app.
- The deploy workflow builds the app's image as well, runs its migrations with it and deploys
  the app before it updates and runs the daily job; the app's steps wait for their variables.
- A `web` target in the Dockerfile: gunicorn as user 10001, with the static files collected
  when the image is built. Compose runs Postgres 18 and the app in its image under the `app`
  profile, and `make db`, `make web` and `make web-up` start them.
- CI runs the app's tests against Postgres 18, the daily run against the real app under
  gunicorn, and the app's image on a read-only root after its migrations; the dependency audit
  covers the app.
- Decision record 5, and the app in the Google Cloud guide: the database at Neon, the secrets,
  the rollout and what it costs.

### Changed

- dbt reads the budgets from `landing_budget` through `stg_budgets`; the budgets seed is gone,
  and the synthetic budgets moved to `config/budgets.synthetic.csv`.
- `cli.py` only parses arguments and prints reports; the wiring, the landing steps and the dbt
  runner moved to their own modules.
- An account's id and its conversions are checked field by field, so an error names the field.
- `make check` also fails when a model changed without a migration, and `make check` and `make
  test` read `.env`, where `ADSPEND_TEST_DATABASE_URL` points the app's tests at Postgres.

### Fixed

- CI's `terraform validate` refused the provider: `init` ran with `-lockfile=readonly`, so it
  could not record the checksum of the unpacked package that later commands check. CI now lets
  `init` add that checksum and fails if anything else in the lock file changes.

## [0.3.0] - 2026-12-02

### Added

- `adspend daily`, the scheduled run: lands the latest data (synthetic or live) and then runs
  `dbt build` as of the same Kyiv day, with the warehouse settings passed on to dbt.
- Terraform for Google Cloud in `infra/`: a Cloud Run job started each morning by Cloud
  Scheduler, the BigQuery datasets and the raw bucket, Secret Manager for live mode, an image
  registry with cleanup, three service accounts with the least they need, a budget alert and an
  optional failure alert, all within the free tier.
- A deploy workflow: on a release tag it builds the image, pushes it, points the job at it by
  digest and runs the job once, with credentials from Workload Identity Federation instead of a
  key file.
- `ADSPEND_ENV_FILE`, a settings file to read instead of `.env`, and `ADSPEND_TRANSFORM_DIR`.
- CI checks the Terraform with `fmt`, `validate` and checkov, builds the Cloud Run image and
  runs the daily command in it and on DuckDB.
- Decision record 4, and a Google Cloud guide rewritten around Terraform.

### Changed

- The BigQuery landing reads its dataset before creating it, so it runs with rights on its own
  datasets only, and stops if the dataset is in another location than configured.
- The Docker image takes several extras (`EXTRAS="fakeads gcp transform-bigquery"`) and carries
  the dbt project, read-only.
- The dependency audit covers everything the images install, the BigQuery extras included.

## [0.2.0] - 2026-12-02

### Added

- Landing tables in BigQuery: free load jobs into an expiring staging table and one `MERGE`
  per account window, never streaming inserts; partitioned by day and clustered by account.
- The raw archive in a Cloud Storage bucket, in the same format as on disk, created and never
  overwritten.
- `ADSPEND_WAREHOUSE` (`duckdb` or `bigquery`) and `ADSPEND_ARCHIVE` (`local` or `gcs`), with
  Google Cloud reached through Application Default Credentials.
- A dbt project for DuckDB and BigQuery: spend in hryvnias at each day's NBU rate, a fact
  table, monthly reports per client and platform, and budget pacing from a budgets seed, with
  data tests, unit tests, a reconciliation test and a source freshness check.
- `adspend demo`, which lands synthetic data from the fake platforms run in process; `make
  demo` now needs no second terminal and ends with the pacing.
- `make transform`, a CI job that builds the models on DuckDB and compiles them for BigQuery,
  and live checks against a throwaway BigQuery dataset and the bucket.
- A Google Cloud setup guide and decision record 3.

### Changed

- Warehouse and archive failures are reported per account like platform failures, instead of
  stopping the run.

### Fixed

- `uv sync` installs Python 3.13, as the Docker image does. Without a pin, a machine with no
  Python 3.13 got the newest one (3.15), for which DuckDB has no wheel, and built DuckDB from
  source for many minutes.

## [0.1.0] - 2026-12-02

### Added

- Connectors for the Google Ads API v26 (GAQL over the REST search stream), the Meta Marketing
  API v26.0 (campaign insights with cursor paging and automatic window splitting) and the
  TikTok API for Business v1.3 (the integrated report in 30-day parts), mapped to one landing
  contract per campaign and day.
- Official hryvnia exchange rates from the National Bank of Ukraine.
- The ingest service: each account's lookback window fetched again on every run, archived
  as received, checked against the contract and replaced in one transaction. A failed
  account is reported without stopping the others.
- Retries with exponential backoff and jitter that honour the waits each platform asks for,
  and an error classification shared by the connectors.
- Google sign-in with the loopback flow and PKCE: `adspend auth google-ads`.
- Local landing tables in DuckDB with numbered migrations, and a raw archive of gzipped JSON
  Lines.
- Fake Google Ads, Meta, TikTok and NBU APIs serving deterministic synthetic data, with
  injectable throttling and server errors.
- The `adspend` command: `ingest`, `fx`, `accounts`, `totals`, `fake-ads` and `auth`.
- Checks against the real sandboxes and the NBU: `make live`.
- A Docker image and a Compose stack, and CI with lint, import rules, strict types, tests,
  branch coverage, a dependency audit and a Docker run.

[Unreleased]: https://github.com/lecorrr/adspend-platform/compare/v0.9.0...HEAD
[0.9.0]: https://github.com/lecorrr/adspend-platform/releases/tag/v0.9.0
[0.8.0]: https://github.com/lecorrr/adspend-platform/releases/tag/v0.8.0
[0.7.0]: https://github.com/lecorrr/adspend-platform/releases/tag/v0.7.0
[0.6.0]: https://github.com/lecorrr/adspend-platform/releases/tag/v0.6.0
[0.5.0]: https://github.com/lecorrr/adspend-platform/releases/tag/v0.5.0
[0.4.0]: https://github.com/lecorrr/adspend-platform/releases/tag/v0.4.0
[0.3.0]: https://github.com/lecorrr/adspend-platform/releases/tag/v0.3.0
[0.2.0]: https://github.com/lecorrr/adspend-platform/releases/tag/v0.2.0
[0.1.0]: https://github.com/lecorrr/adspend-platform/releases/tag/v0.1.0
