# The version of each secret the app and the jobs read. Pinned rather than "latest": a new value
# reaches them through a reviewed change to this list, and the apply after it makes the new
# revisions that read it, while a revision rolled back to keeps the version it had. A secret
# with no value yet, such as the job's two in synthetic mode, has no entry until it has one.
# docs/runbooks/secrets.md says how to add a version and move to it.
locals {
  secret_versions = {
    "adspend-web-database-url"      = 1
    "adspend-web-secret-key"        = 1
    "adspend-alerts-telegram-token" = 1
  }
}
