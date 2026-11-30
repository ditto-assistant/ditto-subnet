###############################################################################
# Ditto fast executor: one small fine-tuned model behind HTTPS for a product
# test (Qwen3.5-2B fine-tuned as a Code Mode executor).
#
# One g6.xlarge (one NVIDIA L4) runs vLLM's OpenAI-compatible server for the
# Hippius Hub model ditto/qwen35-2b-codemode-executor:v1. Ditto's backend calls
# it at https://<executor_hostname>/v1/chat/completions with a bearer
# (DITTO_EXECUTOR_BASE_URL / _MODEL / _API_KEY). Inert by default: see
# variables.tf "activation".
#
# First boot (user-data.sh.tftpl) installs NVIDIA's pinned driver and container
# toolkit, Docker, and a hash-locked hippius-hub venv, then enables three units.
# On every boot they read two Secrets Manager values through the instance
# role, pull the model once with the read-only Hippius key, and run two
# digest-pinned containers:
#
#   :443 Caddy (edge + internal networks)  ->  vLLM :8000 (internal network only)
#
# Ingress follows the repo's Platform pattern (gcp-platform/main.tf app_http):
# Caddy on the host terminates TLS for a DNS-only Cloudflare record and obtains
# its own certificate. Unlike Platform it opens only 443 (TLS-ALPN-01, no :80).
# Caddy rejects every request without the exact bearer with 401 and forwards
# only /v1/chat/completions and /v1/models; vLLM enforces the same key again.
# vLLM is published on no host port, so its unauthenticated routes (/health,
# /metrics, /tokenize, ...) are unreachable from the network.
#
# Identity: the instance role and profile are aws-bootstrap's
# (fast-executor-identity.tf), never this root's, so the CI apply role cannot
# change who may read the two secrets. This root creates the empty secret
# containers; their values are set by an operator and never pass through
# Terraform, its state, or CI (the CI roles are denied every value read).
###############################################################################

locals {
  executor_count = var.enable_fast_executor ? 1 : 0
  name           = "ditto-fast-executor"
  # aws-bootstrap creates this role and grants it GetSecretValue on exactly the
  # two names below.
  role_name = "ditto-fast-executor"

  # Names are part of the aws-bootstrap contract (fast_executor_secret_arns).
  secrets = {
    hippius_registry_read = {
      name        = "ditto-fast-executor/hippius-registry-read"
      description = "Read-only Hippius Hub registry key for the fast executor's model pull. JSON {\"username\": ..., \"password\": ...}. Set out of band."
    }
    api_key = {
      name        = "ditto-fast-executor/api-key"
      description = "Bearer the fast executor's Caddy and vLLM require; the backend's DITTO_EXECUTOR_API_KEY holds the same value. Set out of band."
    }
  }

  # Exact pins shared with infra/ansible/roles/cpm_scorer/defaults/main.yml
  # (NVIDIA's signed CUDA repository for Ubuntu 24.04; key 3bf863cc.pub,
  # fingerprint EB69 3B30 35CD 5710 E231 E123 A4B4 6996 3BF8 63CC). The r595
  # driver branch is CUDA 13.2's and serves the vLLM image's CUDA 13.0 runtime.
  nvidia_repo                      = "https://developer.download.nvidia.com/compute/cuda/repos/ubuntu2404/x86_64/"
  nvidia_apt_key_sha256            = "7eb71103e32e813ea3e1c06bdb01b143f36feb8d83ecac2b0c11c9273f9e6822"
  nvidia_driver_version            = "595.112.07"
  nvidia_driver_package_version    = "595.112.07-1ubuntu1"
  nvidia_container_toolkit_version = "1.20.2-1"
  docker_apt_key_sha256            = "1500c1f56fa9e26b9b8f42452a553675796ade0807cdce11975eb98170b3a570"
  gpu_probe_image                  = "docker.io/nvidia/cuda:13.2.1-base-ubuntu24.04@sha256:7be56e69d8ae7c3648b8fca009fa35980ecd9c6eefaafbff3ee8c224e0043eb5"
  expected_gpu                     = "NVIDIA L4"
  model_pull_requirements          = file("${path.module}/files/model-pull-requirements.txt")
  executor_prepare_py              = file("${path.module}/files/prepare.py")

  # Non-secret runtime contract the boot units read (files/prepare.py).
  executor_config = {
    region            = var.region
    hostname          = var.executor_hostname
    api_key_secret_id = local.secrets.api_key.name
    hippius_secret_id = local.secrets.hippius_registry_read.name
    model_repository  = var.model_repository
    model_revision    = var.model_revision
  }
}

