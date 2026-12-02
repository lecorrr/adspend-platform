# Where the data lives: the raw archive and the two datasets. The job may add to them; only
# Terraform creates them.

resource "google_storage_bucket" "raw" {
  # checkov:skip=CKV_GCP_62: the job only adds objects; Cloud Audit Logs record changes to the bucket
  # checkov:skip=CKV_GCP_78: objects are written once and never replaced, and soft delete keeps a deleted one 7 days

  name                        = "${var.project_id}-adspend-raw"
  location                    = upper(var.region)
  storage_class               = "STANDARD"
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = var.allow_destroy

  lifecycle_rule {
    condition {
      age = var.raw_retention_days
    }
    action {
      type = "Delete"
    }
  }

  depends_on = [google_project_service.used]
}

resource "google_bigquery_dataset" "landing" {
  # checkov:skip=CKV_GCP_81: Google-managed encryption; a Cloud KMS key is not in the free tier

  dataset_id                 = "adspend_landing"
  location                   = var.bigquery_location
  description                = "Campaign days and exchange rates as the platforms reported them, written by the daily job."
  delete_contents_on_destroy = var.allow_destroy

  depends_on = [google_project_service.used]
}

resource "google_bigquery_dataset" "analytics" {
  # checkov:skip=CKV_GCP_81: Google-managed encryption; a Cloud KMS key is not in the free tier

  dataset_id                 = "adspend_analytics"
  location                   = var.bigquery_location
  description                = "The dbt models: the fact table, the monthly reports and budget pacing."
  delete_contents_on_destroy = var.allow_destroy

  depends_on = [google_project_service.used]
}
