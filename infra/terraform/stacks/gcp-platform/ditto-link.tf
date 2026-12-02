# Payload is written directly to Secret Manager via `heyditto apps secret rotate
# dittobench-0f6392 --gcp-secret platform-ditto-link-client-secret --project ditto-app-dev`,
# never Terraform state or GitHub.
resource "google_secret_manager_secret" "ditto_link_client_secret" {
  project   = var.project
  secret_id = "platform-ditto-link-client-secret"
  replication {
    auto {}
  }
  lifecycle {
    prevent_destroy = true
  }
}

# Match the identity attached to the Platform app VMs; do not grant CI access.
resource "google_secret_manager_secret_iam_member" "ditto_link_platform_access" {
  project   = var.project
  secret_id = google_secret_manager_secret.ditto_link_client_secret.secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${var.platform_dedicated_identity_attached ? local.platform_api_sa_email : local.run_sa_email}"
}
