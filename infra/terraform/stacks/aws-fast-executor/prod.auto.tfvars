# Reviewed production intent for the fast executor (runbook: README.md "Turn it on").
# Phase 1: the two secret containers. The owner sets both values from an SSO
# session; CI roles can never read or write them.
enable_fast_executor_secrets = true

# Phase 2: one g6e.xlarge (NVIDIA L40S 48 GB / 32 GiB RAM, ~$1.86/hr) serving
# Ditto's self-hosted main agent and retrieval stack behind Caddy:
# - Code Mode Executor v6.5 (Qwen3.5-9B 128x128 blockwise FP8, vision enabled,
#   131,072-token context, 16 GiB KV at max_num_seqs=64 -> ~29.5 GiB budgeted),
# - DocPointer v3 (0.6B symmetric distilled) + Tools Head v2 (0.6B) sharing one
#   embed_tokens table (3.5 GiB GPU cap, 4 GiB host RAM cap), and
# - shadow CPM packer v3 (0.8B r=32, 3 GiB cap).
# Total peak 36.9 / 44.0 GiB on L40S, leaving 7.1 GiB headroom for vision
# encoder bursts and long 131k-token main-agent prefills.
# gcp-platform's fast_executor_hostname must match and point a DNS-only record
# at output fast_executor_public_ip.
enable_fast_executor            = true
size                            = "gpu-l40s"
executor_hostname               = "fast-executor.heyditto.ai"
enable_executor                 = true
executor_enable_vision          = true
max_model_len                   = 131072
enable_docpointer_v1            = false
enable_tools_head_v1            = false
enable_docpointer_v2            = true
executor_kv_cache_gib           = 16
executor_gpu_memory_utilization = 0.70
executor_max_num_seqs           = 64
docpointer_gpu_memory_gib       = 3.5
docpointer_host_memory_gib      = 4
cpm_gpu_memory_gib              = 3
