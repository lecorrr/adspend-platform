# The app: a Cloud Run service on Postgres at Neon, and a job that migrates its database before
# each release. Its secrets exist from the first apply so their values can be added first; the
# service and the job come with web = true. docs/setup/google-cloud.md, section The app.

locals {
  web_service_name = "adspend-web"
  # Cloud Run's deterministic address, known before the service exists, so the service can be
  # told its own host and the daily job where to find it.
  web_host = "${local.web_service_name}-${data.google_project.this.number}.${var.region}.run.app"
  web_url  = "https://${local.web_host}"

  web_secrets = {
    ADSPEND_WEB_DATABASE_URL = google_secret_manager_secret.web_database_url.secret_id
    ADSPEND_WEB_SECRET_KEY   = google_secret_manager_secret.web_secret_key.secret_id
  }

  web_env = {
    ADSPEND_WEB_ALLOWED_HOSTS = local.web_host
    # Cloud Run's front end, the one proxy that appends to X-Forwarded-For.
    ADSPEND_WEB_PROXIES      = "1"
    ADSPEND_WEB_API_AUDIENCE = local.web_url
    ADSPEND_WEB_API_CALLERS  = google_service_account.job.email
  }

  # With a chat, the app posts its alerts to it straight to Telegram, at the daily run's request
  # (decision record 11); without one they stay on its pages.
  alerts_to_telegram = var.alerts_telegram_chat != ""

  alerts_env = local.alerts_to_telegram ? {
    ADSPEND_WEB_ALERTS_TELEGRAM_CHAT = var.alerts_telegram_chat
  } : {}

  alerts_secrets = local.alerts_to_telegram ? {
    ADSPEND_WEB_ALERTS_TELEGRAM_TOKEN = google_secret_manager_secret.alerts_telegram_token.secret_id
  } : {}

  # The service's own: the migration job needs neither the assistant nor the alerts.
  web_service_env     = merge(local.web_env, local.assistant_env, local.alerts_env)
  web_service_secrets = merge(local.web_secrets, local.assistant_secrets, local.alerts_secrets)

  # Google's sample images, until the deploy workflow sets the release's.
  placeholder_service_image = "us-docker.pkg.dev/cloudrun/container/hello:latest"
}

resource "google_service_account" "web" {
  account_id   = "adspend-web"
  display_name = "adspend app"
  description  = "Runs the app and its migrations: reads its secrets, and calls the MCP server when the assistant runs."

  depends_on = [google_project_service.used]
}

# Containers only, as for the daily job: the values are added with gcloud, never through
# Terraform or its state.
resource "google_secret_manager_secret" "web_database_url" {
  secret_id = "adspend-web-database-url"

  replication {
    auto {}
  }

  depends_on = [google_project_service.used]
}

resource "google_secret_manager_secret" "web_secret_key" {
  secret_id = "adspend-web-secret-key"

  replication {
    auto {}
  }

  depends_on = [google_project_service.used]
}

# The alerts' bot token, a container as well: it exists from this apply so its value can be added
# before alerts_telegram_chat turns the alerts on.
resource "google_secret_manager_secret" "alerts_telegram_token" {
  secret_id = "adspend-alerts-telegram-token"

  replication {
    auto {}
  }

  depends_on = [google_project_service.used]
}

resource "google_cloud_run_v2_service" "web" {
  count = var.web ? 1 : 0

  name                = local.web_service_name
  location            = var.region
  ingress             = "INGRESS_TRAFFIC_ALL"
  deletion_protection = var.allow_destroy == false
  # Public, as a web app with its own sign-in is: anyone may reach the sign-in page, Django decides
  # the rest, and the API checks the job's Google identity token itself. With the invoker check
  # off, no allUsers binding is needed.
  invoker_iam_disabled = true

  template {
    service_account                  = google_service_account.web.email
    timeout                          = "60s"
    max_instance_request_concurrency = 8

    # Scales to zero when idle; two instances at most keep the bill and Neon's connections small.
    scaling {
      min_instance_count = 0
      max_instance_count = 2
    }

    containers {
      image = local.placeholder_service_image

      resources {
        limits = {
          cpu    = "1"
          memory = "512Mi"
        }
        # CPU only while a request is served: the free tier's request-based billing.
        cpu_idle = true
      }

      dynamic "env" {
        for_each = local.web_service_env
        content {
          name  = env.key
          value = env.value
        }
      }

      dynamic "env" {
        for_each = local.web_service_secrets
        content {
          name = env.key
          value_source {
            secret_key_ref {
              secret  = env.value
              version = local.secret_versions[env.value]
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
      template[0].containers[0].image,
    ]

    precondition {
      condition     = alltrue([for secret in values(local.web_service_secrets) : contains(keys(local.secret_versions), secret)])
      error_message = "Each secret the app reads needs its version in infra/secrets.tf; docs/runbooks/secrets.md says how to find it."
    }
  }

  depends_on = [
    google_project_service.used,
    google_secret_manager_secret_iam_member.web_reads_secrets,
  ]
}

resource "google_cloud_run_v2_job" "web_migrate" {
  count = var.web ? 1 : 0

  name                = "adspend-web-migrate"
  location            = var.region
  deletion_protection = var.allow_destroy == false

  template {
    task_count = 1

    template {
      service_account = google_service_account.web.email
      timeout         = "600s"
      max_retries     = 0

      containers {
        image   = local.placeholder_image
        command = ["adspend-web"]
        args    = ["migrate", "--no-input"]

        resources {
          limits = {
            cpu    = "1"
            memory = "512Mi"
          }
        }

        dynamic "env" {
          for_each = local.web_secrets
          content {
            name = env.key
            value_source {
              secret_key_ref {
                secret  = env.value
                version = local.secret_versions[env.value]
              }
            }
          }
        }
      }
    }
  }

  lifecycle {
    ignore_changes = [
      client,
      client_version,
      launch_stage,
      template[0].template[0].containers[0].image,
    ]

    precondition {
      condition     = alltrue([for secret in values(local.web_secrets) : contains(keys(local.secret_versions), secret)])
      error_message = "Each secret the migration reads needs its version in infra/secrets.tf; docs/runbooks/secrets.md says how to find it."
    }
  }

  depends_on = [
    google_project_service.used,
    google_secret_manager_secret_iam_member.web_reads_secrets,
  ]
}
