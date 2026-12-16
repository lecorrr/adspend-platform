# The daily run: `adspend daily` in a Cloud Run job, started by Cloud Scheduler each morning.

locals {
  # Mounted into the job in live mode only; synthetic data needs no credentials.
  secret_files = {
    settings = {
      secret = google_secret_manager_secret.settings.secret_id
      file   = "adspend.env"
    }
    accounts = {
      secret = google_secret_manager_secret.accounts.secret_id
      file   = "accounts.toml"
    }
  }
  mounted_secrets = local.live ? local.secret_files : {}

  job_env = merge(
    {
      ADSPEND_MODE                        = var.mode
      ADSPEND_WAREHOUSE                   = "bigquery"
      ADSPEND_ARCHIVE                     = "gcs"
      ADSPEND_BIGQUERY__PROJECT           = var.project_id
      ADSPEND_BIGQUERY__LOCATION          = var.bigquery_location
      ADSPEND_BIGQUERY__LANDING_DATASET   = google_bigquery_dataset.landing.dataset_id
      ADSPEND_BIGQUERY__ANALYTICS_DATASET = google_bigquery_dataset.analytics.dataset_id
      ADSPEND_GCS__BUCKET                 = google_storage_bucket.raw.name
    },
    local.live ? {
      ADSPEND_ENV_FILE      = "/secrets/settings/adspend.env"
      ADSPEND_ACCOUNTS_FILE = "/secrets/accounts/accounts.toml"
    } : {},
    # The job proves itself to the app with its own identity token; no secret is needed.
    var.clients_from_app ? {
      ADSPEND_APP__URL = local.web_url
    } : {},
  )
}

resource "google_service_account" "job" {
  account_id   = "adspend-job"
  display_name = "adspend daily job"
  description  = "Runs the daily job: writes its two datasets and the raw archive, and reads its secrets in live mode."

  depends_on = [google_project_service.used]
}

resource "google_service_account" "scheduler" {
  account_id   = "adspend-scheduler"
  display_name = "adspend scheduler"
  description  = "Starts the daily job on its schedule, and can do nothing else."

  depends_on = [google_project_service.used]
}

# Containers only: the values are added with gcloud from a file, so they never pass through
# Terraform or its state. docs/setup/google-cloud.md, section Live mode.
resource "google_secret_manager_secret" "settings" {
  secret_id = "adspend-settings"

  replication {
    auto {}
  }

  depends_on = [google_project_service.used]
}

resource "google_secret_manager_secret" "accounts" {
  secret_id = "adspend-accounts"

  replication {
    auto {}
  }

  depends_on = [google_project_service.used]
}

resource "google_cloud_run_v2_job" "daily" {
  name                = "adspend-daily"
  location            = var.region
  deletion_protection = var.allow_destroy == false

  template {
    task_count = 1

    template {
      service_account = google_service_account.job.email
      timeout         = "1800s"
      # No retry the same day: the next run lands the same days again.
      max_retries = 0

      containers {
        image = local.placeholder_image
        args  = ["daily"]

        resources {
          limits = {
            cpu    = "1"
            memory = "1Gi"
          }
        }

        dynamic "env" {
          for_each = local.job_env
          content {
            name  = env.key
            value = env.value
          }
        }

        dynamic "volume_mounts" {
          for_each = local.mounted_secrets
          content {
            name       = volume_mounts.key
            mount_path = "/secrets/${volume_mounts.key}"
          }
        }
      }

      dynamic "volumes" {
        for_each = local.mounted_secrets
        content {
          name = volumes.key
          secret {
            secret = volumes.value.secret
            items {
              version = local.secret_versions[volumes.value.secret]
              path    = volumes.value.file
            }
          }
        }
      }
    }
  }

  lifecycle {
    # The deploy workflow sets the image with gcloud, which also records itself as the client.
    ignore_changes = [
      client,
      client_version,
      launch_stage,
      template[0].template[0].containers[0].image,
    ]

    precondition {
      condition     = alltrue([for mounted in values(local.mounted_secrets) : contains(keys(local.secret_versions), mounted.secret)])
      error_message = "Each secret the job mounts in live mode needs its version in infra/secrets.tf; docs/runbooks/secrets.md says how to find it."
    }
  }

  depends_on = [
    google_project_service.used,
    google_secret_manager_secret_iam_member.job_reads_secrets,
  ]
}

resource "google_cloud_scheduler_job" "daily" {
  name             = "adspend-daily"
  description      = "Starts the adspend-daily Cloud Run job."
  schedule         = var.schedule
  time_zone        = var.time_zone
  region           = var.region
  attempt_deadline = "120s"

  http_target {
    http_method = "POST"
    uri         = "https://run.googleapis.com/v2/projects/${var.project_id}/locations/${var.region}/jobs/${google_cloud_run_v2_job.daily.name}:run"

    oauth_token {
      service_account_email = google_service_account.scheduler.email
      scope                 = "https://www.googleapis.com/auth/cloud-platform"
    }
  }

  depends_on = [google_cloud_run_v2_job_iam_member.scheduler_starts_job]
}