# --- secret containers (phase 1) ----------------------------------------------

# Containers only: there is deliberately no aws_secretsmanager_secret_version,
# so no value is ever in configuration, plan or state. Deleting one (flipping
# phase 1 off) schedules deletion with a 7-day recovery window; the same name
# cannot be recreated until it is restored or the window ends.
resource "aws_secretsmanager_secret" "executor" {
  for_each                = var.enable_fast_executor_secrets ? local.secrets : {}
  name                    = each.value.name
  description             = each.value.description
  recovery_window_in_days = 7
}

# --- identity -----------------------------------------------------------------

# The profile is aws-bootstrap's, never this root's. Reading it fails the plan
# early when the bootstrap has not been applied, and pins the one role allowed
# to read the two secrets.
data "aws_iam_instance_profile" "executor" {
  count = local.executor_count
  name  = var.instance_profile_name

  lifecycle {
    postcondition {
      condition     = self.role_name == local.role_name
      error_message = "The instance profile must wrap ${local.role_name}, the only role aws-bootstrap lets read the fast executor's secrets. Apply aws-bootstrap with enable_fast_executor_identity = true first."
    }
  }
}

# --- network (phase 2) --------------------------------------------------------

resource "aws_vpc" "executor" {
  count                = local.executor_count
  cidr_block           = var.vpc_cidr
  enable_dns_support   = true
  enable_dns_hostnames = true
  tags                 = { Name = "${local.name}-vpc" }

  lifecycle {
    precondition {
      condition     = var.enable_fast_executor_secrets
      error_message = "enable_fast_executor requires enable_fast_executor_secrets (the boot reads both secrets) with both values set."
    }
    precondition {
      condition     = var.executor_hostname != ""
      error_message = "enable_fast_executor requires executor_hostname (Caddy's certificate name; gcp-platform's fast_executor_hostname)."
    }
  }
}

# The VPC's AWS-created default security group is left as AWS made it and
# untouched by Terraform, as in the other AWS roots: managing it would mean
# tagging an existing group into the CI apply role's scope. Nothing attaches to
# it; the only instance here uses its own group (module firewall_id).

resource "aws_internet_gateway" "executor" {
  count  = local.executor_count
  vpc_id = aws_vpc.executor[0].id
  tags   = { Name = "${local.name}-igw" }
}

resource "aws_subnet" "executor" {
  count                   = local.executor_count
  vpc_id                  = aws_vpc.executor[0].id
  cidr_block              = var.vpc_cidr
  availability_zone       = var.availability_zone
  map_public_ip_on_launch = false
  tags                    = { Name = "${local.name}-subnet" }
}

resource "aws_route_table" "executor" {
  count  = local.executor_count
  vpc_id = aws_vpc.executor[0].id
  tags   = { Name = "${local.name}-egress" }
}

resource "aws_route" "executor_egress" {
  count                  = local.executor_count
  route_table_id         = aws_route_table.executor[0].id
  destination_cidr_block = "0.0.0.0/0"
  gateway_id             = aws_internet_gateway.executor[0].id
}

resource "aws_route_table_association" "executor" {
  count          = local.executor_count
  subnet_id      = aws_subnet.executor[0].id
  route_table_id = aws_route_table.executor[0].id
}

