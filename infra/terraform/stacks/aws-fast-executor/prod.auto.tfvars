# Reviewed production intent for the fast executor (runbook: README.md "Turn it on").
# Phase 1: the two secret containers. The owner sets both values from an SSO
# session; CI roles can never read or write them.
enable_fast_executor_secrets = true

# Phase 2: the host (one g6e.xlarge, NVIDIA L40S 48 GB / 32 GiB RAM) serving
# all four models behind Caddy: Code Mode Executor v5.1, Tools Head (t08),
# shadow CPM packer, and DocPointer (v1 0.6B + DocPointer v2 4B + Tools Head v2
# 0.6B). gcp-platform's fast_executor_hostname must match and point a DNS-only
# record at output fast_executor_public_ip.
enable_fast_executor       = true
size                       = "gpu-l40s"
executor_hostname          = "fast-executor.heyditto.ai"
enable_executor            = true
enable_docpointer_v2       = true
docpointer_gpu_memory_gib  = 12.5
docpointer_host_memory_gib = 4
