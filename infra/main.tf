# Everything the app needs in Google Cloud, with the least access possible:
# - a dataset with the query log, the feedback table and two usage views
# - a service account for the hosted app that can run queries, read the data
#   and append to the log, but cannot change or delete any other data
#
# Works in the free BigQuery sandbox (no billing account).

locals {
  log_dataset = "${var.project_id}.${var.log_dataset_id}"
}

resource "google_project_service" "iam" {
  service            = "iam.googleapis.com"
  disable_on_destroy = false
}

resource "google_bigquery_dataset" "logs" {
  dataset_id                 = var.log_dataset_id
  location                   = var.location
  description                = "Chat with Your Data: questions, feedback and usage views."
  delete_contents_on_destroy = true

  lifecycle {
    # The BigQuery sandbox sets a 60-day expiration on its own.
    ignore_changes = [default_table_expiration_ms, default_partition_expiration_ms]
  }
}

resource "google_bigquery_table" "query_log" {
  dataset_id          = google_bigquery_dataset.logs.dataset_id
  table_id            = "query_log"
  description         = "One row per question: the SQL, cost, time and outcome."
  schema              = file("${path.module}/schemas/query_log.json")
  clustering          = ["dataset", "succeeded"]
  deletion_protection = false

  time_partitioning {
    type  = "DAY"
    field = "asked_at"
  }

  lifecycle {
    ignore_changes = [expiration_time]
  }
}

resource "google_bigquery_table" "feedback" {
  dataset_id          = google_bigquery_dataset.logs.dataset_id
  table_id            = "feedback"
  description         = "Thumbs up / down that users gave to answers."
  schema              = file("${path.module}/schemas/feedback.json")
  deletion_protection = false

  time_partitioning {
    type  = "DAY"
    field = "rated_at"
  }

  lifecycle {
    ignore_changes = [expiration_time]
  }
}

resource "google_bigquery_table" "question_feedback" {
  dataset_id          = google_bigquery_dataset.logs.dataset_id
  table_id            = "question_feedback"
  description         = "Each question with its latest thumbs up / down."
  deletion_protection = false

  view {
    use_legacy_sql = false
    query          = <<-SQL
      SELECT q.*, f.rating
      FROM `${local.log_dataset}.${google_bigquery_table.query_log.table_id}` AS q
      LEFT JOIN (
        SELECT question_id, ARRAY_AGG(rating ORDER BY rated_at DESC LIMIT 1)[OFFSET(0)] AS rating
        FROM `${local.log_dataset}.${google_bigquery_table.feedback.table_id}`
        GROUP BY question_id
      ) AS f
      USING (question_id)
    SQL
  }
}

resource "google_bigquery_table" "daily_usage" {
  dataset_id          = google_bigquery_dataset.logs.dataset_id
  table_id            = "daily_usage"
  description         = "Per day: questions, success rate, blocked queries, cost and feedback."
  deletion_protection = false

  view {
    use_legacy_sql = false
    query          = <<-SQL
      SELECT
        DATE(asked_at) AS day,
        dataset,
        COUNT(*) AS questions,
        COUNTIF(succeeded) AS answered,
        ROUND(100 * SAFE_DIVIDE(COUNTIF(succeeded), COUNT(*)), 1) AS answered_pct,
        ROUND(100 * SAFE_DIVIDE(COUNTIF(succeeded AND attempts = 1), COUNT(*)), 1) AS first_try_pct,
        COUNTIF(error_type IN ('unsafe', 'personal_data', 'cost_limit')) AS blocked,
        ROUND(AVG(seconds), 1) AS avg_seconds,
        ROUND(SUM(bytes_processed) / 1e6, 1) AS mb_scanned,
        COUNTIF(rating = 'up') AS thumbs_up,
        COUNTIF(rating = 'down') AS thumbs_down
      FROM `${local.log_dataset}.${google_bigquery_table.question_feedback.table_id}`
      GROUP BY day, dataset
    SQL
  }
}

# ---------- service account for the hosted app ----------

resource "google_service_account" "app" {
  account_id   = var.service_account_id
  display_name = "Chat with Your Data (read-only app)"
  description  = "Runs read-only queries and appends to the query log."
  depends_on   = [google_project_service.iam]
}

# Run query jobs in this project (billed to the project; free in the sandbox).
resource "google_project_iam_member" "job_user" {
  project = var.project_id
  role    = "roles/bigquery.jobUser"
  member  = "serviceAccount:${google_service_account.app.email}"
}

# Append to the log tables and read the usage views. Nothing outside this dataset.
resource "google_bigquery_dataset_iam_member" "logs_editor" {
  dataset_id = google_bigquery_dataset.logs.dataset_id
  role       = "roles/bigquery.dataEditor"
  member     = "serviceAccount:${google_service_account.app.email}"
}

# Read-only access to your own data, if you use it (the public data needs nothing).
resource "google_bigquery_dataset_iam_member" "readers" {
  for_each   = toset(var.readable_datasets)
  dataset_id = each.value
  role       = "roles/bigquery.dataViewer"
  member     = "serviceAccount:${google_service_account.app.email}"
}
