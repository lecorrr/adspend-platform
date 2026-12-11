output "github_variables" {
  description = "The deploy and watchdog workflows' repository variables, as KEY=value lines for gh variable set --env-file."
  value = join("\n", concat(
    [
      "GCP_PROJECT_ID=${var.project_id}",
      "GCP_REGION=${var.region}",
      "GCP_REPOSITORY=${google_artifact_registry_repository.images.repository_id}",
      "GCP_JOB=${google_cloud_run_v2_job.daily.name}",
      "GCP_WORKLOAD_IDENTITY_PROVIDER=${google_iam_workload_identity_pool_provider.github.name}",
      "GCP_DEPLOY_SERVICE_ACCOUNT=${google_service_account.deploy.email}",
    ],
    var.web ? [
      "GCP_WEB_SERVICE=${google_cloud_run_v2_service.web[0].name}",
      "GCP_WEB_MIGRATE_JOB=${google_cloud_run_v2_job.web_migrate[0].name}",
      "GCP_WEB_URL=${local.web_url}",
    ] : [],
    var.assistant ? [
      "GCP_MCP_SERVICE=${google_cloud_run_v2_service.mcp[0].name}",
    ] : [],
  ))
}

output "web_url" {
  description = "The app's address, once web = true."
  value       = var.web ? local.web_url : null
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
