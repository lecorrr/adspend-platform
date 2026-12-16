# Replacing a secret

**When:** a secret may have leaked (a log, a chat, a commit, a screenshot), someone who knew it
left, or it expires. A leaked secret is replaced at once; deleting it from where it leaked does not
undo the leak.

## Where each one lives

| Secret | Kept in | Read by | After the new value |
| --- | --- | --- | --- |
| `adspend-web-secret-key`, Django's key | Secret Manager | The app | Its version, below. Everyone is signed out |
| `adspend-web-database-url` | Secret Manager; the password at Neon | The app and the migration | Reset the password at Neon, add the new URL, then its version |
| `adspend-settings`, the platforms' tokens | Secret Manager | The job, in live mode | Its version; the next run reads it |
| `adspend-accounts`, the accounts file | Secret Manager | The job, in live mode | Its version |
| `adspend-gemini-api-key` | Secret Manager; the key at Google AI Studio | The app | Its version, then delete the old key in AI Studio |
| `adspend-alerts-telegram-token`, the cloud's bot | Secret Manager; the bot at BotFather | The app, with `alerts_telegram_chat` | BotFather's `/revoke` gives a new token and stops the old one at once: add it, then its version |
| The ERPNext billing user's key | `data/erpnext-billing.env` or `.env` | `adspend bill` | `adspend erpnext setup --new-key` with the administrator's key; the old one stops at once |
| The Telegram bot's token, the alerts' signing key | `.env` on the machine that runs n8n | n8n, the app and the relay | [docs/setup/alerts.md](../setup/alerts.md), "Changing the bot, the chat or the key"; revoke an old bot token with BotFather's `/revoke` |
| GitHub | None: deploys use Workload Identity, the watchdog the workflow's own token | | |

## A new version, without it reaching the shell's history

`read` waits for the value to be pasted and shows nothing:

```sh
read -rs NEW_VALUE
```

```sh
printf '%s' "$NEW_VALUE" | gcloud secrets versions add <secret> --project="$PROJECT" --data-file=-
```

```sh
unset NEW_VALUE
```

Django's key needs no pasting:

```sh
python3 -c 'import secrets; print(secrets.token_urlsafe(50), end="")' | gcloud secrets versions add adspend-web-secret-key --project="$PROJECT" --data-file=-
```

## Make the app and the jobs read it

They read each secret at the version that [infra/secrets.tf](../../infra/secrets.tf) names, never
`latest`, so a new value changes nothing until that number changes. Change it to the new version
in a pull request, and once it is merged, apply from `main`:

```sh
terraform -chdir=infra apply
```

The plan changes the service or the job that reads the secret, and the apply makes their new
revisions, which read the new version and replace every instance. A release does not: it keeps
the versions the last apply set. When a leak cannot wait for the pull request's checks, apply
from its branch and merge it the same day, because an apply from a `main` without it would go
back to the old version.

## Retire the old version

Once the new one works, destroy the old version; the free tier holds six active ones. A revision
that still names it can no longer start, so a rollback past this change goes to a revision of
the new version or comes with it:

```sh
gcloud secrets versions list <secret> --project="$PROJECT"
```

```sh
gcloud secrets versions destroy <old version> --secret=<secret> --project="$PROJECT"
```

## Done when

The app or the job works with the new value, `python3 scripts/watchdog.py --url "$APP_URL"
--check-only` says ok, and the old value is destroyed or revoked where it was issued.
