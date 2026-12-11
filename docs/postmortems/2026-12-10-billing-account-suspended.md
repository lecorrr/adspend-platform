# 10 December 2026: the billing account was suspended, and nobody knew for 15 hours

Times are Kyiv's (UTC+2). Written on 11 December. Blameless: it describes what the system and its
process allowed, not who should have done what.

## Summary

Google suspended billing on the project because the billing account's only payment card had
expired, although nothing was owed. From then on Google Cloud refused everything that needs
billing: the 06:17 daily run could not read its image, and the app could not start. Nothing told
anyone. The problem was found at 21:10, when the deploy of release 0.6.0 failed, and everything
was back by 22:11. No data was lost, and it cost nothing.

## Impact

- The daily run did not run at 06:17. The pacing through 9 December reached the app at 21:53
  instead of about 06:20, some 15 hours late.
- The app answered Google's 503 page instead of its own when it was checked at 21:20. When it
  stopped is not known: it scales to zero, so it failed from its first new instance after the
  suspension until 21:33.
- Release 0.6.0 went out at 22:11 instead of 20:53.
- The cloud deployment runs on synthetic data and has no outside users yet, so in practice the cost
  was a delayed release and an evening. With users, account managers would have seen no app and no
  pacing for a working day.
- The account's balance was $0.00, and October to December cost $0.00.

## Timeline

| When | What happened |
| --- | --- |
| 3 Dec | The billing account starts to incur charges (the console's banner). Its only card had expired in September 2025. |
| 9 Dec, 06:17 | The daily run succeeds: the last good one. |
| Between then and 10 Dec, 06:17 | Google turns billing off for the project. The exact time is not known. |
| 10 Dec, 06:17 | The daily run fails without starting a task: `ContainerPermissionDenied`, Cloud Run's service agent "must have permission to read the image". No alert is on, and no one looks. |
| 20:52 | The tag v0.6.0 is pushed. CI passes; the deploy fails at 20:53 while pushing the images: `denied: This API method requires billing to be enabled`. |
| 21:10 | The failed deploy is noticed in `gh run list`. |
| 21:15 | The deploy's log names billing. The console says the billing account "is past due or does not have valid payment information"; the failed daily run and the app's 503 are found. |
| 21:26 | The card's details are updated; `gcloud billing projects describe` says `billingEnabled: true`. |
| 21:28 | The deploy is rerun. Its migration fails with `failed with exit code: 0 and message: Unknown error`, no output, and no task started. |
| 21:33 | The app serves its sign-in page again, still on 0.5.0. |
| 21:40 | Rerun again, the migration fails the same way. Taken at first for a one-off, it was not. |
| 21:53 | The daily run, started by hand with the old image, succeeds: Cloud Run jobs work again, so the image is suspected. |
| 21:59 | The migration, started by hand with the new image, succeeds: the image was fine, and the failures were the jobs' slow recovery. |
| 22:03 to 22:11 | The deploy's fourth attempt succeeds, its own daily run included. |
| 11 Dec, 06:17 | The scheduled run succeeds on 0.6.0. |

## Why

- **The payment card had expired**, and it was the account's only payment method. Once the account
  was charging, Google suspended it within a week, whatever the balance.
- **Nothing was watching from outside.** The only alert, Cloud Monitoring's failure e-mail, was
  off because alerting policies are charged. It would most likely have stayed silent anyway: it
  counts failed task attempts, and the run that day never got as far as an attempt (the console
  showed 0 succeeded and 0 failed). It also lives in the project it watches.
- **Google's own notices** about the card, if any were sent, reached no one's attention; where they
  go has not been checked.
- **After billing came back, Cloud Run jobs could not start tasks for at least 14 minutes**, while
  the app started at once. The deploy was rerun into that window twice. The second failure was
  first taken for a hiccup instead of being tested; one run of the old image and one of the new,
  by hand, settled it.

## What went well

- No data was lost: every run lands its whole window again, so the 21:53 run caught up.
- The deploy's order kept the app safe: it failed before the app was touched, and a migration only
  adds what the previous release ignores.
- Once someone looked, the deploy's log and the execution's status named the cause in minutes.

## Actions

| Action | Kind | Status |
| --- | --- | --- |
| A watchdog outside Google Cloud that reads `/api/v1/health` every morning, fails its workflow and opens an incident issue | Alert | Done in 0.7.0 |
| A runbook for blocked billing, with the jobs' slow recovery, and one per other failure | Runbook | Done in 0.7.0 |
| The monthly cost review checks the payment method's expiry and the backup method | Process | Done in 0.7.0 |
| A backup payment method on the billing account | Guard | To do, by the account's administrator |
| Check where Google Cloud's billing e-mails go, and that no filter hides them | Alert | To do, by the account's administrator |
| Let the deploy retry a migration that never started | Considered, not done | A retry would also repeat real failures; the runbook covers the case |
