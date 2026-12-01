variable "aws_account_id" {
  description = "The only AWS account this root may touch (provider allowed_account_ids). Fixed: aws-bootstrap scopes every grant this root uses to that account."
  type        = string
  default     = "339713011188"

  validation {
    condition     = var.aws_account_id == "339713011188"
    error_message = "aws_account_id is fixed to aws-bootstrap's account; an override would only move the provider's allowed_account_ids guard."
  }
}

variable "region" {
  description = "AWS region. Must match the backend and aws-bootstrap's secret ARNs and region conditions."
  type        = string
  default     = "us-east-1"

  validation {
    condition     = var.region == "us-east-1"
    error_message = "aws-bootstrap scopes this root's grants to us-east-1."
  }
}

# --- activation -------------------------------------------------------------
# Two independent switches, both off: merging and applying this root creates
# nothing. Phase 1 creates only the two empty secret containers, so an operator
# can set their values before anything boots. Phase 2 creates the network and
# the GPU instance, which is what bills.

variable "enable_fast_executor_secrets" {
  description = "Phase 1: create the two empty Secrets Manager containers (Hippius read key, endpoint API key). Values are set out of band and never enter Terraform state. About $0.80/month."
  type        = bool
  default     = false
}

variable "enable_fast_executor" {
  description = "Phase 2: create the VPC, security group and the g6.xlarge instance (about $0.80/hour). Requires enable_fast_executor_secrets, both secret values set, aws-bootstrap's instance identity and executor_hostname."
  type        = bool
  default     = false
}

# --- placement --------------------------------------------------------------

variable "instance_profile_name" {
  description = "Instance profile created by aws-bootstrap (fast-executor-identity.tf). Referenced by name; this root creates no IAM. It must wrap the ditto-fast-executor role."
  type        = string
  default     = "ditto-fast-executor"
}

# The VPC, subnet, zone and the HTTPS security group (with its source list)
# are aws-bootstrap's (fast-executor-network.tf); this root reads them.

variable "size" {
  description = "Logical compute size (modules/compute/aws/locals.tf). gpu-l4 is g6.xlarge: one NVIDIA L4 24 GB, 4 vCPU, 16 GiB."
  type        = string
  default     = "gpu-l4"
}

variable "image" {
  description = "Logical image. NVIDIA's CUDA apt repository pinned in the user data is the Ubuntu 24.04 one."
  type        = string
  default     = "ubuntu-24"

  validation {
    condition     = var.image == "ubuntu-24"
    error_message = "The first boot installs NVIDIA's Ubuntu 24.04 packages; only ubuntu-24 is supported."
  }
}

variable "boot_disk_gb" {
  description = "Encrypted gp3 root volume: NVIDIA driver and toolkit, the vLLM image (tens of GB unpacked), the model weights and Caddy's certificate."
  type        = number
  default     = 100

  validation {
    condition     = var.boot_disk_gb >= 80 && floor(var.boot_disk_gb) == var.boot_disk_gb
    error_message = "boot_disk_gb must be a whole number of at least 80."
  }
}

variable "deletion_protection" {
  description = "EC2 termination protection. Set false only in the reviewed plan that precedes a teardown (README, Teardown)."
  type        = bool
  default     = true
}

# --- ingress ----------------------------------------------------------------

variable "executor_hostname" {
  description = "Public DNS name Caddy serves and obtains its certificate for (TLS-ALPN-01 on 443). gcp-platform's fast_executor_hostname must equal it and point a DNS-only record at output fast_executor_public_ip."
  type        = string
  default     = ""

  validation {
    condition     = var.executor_hostname == "" || can(regex("^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\\.)+heyditto\\.ai$", var.executor_hostname))
    error_message = "executor_hostname must be empty or a lowercase name under heyditto.ai (the zone gcp-platform's fast_executor_hostname can serve)."
  }
}

