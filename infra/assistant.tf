# The assistant: the warehouse's MCP server as a private Cloud Run service only the app may call,
# and the Gemini key the app's page reads. The key's secret exists from the first apply so its
# value can be added first; the service and the app's settings come with assistant = true.
# docs/setup/assistant.md, section On Google Cloud.

locals {
  mcp_service_name = "adspend-mcp"
  # Cloud Run's deterministic address, known before the service exists: the app is told where
  # the server is, and whom the identity token it sends there is for.
  mcp_url = "https://${local.mcp_service_name}-${data.google_project.this.number}.${var.region}.run.app"

  mcp_env = {
    ADSPEND_WAREHOUSE                   = "bigquery"
    ADSPEND_BIGQUERY__PROJECT           = var.project_id
    ADSPEND_BIGQUERY__LOCATION          = var.bigquery_location
    ADSPEND_BIGQUERY__ANALYTICS_DATASET = google_bigquery_dataset.analytics.dataset_id
  }

  assistant_env = var.assistant ? {
    ADSPEND_WEB_ASSISTANT_MCP_URL      = "${local.mcp_url}/mcp"
    ADSPEND_WEB_ASSISTANT_MCP_AUDIENCE = local.mcp_url
  } : {}

  assistant_secrets = var.assistant ? {
    ADSPEND_WEB_GEMINI_API_KEY = google_secret_manager_secret.gemini_api_key.secret_id
  } : {}
}

resource "google_service_account" "mcp" {
  account_id   = "adspend-mcp"
  display_name = "adspend MCP server"
  description  = "Runs the warehouse's MCP server: reads the analytics dataset, and nothing else."

  depends_on = [google_project_service.used]
}

# A container only, as for the app's secrets: the key is added with gcloud, never through
# Terraform or its state.
resource "google_secret_manager_secret" "gemini_api_key" {
  secret_id = "adspend-gemini-api-key"

  replication {
    auto {}
  }

  depends_on = [google_project_service.used]
}

resource "google_cloud_run_v2_service" "mcp" {
  count = var.assistant ? 1 : 0

  name                = local.mcp_service_name
  location            = var.region
  deletion_protection = var.allow_destroy == false
  # The app's calls come over Cloud Run's own front end, so the service is reachable there, and
  # Cloud Run lets a request through only with an identity token of an account that may invoke
  # it: the app's, below.
  ingress = "INGRESS_TRAFFIC_ALL"

  template {
    service_account                  = google_service_account.mcp.email
    timeout                          = "60s"
    max_instance_request_concurrency = 20

    scaling {
      min_instance_count = 0
      max_instance_count = 1
    }

    containers {
      # Google's sample, until the deploy workflow sets the release's job image and its
      # arguments: adspend mcp --http --host=0.0.0.0, on Cloud Run's $PORT.
      image = local.placeholder_service_image

      resources {
        limits = {
          cpu    = "1"
          memory = "512Mi"
        }
        cpu_idle = true
      }

      dynamic "env" {
        for_each = local.mcp_env
        content {
          name  = env.key
          value = env.value
        }
      }
    }
  }

  lifecycle {
    ignore_changes = [
      client,
      client_version,
      launch_stage,
      template[0].containers[0].image,
      template[0].containers[0].args,
    ]
  }

  depends_on = [google_project_service.used]
}
