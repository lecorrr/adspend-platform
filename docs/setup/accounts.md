# Sandbox accounts and credentials

Live mode calls the real APIs. Without access to client accounts, use each platform's
sandbox: the calls, authorization and answers are real, but no ads are delivered, so every
report comes back empty or with zeros. Volume comes from the fake platforms instead (see
[ADR 2](../adr/0002-fake-platforms-for-volume.md)).

The steps follow each platform's console as of December 2026; the labels move from time to
time. Every value below goes into `.env` (copy it from `.env.example`), never into the
repository, an issue or a chat.

## Google Ads

Since 2026, API access belongs to the Google Cloud project that owns the OAuth client:
enabling the Google Ads API on a project grants Test access, which works with test accounts
only (15,000 operations a day). The developer token is optional and ignored by the API.

1. **Test accounts.** Open [Create a test manager account](https://ads.google.com/nav/selectaccount?sf=mt)
   while signed in with a Google account that is not linked to a production Google Ads
   manager account, and create the manager account. Inside it, open Accounts, then the
   plus button, then **Create new account**: every account created there is a test client
   account. Note both ids (`123-456-7890`).
2. **Cloud project.** In the [Google Cloud console](https://console.cloud.google.com/),
   create a project (or pick one) and enable the **Google Ads API** for it.
3. **OAuth client.** In **Google Auth Platform**, set up the app (user type External) and
   add the Google account from step 1 as a test user. Then create an OAuth client of type
   **Desktop app**, and put its id and secret into `.env`:

   ```
   ADSPEND_GOOGLE_ADS__CLIENT_ID=...apps.googleusercontent.com
   ADSPEND_GOOGLE_ADS__CLIENT_SECRET=...
   ADSPEND_GOOGLE_ADS__LOGIN_CUSTOMER_ID=<the test manager id>
   ```

4. **Refresh token.** Run `uv run adspend auth google-ads`, sign in with the account from
   step 1 and allow access. The command prints one line for `.env`:
   `ADSPEND_GOOGLE_ADS__REFRESH_TOKEN=...`.

While the app's publishing status is **Testing**, Google lets its refresh tokens expire
after 7 days. When ingest reports that the refresh token was revoked or has expired, run
step 4 again, or set the app to **In production**: an unverified app still works for its
own developers after a warning screen.

In `config/accounts.toml`, the Google Ads account is the **test client** account; the
manager only goes into `LOGIN_CUSTOMER_ID`.

## Meta

1. At [developers.facebook.com](https://developers.facebook.com/apps/), create an app with
   the use case **Create & manage ads with Marketing API**.
2. In the use case's quickstart, click **Create Sandbox Ad Account**. Note its id
   (`act_...`). An app has one sandbox ad account.
3. Under **Tools**, generate an access token with the **ads_read** permission; reporting
   needs nothing more. Put it into `.env`:

   ```
   ADSPEND_META__ACCESS_TOKEN=...
   ```

Tokens expire. When ingest reports code 190, generate a new one. For production, a system
user token from Meta Business Suite does not expire and is the one to use.

## TikTok

1. In the [TikTok API for Business developer portal](https://business-api.tiktok.com/portal),
   register as a developer and create an app with read permissions for ad account
   information and reporting.
2. Open the app, then **Sandbox Ad Account** in the left menu. It shows the advertiser id,
   currency and time zone; use these in `config/accounts.toml`.
3. On the same page, generate an access token, and put it into `.env`:

   ```
   ADSPEND_TIKTOK__ACCESS_TOKEN=...
   ```

The sandbox has its own host, `https://sandbox-ads.tiktok.com`, which is the default. For
production advertisers set `ADSPEND_TIKTOK__BASE_URL=https://business-api.tiktok.com`.

## Check everything

```sh
cp config/accounts.example.toml config/accounts.toml   # fill in the ids from above
```

In `.env`, set `ADSPEND_MODE=live` and `ADSPEND_ACCOUNTS_FILE=config/accounts.toml`. The
currency and time zone of each account must match what the platform shows; the run refuses
an account whose currency differs.

```sh
uv run adspend accounts     # one ok line per account, with the platform's currency
make live                   # the live checks, including the NBU rates
uv run adspend ingest       # the first real run; sandboxes land no rows
```

A platform you have not set up can stay out of the accounts file: credentials are needed
only for the platforms it lists.
