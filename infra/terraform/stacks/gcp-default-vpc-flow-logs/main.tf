terraform {
  required_version = ">= 1.10.0"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 6.0"
    }
  }

  backend "gcs" {
    bucket = "ditto-app-dev-tfstate"
    prefix = "gcp-default-vpc-flow-logs"
  }
}

locals {
  project = "ditto-app-dev"
}
