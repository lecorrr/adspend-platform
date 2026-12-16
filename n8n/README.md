# n8n: alerts to Telegram

The app tells people when a pacing alert opens or resolves. It writes a notice with the alert's
change, and its relay (`adspend-web relay_alerts`) posts each notice to this workflow, which
sends it on to a Telegram chat.

- `pacing-alerts.json` is the workflow. Its webhook accepts a notice only with a valid JWT,
  signed (HS256) with the key the app has in `ADSPEND_WEB_ALERTS_SECRET` and not expired. The
  notice is in the token's claims, and the workflow reads nothing else of the request. The
  Telegram node posts the notice's `text`, which the app has already written in Telegram's HTML,
  with everything from the data escaped. The webhook answers once Telegram has the message, so
  a failure anywhere comes back to the relay, which tries again later.
- `setup.mjs` stores the signing key and the bot's token as n8n credentials, then imports the
  workflow with the chat filled in and publishes it. The compose file's `n8n-setup` service runs
  it in n8n's own image before n8n starts, from the values in `.env`. n8n 3 encrypts credentials
  with a data key that only its server makes, the first time it starts, and its one-off commands
  such as the imports never make it. So on a new volume, where the import says it has no key,
  the setup starts n8n once on its container's loopback address, waits until n8n is ready and
  stops it, then imports again. `N8N_SETUP_WAIT_S` is how long it waits for each, 180 seconds
  unless set.

Start it with `make n8n-up`, or with the app in Docker with `make alerts-up`. The editor is on
http://127.0.0.1:5678; it asks for an owner account the first time, and shows each run there.
CI's `alerts` job runs the whole path against a fake Telegram (`scripts/fake_telegram.py`) with
`scripts/check_alerts.py`.
