# Decision records

A decision record is written when a choice is expensive to reverse: a new dependency or service,
a storage format, a contract between parts, where something runs, or a process everyone follows.
It says what the situation was, what was decided, what else was considered and what follows, so
that the next person can tell whether the reasons still hold before changing it.

## Writing one

1. Copy [template.md](template.md) to `NNNN-what-was-decided.md` with the next number.
2. Write it in the pull request that makes the change. It starts as `proposed` and becomes
   `accepted` when the pull request is merged.
3. A record is never rewritten to say something else. A decision that changes gets a new record,
   and the old one becomes `superseded by N`; one that no longer applies becomes `deprecated`,
   with a sentence on why.

`tests/test_docs.py` checks that every record is listed here with the status and date it states.

## Records

| # | Decision | Status | Date |
| --- | --- | --- | --- |
| 1 | [One landing contract, and windows replaced on every run](0001-landing-contract-and-window-replacement.md) | accepted | 2026-12-02 |
| 2 | [Fake platforms for volume, sandboxes for formats](0002-fake-platforms-for-volume.md) | accepted | 2026-12-02 |
| 3 | [BigQuery with dbt, and the same models on DuckDB](0003-bigquery-and-dbt.md) | accepted | 2026-12-02 |
| 4 | [A Cloud Run job, Terraform, and deploys without keys](0004-cloud-run-job-terraform-keyless-deploys.md) | accepted | 2026-12-02 |
| 5 | [A Django app on Cloud Run with Postgres at Neon, which the job talks to over HTTP](0005-django-app-on-neon-and-the-job-api.md) | accepted | 2026-12-03 |
| 6 | [Monthly billing in ERPNext, as drafts from settled months](0006-billing-in-erpnext-as-drafts.md) | accepted | 2026-12-04 |
| 7 | [An assistant that reads the warehouse through MCP, measured by evals](0007-assistant-through-mcp-measured-by-evals.md) | accepted | 2026-12-04 |
| 8 | [Alerts to Telegram through n8n, from an outbox in the app](0008-alerts-to-telegram-through-n8n.md) | accepted | 2026-12-04 |
| 9 | [Changes through pull requests, runbooks for failures, and a watchdog outside Google Cloud](0009-pull-requests-runbooks-and-a-watchdog.md) | accepted | 2026-12-11 |
| 10 | [An uptime monitor outside GitHub and Google Cloud gives the morning alert](0010-an-uptime-monitor-for-the-morning-alert.md) | accepted | 2026-12-16 |
| 11 | [The cloud app's alerts go straight to Telegram, delivered at the daily run's request](0011-cloud-alerts-straight-to-telegram.md) | accepted | 2026-12-16 |
