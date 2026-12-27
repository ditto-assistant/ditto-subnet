mock_provider "google" {}

run "sealed_by_default" {
  command = plan
  assert {
    condition = (
      google_kms_crypto_key_version.delegate.state == "DISABLED" &&
      google_kms_crypto_key.delegate.skip_initial_version_creation &&
      google_kms_crypto_key.delegate.purpose == "ASYMMETRIC_SIGN" &&
      google_kms_crypto_key.delegate.version_template[0].algorithm == "EC_SIGN_ED25519" &&
      google_kms_crypto_key.delegate.version_template[0].protection_level == "SOFTWARE"
    )
    error_message = "Only a single disabled Ed25519 delegate is expected."
  }
  assert {
    condition = (
      google_project_iam_audit_config.kms.service == "cloudkms.googleapis.com" &&
      toset([for log in google_project_iam_audit_config.kms.audit_log_config : log.log_type]) == toset(["DATA_READ", "DATA_WRITE", "ADMIN_READ"])
    )
    error_message = "Key reads and signing must be audited."
  }
}

run "explicit_proof" {
  command = plan
  variables { commission_for_proof = true }
  assert {
    condition     = google_kms_crypto_key_version.delegate.state == "ENABLED"
    error_message = "Commissioning must allow the possession proof."
  }
}
