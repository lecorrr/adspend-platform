# ERPNext billing failed or looks wrong

**You see:** `adspend bill` printed `FAIL` for a client or exited with 1, or an invoice in ERPNext
does not match the month's spend.

**It means:** billing is safe to run again at any time: it finds each month's invoice by its billing
key and never makes a second one. What it printed says what it did per client.

## Check

Run it again without writing anything, to see each statement and what the run would do:

```sh
uv run adspend bill --dry-run
```

| It says | Why | Fix |
| --- | --- | --- |
| The month is not settled yet, and when it will be | The warehouse does not cover three days past the month's end (`ADSPEND_BILLING__SETTLE_DAYS`) | Wait for that day's daily run, or check that the runs succeed ([daily-run-failed](daily-run-failed.md)) |
| `FAIL` with HTTP 401 | The billing user's key is wrong, replaced or disabled | `adspend erpnext setup --new-key` with the administrator's key |
| `FAIL` with HTTP 403 | The billing role lacks a right | `adspend erpnext setup` again |
| `NOTE differs` | The spend changed after the invoice was submitted, or someone changed the invoice | Settle the difference in ERPNext with a credit note or an amended invoice |
| `NOTE edited` | Someone saved the draft by hand; the run leaves it as they made it | Check it in ERPNext |

The other messages, and what each kind of invoice gets, are in
[docs/setup/erpnext.md](../setup/erpnext.md), "What a run does" and "When something is off".

## Done when

`adspend bill` prints no `FAIL`, and the month's drafts match the statements of `--dry-run`.
