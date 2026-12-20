# No output carries a secret value; this root never holds one.

output "fast_executor_base_url" {
  description = "Backend DITTO_EXECUTOR_BASE_URL (the client appends /chat/completions, /embeddings or /cpm/pack). Empty when disabled."
  value       = var.enable_fast_executor ? "https://${var.executor_hostname}/v1" : ""
}

output "fast_executor_model" {
  description = "Backend DITTO_EXECUTOR_MODEL: the exact id vLLM serves. Empty when disabled."
  value       = var.enable_fast_executor ? var.served_model_name : ""
}

output "fast_executor_tools_head_model" {
  description = "The \"model\" for POST <base_url>/embeddings (the active tools head: v1 when enable_tools_head_v1 is true, otherwise Tools Head v2). Empty when disabled."
  value       = var.enable_fast_executor ? (var.enable_tools_head_v1 ? var.tools_head_served_name : var.tools_head_v2_served_name) : ""
}

output "fast_executor_cpm_model" {
  description = "The model id POST <base_url>/cpm/pack reports (shadow CPM span packer). Empty when disabled."
  value       = var.enable_fast_executor ? var.cpm_served_name : ""
}

output "fast_executor_docpointer_models" {
  description = "The \"model\" values for POST <base_url>/embeddings that reach the doc pointer server (v1 base/query, plus DocPointer v2 and Tools Head v2 when enable_docpointer_v2 is true). Empty when disabled."
  value       = var.enable_fast_executor ? local.executor_config.docpointer_models : []
}

output "fast_executor_api_key_secret_name" {
  description = "Secrets Manager secret whose value the backend's DITTO_EXECUTOR_API_KEY must equal. Empty when phase 1 is off."
  value       = var.enable_fast_executor_secrets ? aws_secretsmanager_secret.executor["api_key"].name : ""
}

output "fast_executor_hippius_secret_name" {
  description = "Secrets Manager secret that held the read-only Hippius registry key. Kept but no longer read: every model pull is anonymous (Hippius retires its Harbor registry on 2026-12-15). Empty when phase 1 is off."
  value       = var.enable_fast_executor_secrets ? aws_secretsmanager_secret.executor["hippius_registry_read"].name : ""
}

output "fast_executor_public_ip" {
  description = "The executor's Elastic IP (aws-bootstrap's), associated with the current instance: gcp-platform's fast_executor_ipv4. Stable across replacement and stop/start. Empty when disabled. Upgrading from the earlier ephemeral IP: set gcp-platform's fast_executor_ipv4 to this value and apply gcp-platform (README, Operate)."
  value       = var.enable_fast_executor ? aws_eip_association.executor[0].public_ip : ""
}

output "fast_executor_instance_id" {
  description = "EC2 instance ID (the SSM Session Manager target). Empty when disabled."
  value       = var.enable_fast_executor ? module.executor[0].id : ""
}