resource "aws_security_group" "executor" {
  count       = local.executor_count
  name        = "${local.name}-https"
  description = "Fast executor: HTTPS 443 in (Caddy, bearer enforced); HTTP/HTTPS egress only."
  vpc_id      = aws_vpc.executor[0].id
  tags        = { Name = "${local.name}-https" }
}

# The only inbound rule: TCP 443 to Caddy. No SSH; operators use SSM.
resource "aws_vpc_security_group_ingress_rule" "executor_https" {
  for_each          = var.enable_fast_executor ? toset(var.ingress_cidrs) : toset([])
  security_group_id = aws_security_group.executor[0].id
  description       = "HTTPS to Caddy (bearer enforced)"
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
  cidr_ipv4         = each.key
}

# apt, NVIDIA and Docker repositories, PyPI, Hippius Hub, Docker Hub, the
# certificate authority, Secrets Manager and SSM. DNS and Amazon Time Sync use
# the VPC resolver and link-local addresses that security groups do not filter.
resource "aws_vpc_security_group_egress_rule" "executor" {
  for_each          = var.enable_fast_executor ? toset(["80", "443"]) : toset([])
  security_group_id = aws_security_group.executor[0].id
  description       = "TCP ${each.key} egress"
  ip_protocol       = "tcp"
  from_port         = tonumber(each.key)
  to_port           = tonumber(each.key)
  cidr_ipv4         = "0.0.0.0/0"
}

# --- host (phase 2) -----------------------------------------------------------

# Rendered first-boot script. It is larger than EC2's 16 KiB raw user-data
# limit, so it is sent gzip-compressed (cloud-init decompresses it);
# tests/fast-executor.tftest.hcl checks the compressed size.
locals {
  user_data = templatefile("${path.module}/user-data.sh.tftpl", {
    nvidia_repo                      = local.nvidia_repo
    nvidia_apt_key_sha256            = local.nvidia_apt_key_sha256
    nvidia_driver_version            = local.nvidia_driver_version
    nvidia_driver_package_version    = local.nvidia_driver_package_version
    nvidia_container_toolkit_version = local.nvidia_container_toolkit_version
    docker_apt_key_sha256            = local.docker_apt_key_sha256
    gpu_probe_image                  = local.gpu_probe_image
    expected_gpu                     = local.expected_gpu
    vllm_image                       = var.vllm_image
    caddy_image                      = var.caddy_image
    served_model_name                = var.served_model_name
    max_model_len                    = var.max_model_len
    model_pull_requirements          = local.model_pull_requirements
    prepare_py                       = local.executor_prepare_py
    config_json_b64                  = base64encode(jsonencode(local.executor_config))
  })
}

module "executor" {
  source   = "../../modules/compute/aws"
  count    = local.executor_count
  name     = local.name
  size     = var.size
  image    = var.image
  location = var.availability_zone

  subnetwork = aws_subnet.executor[0].id
  # Ingress 443 and egress 80/443 only (above).
  firewall_id = aws_security_group.executor[0].id
  # The public IPv4 is ephemeral: it is stable while the instance runs and
  # changes if it is stopped and started (README, Operate).
  assign_public_ip = true
  boot_disk_gb     = var.boot_disk_gb

  instance_profile_name = data.aws_iam_instance_profile.executor[0].name
  deletion_protection   = var.deletion_protection

  # Module defaults, stated because the boot depends on them: IMDSv2 with hop
  # limit 1 keeps the role credentials out of reach of both containers, and an
  # OS poweroff stops (never deletes) the instance.
  metadata_hop_limit                   = 1
  instance_initiated_shutdown_behavior = "stop"

  user_data_base64 = base64gzip(local.user_data)

  # Not in any Ansible inventory group: the host converges itself.
  labels = {
    env     = "prod"
    role    = "fast-executor"
    managed = "terraform"
  }

  depends_on = [
    aws_route_table_association.executor,
    aws_route.executor_egress,
    aws_secretsmanager_secret.executor,
  ]
}
