# The daily run failed, or the data is stale

**You see:** UptimeRobot's e-mail or the watchdog's issue says the data is stale, a run of
`adspend-daily` shows as failed in Cloud Run, or the app's pacing still shows the day before
yesterday.

**It means:** yesterday's pacing did not reach the app. The run did not start, failed while
landing or building the models, or could not send the pacing to the app. No data is lost: every
run lands its whole window again, 120 days in synthetic mode and each account's lookback in live
mode, so the next good run catches up.

## Check

The last runs and how they ended:

```sh
gcloud run jobs executions list --job=adspend-daily --project="$PROJECT" --region="$REGION" --limit=5
```

What the failed one says, its conditions at the end first:

```sh
gcloud run jobs executions describe <execution> --project="$PROJECT" --region="$REGION"
```

Its output, newest line first:

```sh
gcloud logging read 'resource.type="cloud_run_job" AND labels."run.googleapis.com/execution_name"="<execution>"' --project="$PROJECT" --limit=200 --format='value(textPayload)'
```

| What you find | Why | Fix |
| --- | --- | --- |
| No run at 06:17 | Cloud Scheduler did not start it: the scheduler job is paused, or its account may no longer run the job | `gcloud scheduler jobs describe adspend-daily --location="$REGION" --project="$PROJECT"`; `resume` it, or apply Terraform |
| `ContainerPermissionDenied` and no task ran | Cloud Run could not read the job's image: billing is off, or the image is gone | [billing-blocked](billing-blocked.md); for a missing image, point the job at one that exists ([rollback](rollback.md)) |
| `failed with exit code: 0 and message: Unknown error`, no output at all | Cloud Run did not start the task; seen for a while after billing came back | Wait half an hour, then run it again (below) |
| `FAIL <account>` lines, then `landing FAILED` | A platform refused, often an expired token in live mode, or answered something the connector does not expect | The line names the account and the error; a token: [secrets](secrets.md). The other accounts landed |
| `FAIL exchange rates` | The NBU did not answer. A day without its rate leaves the amount in hryvnias empty, so the fact table's not-null test fails the models too | Run it again once the NBU answers; each run fetches the recent rates again |
| `models FAILED` | A dbt model or test failed | dbt's output above it names the model and the test; fix it in a pull request |
| `FAIL pacing through <day>` | The run could not reach the app, or the app refused it | [app-down](app-down.md); a 401 or 403 means the app does not accept the job's identity, set in Terraform as `ADSPEND_WEB_API_CALLERS` |
| `FAIL alerts`, then `pacing ok, alerts FAILED` | The data is in; alert notices still wait after the run's tries, with Telegram's answer | [alerts](alerts.md). The next run tries them again |
| Exit code 2 | A configuration problem; the message names the setting | Fix it in `infra/` or in its secret |

## Fix

Fix the cause, then run it now rather than waiting for tomorrow:

```sh
gcloud run jobs execute adspend-daily --project="$PROJECT" --region="$REGION" --wait
```

## Done when

The run succeeded, and the app says the data is in:

```sh
python3 scripts/watchdog.py --url "$APP_URL" --check-only
```

The health check keeps a late answer half an hour, so it can say stale for up to 30 minutes after
the run has landed; UptimeRobot's next e-mail says when it is up again.
