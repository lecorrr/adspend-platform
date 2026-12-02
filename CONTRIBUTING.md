# Contributing

## Setup

```sh
make install      # uv sync --locked: the project, the dev tools and the fake platforms
make check        # what CI runs; it has to pass before a change is merged
make demo         # synthetic data, then the models
```

## Changes

- One concern per change: a refactor and a behaviour change go in separate commits, so a
  regression points at one of them.
- A bug fix comes with a test that fails without the fix.
- New behaviour gets a line in [CHANGELOG.md](CHANGELOG.md) under "Unreleased".
- A decision that is expensive to reverse (a new dependency, a storage format, a change to
  the landing contract) gets a short record in [docs/adr](docs/adr).
- Commit messages say what changed and why, in the imperative: "Split Meta windows that are
  too large".

## Code

- The core stays free of I/O; import-linter fails the check otherwise. A new external
  system gets an adapter behind a port in `adspend.core.ports`.
- Answers from the platforms are parsed into models at the boundary. Anything that does not
  fit is a `ResponseShapeError` naming the account and the field.
- Money is integer micros. Never a float.
- Errors raised on purpose are `AdspendError` subclasses with a message a person can act
  on. Anything else is a bug and should crash.
- The schema changes only through a new migration in `storage/duckdb_landing.py`; an
  applied migration is never edited.

## Models

- A model's SQL must run on DuckDB and BigQuery. Dates go through the macros in
  `transform/macros/dates.sql`, money through `micros_to_units`; anything else that differs
  between the engines gets a dispatched macro, not an `if` in the model.
- Facts hold additive measures; ratios and rounding live in the reports, defined once in
  `report_metrics`.
- Every model has its keys tested, and logic beyond a sum has a dbt unit test.

## Infrastructure

- Every change to Google Cloud goes through `infra/`; nothing is changed by hand in the console,
  except the state bucket and the secret values the setup guide describes.
- `terraform fmt`, `validate` and checkov must pass. A checkov finding that does not apply is
  skipped in the resource with a `checkov:skip` comment that says why.
- A new permission goes to one identity, on the narrowest resource that works, in `iam.tf`.
- Secret values never go through Terraform; a new secret is created empty and filled with
  `gcloud secrets versions add` from a file.
- A provider upgrade updates `.terraform.lock.hcl` in the same commit.

## Tests

- One test per rule, parametrized over its bad inputs.
- Connectors are tested against the fake platforms in process (`http` fixture) and against
  canned answers for failures the fake does not produce (`mock_http`). Tests never call a
  real API, never sleep and never depend on the clock: `Sleeps` and `Clock` stand in.
- Checks that call real sandboxes are marked `live` and run only with `make live`.
- Each test runs in its own temporary directory without any `ADSPEND_` variable, so a local
  `.env` cannot change the result.

## Secrets

`.env` and `config/accounts.toml` are ignored by git. Tokens, client secrets and refresh
tokens go there and nowhere else: not in code, tests, issues or logs. A secret that was
pushed anyway is revoked and replaced; removing it from history does not undo the leak.
