# The budget e-mails the billing account's administrators; the failure alert is optional because
# Cloud Monitoring charges for it.

resource "google_billing_budget" "monthly" {
  provider        = google.billing
  billing_account = var.billing_account
  display_name    = "adspend ${var.project_id}"

  budget_filter {
    projects = ["projects/${data.google_project.this.number}"]
    # Costs before any credit, so neither the free trial nor a free-tier discount hides a charge.
    credit_types_treatment = "EXCLUDE_ALL_CREDITS"
    calendar_period        = "MONTH"
  }

  amount {
    specified_amount {
      units = tostring(var.budget_amount)
    }
  }

  threshold_rules {
    threshold_percent = 0.5
  }
  threshold_rules {
    threshold_percent = 0.9
  }
  threshold_rules {
    threshold_percent = 1.0
  }
  threshold_rules {
    threshold_percent = 1.0
    spend_basis       = "FORECASTED_SPEND"
  }

  depends_on = [google_project_service.used]
}

resource "google_monitoring_notification_channel" "email" {
  count        = var.alert_email == null ? 0 : 1
  display_name = "adspend failures"
  type         = "email"

  labels = {
    email_address = var.alert_email
  }

  depends_on = [google_project_service.used]
}

resource "google_monitoring_alert_policy" "daily_failed" {
  count        = var.alert_email == null ? 0 : 1
  display_name = "adspend-daily failed"
  combiner     = "OR"
  severity     = "ERROR"

  conditions {
    display_name = "A run of adspend-daily failed"

    condition_threshold {
      filter = join(" AND ", [
        "resource.type = \"cloud_run_job\"",
        "resource.labels.job_name = \"${google_cloud_run_v2_job.daily.name}\"",
        "metric.type = \"run.googleapis.com/job/completed_task_attempt_count\"",
        "metric.labels.result = \"failed\"",
      ])
      comparison      = "COMPARISON_GT"
      threshold_value = 0
      duration        = "0s"

      aggregations {
        alignment_period   = "300s"
        per_series_aligner = "ALIGN_SUM"
      }

      trigger {
        count = 1
      }
    }
  }

  alert_strategy {
    auto_close = "86400s"
  }

  documentation {
    mime_type = "text/markdown"
    content   = "The daily run failed; its logs are under Cloud Run, Jobs, adspend-daily. The next run lands the same days again. To run it now: `gcloud run jobs execute adspend-daily --region ${var.region}`"
  }

  notification_channels = [google_monitoring_notification_channel.email[0].id]
}
