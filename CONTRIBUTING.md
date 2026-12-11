# Contributing

New here? [docs/onboarding.md](docs/onboarding.md) walks through the first day. This page is the
standard every change is held to.

## Setup

```sh
make install      # uv sync --locked: the project, the dev tools, the fake platforms and the app
make db           # Postgres 18 in Docker, for the app and its tests
make check        # what CI runs; it has to pass before a change is merged
make demo         # synthetic data, then the models
```

Copy `.env.example` to `.env` and set `ADSPEND_WEB_SECRET_KEY`; `ADSPEND_TEST_DATABASE_URL`
there already points the app's tests at `make db`. Without it they are skipped, and in CI that is
an error. When something else on the machine has port 5432, set `POSTGRES_PORT=5433` in `.env`
and change the port in its two database URLs to match.

For billing, `make erpnext-up` starts ERPNext v16 in Docker and readies its site, and `make
erpnext-test` runs the billing tests against it as well as against the fake.

## Pull requests

Nothing reaches `main` but through a pull request with every CI job green; the rulesets in
[.github/rulesets](.github/rulesets) enforce that, for the owner too, and keep release tags from
being moved or deleted.

1. Branch from an up-to-date `main`, named for what it does: `git switch -c budget-alerts-by-email`.
2. Commit in small steps (below), push, and open the pull request: `gh pr create`, or on GitHub.
   Its template's checklist is ticked before anyone is asked to review.
3. The review follows [docs/review.md](docs/review.md). When `main` moves on, the branch is brought
   level with it and the checks run again.
4. Merge with a merge commit, `gh pr merge --merge --delete-branch`, then pull `main`.

## Definition of done

A change is done when:

- `make check` passes, and CI with it, the tests against Postgres, ERPNext and n8n included;
- every rule it adds has a test that breaks it, and a fix has a test that failed before it;
- the real entry point ran once: the command, the page, the endpoint;
- README, ARCHITECTURE and the CHANGELOG's Unreleased section say what changed, and a choice that
  is expensive to reverse has a decision record ([docs/adr](docs/adr/README.md));
- anything someone would have to act on in production has a runbook
  ([docs/runbooks](docs/runbooks/README.md));
- the pull request says what could not be checked.

## Releases

Versions follow semantic versioning: new behaviour is a minor version, a fix a patch.

1. In the release's pull request, set the version in `pyproject.toml`, `src/adspend/__init__.py`
   and `transform/dbt_project.yml`, run `uv lock`, and move the CHANGELOG's Unreleased entries
   under `## [X.Y.Z] - YYYY-MM-DD`, with a one-paragraph summary on top.
2. After the merge, on an up-to-date `main`: `make tag`. It checks that the four files agree, that
   the CHANGELOG has the section, and that `main` is clean and level with GitHub, then makes the
   annotated tag `vX.Y.Z` with the section as its message.
3. `git push origin vX.Y.Z` starts the deploy, and `gh release create vX.Y.Z --notes-from-tag`
   publishes the notes.
4. Watch the deploy, `gh run watch`, then ask the app itself:
   `python3 scripts/watchdog.py --url <the app's address> --check-only`. If the release
   misbehaves, [docs/runbooks/rollback.md](docs/runbooks/rollback.md) puts the previous one back.

## When something breaks

Restore the service first, from the runbook for what you see ([docs/runbooks](docs/runbooks/README.md));
the watchdog's incident issue links the right one. Then find the cause. When people were
affected, a short blameless postmortem goes into [docs/postmortems](docs/postmortems/README.md):
what happened, how it was noticed, why, and what changes. Each action becomes a test, an alert, a
guard or a runbook line, not an intention.

## Changes

- One concern per change: a refactor and a behaviour change go in separate commits, so a
  regression points at one of them.
- A bug fix comes with a test that fails without the fix.
- New behaviour gets a line in [CHANGELOG.md](CHANGELOG.md) under "Unreleased".
- A decision that is expensive to reverse (a new dependency, a storage format, a change to
  the landing contract) gets a short record in [docs/adr](docs/adr/README.md).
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

## The app

- The app imports the pipeline's core and nothing else of it, and the pipeline never imports
  the app or Django; import-linter fails the check otherwise. What they share goes into
  `adspend.core` as a pydantic model that both sides parse with.
- A rule of a model lives in the core's model, checked in `clean()`, and where it needs no
  platform knowledge also in a named database constraint, with a test that breaks the constraint
  in the database.
- Schema changes are migrations made with `adspend-web makemigrations`; `make check` fails when
  a model changed without one, and an applied migration is never edited. The deploy migrates
  before the new revision serves, so a migration only adds what the running release does not
  use yet; a column or table is removed one release after the code stops using it.
- Every view needs `login_required` and a permission, and every change to a client goes through
  `can_manage`. Its tests cover a visitor who is not signed in, a user without the permission and
  the manager of another client, besides the happy path. The API's one public route,
  `/api/v1/health`, tells nothing of any client; a new public route is added to `PUBLIC_ROUTES`
  in `tests/web/test_api.py` on purpose, or the tests fail.
- A list page has a test that adds rows and expects no more queries than before, so a missing
  `select_related` shows up.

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
- Billing tests take the `site` fixture: the fake ERPNext always, and with `-m erpnext` a real
  one (`make erpnext-test`, and CI). A real site keeps what earlier runs made, so a test names
  its clients with `site.name()`; a fault only a fake can stage (a refused call, an answer of another shape)
  uses `fake_site()`. When the fake and ERPNext disagree, the fake is fixed to match.
- The app's tests run against real Postgres through pytest-django, which creates a `test_`
  database next to the one `ADSPEND_TEST_DATABASE_URL` names. The job's client of the app is
  tested against the app itself, through Django's ASGI handler.
- Each test runs in its own temporary directory without any `ADSPEND_` variable, so a local
  `.env` cannot change the result.

## Secrets

`.env`, `config/accounts.toml` and `data/` are ignored by git. Tokens, client secrets, refresh
tokens and ERPNext keys go there and nowhere else: not in code, tests, issues or logs. A secret that was
pushed anyway is revoked and replaced; removing it from history does not undo the leak.
