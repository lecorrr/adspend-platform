# Alerts do not reach Telegram

**You see:** an alert opened or resolved in the app, and no message came.

**It means:** one link of the chain is down: the app keeps a notice only when it has the alerts'
signing key, the relay sends notices to n8n, and n8n posts them to Telegram. That chain runs on
the machine with n8n; the app on Google Cloud has no key, so its alerts stay on its pages by
design ([decision record 8](../adr/0008-alerts-to-telegram-through-n8n.md)).

## Check

1. The admin's **Alert notices**: was the notice kept, is it waiting, sent or given up, and its
   last error.
2. The relay's output, `make relay` or `docker compose logs notifier`: a line for every round that
   sent or failed something.
3. n8n: `docker compose --profile alerts ps`, and in its editor on http://127.0.0.1:5678, the runs
   of **adspend: pacing alerts to Telegram** with Telegram's answer.

What each message means, and its fix, is in the table "When a message does not arrive" in
[docs/setup/alerts.md](../setup/alerts.md).

## Notices given up during a long outage

A notice is given up after eight tries, about an hour of waits doubling from 30 seconds. Once the
cause is fixed, send the given-up notices again by clearing their state:

```sh
uv run adspend-web shell -c "from django.utils import timezone; from adspend.web.pacing.models import AlertNotice; AlertNotice.objects.filter(gave_up_at__isnull=False).update(gave_up_at=None, attempts=0, next_attempt_at=timezone.now())"
```

## Done when

The admin shows the notices as sent, and the messages are in the chat, each opening before its
resolution.
