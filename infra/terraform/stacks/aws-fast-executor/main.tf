###############################################################################
# Ditto fast executor: small fine-tuned models behind HTTPS on one GPU for a
# product test.
#
# One g6.xlarge (one NVIDIA L4) runs, from the pinned vLLM image:
# - the Code Mode executor (Hippius ditto/qwen35-2b-codemode-executor:v3,
#   Qwen3.5-2B) as vLLM chat completions with tools;
# - the tools head (ditto/qwen35-tools-head:t08-merged, Qwen3.5-0.8B
#   bi-encoder) as vLLM /v1/embeddings;
# - the shadow CPM span packer (ditto/qwen35-cpm-span:recall-r48-m4-t6 on the
#   public Qwen/Qwen3.5-0.8B base, recall decoding) as files/cpm_server.py,
#   POST /v1/cpm/pack;
# - the doc pointer's two Qwen3-Embedding-0.6B encoders (the public base and
#   ditto/qwen3-emb-docpointer:q1-merged) in one PyTorch process,
#   files/docpointer_server.py, on /v1/embeddings by served name.
# Ditto's backend calls them at https://<executor_hostname>/v1/... with one
# bearer (DITTO_EXECUTOR_BASE_URL / _MODEL / _API_KEY). Inert by default: see
# variables.tf "activation".
#
# First boot (user-data.sh.tftpl) installs NVIDIA's pinned driver and container
# toolkit, Docker, and a hash-locked huggingface_hub + boto3 venv, then enables
# six units. On every boot they read the API key from Secrets Manager through
# the instance role, pull each model once, anonymously, with every file pinned
# by SHA-256 (files/prepare.py), and run five digest-pinned containers:
#
#   :443 Caddy (edge + internal)  ->  vllm:8000 | embed:8000 | cpm:8000 | docpointer:8000 (internal only)
#
# Ingress follows the repo's Platform pattern (gcp-platform/main.tf app_http):
# Caddy on the host terminates TLS for a DNS-only Cloudflare record and obtains
# its own certificate. Unlike Platform it opens only 443 (TLS-ALPN-01, no :80).
# Caddy rejects every request without the exact bearer with 401 and forwards
# only the listed method+path pairs (prepare.py ROUTES); the model servers
# check the same key again. They publish no host port, so their
# unauthenticated routes (/health, /metrics, /tokenize, ...) are unreachable
# from the network.
#
# Identity: the instance role and profile are aws-bootstrap's
# (fast-executor-identity.tf), never this root's, so the CI apply role cannot
# change who may read the two secrets. This root creates the empty secret
# containers; their values are set by an operator and never pass through
# Terraform, its state, or CI (the CI roles are denied every value read).
# Since the pulls went anonymous (Hippius retires its Harbor registry on
# 2026-12-15), the boot reads only the API key; the Hippius read-key
# container stays, unread, so no grant or secret has to move.
###############################################################################

