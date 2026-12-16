# Restoring the app's database

**When:** data in the app was deleted or changed by mistake: a client removed, budgets
overwritten by a bad import, rows a migration damaged. Not for an app that does not answer
([app-down](app-down.md)) or a release that misbehaves ([rollback](rollback.md)).

Neon keeps every change to the database for a window, six hours on the free plan, and can turn
the production branch back to any moment inside it. What was written after that moment is not
lost: Neon keeps it in a backup branch. Damage found after the window cannot be undone this way
([tech debt](../tech-debt.md)).

## Find the moment

The last minute before the damage, in UTC: from the person who saw it, from the admin's **Recent
actions**, or from the deploy's time when a migration did it. Pick it a little early rather than
late; what is lost by going too far back is in the backup branch.

## Look before you restore

In Neon's console, in the project `adspend`, open **Backup & restore**, choose the moment and
click **Restore**, then **Preview data** in the dialog. It shows the tables as they were then,
read-only, and runs queries against that moment:

```sql
SELECT count(*) FROM clients_client;
```

## Restore

Click **Restore** in the preview. Neon saves the branch as it is now under the name
`production_old_<time>` and turns production back to the moment, in a few seconds. The app's
connection string stays the same: its open connections drop, and the next request connects
again.

## Done when

`python3 scripts/watchdog.py --url "$APP_URL" --check-only` answers ok, and the app's pages show
the data as it was.

## Then

- What people entered after the moment is in the backup branch. Read it in the console's SQL
  editor with that branch selected, and enter it again in the app.
- Delete the backup branch, on the **Branches** page, once nothing more is needed from it and
  within a week: the free plan allows ten branches.
- Write the [postmortem](../postmortems/README.md).

## The drill

Once a quarter, at the cost review in January, April, July and October, and after any change to
how the database is set up. `make restore-drill` reads every table of production in one
snapshot, asks Neon's API for a branch of production as it was at that moment, and checks that
the branch has the same tables and the same rows, the migrations among them. It times each step
and deletes the branch. Production is only read, and the branch's compute runs a minute or two
of the free 100 hours.

1. A key for Neon's API: in Neon's console, **Account settings**, **API keys**. Where the
   account has **Organization settings**, a key scoped to the project there is the safer choice:
   it cannot delete the project. Keep the key in a password manager, not in `.env`.
2. The project's ID in `.env` as `NEON_PROJECT_ID`, from the project's **Settings** page.
3. Give the key to this shell without it reaching the history, then run the drill:

   ```sh
   read -rs NEON_API_KEY && export NEON_API_KEY
   ```

   ```sh
   make restore-drill
   ```

It exits with 0 when the copy matches production. With 1, its lines name each table that
differs, which is an incident: a restore would not bring back what is lost. With 2, it could not
run and says why; a branch it could not delete is named, for the **Branches** page. After the
drill, `unset NEON_API_KEY`, and add its numbers to the log below in a pull request.

| Date | Tables, rows | Branch ready | Data read | Result |
| --- | --- | --- | --- | --- |