# --- models and serving ---------------------------------------------------------
# Three servers share the one L4 (README, Serving). Each Hippius revision is
# pulled once with the read-only key; prepare.py checks it before promoting it.

variable "executor_model_repository" {
  description = "Private Hippius Hub repository (registry.hippius.com) of the Code Mode executor: Qwen3.5-2B, merged fine-tune."
  type        = string
  default     = "ditto/qwen35-2b-codemode-executor"

  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9-]{0,62}/[a-z0-9][a-z0-9._-]{0,127}$", var.executor_model_repository))
    error_message = "executor_model_repository must be <namespace>/<repository>."
  }
}

variable "executor_model_revision" {
  description = "Hippius Hub tag of the executor. v3: v1's data plus 977 passing open-teacher episodes on tools-head shortlists. A change on a running host needs a replacement (README)."
  type        = string
  default     = "v3"

  validation {
    condition     = can(regex("^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}$", var.executor_model_revision))
    error_message = "executor_model_revision must be an OCI tag."
  }
}

variable "served_model_name" {
  description = "Model id vLLM serves for the executor (--served-model-name); the backend's DITTO_EXECUTOR_MODEL must equal it. Kept stable across executor revisions so the backend contract does not move."
  type        = string
  default     = "ditto/qwen35-2b-codemode-executor-v1"

  validation {
    condition     = can(regex("^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$", var.served_model_name))
    error_message = "served_model_name must be 1-200 characters of letters, digits, '.', '_', '/' or '-'."
  }
}

variable "max_model_len" {
  description = "Executor --max-model-len: prompt plus completion tokens per request."
  type        = number
  default     = 16384

  validation {
    condition     = var.max_model_len >= 1024 && var.max_model_len <= 262144 && floor(var.max_model_len) == var.max_model_len
    error_message = "max_model_len must be a whole number from 1024 to 262144."
  }
}

variable "tools_head_repository" {
  description = "Private Hippius Hub repository of the tools head: Qwen3.5-0.8B bi-encoder, LoRA merged. Served as /v1/embeddings."
  type        = string
  default     = "ditto/qwen35-tools-head"

  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9-]{0,62}/[a-z0-9][a-z0-9._-]{0,127}$", var.tools_head_repository))
    error_message = "tools_head_repository must be <namespace>/<repository>."
  }
}

variable "tools_head_revision" {
  description = "Hippius Hub tag of the tools head."
  type        = string
  default     = "t08-merged"

  validation {
    condition     = can(regex("^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}$", var.tools_head_revision))
    error_message = "tools_head_revision must be an OCI tag."
  }
}

variable "tools_head_served_name" {
  description = "Model id of the tools head on /v1/embeddings (the request's \"model\")."
  type        = string
  default     = "ditto/qwen35-tools-head-t08"

  validation {
    condition     = can(regex("^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$", var.tools_head_served_name))
    error_message = "tools_head_served_name must be 1-200 characters of letters, digits, '.', '_', '/' or '-'."
  }
}

variable "cpm_repository" {
  description = "Private Hippius Hub repository of the shadow CPM span model: a LoRA adapter plus span_head.safetensors on the public Qwen/Qwen3.5-0.8B base pinned in main.tf."
  type        = string
  default     = "ditto/qwen35-cpm-span"

  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9-]{0,62}/[a-z0-9][a-z0-9._-]{0,127}$", var.cpm_repository))
    error_message = "cpm_repository must be <namespace>/<repository>."
  }
}

variable "cpm_revision" {
  description = "Hippius Hub tag of the CPM span model. files/cpm_server.py's RECALL_* decoding rule was calibrated for this checkpoint; change them together."
  type        = string
  default     = "recall-r48-m4-t6"

  validation {
    condition     = can(regex("^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}$", var.cpm_revision))
    error_message = "cpm_revision must be an OCI tag."
  }
}

