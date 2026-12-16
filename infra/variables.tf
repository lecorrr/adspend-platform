variable "project_id" {
  description = "The Google Cloud project for everything here, created and linked to billing by hand."
  type        = string

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{4,28}[a-z0-9]$", var.project_id))
    error_message = "A project id is 6 to 30 lowercase letters, digits and hyphens, and starts with a letter."
  }
}

variable "region" {
  description = "Where the bucket, the image registry, the job and its schedule live."
  type        = string
  default     = "us-central1"

  validation {
    condition     = contains(["us-central1", "us-east1", "us-west1"], var.region)
    error_message = "The free tier's Cloud Storage is in us-central1, us-east1 and us-west1 only."
  }
}

variable "bigquery_location" {
  description = "The location of both datasets; it has to match ADSPEND_BIGQUERY__LOCATION."
  type        = string
  default     = "US"
}

variable "billing_account" {
  description = "The billing account the project is linked to, which the budget watches: gcloud billing accounts list."
  type        = string

  validation {
    condition     = can(regex("^[0-9A-F]{6}-[0-9A-F]{6}-[0-9A-F]{6}$", var.billing_account))
    error_message = "A billing account id looks like 012345-6789AB-CDEF01."
  }
}

variable "budget_amount" {
  description = "The monthly budget, a whole amount in the billing account's currency: 5 for USD, or 200 for UAH."
  type        = number

  validation {
    condition     = var.budget_amount >= 1 && floor(var.budget_amount) == var.budget_amount
    error_message = "The budget is a whole amount of at least 1."
  }
}

variable "github_repository_id" {
  description = "The numeric id of the repository that may deploy; GitHub never gives it to another repository."
  type        = string

  validation {
    condition     = can(regex("^[0-9]+$", var.github_repository_id))
    error_message = "The repository id is a number: gh api repos/OWNER/NAME --jq .id"
  }
}

variable "github_owner_id" {
  description = "The numeric id of the repository's owner."
  type        = string

  validation {
    condition     = can(regex("^[0-9]+$", var.github_owner_id))
    error_message = "The owner id is a number: gh api repos/OWNER/NAME --jq .owner.id"
  }
}

variable "mode" {
  description = "synthetic: the job lands data from the fake platforms and needs no secret. live: it calls the real APIs with the settings and accounts files kept in Secret Manager."
  type        = string
  default     = "synthetic"

  validation {
    condition     = contains(["synthetic", "live"], var.mode)
    error_message = "The mode is synthetic or live."
  }
}

variable "schedule" {
  description = "When the daily run starts, as cron in time_zone. By morning the platforms have closed the day before."
  type        = string
  default     = "17 6 * * *"
}

variable "time_zone" {
  description = "The time zone of the schedule."
  type        = string
  default     = "Europe/Kyiv"
}

variable "alert_email" {
  description = "Where to e-mail when a run of the job fails. Cloud Monitoring charges about $0.10 a month for the alert, so there is none unless this is set."
  type        = string
  default     = null

  validation {
    condition     = var.alert_email == null ? true : can(regex("^[^@[:space:]]+@[^@[:space:]]+$", var.alert_email))
    error_message = "This is not an e-mail address."
  }
}

variable "raw_retention_days" {
  description = "How many days the raw archive keeps each API answer before Cloud Storage deletes it."
  type        = number
  default     = 400

  validation {
    condition     = var.raw_retention_days >= 1 && floor(var.raw_retention_days) == var.raw_retention_days
    error_message = "The retention is a whole number of days, at least 1."
  }
}

variable "allow_destroy" {
  description = "Whether terraform destroy may delete the job, the datasets with their tables and the bucket with its objects. Set it to true and apply before tearing everything down."
  type        = bool
  default     = false
}

variable "web" {
  description = "Whether to run the app: a Cloud Run service and its migration job. Add the two secret values first (docs/setup/google-cloud.md, The app), because the service reads them when it starts."
  type        = bool
  default     = false
}

variable "clients_from_app" {
  description = "Whether the daily job takes the clients and budgets from the app, and sends it the pacing, instead of the files. Turn it on once the app has clients with ad accounts."
  type        = bool
  default     = false

  validation {
    condition     = var.clients_from_app == false || var.web
    error_message = "The daily job can take its clients from the app only when the app runs: set web = true as well."
  }
}

variable "assistant" {
  description = "Whether the app has the assistant's page: the warehouse's MCP server as a private Cloud Run service, and the Gemini key the app reads. Add the key's value first (docs/setup/assistant.md), because the app reads it when it starts."
  type        = bool
  default     = false

  validation {
    condition     = var.assistant == false || var.web
    error_message = "The assistant is a page of the app: set web = true as well."
  }
}

variable "alerts_telegram_chat" {
  description = "The Telegram chat the app posts its alerts to: its number (a group's is negative) or a channel's @name. Empty keeps the alerts on the app's pages. Add the bot's token to its secret first (docs/setup/alerts.md), because the app reads it when it starts."
  type        = string
  default     = ""

  validation {
    condition     = var.alerts_telegram_chat == "" || can(regex("^(-?[0-9]+|@[A-Za-z0-9_]{5,})$", var.alerts_telegram_chat))
    error_message = "A chat is its number, negative for a group, or a channel's @name."
  }

  validation {
    condition     = var.alerts_telegram_chat == "" || var.web
    error_message = "The alerts are the app's: set web = true as well."
  }
}
