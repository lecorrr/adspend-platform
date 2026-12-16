# infra

Terraform for the daily pipeline on Google Cloud: a Cloud Run job started by Cloud Scheduler,
the BigQuery datasets and the raw bucket it writes, Secret Manager for live mode, deploys from
GitHub Actions through Workload Identity Federation, and a budget. Everything stays in the free
tier. [docs/setup/google-cloud.md](../docs/setup/google-cloud.md) has the steps, and
[decision record 4](../docs/adr/0004-cloud-run-job-terraform-keyless-deploys.md) the reasons.

| File | Holds |
| --- | --- |
| `main.tf` | The APIs and shared values. |
| `storage.tf` | The raw bucket and the two datasets. |
| `job.tf` | The job, its schedule, its secrets and its environment. |
| `web.tf` | The app's service, its migration job, its secrets and the alerts' bot token. |
| `assistant.tf` | The warehouse's MCP server and the Gemini key's secret. |
| `deploy.tf` | The image registry and the GitHub identity provider. |
| `iam.tf` | Every grant, for the five service accounts. |
| `secrets.tf` | The version of each secret the app and the jobs read. |
| `alerts.tf` | The budget and the optional failure alert. |
| `outputs.tf` | The GitHub variables and the `.env` lines for local runs. |

Conventions:

- `terraform fmt`, `terraform validate` and checkov run in CI. A check that does not apply is
  skipped in the resource with a `checkov:skip` comment that says why.
- The provider version and its checksums are pinned in `.terraform.lock.hcl`, which is
  committed. The first `terraform init` on a machine may add that platform's `h1:` checksum;
  CI fails if `init` changes anything else in the file.
- No secret value goes through Terraform: secrets are created empty and filled with `gcloud`.
  Which version is read is named in `secrets.tf`, never `latest`.
- The state lives in a versioned bucket made by hand before the first `init`.
