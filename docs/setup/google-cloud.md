# Google Cloud

Terraform in [infra/](../../infra) creates everything the daily pipeline needs, and GitHub
Actions deploys each release to it without a key file. Everything fits the always-free tier,
and a budget e-mails you when the month's costs reach half of an amount you choose. These steps
were written in December 2026 for a Linux machine.

## What gets created

| Resource | What it is for |
| --- | --- |
| Cloud Run job `adspend-daily` | Runs `adspend daily`: lands the data, then builds and tests the dbt models. |
| Cloud Scheduler job `adspend-daily` | Starts it at 06:17 Kyiv time every day. |
| BigQuery datasets `adspend_landing` and `adspend_analytics` | The landing tables and the models, in the `US` multi-region. |
| Bucket `<project-id>-adspend-raw` | The raw archive in `us-central1`; objects are deleted after 400 days. |
| Artifact Registry repository `adspend` | The job's images. Older ones are deleted after a week, except the last two. |
| Secrets `adspend-settings` and `adspend-accounts` | The platform tokens and the accounts file for live mode. Terraform creates them empty. |
| Service accounts `adspend-job`, `adspend-scheduler`, `adspend-deploy` | One identity per task, each with the least it needs; [infra/iam.tf](../../infra/iam.tf) lists every grant. |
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

The plan should end with `Plan: 36 to add, 0 to change, 0 to destroy`.

```sh
terraform -chdir=infra apply adspend.tfplan
```

Until the first deploy, the job runs Google's sample image.

## 6. Deploys from GitHub

The deploy workflow reads six repository variables, which Terraform prints:

```sh
terraform -chdir=infra output -raw github_variables | gh variable set --env-file - --repo lecorrr/adspend-platform
```

None of them is a secret: they name the project, the region, the job, the registry, the identity
provider and the deploy account, and only this repository's release tags can use them. Every
`v*` tag pushed from now on builds the image, points the job at it by digest and runs the job
once. Deploy the current release now:

```sh
gh workflow run deploy.yml --ref v0.3.0 --repo lecorrr/adspend-platform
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

Then set `mode = "live"` in `infra/terraform.tfvars` and apply again: the job mounts both
secrets and its account may read them. After a token changes, add a new version and destroy the
old one, because the free tier covers six active versions:

```sh
gcloud secrets versions destroy 1 --secret=adspend-settings
```

## Failure e-mails

A run that fails shows as failed in the Cloud Run console. To be e-mailed as well, set
`alert_email` in `infra/terraform.tfvars` and apply: Cloud Monitoring charges about $0.10 a month
for the alert, which is why it is off by default.

## What it costs

| Service | Free each month | The daily job's use |
| --- | --- | --- |
| Cloud Run jobs | 240,000 vCPU-seconds and 450,000 GiB-seconds | A few minutes a day at 1 vCPU and 1 GiB |
| BigQuery | 1 TiB of queries and 10 GiB of storage | About 1 GB of queries a day, each table billed at its 10 MB minimum |
| Cloud Storage | 5 GB in us-central1, us-east1 or us-west1 | A few MB a month |
| Cloud Scheduler | 3 jobs per billing account | 1 |
| Secret Manager | 6 active versions and 10,000 accesses | 2 versions in live mode, 2 accesses a day |
| Artifact Registry | 0.5 GB | Two images of about 260 MB that share most layers; after a dependency update they can pass 0.5 GB by a few cents a month |

The free tiers of Cloud Run, Cloud Scheduler and Secret Manager are shared by all projects on a
billing account. Rows reach BigQuery through load jobs, which are free; streaming inserts, which
are not, are never used. The dbt profile refuses any single query over 1 GB.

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
