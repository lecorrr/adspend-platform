# Google Cloud: BigQuery and Cloud Storage

The landing tables can live in BigQuery and the raw archive in a Cloud Storage bucket, and dbt
builds the models in BigQuery from there. Everything below fits the always-free tier: 10 GiB of
BigQuery storage and 1 TiB of queries a month, and 5 GB of Standard storage in a US region.
Milestone 3 will create the same resources with Terraform; until then these are the manual
steps, as of December 2026.

## 1. Project and billing

1. Install the [gcloud CLI](https://cloud.google.com/sdk/docs/install) and sign in:
   `gcloud auth login`.
2. Create a project, or reuse the one from the Google Ads setup, and select it:

   ```sh
   gcloud config set project <project-id>
   ```

3. Link a billing account to it in the console. The BigQuery sandbox, which needs none, does
   not run the `MERGE` statements that replace windows and deletes tables after 60 days. New
   accounts get a free trial credit, and usage inside the free tier is not charged.
4. Under Billing, Budgets and alerts, create a budget of a dollar with e-mail alerts, so any
   charge is noticed at once.

## 2. APIs, bucket and credentials

```sh
gcloud services enable bigquery.googleapis.com storage.googleapis.com
```

```sh
gcloud storage buckets create gs://<project-id>-adspend-raw --location=us-central1 --uniform-bucket-level-access --public-access-prevention
```

The bucket stays in `us-central1`, one of the free-tier regions; BigQuery's `US`
multi-region can load from it. Then give adspend and dbt your credentials, without a key
file:

```sh
gcloud auth application-default login
```

## 3. Settings

In `.env`:

```
ADSPEND_WAREHOUSE=bigquery
ADSPEND_ARCHIVE=gcs
ADSPEND_BIGQUERY__PROJECT=<project-id>
ADSPEND_GCS__BUCKET=<project-id>-adspend-raw
```

The datasets default to `adspend_landing` and `adspend_analytics` in the `US` location; the
first ingest creates the landing dataset and tables, and dbt creates its own. `ADSPEND_MODE`
is independent: synthetic data can land in BigQuery as well as sandbox data.

dbt needs its BigQuery adapter, which is installed separately because it is large:

```sh
uv sync --extra transform-bigquery
```

## 4. Check it

```sh
uv run adspend demo --days 120   # synthetic data into BigQuery and the bucket
make transform                   # the models and their tests, in BigQuery
make live                        # includes a round trip through a throwaway dataset
```

## What it costs

Rows are loaded with load jobs, which are free; streaming inserts, which the free tier does not
cover, are never used. Each account's window is replaced by one `MERGE`, billed at the 10 MB
minimum for each of its two tables: a daily run over 50 accounts is about 30 GB a month. A
`dbt build` processes a few hundred MB, and the BigQuery profile refuses any single query over
1 GB (`maximum_bytes_billed`). Both stay far inside the free terabyte.
