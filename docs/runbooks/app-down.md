# The app does not answer

**You see:** UptimeRobot's e-mail or the watchdog's issue says the app did not answer or answered
HTTP 503, Google's page "The service you requested is not available yet", or the app's own error
page.

**It means:** Cloud Run cannot start an instance of the app, or the app starts and fails on every
request. The daily job keeps landing data either way, but its pacing cannot reach the app.

## Check

Ask the app what it says:

```sh
python3 scripts/watchdog.py --url "$APP_URL" --check-only --attempts 1
```

The service, where its traffic goes, and its last revisions:

```sh
gcloud run services describe adspend-web --project="$PROJECT" --region="$REGION" --format='yaml(status.conditions,status.traffic)'
```

```sh
gcloud run revisions list --service=adspend-web --project="$PROJECT" --region="$REGION" --limit=3
```

The app's errors in the last hour, newest first:

```sh
gcloud logging read 'resource.type="cloud_run_revision" AND resource.labels.service_name="adspend-web" AND severity>=ERROR' --project="$PROJECT" --freshness=1h --limit=50 --format='value(textPayload)'
```

| What you find | Why | Fix |
| --- | --- | --- |
| Billing is not enabled, or the image cannot be read | The billing account is suspended | [billing-blocked](billing-blocked.md) |
| The revision is not ready: a secret version cannot be accessed | The version infra/secrets.tf names was disabled or destroyed | Enable it again if it was only disabled, or add a version and name it ([secrets](secrets.md)) |
| `OperationalError`: the database cannot be reached, or timeouts to Neon | Neon stopped the compute when its monthly allowance ran out, or Neon is down | Neon's console: the project's compute and usage; Neon's status page |
| Errors that began with a release | The release | [rollback](rollback.md) |
| `/healthz` answers Google's 404 | Cloud Run's front end keeps paths that end in z for itself; `/healthz` is for the local containers only | Use `/api/v1/health` |

## Done when

The check says ok, and the sign-in page loads.
