# No output carries a secret value; this root never holds one.

output "fast_executor_base_url" {
  description = "Backend DITTO_EXECUTOR_BASE_URL (the client appends /chat/completions). Empty when disabled."
  value       = var.enable_fast_executor ? "https://${var.executor_hostname}/v1" : ""
}

output "fast_executor_model" {
  description = "Backend DITTO_EXECUTOR_MODEL: the exact id vLLM serves. Empty when disabled."
  value       = var.enable_fast_executor ? var.served_model_name : ""
}

output "fast_executor_api_key_secret_name" {
  description = "Secrets Manager secret whose value the backend's DITTO_EXECUTOR_API_KEY must equal. Empty when phase 1 is off."
  value       = var.enable_fast_executor_secrets ? aws_secretsmanager_secret.executor["api_key"].name : ""
}

output "fast_executor_hippius_secret_name" {
  description = "Secrets Manager secret holding the read-only Hippius registry key as JSON {username, password}. Empty when phase 1 is off."
  value       = var.enable_fast_executor_secrets ? aws_secretsmanager_secret.executor["hippius_registry_read"].name : ""
}

output "fast_executor_public_ip" {
  description = "Public IPv4 for gcp-platform's fast_executor_ipv4 (DNS-only A record). Changes if the instance is stopped and started. Empty when disabled."
  value       = var.enable_fast_executor ? module.executor[0].ipv4 : ""
}

output "fast_executor_instance_id" {
  description = "EC2 instance ID (the SSM Session Manager target). Empty when disabled."
  value       = var.enable_fast_executor ? module.executor[0].id : ""
}
