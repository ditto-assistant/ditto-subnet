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

variable "enable_executor" {
  description = "Run the vLLM Code Mode executor container (about 14.5 GiB on the L4 for v6.5-9B-FP8 with 3 GiB KV cache, or about 29.5 GiB on the L40S with vision enabled and 16 GiB KV cache). Disable when the host serves only embedding/CPM models."
  type        = bool
  default     = true
}

variable "executor_enable_vision" {
  description = "Enable the Qwen3.5 vision encoder on the executor (omits --language-model-only and passes --limit-mm-per-prompt '{\"image\": 8, \"video\": 0}'). Set true on gpu-l40s for multimodal main-agent turns; keep false on gpu-l4 where VRAM is tight."
  type        = bool
  default     = false
}

variable "enable_docpointer_v1" {
  description = "Serve the retired v1 doc pointer encoders (Qwen3-Embedding-0.6B base and q1-merged query). Keep false when running DocPointer v3 + Tools Head v2 alongside Executor v6.5-9B-FP8 on one L4 (gpu-l4)."
  type        = bool
  default     = false
}

variable "enable_tools_head_v1" {
  description = "Run the retired v1 tools-head vLLM pooling container (ditto/qwen35-tools-head:t08-merged, about 3.1 GiB VRAM). Keep false on gpu-l4 when Tools Head v2 (0.6B inside docpointer_server) replaces it."
  type        = bool
  default     = false
}

variable "enable_docpointer_v2" {
  description = "Serve DocPointer v2 (symmetric 0.6B distilled) and Tools Head v2 (0.6B) inside the docpointer server. On one L4 (gpu-l4) with enable_executor = true, keep the retired v1 models disabled (enable_docpointer_v1 = false, enable_tools_head_v1 = false); otherwise set enable_executor = false or size = gpu-l40s."
  type        = bool
  default     = true

  validation {
    condition     = var.enable_docpointer_v1 || var.enable_docpointer_v2
    error_message = "At least one of enable_docpointer_v1 or enable_docpointer_v2 must be true."
  }

  validation {
    condition     = var.enable_tools_head_v1 || var.enable_docpointer_v2
    error_message = "enable_tools_head_v1 = false requires enable_docpointer_v2 = true so Tools Head v2 serves /v1/embeddings."
  }

  validation {
    condition     = !(var.enable_docpointer_v2 && var.enable_executor && var.size != "gpu-l40s" && (var.enable_docpointer_v1 || var.enable_tools_head_v1))
    error_message = "enable_docpointer_v2 with enable_executor on gpu-l4 requires retiring v1 models (enable_docpointer_v1 = false and enable_tools_head_v1 = false), or size = gpu-l40s (48 GiB L40S)."
  }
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
  description = "Logical compute size (modules/compute/aws/locals.tf). gpu-l4 is g6.xlarge (L4 24 GB, 16 GiB RAM); gpu-l40s is g6e.xlarge (L40S 48 GB, 32 GiB RAM)."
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
# Four servers share the one L4 (README, Serving). Each revision is pulled once,
# anonymously, from the public Hippius Hub `ditto` project (or Hugging Face for
# the public bases), and prepare.py checks every pulled file against its pin
# before promoting it: a re-pushed tag fails closed.

variable "executor_model_repository" {
  description = "Hippius Hub repository (public `ditto` project, hub.hippius.com) of the Code Mode executor: Qwen3.5-9B (Affine-I-9B), merged SFT quantized to 128x128 blockwise FP8."
  type        = string
  default     = "ditto/qwen35-9b-codemode-executor"

  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9-]{0,62}/[a-z0-9][a-z0-9._-]{0,127}$", var.executor_model_repository))
    error_message = "executor_model_repository must be <namespace>/<repository>."
  }
}

variable "executor_model_revision" {
  description = "Hippius Hub tag of the executor. v6.5-fp8: Qwen3.5-9B (Affine-I-9B) merged SFT+DPO trained at 12,288 ctx with 12-class Backroom operator-review parity (60/60), human voice, multimodal grounding, proactive cross-source fallbacks, dynamic mcp.search_tools discovery, strict Completion Gate JSON, and zero-loop DPO, quantized to 128x128 blockwise FP8. A change on a running host needs a replacement (README)."
  type        = string
  default     = "v6.5-fp8"

  validation {
    condition     = can(regex("^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}$", var.executor_model_revision))
    error_message = "executor_model_revision must be an OCI tag."
  }
}