variable "cpm_sha256" {
  description = "SHA-256 of every file cpm_server.py loads from cpm_revision. prepare.py refuses a pull that differs, so a re-pushed tag fails closed. Change with cpm_revision."
  type        = map(string)
  default = {
    "adapter_config.json"       = "153ae334ef6e464c171fadac80c3c94e16479b47261cc7c4fa26eecb02a9cdba"
    "adapter_model.safetensors" = "df93495c137e0ccbfadcf59f37403bdde47dd67a97c37e669112761104bae8fe"
    "head_meta.json"            = "1d9628ed81f69de6051f0746fbce5094d970c9dc5ed76702be58e1896d6853a7"
    "span_head.safetensors"     = "66b2d6655daab1313f23121d74acab24d19a676002cbc03bfb8a5965a1d090b1"
  }

  validation {
    condition = (
      toset(keys(var.cpm_sha256)) == toset(["adapter_config.json", "adapter_model.safetensors", "head_meta.json", "span_head.safetensors"]) &&
      alltrue([for v in values(var.cpm_sha256) : can(regex("^[0-9a-f]{64}$", v))])
    )
    error_message = "cpm_sha256 must pin exactly adapter_config.json, adapter_model.safetensors, head_meta.json and span_head.safetensors to lowercase hex SHA-256."
  }
}

variable "cpm_rule_sha256" {
  description = "SHA-256 (canonical JSON, sorted keys) of files/cpm_server.py's RECALL_RULE, the decoding rule calibrated for cpm_revision. prepare.py refuses to serve unless the deployed server's rule names cpm_repository:cpm_revision and hashes to this value. A literal reviewed beside cpm_revision, never computed from the file: change all three together."
  type        = string
  default     = "6d73aafe67ea39b88cc4966433597fd219e6e98d2dc96342dd0afe0b93b9a322"

  validation {
    condition     = can(regex("^[0-9a-f]{64}$", var.cpm_rule_sha256))
    error_message = "cpm_rule_sha256 must be a lowercase hex SHA-256."
  }
}

variable "cpm_served_name" {
  description = "Model id the CPM packer reports in its responses."
  type        = string
  default     = "ditto/qwen35-cpm-span-recall-r48-m4-t6"

  validation {
    condition     = can(regex("^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$", var.cpm_served_name))
    error_message = "cpm_served_name must be 1-200 characters of letters, digits, '.', '_', '/' or '-'."
  }
}

# --- GPU memory split -------------------------------------------------------------
# The L4 has about 22 GiB usable. The KV caches are fixed sizes
# (--kv-cache-memory-bytes) rather than fractions, so the split does not depend
# on which process starts first. cpm_gpu_memory_gib's last validation checks
# the three settings together against the smoke-test peaks (README, Serving
# and GPU memory).

locals {
  gpu_budget = {
    usable_gib = 22
    # Smoke-test peak minus its KV cache: weights, activations, CUDA graphs
    # and the CUDA context. Executor 9.1 - 4, tools head 3.1 - 0.5.
    executor_fixed_gib = 5.1
    embed_fixed_gib    = 2.6
    # Whole-device burst peak (16.6 GiB) minus the three per-server peaks.
    device_gib = 0.4
    # --gpu-memory-utilization guards (user-data.sh.tftpl): vLLM starts only
    # when that fraction of the device is free.
    executor_guard = 0.5
    embed_guard    = 0.2
  }
}

variable "executor_kv_cache_gib" {
  description = "Executor vLLM KV cache (GiB). 4 GiB holds well over the 16k context times the expected concurrency on this hybrid model."
  type        = number
  default     = 4

  validation {
    condition     = var.executor_kv_cache_gib >= 1 && var.executor_kv_cache_gib <= 12
    error_message = "executor_kv_cache_gib must be from 1 to 12."
  }
}

variable "embed_kv_cache_gib" {
  description = "Tools-head vLLM KV cache (GiB). Embedding requests hold their cache only for one forward pass."
  type        = number
  default     = 0.5

  validation {
    condition     = var.embed_kv_cache_gib >= 0.25 && var.embed_kv_cache_gib <= 4
    error_message = "embed_kv_cache_gib must be from 0.25 to 4."
  }
}

