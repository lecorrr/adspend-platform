# 3. BigQuery with dbt, and the same models on DuckDB

Date: 2026-12-02. Status: accepted.

## Context

The landing tables need a warehouse the agency's reports and tools can query, on Google Cloud
and within its free tier. The transformations (currency conversion, monthly reports, budget
pacing) should be reviewed, tested and versioned like code, and run without cloud access during
development and in CI.

## Decision

- BigQuery holds the landing tables and the models, in the `US` multi-region. The raw archive
  goes to a Cloud Storage bucket in `us-central1`: Cloud Storage's free tier exists only in three
  US regions, and a `US` dataset can load from any US bucket.
- Rows reach BigQuery through load jobs into a staging table that expires on its own, and each
  account's window is replaced by a single `MERGE ... ON FALSE` that deletes the window and
  inserts the staged rows. Load jobs are free while streaming inserts are not; one statement is
  atomic without a multi-statement transaction, whose table lock would cancel the concurrent
  writes of other accounts. The `MERGE` statements of one process run one at a time.
- dbt models the data. The same project runs on DuckDB, reading the local landing file attached
  read-only, and on BigQuery, chosen by `ADSPEND_WAREHOUSE` like the ingest. Date and money
  expressions go through macros that are exact on both: dbt's cross-database date macros cast
  back to `DATE`, and micros are multiplied by a decimal, never divided.
- Every rule of the models has a test: data tests on keys and values, a test that every micro of
  spend reaches the fact table, a test that money never passed through a float, and unit tests
  for the conversion, the metrics and the pacing.

## Consequences

- Development and CI need no cloud account: `adspend demo` and `make transform` run the whole
  chain on DuckDB in seconds, and CI also compiles every model for BigQuery.
- SQL that compiles for BigQuery can still be refused by it, so the BigQuery adapters and models
  are checked for real by `make live` and `make transform` against the project.
- `dbt-bigquery` brings about 90 packages (Vertex AI, pandas, Arrow), so it is an optional extra
  installed only where the models run on BigQuery.
- Two SQL dialects must be kept in mind when writing models; the macros hold the differences
  found so far.