variable "executor_model_sha256" {
  description = "SHA-256 of every file prepare.py pulls from executor_model_revision (HF_ALLOW_PATTERNS). Change with the revision."
  type        = map(string)
  default = {
    "chat_template.jinja"              = "59a64ebb4df6d1489d09a91267cf3ceb106162d4a893c4f84833cfb8c897ff63"
    "config.json"                      = "9e67229ff30f164d9bafc1b66f1dc00b6dcba7a52bd6188d1f61ab259e16af20"
    "generation_config.json"           = "aaed5b26f1cae55c1ceb58fc483c3cd65ee8d386b61daec3d7a9df82432d9205"
    "merges.txt"                       = "a9d356d7bdf1ef4949e3e748e95b8e10ad9d4e2e838eddc38a0a7b6b94d1db8d"
    "model-00001-of-00003.safetensors" = "b25f1f76e363e2fed57b140e8f7de74a966c8a98ad61fd0cd2b7e08fc55caf3a"
    "model-00002-of-00003.safetensors" = "2d221ed7439dc34d71c09d738ff7cfa2e2bf90ad1197f0a34c8e2f29905eb165"
    "model-00003-of-00003.safetensors" = "5db5401c56eac8ab5e3d1ffe6b808486309f8ddd701b7df923a296483b5a04d9"
    "model.safetensors.index.json"     = "8793f2af7f0fcea6cd497fbe9711f6429a4f6c3f86b98350a170176db731def0"
    "preprocessor_config.json"         = "3a159dfec9978a186a72ba085e0ad6a050f3968d8b364218d7bd13f5c89381f2"
    "processor_config.json"            = "d89ef49ce9cd37fbf510158e13c1ef063d9286411c1ec9049932dbe0487143b1"
    "tokenizer.json"                   = "06b9509352d2af50381ab2247e083b80d32d5c0aba91c272ca9ff729b6a0e523"
    "tokenizer_config.json"            = "792fa3f0cb88b111e54ef3134c873531008c4df471d108da17903426e308aa7b"
    "video_preprocessor_config.json"   = "7768af27c1fafa9cc9011c1dc20067e03f8915e03b63504550e11d5066986d13"
    "vocab.json"                       = "ce99b4cb2983d118806ce0a8b777a35b093e2000a503ebde25853284c9dfa003"
  }

  validation {
    condition     = length(var.executor_model_sha256) > 0 && alltrue([for v in values(var.executor_model_sha256) : can(regex("^[0-9a-f]{64}$", v))])
    error_message = "executor_model_sha256 must pin at least one file, each to a lowercase hex SHA-256."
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

variable "executor_max_num_seqs" {
  description = "Executor --max-num-seqs: concurrent sequence cap. Required for hybrid GDN/Mamba models like Qwen3.5-9B under a fixed KV budget so vLLM's default 1024 does not exceed Mamba state cache blocks."
  type        = number
  default     = 64

  validation {
    condition     = var.executor_max_num_seqs >= 16 && var.executor_max_num_seqs <= 1024 && floor(var.executor_max_num_seqs) == var.executor_max_num_seqs
    error_message = "executor_max_num_seqs must be a whole number from 16 to 1024."
  }
}

variable "tools_head_repository" {
  description = "Hippius Hub repository of the tools head: Qwen3.5-0.8B bi-encoder, LoRA merged. Served as /v1/embeddings."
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

variable "tools_head_sha256" {
  description = "SHA-256 of every file prepare.py pulls from tools_head_revision. Change with the revision."
  type        = map(string)
  default = {
    "chat_template.jinja"                          = "273d8e0e683b885071fb17e08d71e5f2a5ddfb5309756181681de4f5a1822d80"
    "config.json"                                  = "b90b86f35c8e6925ef74ee04d0e758f0a845c83a42089ad82bbaa948de9b4204"
    "merges.txt"                                   = "a9d356d7bdf1ef4949e3e748e95b8e10ad9d4e2e838eddc38a0a7b6b94d1db8d"
    "model.safetensors-00001-of-00001.safetensors" = "72c5f1defb22e8bf70c1212e0c62239defe96d1e05c7c151753349222fd7ce99"
    "model.safetensors.index.json"                 = "d8a08838a613b025eb7952ed9db11696213e57e76a375661ef5c12f9dd5dcf4e"
    "preprocessor_config.json"                     = "27225450ac9c6529872ee1924fcb0962ff5634834f817040f444118116f4e516"
    "tokenizer.json"                               = "5f9e4d4901a92b997e463c1f46055088b6cca5ca61a6522d1b9f64c4bb81cb42"
    "tokenizer_config.json"                        = "49e2b6e395f959f077f1e992b338919c0d4a9732fc6e613995e06557f843500c"
    "video_preprocessor_config.json"               = "7768af27c1fafa9cc9011c1dc20067e03f8915e03b63504550e11d5066986d13"
    "vocab.json"                                   = "ce99b4cb2983d118806ce0a8b777a35b093e2000a503ebde25853284c9dfa003"
  }

  validation {
    condition     = length(var.tools_head_sha256) > 0 && alltrue([for v in values(var.tools_head_sha256) : can(regex("^[0-9a-f]{64}$", v))])
    error_message = "tools_head_sha256 must pin at least one file, each to a lowercase hex SHA-256."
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
  description = "Hippius Hub repository of the shadow CPM span model: a LoRA adapter plus span_head.safetensors on the public Qwen/Qwen3.5-0.8B base pinned in main.tf."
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
  default     = "v3-r32-warm"

  validation {
    condition     = can(regex("^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}$", var.cpm_revision))
    error_message = "cpm_revision must be an OCI tag."
  }
}

variable "cpm_sha256" {
  description = "SHA-256 of every file cpm_server.py loads from cpm_revision. prepare.py refuses a pull that differs, so a re-pushed tag fails closed. Change with cpm_revision."
  type        = map(string)
  default = {
    "adapter_config.json"       = "6a27a6676cdfd1e19cc21bb07f20a3212d0fbce9dae818408d521a3d696ae106"
    "adapter_model.safetensors" = "0db390378a58be870961c62f57ff0371008eb825cb242549931856e4f0a5c939"
    "head_meta.json"            = "9f42820ba40b85e52096fd2e123ccc1307420021992ba0273879dabbe62b7b20"
    "span_head.safetensors"     = "ac55410c2a2febcfecc170a138f68752967ab821f05a3ae8edcdec59b01448a9"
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
  default     = "6074fa32077ac8d1b54e446f7841bdf0bb9d419bb9c941d44866919e15a6f1ac"

  validation {
    condition     = can(regex("^[0-9a-f]{64}$", var.cpm_rule_sha256))
    error_message = "cpm_rule_sha256 must be a lowercase hex SHA-256."
  }
}

variable "cpm_served_name" {
  description = "Model id the CPM packer reports in its responses."
  type        = string
  default     = "ditto/qwen35-cpm-span-v2-r16-warm"

  validation {
    condition     = can(regex("^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$", var.cpm_served_name))
    error_message = "cpm_served_name must be 1-200 characters of letters, digits, '.', '_', '/' or '-'."
  }
}

variable "docpointer_query_repository" {
  description = "Hippius Hub repository of the doc pointer's query encoder: Qwen3-Embedding-0.6B with a query-side LoRA merged, on the base main.tf pins (files/docpointer_server.py)."
  type        = string
  default     = "ditto/qwen3-emb-docpointer"

  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9-]{0,62}/[a-z0-9][a-z0-9._-]{0,127}$", var.docpointer_query_repository))
    error_message = "docpointer_query_repository must be <namespace>/<repository>."
  }
}

variable "docpointer_query_revision" {
  description = "Hippius Hub tag of the doc pointer's query encoder. q1-merged is commit c49750b3fdf573025de6f496862868d59f3c4076."
  type        = string
  default     = "q1-merged"

  validation {
    condition     = can(regex("^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}$", var.docpointer_query_revision))
    error_message = "docpointer_query_revision must be a tag."
  }
}

variable "docpointer_query_sha256" {
  description = "SHA-256 of every file prepare.py pulls from docpointer_query_revision. The server loads config.json, model.safetensors and the four tokenizer files, so those must be pinned. Change with the revision."
  type        = map(string)
  default = {
    "1_Pooling/config.json"             = "37bf193fa101f19101bfad9c31d3eb0f786e247b7b1e5cb7f007d730eed1ddbd"
    "config.json"                       = "b5bf1f51fc45be473a54718cef92448d90a1be001bf9b9a44b8c7f10a19feaa9"
    "config_sentence_transformers.json" = "10667c72ddb772627bf1780cb7f86af8e2ae0032b8c243c731172064105c6961"
    "generation_config.json"            = "28396d421a2108acce96383f6a7de78008f7f1b17f807958f3c14c51dbfb65fb"
    "merges.txt"                        = "8831e4f1a044471340f7c0a83d7bd71306a5b867e95fd870f74d0c5308a904d5"
    "model.safetensors"                 = "45222fbf2236acfb9e86c02886882a94a05b512a8f1bcd6337f236b156eca0b3"
    "modules.json"                      = "84e40c8e006c9b1d6c122e02cba9b02458120b5fb0c87b746c41e0207cf642cf"
    "tokenizer.json"                    = "def76fb086971c7867b829c23a26261e38d9d74e02139253b38aeb9df8b4b50a"
    "tokenizer_config.json"             = "253153d0738ceb4c668d2eff957714dd2bea0b56de772a9fdccd96cbf517e6a0"
    "vocab.json"                        = "ca10d7e9fb3ed18575dd1e277a2579c16d108e32f27439684afa0e10b1440910"
  }

  validation {
    condition     = length(setsubtract(["config.json", "model.safetensors", "tokenizer.json", "tokenizer_config.json", "vocab.json", "merges.txt"], keys(var.docpointer_query_sha256))) == 0 && alltrue([for v in values(var.docpointer_query_sha256) : can(regex("^[0-9a-f]{64}$", v))])
    error_message = "docpointer_query_sha256 must pin config.json, model.safetensors and the four tokenizer files, each to a lowercase hex SHA-256."
  }
}

variable "docpointer_base_served_name" {
  description = "Model id of the doc pointer's base encoder on /v1/embeddings (backend DocPointerBaseModel). Caddy routes a request whose body names it to the doc pointer server."
  type        = string
  default     = "ditto/qwen3-emb-0.6b"

  validation {
    condition     = can(regex("^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$", var.docpointer_base_served_name))
    error_message = "docpointer_base_served_name must be 1-200 characters of letters, digits, '.', '_', '/' or '-'."
  }
}

variable "docpointer_query_served_name" {
  description = "Model id of the doc pointer's query encoder on /v1/embeddings (backend DocPointerQueryModel)."
  type        = string
  default     = "ditto/qwen3-emb-docpointer-q1"

  validation {
    condition     = can(regex("^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$", var.docpointer_query_served_name)) && var.docpointer_query_served_name != var.docpointer_base_served_name && !contains([var.tools_head_served_name, var.served_model_name], var.docpointer_query_served_name) && !contains([var.tools_head_served_name, var.served_model_name], var.docpointer_base_served_name)
    error_message = "The doc pointer's two served names must be distinct from each other and from the tools head's and executor's, each 1-200 characters of letters, digits, '.', '_', '/' or '-'."
  }
}

variable "docpointer_v2_repository" {
  description = "Hippius Hub repository of DocPointer v2: symmetric Qwen3-Embedding-0.6B KL+MSE distilled from the 4B teacher, merged onto the pinned 0.6B base so it shares embed_tokens and tokenizer with Tools Head v2 (files/docpointer_server.py)."
  type        = string
  default     = "ditto/qwen3-emb-docpointer"

  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9-]{0,62}/[a-z0-9][a-z0-9._-]{0,127}$", var.docpointer_v2_repository))
    error_message = "docpointer_v2_repository must be <namespace>/<repository>."
  }
}

variable "docpointer_v2_revision" {
  description = "Hippius Hub tag of DocPointer v3 (symmetric 0.6B distilled merged, served on the stable docpointer-v2 contract)."
  type        = string
  default     = "v3-0.6b-distill"

  validation {
    condition     = can(regex("^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}$", var.docpointer_v2_revision))
    error_message = "docpointer_v2_revision must be a tag."
  }
}

variable "docpointer_v2_sha256" {
  description = "SHA-256 of every file prepare.py pulls from docpointer_v2_revision (single-file 0.6B or sharded checkpoint)."
  type        = map(string)
  default = {
    "1_Pooling/config.json"             = "37bf193fa101f19101bfad9c31d3eb0f786e247b7b1e5cb7f007d730eed1ddbd"
    "config.json"                       = "71cefc44ad3bb309147caf795e2e12eb5b27724e740a7376322b34d6d0f056a5"
    "config_sentence_transformers.json" = "10667c72ddb772627bf1780cb7f86af8e2ae0032b8c243c731172064105c6961"
    "generation_config.json"            = "28396d421a2108acce96383f6a7de78008f7f1b17f807958f3c14c51dbfb65fb"
    "merges.txt"                        = "8831e4f1a044471340f7c0a83d7bd71306a5b867e95fd870f74d0c5308a904d5"
    "model.safetensors"                 = "4f16f9bd482595e3810437872a9dc135deb9742bb7ab693d337643e48c3b06fd"
    "modules.json"                      = "84e40c8e006c9b1d6c122e02cba9b02458120b5fb0c87b746c41e0207cf642cf"
    "tokenizer.json"                    = "def76fb086971c7867b829c23a26261e38d9d74e02139253b38aeb9df8b4b50a"
    "tokenizer_config.json"             = "253153d0738ceb4c668d2eff957714dd2bea0b56de772a9fdccd96cbf517e6a0"
    "vocab.json"                        = "ca10d7e9fb3ed18575dd1e277a2579c16d108e32f27439684afa0e10b1440910"
  }

  validation {
    condition = (
      length(setsubtract(["config.json", "tokenizer.json", "tokenizer_config.json", "vocab.json", "merges.txt"], keys(var.docpointer_v2_sha256))) == 0 &&
      (
        (
          contains(keys(var.docpointer_v2_sha256), "model.safetensors") &&
          !contains(keys(var.docpointer_v2_sha256), "model.safetensors.index.json")
        ) ||
        (
          !contains(keys(var.docpointer_v2_sha256), "model.safetensors") &&
          contains(keys(var.docpointer_v2_sha256), "model.safetensors.index.json") &&
          anytrue([for k in keys(var.docpointer_v2_sha256) : endswith(k, ".safetensors")])
        )
      ) &&
      alltrue([for v in values(var.docpointer_v2_sha256) : can(regex("^[0-9a-f]{64}$", v))])
    )
    error_message = "docpointer_v2_sha256 must pin config.json, either model.safetensors or model.safetensors.index.json plus weight shards (not both), and the four tokenizer files to lowercase hex SHA-256."
  }
}

variable "docpointer_v2_served_name" {
  description = "Model id of DocPointer v2 on /v1/embeddings (backend DocPointerV2Model)."
  type        = string
  default     = "ditto/qwen3-emb-docpointer-v2"

  validation {
    condition     = can(regex("^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$", var.docpointer_v2_served_name)) && !contains([var.tools_head_served_name, var.served_model_name, var.docpointer_base_served_name, var.docpointer_query_served_name], var.docpointer_v2_served_name)
    error_message = "docpointer_v2_served_name must be a distinct served model name."
  }
}

variable "tools_head_v2_repository" {
  description = "Hippius Hub repository of Tools Head v2: Qwen3-Embedding-0.6B LoRA merged (files/docpointer_server.py)."
  type        = string
  default     = "ditto/qwen3-emb-toolshead"

  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9-]{0,62}/[a-z0-9][a-z0-9._-]{0,127}$", var.tools_head_v2_repository))
    error_message = "tools_head_v2_repository must be <namespace>/<repository>."
  }
}

