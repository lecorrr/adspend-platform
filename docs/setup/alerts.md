# Alerts in Telegram

When a client's pacing alert opens or resolves, the app can tell a Telegram chat. The app keeps
a notice of each change, its relay posts the notices to n8n signed, and n8n's workflow sends them
to the chat:

```mermaid
flowchart LR
    job[The daily run] -- pacing --> app[The app: alerts open and resolve]
    app -- notice, same transaction --> outbox[(Notices)]
    outbox --> relay[Relay: adspend-web relay_alerts]
    relay -- JWT, HS256 --> n8n[n8n: check, then post]
    n8n --> telegram[Telegram chat]
```

It runs where n8n runs, on this machine in Docker.
[Decision record 8](../adr/0008-alerts-to-telegram-through-n8n.md) explains why, and
[n8n/](../../n8n) holds the workflow and its setup. On Google Cloud there is no n8n: the app
posts to Telegram itself when the daily run asks, as [On Google Cloud](#on-google-cloud) below
sets up.

A message reads like this:

> ⚠️ **Nordic Gear is over budget in November 2026**
> Through 20 November it has spent 121.2 % of what its budget's pace expects by then.

> ✅ **Nordic Gear: the over budget alert for November 2026 is resolved**
> Back on track as of 24 November.

## 1. A bot and its chat

1. In Telegram, open [@BotFather](https://t.me/BotFather), send `/newbot`, and give the bot a
   name and a username that ends in `bot`. BotFather answers with the bot's token, such as
   `123456789:AA...`. Anyone with it can act as the bot, so it goes into `.env` and nowhere else.
2. Choose where the messages go. For yourself, open the new bot and press **Start**: a bot can
   only write to someone who wrote to it first. For a team, add the bot to the group and send a
   message there that mentions it, `@your_bot hello`.
3. Find the chat's number. With the token in `.env` as `ADSPEND_TELEGRAM_BOT_TOKEN`, this asks
   Telegram for the bot's recent messages and prints each chat's number and name, without the
   token reaching the screen or the shell's history:

```sh
(set -a && . ./.env && curl --silent "https://api.telegram.org/bot${ADSPEND_TELEGRAM_BOT_TOKEN}/getUpdates") | python3 -c 'import json, sys; [print(u["message"]["chat"]["id"], u["message"]["chat"].get("title") or u["message"]["chat"].get("username")) for u in json.load(sys.stdin)["result"] if "message" in u]'
```

A person's chat is a positive number, a group's a negative one. If it prints nothing, send the
bot another message and run it again.

## 2. The settings

In `.env`:

```sh
ADSPEND_TELEGRAM_BOT_TOKEN=<the token>
ADSPEND_TELEGRAM_CHAT_ID=<the chat's number>
ADSPEND_WEB_ALERTS_SECRET=<a key, as below>
```

The key signs every notice, and n8n checks each against it: 32 characters or more, made with

```sh
python3 -c 'import secrets; print(secrets.token_urlsafe(32))'
```

The key is what turns the alerts on in the app: from then on each alert that opens or resolves
leaves a notice. Without it, nothing is kept or sent.

## 3. Start it

With the app in Docker, everything at once: Postgres, the migration, the app, n8n with its
workflow, and the relay:

```sh
make alerts-up
```

With the app from `make web` instead, start n8n in Docker:

```sh
make n8n-up
```

and the relay in another terminal; it finds n8n on `http://127.0.0.1:5678` unless
`ADSPEND_WEB_ALERTS_URL` says otherwise, and runs until Ctrl+C:

```sh
make relay
```

n8n's first start runs `n8n-setup`, which stores the key and the token as n8n credentials and
publishes the workflow with the chat filled in. On a new volume it starts n8n once before that,
because n8n makes the key it encrypts credentials with only when it starts, so the very first
start takes a little longer. Its output says what it did, or names the setting that is missing:

```sh
docker compose --profile alerts logs n8n-setup
```

## 4. See it work

Let the daily run take its clients from the app and send it the pacing, as
[The app](../../README.md#the-app) describes. Early in a month the demo's clients are usually on
their budgets' pace, so make one fall off it: on Kvitka Flowers' page, set this month's budget to
100,000, then run the daily job again:

```sh
uv run adspend daily
```

It ends with `alerts 1 opened`, and the chat gets the message within seconds. Set the budget back
to 650,000 and run the job once more: `1 resolved`, and a second message. In n8n's editor on
[http://127.0.0.1:5678](http://127.0.0.1:5678), which asks for an owner account the first time,
the workflow **adspend: pacing alerts to Telegram** lists each run. In the app's admin, leads see
every notice under **Alert notices**: when it was sent, or how often it was tried and why it
failed.

## Changing the bot, the chat or the key

Edit `.env`, then recreate n8n, which runs the setup again before n8n starts:

```sh
docker compose --profile alerts up --detach --wait --force-recreate n8n
```

A new key also has to reach the app and the relay: restart `make web` and `make relay`, or run
`make alerts-up` again.

## On Google Cloud

No n8n runs there. The app posts its notices to Telegram's Bot API itself, when the daily run
asks it to right after sending the day's pacing. While some wait, the run asks again after 1, 2
and 4 minutes, and a notice still waiting fails the run
([decision record 11](../adr/0011-cloud-alerts-straight-to-telegram.md)):

```mermaid
flowchart LR
    job[The daily run] -- pacing --> app[The app: alerts open and resolve]
    app -- notice, same transaction --> outbox[(Notices)]
    job -- then: deliver what is due --> relay[The app's relay, in that request]
    outbox --> relay
    relay -- sendMessage --> telegram[Telegram chat]
```

A bot of its own keeps the cloud's messages apart from this machine's: make one and find its
chat as in [step 1](#1-a-bot-and-its-chat). The commands use `$PROJECT` and `$REGION`, set as in
[docs/runbooks](../runbooks/README.md#before-you-start).

1. If Terraform has not been applied since 0.9.0, plan and apply it first. Expect 1 to add: the
   bot token's secret, `adspend-alerts-telegram-token`, empty.
2. Give it the token without the token reaching the shell's history. `read` waits for you to
   paste it and press Enter, and shows nothing:

   ```sh
   read -rs BOT_TOKEN
   ```

   ```sh
   printf '%s' "$BOT_TOKEN" | gcloud secrets versions add adspend-alerts-telegram-token --project="$PROJECT" --data-file=-
   ```

   ```sh
   unset BOT_TOKEN
   ```

   The app reads the token at the version `infra/secrets.tf` names: add
   `"adspend-alerts-telegram-token" = 1` there, in a pull request, for the token's first version.
3. Set the chat in `infra/terraform.tfvars`, `alerts_telegram_chat = "<the chat's number>"`,
   then plan and apply. Expect 1 to add, the app's right to read the token, and 1 to change, the
   app's service, which now has the chat and the token. The app reads the token when it starts,
   which is why the secret's value comes first.
4. The first message comes with the next alert that opens or resolves. To see one now, set
   Kvitka Flowers' budget for this month to 100,000 in the app, as in [step 4](#4-see-it-work),
   and run the job, which sends the same day's pacing again:

   ```sh
   gcloud run jobs execute adspend-daily --project="$PROJECT" --region="$REGION" --wait
   ```

   Its log (Cloud Run, Jobs, `adspend-daily`) has `ok   alerts: 1 delivered`, and the chat has
   the message. Set the budget back to 650,000 and run the job again for the resolution.

Without `alerts_telegram_chat` the app keeps its alerts on its pages, as before.

## When a message does not arrive

The relay prints a line for every round that sent or failed something, on Google Cloud the
daily run's log has the alerts' line, and the admin keeps the last error of each notice. A
notice that fails waits 30 seconds, then twice as long each time, and is given up after eight
tries.

| The relay, the daily run or the admin says | What it means |
| --- | --- |
| Nothing at all | The app has no `ADSPEND_WEB_ALERTS_SECRET`, so it keeps no notices, or the relay is not running. |
| n8n could not be reached | n8n is not running: `make n8n-up`, or `docker compose --profile alerts ps`. |
| n8n answered 403: invalid signature | The app and n8n have different keys: recreate n8n as above, and restart the app and the relay. |
| n8n answered 403: jwt expired | The machine's clock is off by minutes; a token is valid for five. |
| n8n answered 404 | The workflow is not published: read `n8n-setup`'s log. |
| n8n answered 500 | Telegram refused the message: a wrong chat number, a bot that is not in the group or was blocked, or a wrong token. n8n's editor shows the run with Telegram's answer. |
| Telegram answered 400: Bad Request: chat not found | On Google Cloud: `alerts_telegram_chat` is not a chat this bot is in. |
| Telegram answered 401: Unauthorized | On Google Cloud: the token was revoked or mistyped: a new version of `adspend-alerts-telegram-token` ([secrets](../runbooks/secrets.md)). |
| Telegram answered 403: Forbidden: … | On Google Cloud: the bot was removed from the group, blocked in its private chat, or is not in the channel: add it again, or start it again. |
| Telegram could not be reached | On Google Cloud: Telegram or Google's network was down; the next day's run tries again. |
