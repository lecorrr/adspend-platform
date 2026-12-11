# Postmortems

A postmortem is written within a week of any incident in which people could not work, data was
late, wrong or lost, or money was spent unexpectedly. It is blameless: it describes what the
system and its process allowed, because the next person in the same place would have done the
same. Its value is in the actions, and each one becomes a test, an alert, a guard or a runbook
line, with someone who does it.

## Writing one

A file named `YYYY-MM-DD-what-happened.md`, with these parts:

1. **Summary:** three or four sentences that someone who reads nothing else understands.
2. **Impact:** who was affected, for how long, what it cost, in numbers.
3. **Timeline:** times with their zone, from the first cause to the all-clear, including when it
   was noticed and how.
4. **Why:** the causes, the gaps that let them through, and what slowed the fix.
5. **What went well:** what limited the damage, so that it is kept.
6. **Actions:** each with its kind (alert, guard, test, runbook, process) and its status.

It is reviewed in a pull request like the code, and the runbooks it changes are fixed in the same
one.

## Incidents

| Date | What happened | Down for |
| --- | --- | --- |
| 2026-12-10 | [The billing account was suspended, and nobody knew for 15 hours](2026-12-10-billing-account-suspended.md) | The daily run and the app, most of a day |
