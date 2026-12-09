###############################################################################
# DNS for the AWS fast executor (infra/terraform/stacks/aws-fast-executor).
#
# The same pattern as the Platform API records (main.tf cloudflare_record.api):
# a DNS-only A record to the host's public IP, so Caddy on the host can obtain
# its own certificate. It lives here because this root already holds the
# heyditto.ai zone and Cloudflare credentials; AWS roots get no Cloudflare
# input in the protected workflow. Off until both values are set from
# aws-fast-executor's executor_hostname and output fast_executor_public_ip.
###############################################################################

variable "fast_executor_hostname" {
  description = "The fast executor's public name in heyditto.ai; must equal aws-fast-executor's executor_hostname. Empty creates no record."
  type        = string
  default     = ""

  validation {
    condition     = var.fast_executor_hostname == "" || can(regex("^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\\.)+heyditto\\.ai$", var.fast_executor_hostname))
    error_message = "fast_executor_hostname must be empty or a lowercase name under heyditto.ai."
  }
}

variable "fast_executor_ipv4" {
  description = "aws-fast-executor output fast_executor_public_ip: aws-bootstrap's Elastic IP, stable across instance replacement and stop/start. Empty creates no record."
  type        = string
  default     = ""

  validation {
    # Dotted quad only: cidrhost() also accepts an IPv6 address with a /32
    # prefix, which a Cloudflare A record cannot hold.
    condition     = var.fast_executor_ipv4 == "" || can(regex("^((25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9])\\.){3}(25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9])$", var.fast_executor_ipv4))
    error_message = "fast_executor_ipv4 must be empty or an IPv4 address (dotted quad)."
  }
}

resource "cloudflare_record" "fast_executor" {
  count = var.manage_dns && var.fast_executor_hostname != "" && var.fast_executor_ipv4 != "" ? 1 : 0

  zone_id = var.cloudflare_zone_id
  name    = var.fast_executor_hostname
  type    = "A"
  content = var.fast_executor_ipv4
  proxied = false # DNS-only so Caddy on the host can issue its certificate
  ttl     = 300
  comment = "managed by terraform (infra/terraform/stacks/gcp-platform/fast-executor-dns.tf)"
}
