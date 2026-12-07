variable "project_id" {
  description = "Google Cloud project that runs the queries and holds the logs."
  type        = string
}

variable "location" {
  description = "BigQuery location. Must match the data you query (the public theLook data is in US)."
  type        = string
  default     = "US"
}

variable "log_dataset_id" {
  description = "Dataset for the query log, the feedback and the usage views."
  type        = string
  default     = "chat_with_data_logs"
}

variable "service_account_id" {
  description = "Name of the service account the hosted app runs as."
  type        = string
  default     = "chat-with-data-app"
}

variable "readable_datasets" {
  description = "Your own datasets the app may read, for example [\"raw\"] for the Netflix table. Public datasets need nothing here."
  type        = list(string)
  default     = []
}
