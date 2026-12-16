# Runbooks

One page per thing that can go wrong, each in the same order: what you see, what it means, what
to check, the fix, and how to know it worked. Restore the service first and find the cause after.
A page that was wrong, or missed the case you met, is fixed in a pull request the same week.

## Before you start

The commands use three variables; set them once in the terminal, in the repository's folder:

```sh
export PROJECT=<project-id> REGION=us-central1
```

```sh
export APP_URL="$(terraform -chdir=infra output -raw web_url)"
```

`gcloud` signs in as someone who may change the project, the owner so far: `gcloud auth login`.

## What you see

| You see | Start with |
| --- | --- |
| UptimeRobot e-mails that the health check is down: open `$APP_URL/api/v1/health` | `"status": "stale"`: [daily-run-failed](daily-run-failed.md); no answer or HTTP 5xx: [app-down](app-down.md) |
| The watchdog's issue says the data is stale, or a run of `adspend-daily` failed | [daily-run-failed](daily-run-failed.md) |
| The watchdog's issue says the app did not answer or answered HTTP 5xx | [app-down](app-down.md) |
| Google Cloud says billing is not enabled, or `ContainerPermissionDenied` | [billing-blocked](billing-blocked.md) |
| The Deploy workflow failed | [deploy-failed](deploy-failed.md) |
| The deploy failed at "Migrate the app's database" | [migration-failed](migration-failed.md) |
| A release misbehaves and has to go back | [rollback](rollback.md) |
| Data in the app was deleted or changed by mistake, or the quarter's restore drill is due | [restore](restore.md) |
| A token, key or password may have leaked, or expires | [secrets](secrets.md) |
| Alerts do not reach Telegram | [alerts](alerts.md) |
| The assistant does not answer | [assistant](assistant.md) |
| ERPNext billing failed or its invoices look wrong | [erpnext-billing](erpnext-billing.md) |
| The first working day of the month | [cost-review](cost-review.md) |

## The uptime monitor

[UptimeRobot](https://uptimerobot.com)'s free plan reads `$APP_URL/api/v1/health` every five
minutes, from outside both Google Cloud and GitHub, and e-mails when the answer lacks
`"status": "ok"`: the app does not answer, answers an error, or says the data is stale. It is the
morning alert; the [watchdog](#the-watchdog) keeps the incident issue
([decision record 10](../adr/0010-an-uptime-monitor-for-the-morning-alert.md)). It is set up once,
in UptimeRobot's dashboard:

1. Sign up with the e-mail address that should get the alerts. The free plan needs no card.
2. Add a monitor of the type Keyword, with the URL `$APP_URL/api/v1/health`, the keyword
   `"status": "ok"`, an alert when the keyword does not exist, and checks every five minutes.
3. Keep the e-mail contact on the monitor, and save it.

- The app reads its database for this only when the answer may have changed: every six hours
  while the pacing is in time, every half hour while it is late, and when the due date moves on
  at 07:30. Each read keeps Neon's compute up about five minutes, a few of its 100 free hours a
  month. A database that stops between two reads shows here at the next read; the pages show it
  at once.
- Pause the monitor in its dashboard during planned work, and resume it after.

## The watchdog

[.github/workflows/watchdog.yml](../../.github/workflows/watchdog.yml) reads the app's
`/api/v1/health` every morning at 05:47 UTC, 07:47 in Kyiv in winter and 08:47 in summer, and again
two hours later, because GitHub may start a scheduled run late or drop it when it is busy. When the
app does not answer, or yesterday's pacing is not in by 07:30 in Kyiv, the run fails, so GitHub
e-mails the person who last changed its schedule, and it opens an issue labelled `incident` and
`watchdog` that links the page to start from. While the problem lasts each run comments on the same
issue, and the first healthy run closes it. From 12 to 15 December GitHub started it 14 to 20
hours late, so the [uptime monitor](#the-uptime-monitor) gives the alert, and the watchdog's issue
follows when GitHub runs it.

- Ask the app now: `python3 scripts/watchdog.py --url "$APP_URL" --check-only`.
- Run the watchdog now, which also closes a fixed incident:
  `gh workflow run watchdog.yml -R lecorrr/adspend-platform`.
- It is skipped until the repository variable `GCP_WEB_URL` exists:
  `gh variable set GCP_WEB_URL --body "$APP_URL" -R lecorrr/adspend-platform`.
- A run that ends with exit code 2 means the watchdog itself failed, mostly because `gh` refused;
  its log says why and what it had found.
- GitHub stops scheduled workflows in a public repository after 60 days without activity, and
  e-mails before it does. Turn it back on with `gh workflow enable watchdog.yml -R lecorrr/adspend-platform`.

## During an incident

1. Say in the issue that you are on it, so nobody starts the same work twice. Found it yourself?
   Open one with the incident form.
2. Follow the page for what you see, and write in the issue what you checked and did, with times.
3. The watchdog closes its issue on its first healthy run; run it by hand to close it sooner.
4. When people were affected, write a postmortem: [docs/postmortems](../postmortems/README.md).
