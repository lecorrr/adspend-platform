# Changelog

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project
uses [semantic versioning](https://semver.org/).

## [Unreleased]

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

[0.1.0]: https://github.com/lecorrr/adspend-platform/releases/tag/v0.1.0