variable "tools_head_v2_revision" {
  description = "Hippius Hub tag of Tools Head v2 (0.6B merged)."
  type        = string
  default     = "v2-0.6b-merged"

  validation {
    condition     = can(regex("^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}$", var.tools_head_v2_revision))
    error_message = "tools_head_v2_revision must be a tag."
  }
}

variable "tools_head_v2_sha256" {
  description = "SHA-256 of every file prepare.py pulls from tools_head_v2_revision."
  type        = map(string)
  default = {
    "1_Pooling/config.json"             = "37bf193fa101f19101bfad9c31d3eb0f786e247b7b1e5cb7f007d730eed1ddbd"
    "config.json"                       = "e2e219a6281a5d752c0c806eb2d2a8791c545ea972350f6c727be40840f15cbf"
    "config_sentence_transformers.json" = "10667c72ddb772627bf1780cb7f86af8e2ae0032b8c243c731172064105c6961"
    "generation_config.json"            = "28396d421a2108acce96383f6a7de78008f7f1b17f807958f3c14c51dbfb65fb"
    "merges.txt"                        = "8831e4f1a044471340f7c0a83d7bd71306a5b867e95fd870f74d0c5308a904d5"
    "model.safetensors"                 = "e7ff538e5e57f705320473aa908ab6355a2dec09c8708f9caad83ce6ec4cb777"
    "modules.json"                      = "84e40c8e006c9b1d6c122e02cba9b02458120b5fb0c87b746c41e0207cf642cf"
    "tokenizer.json"                    = "def76fb086971c7867b829c23a26261e38d9d74e02139253b38aeb9df8b4b50a"
    "tokenizer_config.json"             = "253153d0738ceb4c668d2eff957714dd2bea0b56de772a9fdccd96cbf517e6a0"
    "vocab.json"                        = "ca10d7e9fb3ed18575dd1e277a2579c16d108e32f27439684afa0e10b1440910"
  }

  validation {
    condition     = length(setsubtract(["config.json", "model.safetensors", "tokenizer.json", "tokenizer_config.json", "vocab.json", "merges.txt"], keys(var.tools_head_v2_sha256))) == 0 && alltrue([for v in values(var.tools_head_v2_sha256) : can(regex("^[0-9a-f]{64}$", v))])
    error_message = "tools_head_v2_sha256 must pin config.json, model.safetensors and the four tokenizer files to lowercase hex SHA-256."
  }
}

