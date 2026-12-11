# Replacing a secret

**When:** a secret may have leaked (a log, a chat, a commit, a screenshot), someone who knew it
left, or it expires. A leaked secret is replaced at once; deleting it from where it leaked does not
undo the leak.

## Where each one lives

| Secret | Kept in | Read by | After the new value |
| --- | --- | --- | --- |
| `adspend-web-secret-key`, Django's key | Secret Manager | The app, when an instance starts | A new revision (below). Everyone is signed out |
| `adspend-web-database-url` | Secret Manager; the password at Neon | The app and the migration | Reset the password at Neon, add the new URL, then a new revision |
| `adspend-settings`, the platforms' tokens | Secret Manager | The job, at each run | Nothing: the next run reads it |
| `adspend-accounts`, the accounts file | Secret Manager | The job, at each run | Nothing |
| `adspend-gemini-api-key` | Secret Manager; the key at Google AI Studio | The app | A new revision, then delete the old key in AI Studio |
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

## Make the app read it

The app reads its secrets when an instance starts, and an unchanged service makes no new revision,
so change something harmless; the new revision replaces every instance:

```sh
gcloud run services update adspend-web --update-env-vars="SECRETS_READ_AT=$(date -u +%Y%m%dT%H%M%SZ)" --project="$PROJECT" --region="$REGION"
```

The app ignores that variable, and Terraform removes it at its next apply, which is harmless. A new
release does the same, since every deploy makes new revisions.

## Retire the old version

Once the new one works, destroy the old version; the free tier holds six active ones:

```sh
gcloud secrets versions list <secret> --project="$PROJECT"
```

```sh
gcloud secrets versions destroy <old version> --secret=<secret> --project="$PROJECT"
```

## Done when

The app or the job works with the new value, `python3 scripts/watchdog.py --url "$APP_URL"
--check-only` says ok, and the old value is destroyed or revoked where it was issued.
