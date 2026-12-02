# adspend-platform

[![CI](https://github.com/lecorrr/adspend-platform/actions/workflows/ci.yml/badge.svg)](https://github.com/lecorrr/adspend-platform/actions/workflows/ci.yml)

Daily ad spend and results from Google Ads, Meta and TikTok in one place, for an agency that
runs many clients' ad accounts. Connectors fetch each account's campaigns by day, keep every
response as received, check the batch against one landing contract and replace the account's
recent days in a single transaction, so a run can be repeated at any time and conversions that
arrive late are picked up.

This is the first milestone of a platform planned on Google Cloud: a BigQuery warehouse
modelled with dbt, Terraform, a Django app for budget pacing, billing in ERPNext and an
assistant with MCP tools. The [roadmap](#roadmap) says what is built and what comes next.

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
- Raw responses archived as gzipped JSON Lines, so a window can be parsed again without
  calling the platform.
- A local fake of all four APIs with deterministic synthetic data, because sandbox ad
  accounts report no metrics. It can inject throttling and server errors.
- Checks against the real sandboxes with `make live`.

## How it works

```mermaid
flowchart LR
    accounts[accounts.toml] --> ingest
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
    ingest --> raw[(Raw archive)]
    ingest --> checks{Landing contract}
    checks --> landing[(Landing tables)]
```

For each account the ingest service asks the platform for the account's currency and checks
it against the configuration, fetches the campaign results per day, archives the raw pages,
checks the rows (this account, inside the window, one currency, each campaign and day once)
and replaces the window. [ARCHITECTURE.md](ARCHITECTURE.md) covers the modules, the landing
contract, the decisions and the threat model.

## Quick start

Needs Python 3.13 and [uv](https://docs.astral.sh/uv/).

```sh
make install
make fake-ads     # in one terminal: the fake platforms on 127.0.0.1:8070
make demo         # in another: 90 days for 8 accounts, the exchange rates, then the totals
```

With Docker instead: `make up`. The totals look like this (the synthetic data follows the
calendar, so the numbers change from day to day):

```
google_ads:5551230001              UAH     270 rows  2026-09-04..2026-12-02  spend       900,712.68
google_ads:5551230002              EUR     180 rows  2026-09-04..2026-12-02  spend        21,689.70
meta:1023456789012341              UAH     180 rows  2026-09-04..2026-12-02  spend       657,296.87
tiktok:7301234567890123453         USD     270 rows  2026-09-04..2026-12-02  spend        12,622.95
```

The data lands in `data/landing.duckdb`, which any DuckDB client can query; the raw
responses are under `data/raw/`.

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
```

`conversions` names the Meta action types or TikTok metrics that count as conversions and
as their value; Google Ads uses the conversion actions set as primary in the account.

## Commands

| Command | What it does |
| --- | --- |
| `adspend ingest` | Fetches every account's lookback window into the landing tables. `--platform`, `--client`, `--days N` or `--since` and `--until` narrow it. |
| `adspend fx` | Fetches the NBU rates for the accounts' currencies, USD and EUR. |
| `adspend accounts` | Checks each account against its platform: access, currency, time zone. |
| `adspend totals` | Rows, days and spend per account in the landing tables. |
| `adspend fake-ads` | Serves the fake platforms. `--failure-rate 0.2` throttles a fifth of the requests. |
| `adspend auth google-ads` | Signs in to Google once and prints the refresh token for `.env`. |

`ingest` and `fx` exit with 1 when an account or the rates failed, and with 2 when the
configuration is wrong; the message names the file or the variable.

## Sandboxes and live mode

[docs/setup/accounts.md](docs/setup/accounts.md) walks through the Google Ads test accounts,
the Meta sandbox ad account and the TikTok sandbox, and where each value in `.env` comes from.
Then:

```sh
cp .env.example .env              # set ADSPEND_MODE=live and the credentials
cp config/accounts.example.toml config/accounts.toml
uv run adspend accounts           # every account should print ok
make live                         # the checks against the real APIs
```

## Configuration

Settings come from the environment or `.env` ([.env.example](.env.example) lists them all).

| Variable | Default | Meaning |
| --- | --- | --- |
| `ADSPEND_MODE` | `synthetic` | `synthetic` uses the fake platforms; `live` calls the real APIs. |
| `ADSPEND_ACCOUNTS_FILE` | `config/accounts.synthetic.toml` | The clients and accounts. |
| `ADSPEND_DATA_DIR` | `data` | Landing tables and raw archive. |
| `ADSPEND_FAKE_ADS_URL` | `http://127.0.0.1:8070` | The fake platforms, in synthetic mode. |
| `ADSPEND_CONCURRENCY` | `4` | Accounts fetched at the same time. |
| `ADSPEND_RETRY_ATTEMPTS` | `5` | Tries per request for transient errors. |
| `ADSPEND_HTTP_TIMEOUT_S` | `60` | Timeout per request. |

## Development

```sh
make check        # format, lint, import rules, strict types, tests with branch coverage
```

The core has no I/O, and import-linter keeps it that way: connectors, storage and the fake
platforms are adapters, and only the CLI wires them together. The tests run every connector
against the fake platforms in process and against canned answers for the failures the fake
does not produce; one test ingests 45 days for all 8 accounts and checks that every micro of
spend lands. Each rule was checked by planting a bug and watching a test fail.
[CONTRIBUTING.md](CONTRIBUTING.md) has the conventions.

## Roadmap

| Milestone | Scope | Status |
| --- | --- | --- |
| 1 | Connectors, fake platforms, local landing tables, CI | Done in 0.1.0 |
| 2 | BigQuery landing tables and dbt models: spend in UAH, daily pacing, client reports | Next |
| 3 | Terraform for Google Cloud: BigQuery, Cloud Run jobs, Scheduler, Secret Manager, budget alerts | Planned |
| 4 | Django app on Cloud Run: clients, budgets, pacing alerts | Planned |
| 5 | Monthly billing in ERPNext from the warehouse | Planned |
| 6 | An assistant with an MCP server over the warehouse, n8n alerts, evaluations | Planned |
| 7 | Team standards: decision records, review checklists, runbooks | Planned |

Everything is planned to run within the Google Cloud free tier.

## License

[MIT](LICENSE)