locals {
  executor_count = var.enable_fast_executor ? 1 : 0
  name           = "ditto-fast-executor"
  # aws-bootstrap creates this role and grants it GetSecretValue on exactly the
  # two names below.
  role_name = "ditto-fast-executor"

  # Names are part of the aws-bootstrap contract (fast_executor_secret_arns).
  # The boot no longer reads hippius_registry_read (anonymous pulls). Its
  # description is left as is: changing it would need secretsmanager:UpdateSecret,
  # which NeverHandleSecretValues denies every CI role.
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
  expected_gpu                     = var.size == "gpu-l40s" ? "NVIDIA L40S" : "NVIDIA L4"
  model_pull_requirements          = file("${path.module}/files/model-pull-requirements.txt")
  # Uploaded to the code bucket; the user data pins each one's SHA-256. The
  # boot config rides there too: its file pins alone would crowd the user
  # data toward EC2's 16 KiB limit.
  boot_code = {
    "prepare.py"           = file("${path.module}/files/prepare.py")
    "cpm_server.py"        = file("${path.module}/files/cpm_server.py")
    "docpointer_server.py" = file("${path.module}/files/docpointer_server.py")
    "config.json"          = jsonencode(local.executor_config)
  }

  # The CPM adapter's base: public, pulled from Hugging Face at this commit
  # (services/cpm-scorer/cpm_scorer/bases.py "qwen3.5-0.8b"), every file
  # checked against these hashes before it is used.
  cpm_base_repository = "Qwen/Qwen3.5-0.8B"
  cpm_base_revision   = "2fc06364715b967f1860aea9cf38778875588b17"
  cpm_base_sha256 = {
    "chat_template.jinja"                          = "273d8e0e683b885071fb17e08d71e5f2a5ddfb5309756181681de4f5a1822d80"
    "config.json"                                  = "b90b86f35c8e6925ef74ee04d0e758f0a845c83a42089ad82bbaa948de9b4204"
    "merges.txt"                                   = "a9d356d7bdf1ef4949e3e748e95b8e10ad9d4e2e838eddc38a0a7b6b94d1db8d"
    "model.safetensors-00001-of-00001.safetensors" = "04b1c301231dd422b8860db31311ab2721511346a32cb1e079c4c4e5f1fe4696"
    "model.safetensors.index.json"                 = "d8a08838a613b025eb7952ed9db11696213e57e76a375661ef5c12f9dd5dcf4e"
    "preprocessor_config.json"                     = "27225450ac9c6529872ee1924fcb0962ff5634834f817040f444118116f4e516"
    "tokenizer.json"                               = "5f9e4d4901a92b997e463c1f46055088b6cca5ca61a6522d1b9f64c4bb81cb42"
    "tokenizer_config.json"                        = "49e2b6e395f959f077f1e992b338919c0d4a9732fc6e613995e06557f843500c"
    "video_preprocessor_config.json"               = "7768af27c1fafa9cc9011c1dc20067e03f8915e03b63504550e11d5066986d13"
    "vocab.json"                                   = "ce99b4cb2983d118806ce0a8b777a35b093e2000a503ebde25853284c9dfa003"
  }

  # The doc pointer's base encoder: public, pulled from Hugging Face at this
  # commit, every file checked against these hashes. The query encoder
  # (variables.tf docpointer_query_*) is this checkpoint with a LoRA merged,
  # so the two share every file but model.safetensors.
  docpointer_base_repository = "Qwen/Qwen3-Embedding-0.6B"
  docpointer_base_revision   = "97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3"
  docpointer_base_sha256 = {
    "1_Pooling/config.json"             = "37bf193fa101f19101bfad9c31d3eb0f786e247b7b1e5cb7f007d730eed1ddbd"
    "config.json"                       = "b5bf1f51fc45be473a54718cef92448d90a1be001bf9b9a44b8c7f10a19feaa9"
    "config_sentence_transformers.json" = "10667c72ddb772627bf1780cb7f86af8e2ae0032b8c243c731172064105c6961"
    "generation_config.json"            = "28396d421a2108acce96383f6a7de78008f7f1b17f807958f3c14c51dbfb65fb"
    "merges.txt"                        = "8831e4f1a044471340f7c0a83d7bd71306a5b867e95fd870f74d0c5308a904d5"
    "model.safetensors"                 = "0437e45c94563b09e13cb7a64478fc406947a93cb34a7e05870fc8dcd48e23fd"
    "modules.json"                      = "84e40c8e006c9b1d6c122e02cba9b02458120b5fb0c87b746c41e0207cf642cf"
    "tokenizer.json"                    = "def76fb086971c7867b829c23a26261e38d9d74e02139253b38aeb9df8b4b50a"
    "tokenizer_config.json"             = "253153d0738ceb4c668d2eff957714dd2bea0b56de772a9fdccd96cbf517e6a0"
    "vocab.json"                        = "ca10d7e9fb3ed18575dd1e277a2579c16d108e32f27439684afa0e10b1440910"
  }

  # Non-secret runtime contract the boot units read (files/prepare.py). The
  # model keys name the directories the run-*.sh wrappers mount. Every source
  # is an anonymous Hugging Face Hub API pull ("hippius": hub.hippius.com).
  tools_head_v1_models = {
    tools_head = { source = "hippius", kind = "qwen35_pinned", repository = var.tools_head_repository, revision = var.tools_head_revision, sha256 = var.tools_head_sha256 }
  }
  docpointer_v1_models = {
    docpointer_base  = { source = "huggingface", kind = "qwen3_embedding", repository = local.docpointer_base_repository, revision = local.docpointer_base_revision, sha256 = local.docpointer_base_sha256 }
    docpointer_query = { source = "hippius", kind = "qwen3_embedding", repository = var.docpointer_query_repository, revision = var.docpointer_query_revision, sha256 = var.docpointer_query_sha256 }
  }
  docpointer_v2_models = {
    docpointer_v2 = { source = "hippius", kind = "qwen3_embedding", repository = var.docpointer_v2_repository, revision = var.docpointer_v2_revision, sha256 = var.docpointer_v2_sha256 }
    tools_head_v2 = { source = "hippius", kind = "qwen3_embedding", repository = var.tools_head_v2_repository, revision = var.tools_head_v2_revision, sha256 = var.tools_head_v2_sha256 }
  }
  executor_config = {
    region               = var.region
    hostname             = var.executor_hostname
    api_key_secret_id    = local.secrets.api_key.name
    enable_tools_head_v1 = var.enable_tools_head_v1
    # Caddy routes POST /v1/embeddings naming one of these to the doc pointer.
    docpointer_models = concat(
      var.enable_docpointer_v1 ? [var.docpointer_base_served_name, var.docpointer_query_served_name] : [],
      var.enable_docpointer_v2 ? [var.docpointer_v2_served_name, var.tools_head_v2_served_name] : [],
    )
    models = merge(
      var.enable_executor ? {
        executor = { source = "hippius", kind = "qwen35_pinned", repository = var.executor_model_repository, revision = var.executor_model_revision, sha256 = var.executor_model_sha256 }
      } : {},
      var.enable_tools_head_v1 ? local.tools_head_v1_models : {},
      {
        cpm      = { source = "hippius", kind = "span_adapter", repository = var.cpm_repository, revision = var.cpm_revision, base = "cpm_base", sha256 = var.cpm_sha256, rule_sha256 = var.cpm_rule_sha256 }
        cpm_base = { source = "huggingface", kind = "qwen35_pinned", repository = local.cpm_base_repository, revision = local.cpm_base_revision, sha256 = local.cpm_base_sha256 }
      },
      var.enable_docpointer_v1 ? local.docpointer_v1_models : {},
      var.enable_docpointer_v2 ? local.docpointer_v2_models : {},
    )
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

# --- network (aws-bootstrap's) -------------------------------------------------

# The VPC, subnet, route and the HTTPS-only security group are aws-bootstrap's
# (fast-executor-network.tf), applied by an administrator: no CI role can
# authorize ingress anywhere. This root reads them by Name and may only launch
# its tagged instance into them (aws-bootstrap LaunchIntoFastExecutorNetwork).
data "aws_subnet" "executor" {
  count = local.executor_count
  filter {
    name   = "tag:Name"
    values = ["ditto-fast-executor-subnet"]
  }
  filter {
    name   = "tag:stack"
    values = ["aws-bootstrap"]
  }

  lifecycle {
    precondition {
      condition     = var.enable_fast_executor_secrets
      error_message = "enable_fast_executor requires enable_fast_executor_secrets (the boot reads the API key secret) with its value set."
    }
    precondition {
      condition     = var.executor_hostname != ""
      error_message = "enable_fast_executor requires executor_hostname (Caddy's certificate name; gcp-platform's fast_executor_hostname)."
    }
  }
}

data "aws_security_group" "executor" {
  count  = local.executor_count
  vpc_id = data.aws_subnet.executor[0].vpc_id
  filter {
    name   = "group-name"
    values = ["ditto-fast-executor-https"]
  }
  filter {
    name   = "tag:stack"
    values = ["aws-bootstrap"]
  }
}

# The executor's Elastic IP is aws-bootstrap's too (fast-executor-network.tf):
# the stable address gcp-platform's DNS-only record names. This root only
# associates it with the current instance (aws-bootstrap
# AssociateFastExecutorAddress*), so replacing, stopping or starting the host
# never changes the published address.
data "aws_eip" "executor" {
  count = local.executor_count
  filter {
    name   = "tag:Name"
    values = ["ditto-fast-executor-ip"]
  }
  filter {
    name   = "tag:stack"
    values = ["aws-bootstrap"]
  }
}

resource "aws_eip_association" "executor" {
  count         = local.executor_count
  allocation_id = data.aws_eip.executor[0].id
  instance_id   = module.executor[0].id
}

# --- boot code (phase 2) --------------------------------------------------------

# prepare.py, the two Python servers and the boot config together exceed
# EC2's 16 KiB user-data limit, so they ride in this bucket. The user data pins each file's SHA-256 from
# the reviewed source, and the host refuses an object that differs. The
# bucket holds only source from this repository, never a secret.
resource "aws_s3_bucket" "code" {
  count         = local.executor_count
  bucket        = "ditto-fast-executor-files-${var.aws_account_id}"
  force_destroy = true
}

resource "aws_s3_bucket_ownership_controls" "code" {
  count  = local.executor_count
  bucket = aws_s3_bucket.code[0].id
  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_public_access_block" "code" {
  count                   = local.executor_count
  bucket                  = aws_s3_bucket.code[0].id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

# Refuse plain-HTTP requests (SOC 2; Vanta "S3 buckets allow only HTTPS
# traffic"). The host and Terraform already use HTTPS, so this changes no
# working path.
data "aws_iam_policy_document" "code_https_only" {
  count = local.executor_count

  statement {
    sid       = "DenyInsecureTransport"
    effect    = "Deny"
    actions   = ["s3:*"]
    resources = [aws_s3_bucket.code[0].arn, "${aws_s3_bucket.code[0].arn}/*"]

    principals {
      type        = "*"
      identifiers = ["*"]
    }

    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
}

resource "aws_s3_bucket_policy" "code" {
  count  = local.executor_count
  bucket = aws_s3_bucket.code[0].id
  policy = data.aws_iam_policy_document.code_https_only[0].json

  depends_on = [aws_s3_bucket_public_access_block.code]
}

resource "aws_s3_bucket_server_side_encryption_configuration" "code" {
  count  = local.executor_count
  bucket = aws_s3_bucket.code[0].id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_object" "code" {
  for_each     = var.enable_fast_executor ? local.boot_code : {}
  bucket       = aws_s3_bucket.code[0].id
  key          = "code/${each.key}"
  content      = each.value
  content_type = endswith(each.key, ".json") ? "application/json" : "text/x-python"
  depends_on = [
    aws_s3_bucket_ownership_controls.code,
    aws_s3_bucket_public_access_block.code,
    aws_s3_bucket_server_side_encryption_configuration.code,
  ]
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
    executor_max_num_seqs            = var.executor_max_num_seqs
    tools_head_served_name           = var.tools_head_served_name
    cpm_served_name                  = var.cpm_served_name
    executor_kv_cache_bytes          = floor(var.executor_kv_cache_gib * 1073741824)
    executor_gpu_memory_utilization  = var.executor_gpu_memory_utilization
    embed_kv_cache_bytes             = floor(var.embed_kv_cache_gib * 1073741824)
    cpm_gpu_memory_gib               = var.cpm_gpu_memory_gib
    cpm_server_py_sha256             = sha256(local.boot_code["cpm_server.py"])
    docpointer_server_py_sha256      = sha256(local.boot_code["docpointer_server.py"])
    enable_executor                  = var.enable_executor
    executor_enable_vision           = var.executor_enable_vision
    enable_docpointer_v1             = var.enable_docpointer_v1
    enable_tools_head_v1             = var.enable_tools_head_v1
    enable_docpointer_v2             = var.enable_docpointer_v2
    docpointer_base_served_name      = var.docpointer_base_served_name
    docpointer_query_served_name     = var.docpointer_query_served_name
    docpointer_v2_served_name        = var.docpointer_v2_served_name
    tools_head_v2_served_name        = var.tools_head_v2_served_name
    docpointer_gpu_memory_gib        = var.docpointer_gpu_memory_gib
    docpointer_host_memory_mib       = floor(var.docpointer_host_memory_gib * 1024)
    model_pull_requirements          = local.model_pull_requirements
    region                           = var.region
    code_bucket                      = "ditto-fast-executor-files-${var.aws_account_id}"
    prepare_py_sha256                = sha256(local.boot_code["prepare.py"])
    config_json_sha256               = sha256(local.boot_code["config.json"])
  })
}

module "executor" {
  source   = "../../modules/compute/aws"
  count    = local.executor_count
  name     = local.name
  size     = var.size
  image    = var.image
  location = data.aws_subnet.executor[0].availability_zone

  subnetwork = data.aws_subnet.executor[0].id
  # aws-bootstrap's group: ingress TCP 443 only, egress 80/443 only.
  firewall_id = data.aws_security_group.executor[0].id
  # Egress needs a public IPv4 from the first instant of boot. The published
  # address is the Elastic IP associated below (aws_eip_association), which
  # replaces this ephemeral one and stays fixed across replacement.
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
    aws_s3_object.code,
    aws_secretsmanager_secret.executor,
  ]
}
