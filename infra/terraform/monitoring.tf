# P17 / F25-16 (4 Dec): the out-of-memory restart of 4 Dec told nobody. With var.alert_email
# set, Cloud Monitoring mails you when a job-engine service runs out of memory or logs an
# ERROR, and when /health of job-engine-dev stops answering. Nothing is made while
# alert_email is empty. The bot's logs carry a severity since P17 (src/jobengine/logsetup.py).

locals {
  alerts = var.alert_email != "" ? 1 : 0
}

resource "google_project_service" "monitoring" {
  count              = local.alerts
  service            = "monitoring.googleapis.com"
  disable_on_destroy = false
}

resource "google_monitoring_notification_channel" "email" {
  count        = local.alerts
  display_name = "Job Engine alerts"
  type         = "email"
  labels = {
    email_address = var.alert_email
  }
  depends_on = [google_project_service.monitoring]
}

resource "google_monitoring_alert_policy" "crash" {
  count        = local.alerts
  display_name = "Job Engine: out of memory or an ERROR"
  combiner     = "OR"

  conditions {
    display_name = "Memory limit exceeded or an ERROR line"
    condition_matched_log {
      filter = join(" ", [
        "resource.type=\"cloud_run_revision\"",
        "resource.labels.service_name=starts_with(\"job-engine-\")",
        "(textPayload:\"Memory limit\" OR severity>=ERROR)",
      ])
    }
  }

  alert_strategy {
    notification_rate_limit {
      period = "3600s" # at most one mail an hour
    }
    auto_close = "86400s"
  }

  notification_channels = [google_monitoring_notification_channel.email[0].id]
}

resource "google_monitoring_uptime_check_config" "dev_health" {
  count        = local.alerts
  display_name = "job-engine-dev /health"
  timeout      = "10s"
  period       = "900s" # every 15 minutes

  http_check {
    path         = "/health"
    port         = 443
    use_ssl      = true
    validate_ssl = true
  }

  monitored_resource {
    type = "uptime_url"
    labels = {
      project_id = var.project_id
      host       = trimsuffix(trimprefix(google_cloud_run_v2_service.job_engine["dev"].uri, "https://"), "/")
    }
  }

  depends_on = [google_project_service.monitoring]
}

resource "google_monitoring_alert_policy" "dev_down" {
  count        = local.alerts
  display_name = "Job Engine: job-engine-dev /health does not answer"
  combiner     = "OR"

  conditions {
    display_name = "Uptime check failed"
    condition_threshold {
      filter          = "metric.type=\"monitoring.googleapis.com/uptime_check/check_passed\" AND resource.type=\"uptime_url\" AND metric.label.check_id=\"${google_monitoring_uptime_check_config.dev_health[0].uptime_check_id}\""
      comparison      = "COMPARISON_GT"
      threshold_value = 1
      duration        = "1800s"
      aggregations {
        alignment_period     = "1200s"
        per_series_aligner   = "ALIGN_NEXT_OLDER"
        cross_series_reducer = "REDUCE_COUNT_FALSE"
        group_by_fields      = ["resource.label.host"]
      }
    }
  }

  notification_channels = [google_monitoring_notification_channel.email[0].id]
}
