# Reviewed production intent for the fast executor (runbook: README.md "Turn it on").
# Phase 1: the two secret containers. The owner sets both values from an SSO
# session; CI roles can never read or write them.
enable_fast_executor_secrets = true

# Phase 2: one g6.xlarge (NVIDIA L4 24 GB / 16 GiB RAM, ~$0.80/hr) serving the
# latest models behind Caddy: Code Mode Executor v6.5 (9B 128x128 blockwise FP8,
# 10.29 GiB weights + 3 GiB KV at max_num_seqs=64 -> 14.5 GiB), DocPointer v3
# (0.6B symmetric distilled) + Tools Head v2 (0.6B) sharing one embed_tokens
# table (1.93 GiB loaded / 2.40 GiB steady, 3.5 GiB cap for concurrent 128-tool
# warm batches), and shadow CPM packer v3 (0.8B r=32, 3 GiB cap). Total peak
# 22.0 / 22.0 GiB on the existing L4 without upgrading to g6e.xlarge.
# gcp-platform's fast_executor_hostname must match and point a DNS-only record
# at output fast_executor_public_ip.
enable_fast_executor            = true
size                            = "gpu-l4"
executor_hostname               = "fast-executor.heyditto.ai"
enable_executor                 = true
enable_docpointer_v1            = false
enable_tools_head_v1            = false
enable_docpointer_v2            = true
executor_kv_cache_gib           = 3
executor_gpu_memory_utilization = 0.65
executor_max_num_seqs           = 64
docpointer_gpu_memory_gib       = 3.5
docpointer_host_memory_gib      = 2.5
cpm_gpu_memory_gib              = 3
