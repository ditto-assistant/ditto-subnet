###############################################################################
# Trusted monorepo image-build and hosted DittoBench release identities.
#
# GitHub's scoped WIF principal publishes the reviewed builder and screener
# images. The protected candidate repository is retained for historical
# Terraform state; no active Targon credential or token mint remains.
###############################################################################

resource "google_artifact_registry_repository" "public_builders" {
  project       = var.project
  location      = var.region
  repository_id = "ditto-public-builders"
  format        = "DOCKER"
  description   = "Public, reviewed builder images used by the screener fleet."

  cleanup_policy_dry_run = false
  cleanup_policies {
    id     = "keep-recent-versions"
    action = "KEEP"
    most_recent_versions {
      keep_count = 20
    }
  }
  cleanup_policies {
    id     = "keep-release-tags"
    action = "KEEP"
    condition {
      tag_state    = "TAGGED"
      tag_prefixes = ["v", "latest", "pinned-"]
    }
  }
  cleanup_policies {
    id     = "delete-old-versions"
    action = "DELETE"
    condition {
      tag_state  = "ANY"
      older_than = "2592000s" # 30 days
    }
  }

  lifecycle {
    prevent_destroy = true
  }
}

resource "google_artifact_registry_repository" "public_runtime" {
  project       = var.project
  location      = var.region
  repository_id = "ditto-public-runtime"
  format        = "DOCKER"
  description   = "Public, immutable Ditto subnet worker runtime images."

  docker_config {
    immutable_tags = true
  }

  cleanup_policy_dry_run = false
  cleanup_policies {
    id     = "keep-recent-versions"
    action = "KEEP"
    most_recent_versions {
      keep_count = 20
    }
  }
  cleanup_policies {
    id     = "keep-release-tags"
    action = "KEEP"
    condition {
      tag_state    = "TAGGED"
      tag_prefixes = ["v", "latest", "pinned-"]
    }
  }
  cleanup_policies {
    id     = "delete-old-versions"
    action = "DELETE"
    condition {
      tag_state  = "ANY"
      older_than = "2592000s" # 30 days
    }
  }

  lifecycle {
    prevent_destroy = true
  }
}

resource "google_artifact_registry_repository" "screening_candidates" {
  project       = var.project
  location      = var.region
  repository_id = "ditto-screening-candidates"
  format        = "DOCKER"
  description   = "Private, ephemeral miner images promoted only after Platform byte verification."

  cleanup_policy_dry_run = false
  cleanup_policies {
    id     = "delete-old-candidates"
    action = "DELETE"
    condition {
      tag_state  = "ANY"
      older_than = "86400s"
    }
  }

  lifecycle {
    prevent_destroy = true
  }
}

resource "google_artifact_registry_repository_iam_member" "public_builders_reader" {
  project    = var.project
  location   = var.region
  repository = google_artifact_registry_repository.public_builders.repository_id
  role       = "roles/artifactregistry.reader"
  member     = "allUsers"
}

resource "google_artifact_registry_repository_iam_member" "public_runtime_reader" {
  project    = var.project
  location   = var.region
  repository = google_artifact_registry_repository.public_runtime.repository_id
  role       = "roles/artifactregistry.reader"
  member     = "allUsers"
}

resource "google_service_account" "subnet_build" {
  project      = var.project
  account_id   = "github-actions-subnet-build"
  display_name = "GitHub Actions Subnet Trusted Build"
}

resource "google_service_account_iam_member" "subnet_build_wif" {
  service_account_id = google_service_account.subnet_build.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principal://iam.googleapis.com/projects/${data.google_project.this.number}/locations/global/workloadIdentityPools/${var.wif_pool_id}/subject/repo:ditto-assistant/ditto-subnet:environment:${var.platform_deploy_environment}"
}

resource "google_artifact_registry_repository_iam_member" "subnet_build_public_builders_writer" {
  project    = var.project
  location   = var.region
  repository = google_artifact_registry_repository.public_builders.repository_id
  role       = "roles/artifactregistry.writer"
  member     = "serviceAccount:${google_service_account.subnet_build.email}"
}

resource "google_artifact_registry_repository_iam_member" "subnet_build_public_runtime_writer" {
  project    = var.project
  location   = var.region
  repository = google_artifact_registry_repository.public_runtime.repository_id
  role       = "roles/artifactregistry.writer"
  member     = "serviceAccount:${google_service_account.subnet_build.email}"
}

resource "google_secret_manager_secret_iam_member" "subnet_build_controller_token_access" {
  count     = local.screener_capacity_controller_count
  project   = var.project
  secret_id = google_secret_manager_secret.screener_controller_api_token[0].secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.subnet_build.email}"
}

# Hosted DittoBench deploys are no longer a side effect of its component CI.
# This prod-environment principal can write only its existing repository and
# update Cloud Run; actAs is scoped to the service's current runtime identity.
data "google_artifact_registry_repository" "dittobench_hosted" {
  project       = var.project
  location      = var.region
  repository_id = "cloud-run-source-deploy"
}

resource "google_service_account" "dittobench_deploy" {
  project      = var.project
  account_id   = "github-actions-dittobench"
  display_name = "GitHub Actions Hosted DittoBench Deploy"
}

resource "google_service_account_iam_member" "dittobench_deploy_wif" {
  service_account_id = google_service_account.dittobench_deploy.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principal://iam.googleapis.com/projects/${data.google_project.this.number}/locations/global/workloadIdentityPools/${var.wif_pool_id}/subject/repo:ditto-assistant/ditto-subnet:environment:${var.platform_deploy_environment}"
}

resource "google_artifact_registry_repository_iam_member" "dittobench_deploy_writer" {
  project    = var.project
  location   = var.region
  repository = data.google_artifact_registry_repository.dittobench_hosted.repository_id
  role       = "roles/artifactregistry.writer"
  member     = "serviceAccount:${google_service_account.dittobench_deploy.email}"
}

resource "google_cloud_run_v2_service_iam_member" "dittobench_deploy_run_admin" {
  project  = var.project
  location = var.region
  name     = var.dittobench_cloud_run_service_name
  role     = "roles/run.admin"
  member   = "serviceAccount:${google_service_account.dittobench_deploy.email}"
}

# Practice requests supply their own model credentials. No project roles.
resource "google_service_account" "dittobench_runtime" {
  project      = var.project
  account_id   = "dittobench-runtime"
  display_name = "DittoBench Cloud Run runtime"
}

resource "google_service_account_iam_member" "dittobench_deploy_actas_dedicated" {
  service_account_id = google_service_account.dittobench_runtime.name
  role               = "roles/iam.serviceAccountUser"
  member             = "serviceAccount:${google_service_account.dittobench_deploy.email}"
}

output "subnet_build_sa_email" {
  description = "Set as ditto-subnet's GCP_SUBNET_BUILD_SA prod-environment secret."
  value       = google_service_account.subnet_build.email
}

output "dittobench_deploy_sa_email" {
  description = "Set as ditto-subnet's GCP_DITTOBENCH_DEPLOY_SA prod-environment secret."
  value       = google_service_account.dittobench_deploy.email
}
