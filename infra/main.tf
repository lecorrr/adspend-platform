# The daily pipeline on Google Cloud: a Cloud Run job, started each morning by Cloud Scheduler,
# lands the platforms' results in BigQuery and Cloud Storage and builds the dbt models. GitHub
# Actions deploys new images without key files. ARCHITECTURE.md explains the choices.

locals {
  # The bootstrap step in docs/setup/google-cloud.md enables the same list before the first plan.
  services = toset([
    "artifactregistry.googleapis.com",
    "bigquery.googleapis.com",
    "billingbudgets.googleapis.com",
    "cloudresourcemanager.googleapis.com",
    "cloudscheduler.googleapis.com",
    "iam.googleapis.com",
    "iamcredentials.googleapis.com",
    "monitoring.googleapis.com",
    "run.googleapis.com",
    "secretmanager.googleapis.com",
    "serviceusage.googleapis.com",
    "storage.googleapis.com",
    "sts.googleapis.com",
  ])

  live = var.mode == "live"

  # Google's sample job, until the deploy workflow points the job at the first release's image.
  placeholder_image = "us-docker.pkg.dev/cloudrun/container/job:latest"
}

data "google_project" "this" {}

resource "google_project_service" "used" {
  for_each = local.services
  service  = each.value

  # Other things in the project may use these APIs too.
  disable_on_destroy = false
}
