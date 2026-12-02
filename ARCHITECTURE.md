# Architecture

## Modules

| Module | Owns |
| --- | --- |
| `adspend.core` | The landing contract (`CampaignDay`), accounts and their validation, money in micros, date windows, the rules every batch must pass, and the ports the service needs. No I/O. |
| `adspend.connectors` | One adapter per API: Google Ads, Meta, TikTok and the NBU, plus the Google sign-in. Each validates answers at the boundary and maps them to the contract. `http.py` holds the shared retries, exact JSON decoding and raw pages. |
| `adspend.storage` | The raw archive (gzipped JSON Lines on disk) and the landing tables (DuckDB). |
| `adspend.synthetic` | Deterministic campaigns and daily results for any account. |
| `adspend.fakeads` | The fake APIs: the real paths, JSON and error envelopes, serving the synthetic data, with failures that can be injected. |
| `adspend.ingest` | The use case: for each account fetch, archive, check and replace; for each run a report. |
| `adspend.settings` | Configuration from the environment and `.env`, validated before anything runs. |
| `adspend.cli` | The `adspend` command, and the only place that wires settings, connectors and storage together. |

import-linter enforces the layers on every check:

```
adspend.cli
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
- **DuckDB locally, BigQuery next.** The local landing tables mirror the planned BigQuery
  schema behind the `LandingSink` port. Milestone 2 adds BigQuery and Cloud Storage
  adapters for the same ports.
- **Explicit SQL migrations.** The schema is created by numbered migrations recorded in
  `schema_migrations`, not at startup with `IF NOT EXISTS`.

## Errors and retries

| Kind | Examples | What happens |
| --- | --- | --- |
| Transient | timeouts, HTTP 408, 429 and 5xx; Google `RESOURCE_EXHAUSTED`; Meta codes 1, 2, 4, 17, 32, 613 and 80000 to 80014; TikTok 40100 and 5xxxx | Retried with exponential backoff and full jitter, up to `ADSPEND_RETRY_ATTEMPTS` tries. A wait the platform asks for (Google's `retryDelay`, Meta's `x-business-use-case-usage`, `Retry-After`) is honoured; a wait over 60 s fails the account instead of stalling the run. |
| Too much data | Meta code 1 "reduce the amount of data" | The window is split in halves, up to 7 times. |
| Access | HTTP 401 and 403; Meta 10, 102, 190 and 200 to 299; TikTok 40001, 40104 and 40105; a revoked Google refresh token | Fails the account at once with the platform's message. A Google access token refused before it expires is refreshed and the call repeated once. |
| Format | anything that does not parse into the expected models | Fails the account: usually an API change, which a retry would not fix. |
| Contract | wrong currency, rows outside the window, repeated campaign days | Fails the account after archiving the raw pages; nothing is written. |

Anything else is a bug and stops the run with a traceback.

## Threat model

What we protect: the platform credentials (each can read every client's ad data, and a
Meta or Google token can do more than read if its scopes allow), and the clients' spend.

- **Credentials** live only in `.env` or the environment (Secret Manager from milestone 3).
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
- **Supply chain:** dependencies install from `uv.lock`, CI actions are pinned to commit
  SHAs, and `pip-audit` checks the runtime dependencies on every push.

## Extending

- **A new platform:** a `Platform` value, a connector implementing `CampaignSource`, its
  defaults in `DEFAULT_CONVERSIONS` and `DEFAULT_LOOKBACK_DAYS`, its id rule in
  `normalize_account_id`, an entry in `build_sources`, routes and formats in the fake, and
  tests against both.
- **A new metric:** a new migration, a field in `CampaignDay`, its mapping in each
  connector and the fake, and a test per connector.
- **Another warehouse:** an adapter for `LandingSink` and one for `RawArchive`; nothing
  else changes.

## Operations

- Re-running a window is always safe. For a backfill, give `--since` and `--until`: Meta
  splits long windows itself and TikTok is asked in 30-day parts.
- The archive layout is `data/raw/<platform>/<account>/<start>_<end>/<run id>.jsonl.gz`;
  run ids sort by start time.
- Exit codes: 0 when everything loaded, 1 when an account or the rates failed (each is
  listed), 2 for a configuration problem.
