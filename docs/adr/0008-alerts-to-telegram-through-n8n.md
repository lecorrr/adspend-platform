# 8. Alerts to Telegram through n8n, from an outbox in the app

Date: 2026-12-04. Status: accepted.

## Context

The app opens a pacing alert when a client spends over or under its budget's pace, and resolves
it when the pace recovers or the month ends. Account managers see the alerts when they open the
app; they would rather be told, in Telegram, where the team talks. Where a message should go
changes more often than the rules that raise it: another chat, a channel per manager, e-mail as
well. n8n keeps that wiring where people who are not developers can change it, and it runs
locally in Docker; the cloud app has no n8n to call.

An alert changes inside the transaction that stores a day's pacing. A message sent from inside
it could announce a change that then rolls back, and a message sent after it could be lost if
the process stops in between, or if n8n or Telegram is down.

## Decision

- **An outbox in the app.** Where the app has the alerts' signing key, each alert that opens or
  resolves leaves a notice in the same transaction: the facts of the change and its message,
  written by the app in Telegram's HTML with every value from the data escaped. No change is
  lost, and none is told that did not happen. Without the key, as on Cloud Run, nothing is kept
  and the alerts stay on the app's pages.
- **A relay delivers the notices** (`adspend-web relay_alerts`), one at a time: it claims the
  next due notice in a short transaction, with `SKIP LOCKED` and a lease so a second relay
  leaves it alone, posts it to n8n outside any transaction, and records the answer. A failure
  waits 30 seconds, then twice as long each time up to an hour, and is given up after eight
  tries, staying in the admin. When n8n cannot be reached at all, the round stops without
  spending the other notices' tries. A notice waits for any earlier one about the same alert,
  so a resolution never arrives before its opening. Delivery is at least once.
- **Signed with a JWT.** The request carries the notice as the claims of a token signed with
  HS256 and the shared key, valid for five minutes. n8n's webhook checks the signature and the
  expiry with its own JWT authentication, and the workflow reads the claims and nothing else
  of the request.
- **n8n posts it.** The workflow is a webhook and a Telegram node with the bot's token as an n8n
  credential; the webhook answers once Telegram has the message, so a failure anywhere comes back
  to the relay. A setup script stores the key and the token as credentials and publishes the
  workflow with the chat from `.env`, before n8n starts. Changing where messages go is a change
  in n8n, not in the app.
- **Checked end to end in CI** with the real n8n image and a fake Telegram that parses HTML as
  Telegram does: an opening and then its resolution must arrive word for word, in order.

## Alternatives

- **The app calls Telegram itself.** One service fewer, but every new channel would be code in
  the app, where an n8n workflow is something more people can change.
- **Posting from the transaction's commit hook.** Simpler than an outbox, but a notice is lost
  when the process stops or n8n is down at that moment, and the request that stored the pacing
  would wait on Telegram.
- **n8n polling the app's API.** No relay, but n8n would need an API token for the app and a
  schedule, and messages would wait for the next poll.
- **A shared secret in a header.** n8n's header authentication compares a fixed value that, once
  seen, can be replayed for ever and with any body; a JWT ties the content to the signature and
  expires.

## Consequences

- An alert reaches Telegram seconds after the pacing that raised it, or later after a failure,
  and the admin shows how each notice went.
- A relay that stops between n8n's answer and its own record sends that notice again; a
  duplicate message is the price of never losing one.
- The cloud app sends nothing until an n8n is reachable from it; giving it one is a URL and the
  key in Secret Manager.