variable "tools_head_v2_served_name" {
  description = "Model id of Tools Head v2 on /v1/embeddings (backend ToolsHeadV2Model)."
  type        = string
  default     = "ditto/qwen3-emb-toolshead-v2"

  validation {
    condition     = can(regex("^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$", var.tools_head_v2_served_name)) && !contains([var.tools_head_served_name, var.served_model_name, var.docpointer_base_served_name, var.docpointer_query_served_name, var.docpointer_v2_served_name], var.tools_head_v2_served_name)
    error_message = "tools_head_v2_served_name must be a distinct served model name."
  }
}

variable "docpointer_host_memory_gib" {
  description = "Hard host-memory cap (docker --memory) of the doc pointer container. Over the cap only this container is killed (and restarted), never a vLLM server."
  type        = number
  default     = 2.5

  validation {
    condition     = var.docpointer_host_memory_gib >= 1.5 && var.docpointer_host_memory_gib <= (var.enable_executor && var.size != "gpu-l40s" ? 3 : 6)
    error_message = "docpointer_host_memory_gib must be from 1.5 to 3 when enable_executor is true on gpu-l4 (or up to 6 when enable_executor is false or size is gpu-l40s)."
  }
}

# --- GPU memory split -------------------------------------------------------------
# L4 has ~22 GiB usable; L40S (gpu-l40s) has ~44 GiB usable. The KV caches are
# fixed sizes (--kv-cache-memory-bytes) rather than fractions, so the split does
# not depend on which process starts first. cpm_gpu_memory_gib's last validation
# checks the four settings together against the smoke-test peaks.

