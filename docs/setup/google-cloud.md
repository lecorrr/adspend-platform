# Google Cloud

Terraform in [infra/](../../infra) creates everything the daily pipeline and the app need, and
GitHub Actions deploys each release to them without a key file. Everything fits the always-free
tier, the app's database included, which runs on Neon's free plan, and a budget e-mails you when
the month's costs reach half of an amount you choose. These steps were written in December 2026
for a Linux machine.

## What gets created

| Resource | What it is for |
| --- | --- |
| Cloud Run job `adspend-daily` | Runs `adspend daily`: lands the data, then builds and tests the dbt models. |
| Cloud Scheduler job `adspend-daily` | Starts it at 06:17 Kyiv time every day. |
| BigQuery datasets `adspend_landing` and `adspend_analytics` | The landing tables and the models, in the `US` multi-region. |
| Bucket `<project-id>-adspend-raw` | The raw archive in `us-central1`; objects are deleted after 400 days. |
| Cloud Run service `adspend-web` | The app, with `web = true`: [The app](#8-the-app) below. |
| Cloud Run job `adspend-web-migrate` | Brings the app's database up to date before each release, with `web = true`. |
| Cloud Run service `adspend-mcp` | The warehouse's MCP server for the app's assistant, with `assistant = true`: [docs/setup/assistant.md](assistant.md). |
| Artifact Registry repository `adspend` | The job's and the app's images. Older ones are deleted after a week, except the last two of each. |
| Secrets `adspend-settings` and `adspend-accounts` | The platform tokens and the accounts file for live mode. Terraform creates them empty. |
| Secrets `adspend-web-database-url` and `adspend-web-secret-key` | The app's database address and its Django key. Terraform creates them empty. |
| Secret `adspend-gemini-api-key` | The Gemini key for the app's assistant. Terraform creates it empty. |
| Secret `adspend-alerts-telegram-token` | The bot that posts the app's alerts to Telegram, with `alerts_telegram_chat`: [docs/setup/alerts.md](alerts.md#on-google-cloud). Terraform creates it empty. |
| Service accounts `adspend-job`, `adspend-scheduler`, `adspend-web`, `adspend-mcp`, `adspend-deploy` | One identity per task, each with the least it needs; [infra/iam.tf](../../infra/iam.tf) lists every grant. |
| Workload identity pool `github` | Lets the release workflows of this repository act as `adspend-deploy` for an hour. |
| Budget | E-mails the billing account's administrators at 50 %, 90 % and 100 % of the monthly amount, and when the month's forecast passes it. |

## 1. Tools

The [gcloud CLI](https://cloud.google.com/sdk/docs/install), from Google's snap:

```sh
sudo snap install google-cloud-cli --classic
```

[Terraform](https://developer.hashicorp.com/terraform/install) 1.9 or later, from HashiCorp's
apt repository:

```sh
wget -O - https://apt.releases.hashicorp.com/gpg | sudo gpg --dearmor -o /usr/share/keyrings/hashicorp-archive-keyring.gpg
```

```sh
echo "deb [arch=$(dpkg --print-architecture) signed-by=/usr/share/keyrings/hashicorp-archive-keyring.gpg] https://apt.releases.hashicorp.com $(grep -oP '(?<=UBUNTU_CODENAME=).*' /etc/os-release || lsb_release -cs) main" | sudo tee /etc/apt/sources.list.d/hashicorp.list
```

```sh
sudo apt update && sudo apt install terraform
```

The [GitHub CLI](https://cli.github.com/), signed in to the account that owns the repository.

## 2. Project and billing

Pick a project id: 6 to 30 lowercase letters, digits and hyphens, unique across Google Cloud.

```sh
gcloud auth login
```

```sh
gcloud projects create <project-id>
```

```sh
gcloud config set project <project-id>
```

Link a billing account. New accounts get a free trial credit, and usage inside the free tier is
never charged; the BigQuery sandbox, which needs no billing, cannot run the `MERGE` statements
that replace windows.

```sh
gcloud billing accounts list
```

```sh
gcloud billing projects link <project-id> --billing-account=<billing-account-id>
```

Then give Terraform, adspend and dbt your credentials, without a key file. With the project set
first, it also becomes the quota project of these credentials:

```sh
gcloud auth application-default login
```

## 3. APIs and the state bucket

Enable the APIs before the first plan, so none is still being switched on while Terraform runs:

```sh
gcloud services enable artifactregistry.googleapis.com bigquery.googleapis.com billingbudgets.googleapis.com cloudresourcemanager.googleapis.com cloudscheduler.googleapis.com iam.googleapis.com iamcredentials.googleapis.com monitoring.googleapis.com run.googleapis.com secretmanager.googleapis.com serviceusage.googleapis.com storage.googleapis.com sts.googleapis.com
```

Terraform keeps its state in a bucket, which has to exist before Terraform does:

```sh
gcloud storage buckets create gs://<project-id>-tfstate --location=us-central1 --uniform-bucket-level-access --public-access-prevention
```

```sh
gcloud storage buckets update gs://<project-id>-tfstate --versioning
```

## 4. Variables

The commands from here on run in the repository's folder, for example after
`cd ~/projects/adspend-platform`.

```sh
cp infra/terraform.tfvars.example infra/terraform.tfvars
```

Set `project_id`, `billing_account` (from `gcloud billing accounts list`) and `budget_amount`, a
whole amount in the billing account's currency. Then add the repository's numeric ids, which
GitHub never gives to another repository:

```sh
gh api repos/lecorrr/adspend-platform --jq '"github_repository_id = \"\(.id)\"", "github_owner_id      = \"\(.owner.id)\""' >> infra/terraform.tfvars
```

`terraform.tfvars` holds no secret, but git ignores it because it names your billing account.

## 5. Apply

```sh
terraform -chdir=infra init -backend-config="bucket=<project-id>-tfstate"
```

The first `init` may add a checksum for your platform to `infra/.terraform.lock.hcl`; commit
that change.

```sh
terraform -chdir=infra plan -out=adspend.tfplan
```

The plan should end with `Plan: 42 to add, 0 to change, 0 to destroy`.

```sh
terraform -chdir=infra apply adspend.tfplan
```

Until the first deploy, the job runs Google's sample image.

## 6. Deploys from GitHub

The deploy workflow reads six repository variables, eight once the app runs and nine with the
assistant, which Terraform prints:

```sh
terraform -chdir=infra output -raw github_variables | gh variable set --env-file - --repo lecorrr/adspend-platform
```

None of them is a secret: they name the project, the region, the job, the registry, the identity
provider and the deploy account, and only this repository's release tags can use them. Every
`v*` tag pushed from now on builds the image, points the job at it by digest and runs the job
once. Deploy the current release now:

```sh
gh workflow run deploy.yml --ref v0.4.0 --repo lecorrr/adspend-platform
```

```sh
gh run watch --repo lecorrr/adspend-platform
```

A run started from a branch instead of a tag fails at the Google sign-in: the identity provider
accepts release tags only.

## 7. Check it

```sh
gcloud run jobs executions list --job=adspend-daily --region=us-central1
```

```sh
bq query --use_legacy_sql=false 'select client_id, budget_uah, spend_to_date_uah, pacing, status from adspend_analytics.client_pacing order by client_id'
```

To run the job now rather than at 06:17:

```sh
gcloud run jobs execute adspend-daily --region=us-central1 --wait
```

## 8. The app

The app keeps the clients, their ad accounts and budgets, and the pacing alerts. Its database is
Postgres at [Neon](https://neon.com), whose free plan needs no card: 1 GB of storage and 100
compute hours a month, with the compute stopped after five minutes without a query. The first
page after a quiet spell therefore takes a few seconds, while Cloud Run and Neon start.

### The database

1. Sign up at [neon.com](https://neon.com) and create a project named `adspend` with Postgres
   18, in AWS US East (Ohio), the region nearest to Cloud Run's `us-central1`.
2. Open the project's **Connect** dialog, switch **Connection pooling** off, and copy the
   connection string. It starts with `postgresql://` and asks for `sslmode=require`. A direct
   connection suits the migrations, and the app keeps few connections of its own.

### The secrets

If Terraform has not been applied since this version, apply it first: it adds the app's
account and its two secrets, empty (`Plan: 6 to add`). Then give the database URL to Secret
Manager without it reaching the shell's history. `read` waits for you to paste it and press
Enter, and shows nothing:

```sh
read -rs DATABASE_URL
```

```sh
printf '%s' "$DATABASE_URL" | gcloud secrets versions add adspend-web-database-url --data-file=-
```

```sh
unset DATABASE_URL
```

Django's key is 50 random characters or more, made and stored in one step:

```sh
python3 -c 'import secrets; print(secrets.token_urlsafe(50), end="")' | gcloud secrets versions add adspend-web-secret-key --data-file=-
```

The app reads each secret at the version that `infra/secrets.tf` names, and a new secret's first
version is 1, as that file says. If either already had a version, name the one just added there:

```sh
gcloud secrets versions list adspend-web-database-url --filter=state=ENABLED --format='value(name.basename())'
```

### The service

Set `web = true` in `infra/terraform.tfvars`, then plan and apply as in step 5; the plan adds 4:
the service, the migration job and the deploy account's rights on both. The service reads the
two secrets when it starts, which is why they come first. Until the next deploy it shows
Google's sample page.

The deploy workflow needs the new variables, and the watchdog the app's address:

```sh
terraform -chdir=infra output -raw github_variables | gh variable set --env-file - --repo lecorrr/adspend-platform
```

From now on a release builds both images, runs the migrations with the new one, deploys the app
and then runs the daily job, and the uptime monitor and the watchdog check the app
([docs/runbooks](../runbooks/README.md#the-uptime-monitor)). If the release tag was pushed before these variables existed, run
the deploy again:

```sh
gh workflow run deploy.yml --ref v0.4.0 --repo lecorrr/adspend-platform
```

### Clients and the first sign-in

Load the clients and budgets the fake platforms know, with the migration job's image:

```sh
gcloud run jobs execute adspend-web-migrate --region=us-central1 --args=seed_demo --wait
```

Create your own sign-in from your machine. The two values come straight from Secret Manager into
this one command, so they are neither typed nor kept:

```sh
ADSPEND_WEB_DATABASE_URL="$(gcloud secrets versions access latest --secret=adspend-web-database-url)" ADSPEND_WEB_SECRET_KEY="$(gcloud secrets versions access latest --secret=adspend-web-secret-key)" uv run adspend-web createsuperuser
```

The password needs 15 characters or more. The app's address:

```sh
terraform -chdir=infra output -raw web_url
```

### The daily job and the app

Set `clients_from_app = true` in `infra/terraform.tfvars` and apply (`1 to change`): the job now
takes the clients and budgets from the app and ends each run by sending it the pacing. Run it
once instead of waiting for 06:17:

```sh
gcloud run jobs execute adspend-daily --region=us-central1 --wait
```

The dashboard then shows each client's pacing, and the alerts page any client that is over or
under its budget's pace. People get their sign-in in the admin, at `/admin/` on the same
address: a user in one of the groups `Viewers`, `Account managers` or `Leads`, and for leads also
**Staff status**, which opens the admin.

### The assistant

The app's assistant page needs the warehouse's MCP server and a Gemini key;
[docs/setup/assistant.md](assistant.md), On Google Cloud, adds both. Alerts to Telegram need an
n8n the app can reach, which runs on your machine instead: [docs/setup/alerts.md](alerts.md).

## Running locally against the same warehouse

Terraform prints the settings; put them in `.env` in place of the warehouse lines there:

```sh
terraform -chdir=infra output -raw local_env
```

dbt's BigQuery adapter is installed separately, because it is large:

```sh
uv sync --extra transform-bigquery
```

Then `uv run adspend totals`, `make transform` and `make live` work against BigQuery with your own
credentials.

## Live mode

The job reads the platform tokens and the accounts file from Secret Manager. Each `gcloud` below
reads a file, so no value is typed on a command line or passes through Terraform. First the
credentials from `.env`, and nothing else:

```sh
grep -E '^ADSPEND_(GOOGLE_ADS|META|TIKTOK)__' .env | gcloud secrets versions add adspend-settings --data-file=-
```

```sh
gcloud secrets versions add adspend-accounts --data-file=config/accounts.toml
```

Name both versions in `infra/secrets.tf`, `"adspend-settings" = 1` and `"adspend-accounts" = 1`
for first versions, in a pull request. Then set `mode = "live"` in `infra/terraform.tfvars` and
apply again: the job mounts both secrets at those versions and its account may read them. After
a token changes, add a new version, name it there and apply, then destroy the old one, because
the free tier covers six active versions ([secrets](../runbooks/secrets.md)):

```sh
gcloud secrets versions destroy 1 --secret=adspend-settings
```

## Failure e-mails

A run that fails shows as failed in the Cloud Run console. An uptime monitor at UptimeRobot
([docs/runbooks](../runbooks/README.md#the-uptime-monitor)) checks every five minutes, for free,
that the app answers and yesterday's data reached it, and e-mails when not. The watchdog
([docs/runbooks](../runbooks/README.md#the-watchdog)) checks the same from GitHub and opens an
incident issue; it needs the repository variable `GCP_WEB_URL`, which the `github_variables`
output sets once `web = true`. Both are outside Google Cloud, so they also see a project that has
stopped altogether, as on [10 December](../postmortems/2026-12-10-billing-account-suspended.md).

Cloud Monitoring can e-mail as well when a task attempt of the job fails: set `alert_email` in
`infra/terraform.tfvars` and apply. Google charges about $0.10 a month for the alert, which is
why it is off by default, and it misses a run that never starts a task.

## What it costs

| Service | Free each month | The daily job's use |
| --- | --- | --- |
| Cloud Run jobs | 240,000 vCPU-seconds and 450,000 GiB-seconds | A few minutes a day at 1 vCPU and 1 GiB |
| BigQuery | 1 TiB of queries and 10 GiB of storage | About 1 GB of queries a day, each table billed at its 10 MB minimum, and about 50 MB per question to the assistant |
| Cloud Storage | 5 GB in us-central1, us-east1 or us-west1 | A few MB a month |
| Cloud Scheduler | 3 jobs per billing account | 1 |
| Cloud Run services | 180,000 vCPU-seconds, 360,000 GiB-seconds and 2 million requests | The app's and the MCP server's requests: seconds of CPU a day at 1 vCPU and 512 MiB |
| Secret Manager | 6 active versions and 10,000 accesses | The app's 2 versions, 2 more in live mode, 1 more with the assistant and 1 with alerts to Telegram; a few accesses a day |
| Artifact Registry | 0.5 GB | Two versions of the job's image, about 300 MB each, and two of the app's, about 95 MB each, which share Python's layers with the job's; together they pass 0.5 GB by a few cents a month |
| Neon (outside Google Cloud) | 1 GB of storage and 100 compute hours per project | A few MB, and minutes of compute a day |

The free tiers of Cloud Run, Cloud Scheduler and Secret Manager are shared by all projects on a
billing account. Neon stops the database's compute when a monthly allowance runs out instead of
charging for it. Rows reach BigQuery through load jobs, which are free; streaming inserts, which
are not, are never used. The dbt profile refuses any single query over 1 GB, and the assistant's
tools any over 100 MB. The Gemini API is outside Google Cloud's bill: its free tier, on a key from
a project without billing, costs nothing.

## Tearing it down

Deleting the project removes everything, the state bucket included:

```sh
gcloud projects delete <project-id>
```

To keep the project, set `allow_destroy = true` in `infra/terraform.tfvars`, apply, and then:

```sh
terraform -chdir=infra destroy
```

Google keeps a deleted workload identity pool for 30 days, so applying again within that time
needs the pool undeleted first: `gcloud iam workload-identity-pools undelete github --location=global`.

The Neon project is deleted in Neon's console, under the project's settings.
