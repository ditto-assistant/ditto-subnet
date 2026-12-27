terraform {
  required_version = ">= 1.10.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }
}

provider "aws" {
  region              = var.region
  allowed_account_ids = [var.aws_account_id]

  # stack = aws-fast-executor scopes the CI apply role's EC2 grants, its only
  # ingress grant, and its secret-container grants (aws-bootstrap/main.tf).
  default_tags {
    tags = {
      system = "sn118"
      stack  = "aws-fast-executor"
    }
  }
}
