# Who may do what, in one place. Four identities, each with the least it needs:
#   adspend-job       the daily run: queries, its two datasets, new objects in the raw archive,
#                     and its secrets in live mode
#   adspend-scheduler starts the job, nothing else
#   adspend-web       the app and its migrations: its two secrets, nothing else
#   adspend-deploy    GitHub Actions: pushes images, updates the jobs and the app, runs them once

resource "google_project_iam_member" "job_runs_queries" {
  project = var.project_id
  role    = "roles/bigquery.jobUser"
  member  = google_service_account.job.member
}

resource "google_bigquery_dataset_iam_member" "job_writes_datasets" {
  for_each = {
    landing   = google_bigquery_dataset.landing.dataset_id
    analytics = google_bigquery_dataset.analytics.dataset_id
  }
  dataset_id = each.value
  role       = "roles/bigquery.dataEditor"
  member     = google_service_account.job.member
}

# Create only: the job never replaces or deletes an archived answer.
resource "google_storage_bucket_iam_member" "job_archives_answers" {
  bucket = google_storage_bucket.raw.name
  role   = "roles/storage.objectCreator"
  member = google_service_account.job.member
}

resource "google_secret_manager_secret_iam_member" "job_reads_secrets" {
  for_each  = local.mounted_secrets
  secret_id = each.value.secret
  role      = "roles/secretmanager.secretAccessor"
  member    = google_service_account.job.member
}

resource "google_cloud_run_v2_job_iam_member" "scheduler_starts_job" {
  location = google_cloud_run_v2_job.daily.location
  name     = google_cloud_run_v2_job.daily.name
  role     = "roles/run.invoker"
  member   = google_service_account.scheduler.member
}

resource "google_artifact_registry_repository_iam_member" "deploy_pushes_images" {
  location   = google_artifact_registry_repository.images.location
  repository = google_artifact_registry_repository.images.repository_id
  role       = "roles/artifactregistry.writer"
  member     = google_service_account.deploy.member
}

resource "google_cloud_run_v2_job_iam_member" "deploy_updates_job" {
  location = google_cloud_run_v2_job.daily.location
  name     = google_cloud_run_v2_job.daily.name
  role     = "roles/run.developer"
  member   = google_service_account.deploy.member
}

# Updating a job that runs as a service account means acting as that account.
resource "google_service_account_iam_member" "deploy_acts_as_job" {
  service_account_id = google_service_account.job.name
  role               = "roles/iam.serviceAccountUser"
  member             = google_service_account.deploy.member
}

# The release workflows of one repository may act as the deploy account; the provider's
# condition has already checked the owner, the repository and the tag.
resource "google_service_account_iam_member" "github_deploys" {
  service_account_id = google_service_account.deploy.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.github.name}/attribute.repository_id/${var.github_repository_id}"
}

resource "google_secret_manager_secret_iam_member" "web_reads_secrets" {
  for_each  = local.web_secrets
  secret_id = each.value
  role      = "roles/secretmanager.secretAccessor"
  member    = google_service_account.web.member
}

resource "google_cloud_run_v2_service_iam_member" "deploy_updates_web" {
  count    = var.web ? 1 : 0
  location = google_cloud_run_v2_service.web[0].location
  name     = google_cloud_run_v2_service.web[0].name
  role     = "roles/run.developer"
  member   = google_service_account.deploy.member
}

resource "google_cloud_run_v2_job_iam_member" "deploy_runs_web_migrate" {
  count    = var.web ? 1 : 0
  location = google_cloud_run_v2_job.web_migrate[0].location
  name     = google_cloud_run_v2_job.web_migrate[0].name
  role     = "roles/run.developer"
  member   = google_service_account.deploy.member
}

# Deploying a revision or a job that runs as the app's account means acting as that account.
resource "google_service_account_iam_member" "deploy_acts_as_web" {
  service_account_id = google_service_account.web.name
  role               = "roles/iam.serviceAccountUser"
  member             = google_service_account.deploy.member
}
