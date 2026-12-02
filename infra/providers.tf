provider "google" {
  project = var.project_id
  region  = var.region

  default_labels = {
    app        = "adspend"
    managed-by = "terraform"
  }
}

# The Billing Budgets API refuses user credentials that name no quota project, so the budget
# alone is sent with this project as its quota project.
provider "google" {
  alias                 = "billing"
  project               = var.project_id
  billing_project       = var.project_id
  user_project_override = true
}
