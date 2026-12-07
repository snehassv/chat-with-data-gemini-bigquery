output "query_log_dataset" {
  description = "Put this in .env (or Streamlit secrets) as QUERY_LOG_DATASET."
  value       = local.log_dataset
}

output "service_account_email" {
  description = "The service account the hosted app runs as."
  value       = google_service_account.app.email
}