variable "cpm_gpu_memory_gib" {
  description = "Hard PyTorch cap for the CPM packer (GiB): bfloat16 weights plus one 8k-token forward pass. Over the cap a request gets 503, never another server's memory."
  type        = number
  default     = 4

  validation {
    condition     = var.cpm_gpu_memory_gib >= 3 && var.cpm_gpu_memory_gib <= 8
    error_message = "cpm_gpu_memory_gib must be from 3 to 8."
  }

  # The whole split, on every plan whether or not the host is enabled:
  # 1. every server at its peak fits the usable memory;
  # 2. the executor's vLLM can start last: with the tools head and the CPM
  #    packer at their peaks, its guard fraction is still free;
  # 3. likewise the tools head, with the executor and the CPM packer at peak.
  # Defaults: 16.6 of 22 GiB, executor start 7.5 of 11, tools head start
  # 13.5 of 17.6.
  validation {
    condition = (
      var.executor_kv_cache_gib + var.embed_kv_cache_gib + var.cpm_gpu_memory_gib +
      local.gpu_budget.executor_fixed_gib + local.gpu_budget.embed_fixed_gib + local.gpu_budget.device_gib
      <= local.gpu_budget.usable_gib
      ) && (
      var.embed_kv_cache_gib + local.gpu_budget.embed_fixed_gib + var.cpm_gpu_memory_gib + local.gpu_budget.device_gib
      <= (1 - local.gpu_budget.executor_guard) * local.gpu_budget.usable_gib
      ) && (
      var.executor_kv_cache_gib + local.gpu_budget.executor_fixed_gib + var.cpm_gpu_memory_gib + local.gpu_budget.device_gib
      <= (1 - local.gpu_budget.embed_guard) * local.gpu_budget.usable_gib
    )
    error_message = "The GPU memory split does not fit one L4 (22 GiB usable): executor_kv_cache_gib + embed_kv_cache_gib + cpm_gpu_memory_gib plus 8.1 GiB of measured weights, activations and overhead must be at most 22; embed_kv_cache_gib + cpm_gpu_memory_gib at most 8.0 (so the executor's 0.5 start guard holds); executor_kv_cache_gib + cpm_gpu_memory_gib at most 12.1 (so the tools head's 0.2 start guard holds)."
  }
}

variable "vllm_image" {
  description = "vLLM OpenAI server image, pinned by digest. It runs all three servers: vLLM for the executor and the tools head, and its own Python (torch, transformers) for files/cpm_server.py. Default: vllm/vllm-openai:v0.32.0 (multi-arch index), which registers Qwen3_5ForConditionalGeneration, the qwen3_coder tool parser and the pooling runner."
  type        = string
  default     = "docker.io/vllm/vllm-openai@sha256:befccf0e7e4089aa23926bb6f887a85c0d46c2a99e6de5c5ffdf5cb7957c5b34"

  validation {
    condition     = can(regex("^[a-z0-9.-]+(:[0-9]+)?/[a-z0-9._/-]+@sha256:[0-9a-f]{64}$", var.vllm_image))
    error_message = "vllm_image must be registry/repository@sha256:<64 hex>."
  }
}

variable "caddy_image" {
  description = "Caddy image that terminates TLS and enforces the bearer, pinned by digest. Default: caddy:2.11.4 (multi-arch index), the Caddy version infra CI tests the Platform Caddyfile against."
  type        = string
  default     = "docker.io/library/caddy@sha256:0c994536bddb66445885237f1a5dcc1916bccea922661c76b4e9fc24061f9b52"

  validation {
    condition     = can(regex("^[a-z0-9.-]+(:[0-9]+)?/[a-z0-9._/-]+@sha256:[0-9a-f]{64}$", var.caddy_image))
    error_message = "caddy_image must be registry/repository@sha256:<64 hex>."
  }
}
