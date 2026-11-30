variable "aws_account_id" {
  description = "The only AWS account this root may touch (provider allowed_account_ids)."
  type        = string
  default     = "339713011188"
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

variable "availability_zone" {
  description = "Zone for the subnet and instance. Confirm g6.xlarge is offered there before enabling (README, Turn it on)."
  type        = string
  default     = "us-east-1a"
}

variable "vpc_cidr" {
  description = "Dedicated VPC, distinct from the generator scorer's 10.118.0.0/24 and the screener's 10.118.1.0/24 (and 10.118.2.0/24, reserved for the CPM scorer). One /24 holds one public subnet."
  type        = string
  default     = "10.118.3.0/24"

  validation {
    condition     = can(cidrhost(var.vpc_cidr, 0))
    error_message = "vpc_cidr must be an IPv4 CIDR block."
  }
}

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
    condition     = var.executor_hostname == "" || can(regex("^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\\.)+[a-z]{2,63}$", var.executor_hostname))
    error_message = "executor_hostname must be empty or a lowercase fully qualified DNS name."
  }
}

variable "ingress_cidrs" {
  description = "Sources allowed to reach TCP 443. Caddy answers every request without the bearer with 401. The certificate authority validates over this port from addresses it does not publish, so narrowing this list below 0.0.0.0/0 stops certificate issuance and renewal."
  type        = list(string)
  default     = ["0.0.0.0/0"]

  validation {
    condition     = length(var.ingress_cidrs) > 0 && alltrue([for cidr in var.ingress_cidrs : can(cidrhost(cidr, 0)) && !strcontains(cidr, ":")])
    error_message = "ingress_cidrs must be a non-empty list of IPv4 CIDR blocks."
  }
}

# --- model and serving --------------------------------------------------------

variable "model_repository" {
  description = "Private Hippius Hub model repository (registry.hippius.com) the first boot pulls with the read-only key."
  type        = string
  default     = "ditto/qwen35-2b-codemode-executor"

  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9-]{0,62}/[a-z0-9][a-z0-9._-]{0,127}$", var.model_repository))
    error_message = "model_repository must be <namespace>/<repository>."
  }
}

variable "model_revision" {
  description = "Hippius Hub revision (tag) to pull. Changing it on a running host needs a replacement or an operator re-pull (README)."
  type        = string
  default     = "v1"

  validation {
    condition     = can(regex("^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}$", var.model_revision))
    error_message = "model_revision must be an OCI tag."
  }
}

variable "served_model_name" {
  description = "Model id vLLM serves (--served-model-name); the backend's DITTO_EXECUTOR_MODEL must equal it."
  type        = string
  default     = "ditto/qwen35-2b-codemode-executor-v1"

  validation {
    condition     = can(regex("^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$", var.served_model_name))
    error_message = "served_model_name must be 1-200 characters of letters, digits, '.', '_', '/' or '-'."
  }
}

variable "max_model_len" {
  description = "vLLM --max-model-len: prompt plus completion tokens per request."
  type        = number
  default     = 16384

  validation {
    condition     = var.max_model_len >= 1024 && var.max_model_len <= 262144 && floor(var.max_model_len) == var.max_model_len
    error_message = "max_model_len must be a whole number from 1024 to 262144."
  }
}

variable "vllm_image" {
  description = "vLLM OpenAI server image, pinned by digest. Default: vllm/vllm-openai:v0.32.0 (multi-arch index), which registers Qwen3_5ForCausalLM / Qwen3_5ForConditionalGeneration and the qwen3_coder tool parser."
  type        = string
  default     = "docker.io/vllm/vllm-openai@sha256:befccf0e7e4089aa23926bb6f887a85c0d46c2a99e6de5c5ffdf5cb7957c5b34"

  validation {
    condition     = can(regex("^[a-z0-9.-]+(?::[0-9]+)?/[a-z0-9._/-]+@sha256:[0-9a-f]{64}$", var.vllm_image))
    error_message = "vllm_image must be registry/repository@sha256:<64 hex>."
  }
}

variable "caddy_image" {
  description = "Caddy image that terminates TLS and enforces the bearer, pinned by digest. Default: caddy:2.11.4 (multi-arch index), the Caddy version infra CI tests the Platform Caddyfile against."
  type        = string
  default     = "docker.io/library/caddy@sha256:0c994536bddb66445885237f1a5dcc1916bccea922661c76b4e9fc24061f9b52"

  validation {
    condition     = can(regex("^[a-z0-9.-]+(?::[0-9]+)?/[a-z0-9._/-]+@sha256:[0-9a-f]{64}$", var.caddy_image))
    error_message = "caddy_image must be registry/repository@sha256:<64 hex>."
  }
}
