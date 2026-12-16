# Alerts do not reach Telegram

**You see:** an alert opened or resolved in the app, and no message came.

**It means:** one link of the chain is down. On the machine with n8n: the app keeps a notice only
when it has the alerts' signing key, the relay sends notices to n8n, and n8n posts them to
Telegram ([decision record 8](../adr/0008-alerts-to-telegram-through-n8n.md)). On Google Cloud:
the app keeps notices only when Terraform gave it `alerts_telegram_chat` and the bot's token, and
posts them to Telegram itself when the daily run asks
([decision record 11](../adr/0011-cloud-alerts-straight-to-telegram.md)).

## Check

1. The admin's **Alert notices**: was the notice kept, is it waiting, sent or given up, and its
   last error.
2. The relay's output, `make relay` or `docker compose logs notifier`: a line for every round that
   sent or failed something. On Google Cloud, the daily run's log (Cloud Run, Jobs,
   `adspend-daily`): its `alerts` line, with Telegram's answer to the oldest notice that waits.
3. n8n: `docker compose --profile alerts ps`, and in its editor on http://127.0.0.1:5678, the runs
   of **adspend: pacing alerts to Telegram** with Telegram's answer.

What each message means, and its fix, is in the table "When a message does not arrive" in
[docs/setup/alerts.md](../setup/alerts.md).

## Notices given up during a long outage

A notice is given up after eight tries, about an hour of waits doubling from 30 seconds. On Google
Cloud it is tried only while the daily run asks: four times on the first day, then once a day, so
the fifth day's run gives it up and its line says so. Once the cause is fixed, send the given-up
notices again by clearing their state:

```sh
uv run adspend-web shell -c "from django.utils import timezone; from adspend.web.pacing.models import AlertNotice; AlertNotice.objects.filter(gave_up_at__isnull=False).update(gave_up_at=None, attempts=0, next_attempt_at=timezone.now())"
```

On Google Cloud, the same against the app's database, then the job once:

```sh
ADSPEND_WEB_DATABASE_URL="$(gcloud secrets versions access latest --secret=adspend-web-database-url --project="$PROJECT")" ADSPEND_WEB_SECRET_KEY="$(gcloud secrets versions access latest --secret=adspend-web-secret-key --project="$PROJECT")" uv run adspend-web shell -c "from django.utils import timezone; from adspend.web.pacing.models import AlertNotice; AlertNotice.objects.filter(gave_up_at__isnull=False).update(gave_up_at=None, attempts=0, next_attempt_at=timezone.now())"
```

```sh
gcloud run jobs execute adspend-daily --project="$PROJECT" --region="$REGION" --wait
```

## Done when

The admin shows the notices as sent, and the messages are in the chat, each opening before its
resolution.
