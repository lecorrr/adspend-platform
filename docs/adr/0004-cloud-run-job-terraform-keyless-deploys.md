# 4. A Cloud Run job, Terraform, and deploys without keys

Date: 2026-12-02. Status: accepted.

## Context

The pipeline has to run every day without a laptop: land each account's recent days, then build
the models. It should cost nothing at the agency's size, be reproducible from the repository, and
hold the platform tokens, which can read every client's ad data, somewhere safer than a file on
a server. Releases should reach it without anyone copying a credential into GitHub.

## Decision

- **A Cloud Run job, started by Cloud Scheduler.** The run is a batch that takes minutes, so a
  job fits better than a service: no HTTP server, no idle instance, billed only while it runs,
  and the jobs free tier covers it many times over. One command, `adspend daily`, lands the data
  and then runs `dbt build` as of the same Kyiv day. Every step runs even when one before it
  failed, so the models refresh with whatever landed, and the exit status marks the execution as
  failed. A failed run is not retried the same day: the next one lands the same days again.
- **One image for every mode.** The Cloud Run image is the Compose image with more extras
  (`fakeads gcp transform-bigquery`) and the dbt project, read-only; dbt writes under `/tmp`.
  The same image runs synthetic or live, chosen by `ADSPEND_MODE`.
- **Terraform owns the infrastructure; the workflow owns the image.** Terraform creates the job
  with Google's sample image and ignores the image from then on. A release workflow builds the
  image, pushes it, points the job at it by digest and runs it once, so a release that cannot
  run fails its own workflow instead of the next morning.
- **No key files.** GitHub's OIDC token is exchanged through Workload Identity Federation for an
  hour as the deploy service account. The provider admits only this repository's release tags,
  checked by GitHub's numeric owner and repository ids, which are never reused, unlike names.
  Terraform and local runs use the developer's own Application Default Credentials.
- **Three identities with the least they need.** The job may run queries, write its two
  datasets, add objects to the archive (never replace or delete them) and, in live mode, read
  its two secrets. The scheduler may start the job and nothing else. The deploy account may push
  images, update and run this job, and act as the job's account.
- **Secrets as two files.** The platform tokens are one dotenv file and the accounts another,
  each one secret mounted into the job, read through `ADSPEND_ENV_FILE` and
  `ADSPEND_ACCOUNTS_FILE`. Two versions stay inside the free tier's six, where one secret per
  token would not leave room to rotate. Terraform creates the secrets empty; values are added
  with `gcloud` from files, so they never enter the Terraform state.
- **Guarding the bill.** A budget on the project e-mails at 50 %, 90 % and 100 % and on the
  forecast, counting costs before credits, so a trial credit cannot hide a charge. Images older
  than a week are deleted except the last two, raw objects after 400 days. Scanning images and
  the failure alert are billed per use, so scanning is off and the alert is opt-in.

## Consequences

- Nothing in this setup can be tried without a Google Cloud project: CI checks the Terraform
  with `fmt`, `validate` and checkov, builds the Cloud Run image and runs `adspend daily` in it up
  to the warehouse, and the release workflow is the first real run.
- The job's permissions are narrower than BigQuery's usual `bigquery.user`, so adspend reads the
  dataset before it would create one, and dbt finds both datasets already there.
- Two runs at the same time, the schedule and a deploy, can conflict on the same `MERGE`; one
  fails and the next run repairs it. A lock was not worth its cost at one run a day.
- Workload identity pools are kept for 30 days after deletion, so recreating the project's
  infrastructure within that time needs the pool undeleted.
