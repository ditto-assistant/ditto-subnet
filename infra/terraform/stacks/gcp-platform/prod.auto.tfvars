# Reviewed, non-secret production intent. Terraform loads this file
# automatically in local and GitHub Actions plans so an omitted CLI flag cannot
# silently propose destroying an already-managed optional service.

project               = "ditto-app-dev"
manage_dns            = true
enable_datapipeline   = true
enable_embedder       = true
enable_validator      = true
enable_validator_prod = true
# Permanent dev stays TERMINATED to avoid compute spend; per-PR previews
# (preview-stack.yml) replace it for active dev. Keep dev_vms_enabled = true
# per DITTO-3429 so the existing stopped VMs (ditto-platform-dev,
# ditto-validator-dev) are labeled rather than deleted.
dev_environment_running = false
dev_vms_enabled         = true
# Snapshot metadata only; encrypted-backup custody is in ditto-subnet.
enable_platform_postgres_snapshot_reader = true
# Treasury hosts remain physically absent until separately reviewed applies.
enable_treasury_host         = false
enable_treasury_planner_host = false
# Shadow coding remains physically absent until a separately reviewed protected
# apply creates the complete three-host executor cohort. No worker, daemon, or
# provider route is activated by this default.
coding_executor_host_count = 0
# SN-138: the native-v2 host module is removed for reviewed retirement.
# Retain cold snapshot ditto-coding-hosted-v2-cold-20261009 outside this root.
# The generator VM must never become persistent production intent. The
# protected plan workflow overrides this only for a supervised bootstrap/armed
# window, then seals a teardown plan returning it to absent.
validator_hotkey_admin_phase = "absent"
# The static ditto-screener-prod pet is retired. Hetzner is primary and the
# independently managed GCE MIG remains the bounded overflow path.
enable_screener_prod = false

# The fleet and its secret/IAM phase already exist in production. Hetzner is
# primary, with the independently managed GCE MIG as bounded overflow.
enable_screener_fleet_secrets       = true
enable_screener_fleet               = true
enable_screener_capacity_controller = true
# Private VM that builds and runs miner generators for the shadow generator
# competition. Its identity reads only generator-scorer-token-prod.
enable_generator_scorer = true
# CPM (model_context) scorer bearer container (cpm-scorer.tf). Off until its
# activation: flipping it creates the empty model-context-scorer-token-prod and
# Platform's read grant; cpm_scorer_aws_account_id (unset) federates the AWS
# GPU host afterwards.
enable_model_context_scorer_secret = false
# Rehearsal VM is opt-in through the protected workflow and absent otherwise.
enable_screener_fleet_dev_host = false
# Robot server 3062657 (subnet-screener-1) was cancelled on 2026-11-14. Retire
# only its X.509 identity; the AWS pool and the shared viewer grant stay.
# Removing it is an IAM change, so an operator applies it (ci-bootstrap.md).
enable_screener_fleet_x509_identity       = false
enable_screener_fleet_x509_node2_identity = false
# DITTO-2594: the on-demand EC2 screener's WIF pool, review-key grants and
# registration-grant secret are enabled through the protected apply workflow.
enable_screener_aws_identity = true

screener_fleet_min_replicas         = 0
screener_fleet_max_replicas         = 6
screener_fleet_backlog_per_instance = 6

# App VMs share one boot disk size. 30G filled ditto-platform-prod during
# git fetch (uv cache + unbounded pm2 logs + relay trace spool). Provider 6.x
# ForceNew on size: grow the live disks, then pin 100G here.
app_boot_disk_gb = 100
# AWS fast executor (aws-fast-executor): DNS-only A record so Caddy on the host
# obtains its own certificate. The IP is aws-bootstrap's Elastic IP
# (output fast_executor_public_ip), which aws-fast-executor associates with
# its instance; it is stable across replacement and stop/start.
fast_executor_hostname = "fast-executor.heyditto.ai"
fast_executor_ipv4     = "184.73.174.241"
