# A migration failed

**You see:** the deploy stopped at "Migrate the app's database with the new image", with
`ERROR: (gcloud.run.jobs.update) The execution failed.`

**It means:** the job `adspend-web-migrate` ran `adspend-web migrate` with the new release's image
and it did not finish. The app still serves the previous release, which does not need the new
migrations. Postgres runs each migration in a transaction, so a failed one leaves nothing half
done; the ones before it stay applied, and the previous release ignores them.

## Check

```sh
gcloud run jobs executions list --job=adspend-web-migrate --project="$PROJECT" --region="$REGION" --limit=3
```

Its output, newest line first:

```sh
gcloud logging read 'resource.type="cloud_run_job" AND resource.labels.job_name="adspend-web-migrate"' --project="$PROJECT" --freshness=1h --limit=100 --format='value(textPayload)'
```

| What you find | Why | Fix |
| --- | --- | --- |
| `canceling statement due to lock timeout` | A long transaction held a lock past the migration's 5-second `lock_timeout` | Run it again. If it repeats, find the holder in Neon's SQL editor: `select pid, state, query_start, query from pg_stat_activity where state <> 'idle' order by query_start;` |
| An `IntegrityError`, or a constraint "is violated by some row" | Rows already in the database break a rule the migration adds | Fix the rows, or the migration in a new pull request; an applied migration is never edited |
| The database cannot be reached | Neon's compute is stopped or Neon is down | As in [app-down](app-down.md) |
| `failed with exit code: 0 and message: Unknown error`, no output, no task started | Cloud Run did not start the task, as after billing came back on 10 December | Wait, then run it by hand (below) |

## Run it by hand

The job already points at the new image:

```sh
gcloud run jobs execute adspend-web-migrate --project="$PROJECT" --region="$REGION" --wait
```

Its log lists `Applying <app>.<migration>... OK` for each one, and ends with
`Container called exit(0).` Then rerun the deploy's failed job; its migration step finds nothing
left to do:

```sh
gh run rerun <run id> -R lecorrr/adspend-platform --failed
```

## Done when

The migrations are applied and the deploy is green.
