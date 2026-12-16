# Deploys from GitHub Actions without key files: a release workflow of one repository proves
# who it is with GitHub's OIDC token and acts as the deploy service account for an hour.

resource "google_artifact_registry_repository" "images" {
  # checkov:skip=CKV_GCP_84: Google-managed encryption; a Cloud KMS key is not in the free tier

  location      = var.region
  repository_id = "adspend"
  description   = "Images of the daily job, one per release."
  format        = "DOCKER"

  # The free tier holds 0.5 GB. Keep the two newest images of each kind, the one that runs and
  # the one before it for a rollback, and delete every other once it is a day old: waiting a week
  # kept five of each after a busy week in December 2026.
  cleanup_policy_dry_run = false
  cleanup_policies {
    id     = "delete-after-a-day"
    action = "DELETE"
    condition {
      tag_state  = "ANY"
      older_than = "1d"
    }
  }
  cleanup_policies {
    id     = "keep-the-last-two"
    action = "KEEP"
    most_recent_versions {
      keep_count = 2
    }
  }

  # Scanning is billed per image; CI audits the Python packages with pip-audit instead.
  vulnerability_scanning_config {
    enablement_config = "DISABLED"
  }

  depends_on = [google_project_service.used]
}

resource "google_iam_workload_identity_pool" "github" {
  workload_identity_pool_id = "github"
  display_name              = "GitHub Actions"
  description               = "Short-lived credentials for this repository's release workflows."

  depends_on = [google_project_service.used]
}

resource "google_iam_workload_identity_pool_provider" "github" {
  # checkov:skip=CKV_GCP_125: the condition checks GitHub's numeric owner and repository ids and the tag,
  # which google-github-actions/auth advises over the names in the sub claim

  workload_identity_pool_id          = google_iam_workload_identity_pool.github.workload_identity_pool_id
  workload_identity_pool_provider_id = "adspend-platform"
  display_name                       = "adspend-platform"
  description                        = "Workflows of one repository, on release tags only."

  attribute_mapping = {
    "google.subject"                = "assertion.sub"
    "attribute.repository_id"       = "assertion.repository_id"
    "attribute.repository_owner_id" = "assertion.repository_owner_id"
    "attribute.ref"                 = "assertion.ref"
  }

  # Numeric ids, because GitHub can give a deleted repository's name to someone else.
  attribute_condition = join(" && ", [
    "assertion.repository_owner_id == '${var.github_owner_id}'",
    "assertion.repository_id == '${var.github_repository_id}'",
    "assertion.ref.startsWith('refs/tags/v')",
  ])

  oidc {
    issuer_uri = "https://token.actions.githubusercontent.com"
  }
}

resource "google_service_account" "deploy" {
  account_id   = "adspend-deploy"
  display_name = "adspend deploy"
  description  = "Pushes release images and points the daily job at them, from GitHub Actions."

  depends_on = [google_project_service.used]
}
