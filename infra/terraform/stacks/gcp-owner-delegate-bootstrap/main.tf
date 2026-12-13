# Operator bootstrap. The collector deployment identities have no KMS role.
terraform {
  required_version = ">= 1.10.0"
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "6.50.0"
    }
  }
  backend "gcs" {
    bucket = "sn118-gamma-custody-tfstate"
    prefix = "gcp-owner-delegate-bootstrap"
  }
}

locals {
  project = "sn118-gamma-custody"
}

provider "google" {
  project = local.project
  region  = "us-central1"
}

# A one-time owner ceremony, separate from collector state and CI identities.
# Only the explicit commissioning plan may temporarily enable this version.
variable "commission_for_proof" {
  type        = bool
  default     = false
  nullable    = false
  description = "Enable only to sign the fixed possession challenge, then apply defaults immediately."
}

resource "google_project_service" "kms" {
  project            = local.project
  service            = "cloudkms.googleapis.com"
  disable_on_destroy = false
  lifecycle { prevent_destroy = true }
}

resource "google_project_iam_audit_config" "kms" {
  project = local.project
  service = google_project_service.kms.service
  audit_log_config { log_type = "ADMIN_READ" }
  audit_log_config { log_type = "DATA_READ" }
  audit_log_config { log_type = "DATA_WRITE" }
  lifecycle { prevent_destroy = true }
}

resource "google_kms_key_ring" "owner" {
  project    = local.project
  name       = "sn118-owner"
  location   = "us-central1"
  depends_on = [google_project_iam_audit_config.kms]
  lifecycle { prevent_destroy = true }
}

# Each version is a different SS58 address. Never auto-rotate a live delegate.
resource "google_kms_crypto_key" "delegate" {
  name                          = "finney-delegate"
  key_ring                      = google_kms_key_ring.owner.id
  purpose                       = "ASYMMETRIC_SIGN"
  skip_initial_version_creation = true
  version_template {
    algorithm        = "EC_SIGN_ED25519"
    protection_level = "SOFTWARE"
  }
  lifecycle { prevent_destroy = true }
}

resource "google_kms_crypto_key_version" "delegate" {
  crypto_key = google_kms_crypto_key.delegate.id
  state      = var.commission_for_proof ? "ENABLED" : "DISABLED"
  lifecycle { prevent_destroy = true }
}
