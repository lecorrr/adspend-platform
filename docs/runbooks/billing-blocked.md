# Google Cloud billing is blocked

**You see** any of these, often together:

- the deploy fails at "Push the images" with `denied: This API method requires billing to be enabled`;
- a run of `adspend-daily` fails without starting a task, with `ContainerPermissionDenied`: the
  Cloud Run service agent "must have permission to read the image";
- the app answers Google's 503 page;
- the console's Billing page says the billing account "is past due or does not have valid payment
  information".

**It means:** the billing account behind the project is not in good standing, most often because
its only payment card expired or was declined, so Google turns billing off for the project. Nothing
that needs billing works: no image can be read or pushed, and no instance or task starts. This
happens even when nothing is owed. Google warns that some resources may be deleted while billing
is off, so fix it the same day.

## Check

```sh
gcloud billing projects describe "$PROJECT"
```

`billingEnabled: false` confirms it.

## Fix

Only a billing administrator of the account can, in the console: Billing, Overview, then the
"How you pay" tab. A red bar there says what is wrong. Its "Fix" updates an expired card's date;
"Manage payment methods" adds another card, to make the primary one. Pay the balance if one is due,
and add a backup payment method while there.

## After billing is back

1. Within minutes `gcloud billing projects describe "$PROJECT"` says `billingEnabled: true`, and the
   app starts again on its next request.
2. Cloud Run jobs can take longer. On 10 December, for at least 14 minutes after billing came
   back, runs failed with `failed with exit code: 0 and message: Unknown error`, without output and
   without starting a task; the same runs worked half an hour later. Wait, then catch up the daily
   run:

   ```sh
   gcloud run jobs execute adspend-daily --project="$PROJECT" --region="$REGION" --wait
   ```

3. A deploy that failed meanwhile: rerun its failed job,
   `gh run rerun <run id> --failed -R lecorrr/adspend-platform`. If its migration fails the same
   way, run the migration once by hand ([migration-failed](migration-failed.md)), then rerun.

## Done when

`billingEnabled: true`, a run of `adspend-daily` succeeded, and the watchdog's check says ok.

## Keep it from happening again

- A backup payment method on the billing account.
- Each card's expiry date in the calendar of whoever administers the account.
- The watchdog, which reports a stopped project the next morning.

What happened on 10 December: [the postmortem](../postmortems/2026-12-10-billing-account-suspended.md).
