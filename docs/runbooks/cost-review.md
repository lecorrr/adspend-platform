# The monthly cost review

**When:** the first working day of each month, and whenever the budget's e-mail arrives.

**Why:** everything is meant to fit the free tiers ([docs/setup/google-cloud.md](../setup/google-cloud.md),
"What it costs"), and use creeps up unnoticed: images grow, queries widen, old secret versions stay
active, and a payment card expires.

## Look at

1. **Last month's bill.** In the console, Billing, Reports: last month, grouped by service, with
   credits excluded so that a free-tier credit hides nothing. Every line above zero is explained in
   the month's note.
2. **Artifact Registry**, against its free 0.5 GB. `gcloud` prints the size as a line of its
   own, `Repository Size`, and not as a field that `--format` can pick:

   ```sh
   gcloud artifacts repositories describe adspend --location="$REGION" --project="$PROJECT" 2>&1 | grep 'Repository Size'
   ```

   The two versions of each image that the registry keeps come to about 0.7 GB. More than two of
   an image a day after the last release means its cleanup is not working:

   ```sh
   gcloud artifacts docker images list "$REGION-docker.pkg.dev/$PROJECT/adspend" --format='value(package)' | sort | uniq -c
   ```

3. **BigQuery**, the bytes billed by the last 30 days' queries, against the free 1 TiB a month:

   ```sh
   bq query --project_id="$PROJECT" --use_legacy_sql=false 'SELECT ROUND(SUM(total_bytes_billed) / POW(1024, 3), 1) AS gib_billed FROM `region-us`.INFORMATION_SCHEMA.JOBS WHERE creation_time > TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 30 DAY)'
   ```

4. **Secret Manager**, the active versions, against the free six:

   ```sh
   gcloud secrets list --project="$PROJECT" --format='value(name)' | while read -r name; do gcloud secrets versions list "$name" --project="$PROJECT" --filter='state=ENABLED' --format="value(name.basename())" | sed "s/^/$name /"; done
   ```

5. **Neon**, in its console: the month's compute hours and the storage, against 100 hours and
   1 GB. When an allowance runs out, Neon stops the database rather than charging.
6. **The payment method.** Its expiry date, and that a backup method is set: an expired card
   stops the whole project even when nothing is owed
   ([postmortem](../postmortems/2026-12-10-billing-account-suspended.md)).
7. **The restore drill**, in January, April, July and October: `make restore-drill`, as
   [restore](restore.md) says, and its numbers in the log there.

## When something grows

Note it in the [tech debt register](../tech-debt.md) with what it costs and the fix: destroy old
secret versions ([secrets](secrets.md)), keep fewer images, slim the job's image, or narrow a query
that reads more than it needs. A line above zero that cannot be explained is an incident: open an
issue with the incident form.
