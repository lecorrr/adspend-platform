# 5. A Django app on Cloud Run with Postgres at Neon, which the job talks to over HTTP

Date: 2026-12-03. Status: accepted.

## Context

The clients, their ad accounts and their monthly budgets lived in a TOML file and a CSV in the
repository, so only someone with commit rights could change a budget, and the pacing the models
computed every morning reached nobody unless they queried BigQuery. Account managers need a
place to keep that reference data and to see, the morning it happens, which clients spend ahead
of or behind their budget. The app has to cost nothing at the agency's size, run next to the
pipeline, and keep the two apart: neither should have to be deployed, tested or understood as
part of the other.

## Decision

- **Django.** Users, sessions, permissions, password hashing, CSRF protection, an admin for
  the reference data and migrations come with it, which is most of an internal tool, and since
  6.0 it sets a Content Security Policy itself. The pages are server-rendered templates without
  JavaScript.
- **Postgres at Neon's free plan, not Cloud SQL.** The smallest Cloud SQL instance runs all the
  time for about $9 a month. Neon's free plan costs nothing: 1 GB of storage and 100 compute
  hours a month, with the compute stopped after five minutes without a query. The app is used
  for minutes a day and the job calls it three times, so the allowance is far away. Nothing
  outside one secret names Neon: the app needs standard Postgres (array columns, partial unique
  indexes, CHECK constraints, advisory locks), and moving means a dump and a new URL.
- **A Cloud Run service billed per request.** It scales to zero, and at most two instances keep
  the database connections few. The service is public, because Django signs people in; the
  invoker check is switched off instead of granting the invoker role to everyone. A Google
  sign-in in front, through Identity-Aware Proxy, is free on Cloud Run and can be added later,
  but it would tie every user to a Google account.
- **The app owns the clients and budgets; the warehouse owns the spend.** The daily job asks the
  app for the clients with their active accounts and for the budgets, checks them by the same
  rules as the files (the pydantic models in `adspend.core` serve both), lands them, builds the
  models, and sends the app the day's pacing. The app never reads the warehouse and dbt never
  reads the app's database. With `ADSPEND_APP__URL` unset the pipeline runs from the files as
  before.
- **Google identity tokens instead of a shared secret.** On Cloud Run the job asks the metadata
  server for an identity token for the app's address. The app checks Google's signature, that
  the audience is its own address and that the token names a verified account from its list, the
  job's. No key or password exists to leak or rotate. A local app accepts a static token of 32
  characters or more instead, compared in constant time; it is never set on Cloud Run.
- **Alerts are state that the newest day moves.** A day's pacing is stored as one snapshot per
  client. Only the newest day opens and resolves alerts; the same day sent again, or an older
  day sent late, changes nothing else, so the job can be repeated at any time. One alert per
  client, month and kind is active at a time, a partial unique index makes sure of it, and an
  alert resolves itself with a reason once the pacing no longer bears it out.
- **Migrations before the switch.** The deploy runs the new image's migrations as a Cloud Run
  job and only then deploys the service. A migration adds what the running revision does not
  use yet and removes only what the previous release stopped using, so the old revision keeps
  working until the switch and going back to it stays possible.

## Consequences

- While the job takes its clients from the app (`clients_from_app`), a day the app cannot answer
  is a failed landing; the next run repeats it, and turning the variable off brings back the
  files.
- The first request after a quiet spell waits for a Cloud Run instance and Neon's compute to
  start, a few seconds. Neon's nearest region to `us-central1` is AWS in Ohio, so every query
  crosses between providers; pages make a handful of queries, the dashboard eight.
- The app's tests need Postgres. CI runs Postgres 18 as a service container and fails if the
  tests would be skipped; locally `make db` starts it in Docker.
- Sign-in is a password: Argon2id, 15 characters or more, a lockout after five failures. There is
  no second factor yet; Identity-Aware Proxy or passkeys are the ways to add one.
