output "github_variables" {
  description = "The deploy workflow's repository variables, as KEY=value lines for gh variable set --env-file."
  value = join("\n", [
    "GCP_PROJECT_ID=${var.project_id}",
    "GCP_REGION=${var.region}",
    "GCP_REPOSITORY=${google_artifact_registry_repository.images.repository_id}",
    "GCP_JOB=${google_cloud_run_v2_job.daily.name}",
    "GCP_WORKLOAD_IDENTITY_PROVIDER=${google_iam_workload_identity_pool_provider.github.name}",
    "GCP_DEPLOY_SERVICE_ACCOUNT=${google_service_account.deploy.email}",
  ])
}

output "local_env" {
  description = "Lines for .env, to run adspend and dbt from a laptop against the same warehouse."
  value = join("\n", [
    "ADSPEND_WAREHOUSE=bigquery",
    "ADSPEND_ARCHIVE=gcs",
    "ADSPEND_BIGQUERY__PROJECT=${var.project_id}",
    "ADSPEND_BIGQUERY__LOCATION=${var.bigquery_location}",
    "ADSPEND_GCS__BUCKET=${google_storage_bucket.raw.name}",
  ])
}

output "job" {
  description = "The Cloud Run job that runs adspend daily."
  value       = google_cloud_run_v2_job.daily.name
}