locals {
  gpu_budget = {
    usable_gib = var.size == "gpu-l40s" ? 44 : 22
    # Measured peak minus its KV cache: weights, activations, CUDA graphs and
    # the CUDA context. Executor v6.5-9B-FP8 (vLLM v0.32.0, --max-num-seqs 64):
    # 10.29 GiB weights + ~1.18 GiB graphs/activations (14.47 GiB total with
    # 3 GiB KV -> 11.47 GiB fixed, budgeted at 11.6 GiB text-only; +1.9 GiB
    # budgeted when executor_enable_vision loads the vision tower and multimodal
    # profiling activations -> 13.5 GiB). Retired tools head v1: 3.1 - 0.5 = 2.6 GiB.
    executor_fixed_gib = var.executor_enable_vision ? 13.5 : 11.6
    embed_fixed_gib    = 2.6
    # Whole-device burst peak overhead minus per-server peaks.
    device_gib = 0.4
    # The doc pointer's CUDA context and allocator slack, outside its PyTorch
    # cap (docpointer_gpu_memory_gib).
    docpointer_context_gib = 0.5
    # --gpu-memory-utilization guards (user-data.sh.tftpl): vLLM starts only
    # when that fraction of the device is free.
    executor_guard = var.executor_gpu_memory_utilization
    embed_guard    = 0.2
  }
}

