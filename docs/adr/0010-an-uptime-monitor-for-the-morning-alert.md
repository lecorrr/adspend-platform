# 10. An uptime monitor outside GitHub and Google Cloud gives the morning alert

Date: 2026-12-16. Status: accepted.

## Context

[Decision record 9](0009-pull-requests-runbooks-and-a-watchdog.md) made a GitHub workflow the
morning check: at 05:47 UTC it reads `/api/v1/health`, and when the app does not answer or
yesterday's pacing is late, it fails, so GitHub e-mails its owner, and it opens an incident issue.
From 12 to 15 December GitHub started each of its scheduled runs between 14 and 20 hours late, in
the evening or the following night, so a check meant to warn by 08:00 warned the next night.
GitHub documents that scheduled workflows can be delayed when Actions is busy and that queued
runs may be dropped, and other repositories reported delays of many hours in the same weeks. A
second run two hours later does not help when every run is that late. Runs started by hand begin
at once.

## Decision

- **An uptime monitor at UptimeRobot** reads `/api/v1/health` every five minutes and e-mails
  when the answer lacks `"status": "ok"`: the app does not answer, answers an error, or says the
  data is stale. It runs outside both Google Cloud and GitHub, needs no token because the route
  is public, and its free plan costs nothing. It is set up by hand in UptimeRobot's dashboard, as
  the [runbooks](../runbooks/README.md#the-uptime-monitor) describe.
- **The health check keeps its answer.** Each read of the database wakes Neon's compute, which
  then runs five more minutes, and Neon's free plan has 100 compute hours a month: a read every
  five minutes would keep it awake and use the hours up in about four days, after which Neon
  stops the database and the app with it. The app keeps the newest pacing day it read for six
  hours while it is in time, for half an hour while it is late, and reads it again when the due
  date moves on at 07:30.
- **The watchdog stays**, for the incident issue and the runbook it links. Its lateness now only
  delays the issue, not the alert.

## Alternatives

- An outside scheduler, cron-job.org or a Cloudflare Worker, starting the watchdog through
  `workflow_dispatch` at 07:47. The issue would open on time, but a token able to start the
  repository's workflows would be kept by a third party.
- Cloud Scheduler, or Cloud Monitoring's uptime checks. They belong to the project they watch,
  so a suspended billing account, as on 10 December, may silence them with it, and Cloud
  Monitoring's alerting policies are charged.
- Leaving the watchdog as the only check. A morning alert that comes the next night is not one.

## Consequences

- The alert goes to the e-mail address of the UptimeRobot account, one person's, not a team's,
  and the free plan is for non-commercial use, which this demo is. The
  [tech debt register](../tech-debt.md) tracks both.
- Between two reads the health check trusts its last answer: a database that stops shows there
  at the next read, within six hours, and on the app's pages at once.
- On one Cloud Run instance with gunicorn's two workers, the health check reads the database
  about ten times a day at most, each keeping Neon's compute up about five minutes: some 25 of
  the free plan's 100 hours a month at worst, with the app's own use on top.
- The monitor keeps an instance of the app warm, so the first page of a quiet morning no longer
  waits for Cloud Run to start one; Cloud Run bills only the time spent answering.
