# 11. The cloud app's alerts go straight to Telegram, delivered at the daily run's request

Date: 2026-12-16. Status: accepted.

## Context

[Decision record 8](0008-alerts-to-telegram-through-n8n.md) sends alert notices from an outbox
in the app to n8n, which posts them to Telegram. n8n runs on a developer's machine, so the app
on Google Cloud kept its alerts on its pages: account managers heard of an alert only when they
opened the app. Giving the cloud app an n8n means running n8n on Cloud Run, with a database of
its own, its own encryption key and the bot's token as secrets, a setup job before it starts,
and a cold start of tens of seconds whenever the relay calls it.

The outbox and its relay need something to run them. Locally a relay runs beside the app every
few seconds. On Cloud Run a process that runs all the time is billed all the time, and a
schedule that asks every few minutes would wake Neon's compute each time, against its 100 free
hours a month. Notices are written only when the daily run sends its pacing.

## Decision

- **The relay can post to Telegram itself.** Besides n8n's webhook, it can send a notice's text,
  already in Telegram's HTML, to one chat through the Bot API. The app's settings choose one:
  `ADSPEND_WEB_ALERTS_SECRET` for n8n, `ADSPEND_WEB_ALERTS_TELEGRAM_TOKEN` with `_CHAT` for
  Telegram, never both. The outbox, the order of an alert's notices, the waits and the giving up
  stay as they were.
- **The daily run asks for the delivery.** Right after the app has the day's pacing, the run
  calls `POST /api/v1/alerts/deliver`, which runs the relay inside the request for up to 20
  seconds. While notices wait, the run asks again after 1, 2 and 4 minutes. What still waits
  fails the run, so the failure is seen, and the next day's run tries it again.
- **The token is a secret, and never in a log.** The bot's token is in Secret Manager, pinned to
  a version like the others; the chat is a Terraform variable, and an empty one keeps the alerts
  on the pages. The token is part of every URL the bot calls, so it is kept out of the settings'
  repr and every error, and the HTTP client's line for each request is not logged.
- **Locally nothing changes:** n8n's workflow, its signed requests and the relay beside the app.

## Alternatives

- **n8n on Cloud Run.** Where messages go would stay an edit in n8n, the reason for decision
  record 8, but it doubles what has to be deployed, secured and kept up for one message a day,
  and every delivery would wait for n8n's cold start.
- **A scheduler that asks every few minutes.** Messages would not wait for the daily run's end,
  but each request wakes the app and Neon's compute, mostly to find nothing.
- **Cloud Tasks, one task per notice.** Retries with backoff for free and no polling, but a
  queue, its account and its grants for a message a day, and another Google Cloud dependency in
  the app.
- **E-mail through a free provider.** Every manager has e-mail, but it needs a new account and a
  verified sender, and mail from a gmail.com address sent by a third party tends to land in spam.

## Consequences

- An alert reaches the chat seconds after the daily run stores the pacing that changed it.
- A Telegram outage longer than the run's seven minutes of retries holds the notice until the
  next day's run, and fails today's run so it is seen; the admin shows each notice's last error.
- Changing where the cloud's alerts go is a new chat in `infra/terraform.tfvars` and an apply,
  or a code change for another channel, not an edit in n8n.
- Two delivery paths share one relay and one set of tests. The fake Telegram behind CI's
  end-to-end check of the n8n path also takes, in the test suite, what the relay posts straight.