variable "executor_gpu_memory_utilization" {
  description = "Executor vLLM --gpu-memory-utilization start guard (fraction of GPU memory that must be free when vLLM boots). KV cache size is pinned separately by executor_kv_cache_gib; 0.65 fits Executor v6.5-9B-FP8 (14.5 GiB) beside DocPointer v3 0.6B (3.5 GiB) + CPM v3 (3 GiB) on gpu-l4."
  type        = number
  default     = 0.65

  validation {
    condition     = var.executor_gpu_memory_utilization >= 0.3 && var.executor_gpu_memory_utilization <= 0.85
    error_message = "executor_gpu_memory_utilization must be from 0.3 to 0.85."
  }
}

variable "executor_kv_cache_gib" {
  description = "Executor vLLM KV cache (GiB). 3 GiB holds ~80,195 tokens (~4.89x full 16k concurrency) on Qwen3.5-9B hybrid GDN/Mamba; 16 GiB on gpu-l40s holds ~427k tokens (~3.26x full 131k concurrency)."
  type        = number
  default     = 3

  validation {
    condition     = var.executor_kv_cache_gib >= 1 && var.executor_kv_cache_gib <= (var.size == "gpu-l40s" ? 24 : 12)
    error_message = "executor_kv_cache_gib must be from 1 to 12 on gpu-l4 (or up to 24 on gpu-l40s)."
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

variable "docpointer_gpu_memory_gib" {
  description = "Hard PyTorch cap for the doc pointer server (GiB): bfloat16 weights (about 1.93 GiB loaded for DocPointer v2 0.6B distilled + Tools Head v2 sharing one 0.3 GiB embedding table, or 8.7 GiB for the 4B checkpoint) plus concurrent 128-tool warm / 8,192-token batches (3.5 GiB prevents 503 allocator OOMs on L4). Over the cap a request gets 503, never another server's memory."
  type        = number
  default     = 3.5

  validation {
    condition = var.docpointer_gpu_memory_gib >= 2 && var.docpointer_gpu_memory_gib <= (
      var.enable_executor && var.size != "gpu-l40s" ? (
        !var.enable_docpointer_v1 && !var.enable_tools_head_v1 ? 10 : 6
      ) : 14
    )
    error_message = "docpointer_gpu_memory_gib must be from 2 to 6 with v1 + executor on gpu-l4, up to 10 with v2-only + executor on gpu-l4, or up to 14 when enable_executor is false or size is gpu-l40s."
  }
}

variable "cpm_gpu_memory_gib" {
  description = "Hard PyTorch cap for the CPM packer (GiB): bfloat16 weights plus one 8k-token forward pass. Over the cap a request gets 503, never another server's memory."
  type        = number
  default     = 3

  validation {
    condition     = var.cpm_gpu_memory_gib >= 3 && var.cpm_gpu_memory_gib <= 8
    error_message = "cpm_gpu_memory_gib must be from 3 to 8."
  }

  # The whole split, on every plan whether or not the host is enabled:
  # 1. every enabled server at its peak fits the usable memory;
  # 2. when enable_executor is true, the executor's vLLM can start last;
  # 3. when enable_tools_head_v1 is true, the tools head can start last.
  validation {
    condition = (
      (
        (var.enable_executor ? var.executor_kv_cache_gib + local.gpu_budget.executor_fixed_gib : 0) +
        (var.enable_tools_head_v1 ? var.embed_kv_cache_gib + local.gpu_budget.embed_fixed_gib : 0) +
        var.cpm_gpu_memory_gib + var.docpointer_gpu_memory_gib +
        local.gpu_budget.docpointer_context_gib + local.gpu_budget.device_gib
        <= local.gpu_budget.usable_gib
        ) && (
        !var.enable_executor || (
          (var.enable_tools_head_v1 ? var.embed_kv_cache_gib + local.gpu_budget.embed_fixed_gib : 0) +
          var.cpm_gpu_memory_gib + var.docpointer_gpu_memory_gib +
          local.gpu_budget.docpointer_context_gib + local.gpu_budget.device_gib
          <= (1 - local.gpu_budget.executor_guard) * local.gpu_budget.usable_gib
        )
        ) && (
        !var.enable_tools_head_v1 || (
          (var.enable_executor ? var.executor_kv_cache_gib + local.gpu_budget.executor_fixed_gib : 0) +
          var.cpm_gpu_memory_gib + var.docpointer_gpu_memory_gib +
          local.gpu_budget.docpointer_context_gib + local.gpu_budget.device_gib
          <= (1 - local.gpu_budget.embed_guard) * local.gpu_budget.usable_gib
        )
      )
    )
    error_message = "The GPU memory split does not fit the selected GPU with the enabled servers and vLLM start guards."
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
