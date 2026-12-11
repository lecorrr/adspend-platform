# Your first day

This gets a new developer from a clean machine to a first merged pull request. It takes a day; the
first two hours are setup, the rest is reading and one small change. Ask in the team's chat at
any point; nothing here is meant to be worked out alone.

## What this is

A marketing agency buys ads on Google Ads, Meta and TikTok for its clients. Every morning a job
lands the day's spend and results in BigQuery, dbt turns them into reports and budget pacing, and
a Django app shows the pacing and alerts to the account managers. Billing turns a settled month
into invoices in ERPNext, and an assistant answers questions about the data. The
[README](../README.md) is the tour; [ARCHITECTURE.md](../ARCHITECTURE.md) is the map, with a table
of every module and what it may import.

## Setup

You need Linux or macOS, [uv](https://docs.astral.sh/uv/), Docker with Compose, `make`, `git` and
the [GitHub CLI](https://cli.github.com/). Then, in a clone of the repository:

```sh
cp .env.example .env
```

Set `ADSPEND_WEB_SECRET_KEY` in `.env` to 50 random characters
(`python3 -c 'import secrets; print(secrets.token_urlsafe(50))'`). If something on the machine
already uses port 5432, set `POSTGRES_PORT=5433` there too and change 5432 to 5433 in its two
database URLs.

```sh
make install
```

```sh
make db
```

```sh
make check
```

`make check` is what CI runs: formatting, lint, import rules, strict types, missing migrations and
the tests with coverage. It passes on a clean clone; if it does not on yours, that is the first
thing to fix together, not to work around.

```sh
make demo
```

Start the app with the demo clients on http://127.0.0.1:8000; it brings its database up to date
first:

```sh
make web
```

Then, in a second terminal, make yourself a sign-in with every permission:

```sh
uv run adspend-web createsuperuser
```

## Where things are

| Folder | What is in it |
| --- | --- |
| `src/adspend/core` | The rules, with no I/O: the landing contract, money in micros, accounts, budgets, pacing, billing statements |
| `src/adspend/connectors`, `storage` | One adapter per outside system: the ad platforms, the NBU, BigQuery, Cloud Storage, ERPNext, the app's API |
| `src/adspend/web` | The Django app: clients, pacing and alerts, the API, the assistant's page |
| `src/adspend/assistant` | The assistant's loop around Gemini and the warehouse's MCP tools |
| `transform/` | The dbt models, for DuckDB here and BigQuery in the cloud |
| `infra/` | Terraform for everything on Google Cloud |
| `tests/` | The tests, with fakes for every outside system |
| `docs/` | Setup guides, [decision records](adr/README.md), [runbooks](runbooks/README.md), [postmortems](postmortems/README.md) |

## How we work

- [CONTRIBUTING.md](../CONTRIBUTING.md) is the standard: the rules per area, the definition of
  done, how releases are made.
- Every change goes through a pull request with green checks; [docs/review.md](review.md) is how
  reviews go and what they look at first.
- A choice that is expensive to reverse gets a [decision record](adr/README.md). Read 1, 4, 5 and
  9 on the first day; they explain most of the shape of the code.
- When something breaks in production, the [runbooks](runbooks/README.md) say what to do, and the
  watchdog's incident issue links the right one.

## Planning and estimates

Work starts from an issue made with one of the forms, and each issue gets a size when it is
triaged:

| Size | Means |
| --- | --- |
| S | Up to half a day, tests and docs included |
| M | Up to two days |
| L | Up to a week |
| XL | More than a week: split it into issues of L or less before starting |

Sizes are for planning a release, not for judging anyone. When an issue turns out bigger than its
size, say so in the issue the day you notice, and split what is left.

## Your first change

Pick an issue labelled `good first issue`, or one of these, each an S:

- Run every **Check** command of one [runbook](runbooks/README.md) you can run locally, and fix
  whatever the page gets wrong or leaves out.
- Find a rule in `src/adspend/core` and plant a bug in it: change a comparison or a constant. If
  no test fails, that is a missing test; write it.
- Take an item from the [tech debt register](tech-debt.md) marked S.

Open the pull request early, as a draft, and ask for a review when its checklist is ticked. The
first one is reviewed together on a call.

## Words used here

| Word | Means |
| --- | --- |
| Landing | Writing the platforms' rows, unchanged in meaning, into the landing tables |
| Window | The days a run lands again; every run replaces its whole window, so a run can be repeated safely |
| Micros | Money as an integer, millionths of a currency unit; never a float |
| Pacing | Spend through the last complete day against the budget's share for the days gone |
| Through day | The last complete day a set of data covers |
| Settled month | A month the warehouse covers three days past its end; only then is it billed |
| Notice | A record of an alert opening or resolving, kept in the same transaction, which the relay sends to n8n |
| Eval set | The questions the assistant is measured on, with answers graded by code |
