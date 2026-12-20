###############################################################################
# Fast executor network (infra/terraform/stacks/aws-fast-executor).
#
# The VPC, its public subnet and route, and the one security group that opens
# TCP 443 to Caddy live here, applied by an SSO administrator, and not in the
# CI-applied aws-fast-executor root. No CI role can authorize ingress on any
# security group: the only inbound rule in the account's CI-managed hosts is
# this one, fixed to TCP 443 from fast_executor_ingress_cidrs. The CI apply
# role may only launch an instance tagged stack = aws-fast-executor into this
# subnet with this group (main.tf LaunchIntoFastExecutorNetwork). These
# resources carry stack = aws-bootstrap, outside every CI tag scope, so CI can
# neither modify, re-tag, nor delete them.
#
# The Elastic IP is here too, so the executor's public address (and the
# DNS-only record gcp-platform publishes for it) survives instance
# replacement and stop/start. The CI apply role may only associate this one
# address with an instance tagged stack = aws-fast-executor
# (main.tf AssociateFastExecutorAddress*); it can never allocate, release or
# re-tag it.
#
# aws-fast-executor reads the subnet, group and address by Name tag.
###############################################################################

variable "enable_fast_executor_network" {
  description = "Create the fast executor's VPC, public subnet, HTTPS security group and Elastic IP. Off by default so applying this root changes nothing for the executor. No NAT gateway; the one public IPv4 address bills like any other (about $3.65 a month)."
  type        = bool
  default     = false
}

variable "fast_executor_availability_zone" {
  description = "Zone of the fast executor's subnet. Confirm g6.xlarge is offered there (aws-fast-executor README, Turn it on)."
  type        = string
  default     = "us-east-1a"

  validation {
    condition     = can(regex("^us-east-1[a-f]$", var.fast_executor_availability_zone))
    error_message = "fast_executor_availability_zone must be a us-east-1 zone."
  }
}

variable "fast_executor_vpc_cidr" {
  description = "Dedicated VPC, distinct from the generator scorer's 10.118.0.0/24 and the screener's 10.118.1.0/24 (and 10.118.2.0/24, reserved for the CPM scorer). One /24 holds one public subnet."
  type        = string
  default     = "10.118.3.0/24"

  validation {
    condition     = can(cidrhost(var.fast_executor_vpc_cidr, 0)) && !strcontains(var.fast_executor_vpc_cidr, ":")
    error_message = "fast_executor_vpc_cidr must be an IPv4 CIDR block."
  }
}

variable "fast_executor_ingress_cidrs" {
  description = "Sources allowed to reach TCP 443. Caddy answers every request without the bearer with 401. The certificate authority validates over this port from addresses it does not publish, so narrowing this list below 0.0.0.0/0 stops certificate issuance and renewal."
  type        = list(string)
  default     = ["0.0.0.0/0"]

  validation {
    condition     = length(var.fast_executor_ingress_cidrs) > 0 && alltrue([for cidr in var.fast_executor_ingress_cidrs : can(cidrhost(cidr, 0)) && !strcontains(cidr, ":")])
    error_message = "fast_executor_ingress_cidrs must be a non-empty list of IPv4 CIDR blocks."
  }
}

locals {
  fast_executor_network_count = var.enable_fast_executor_network ? 1 : 0
  # aws-fast-executor looks these up by Name.
  fast_executor_subnet_name         = "ditto-fast-executor-subnet"
  fast_executor_security_group_name = "ditto-fast-executor-https"
  fast_executor_address_name        = "ditto-fast-executor-ip"
}

resource "aws_vpc" "fast_executor" {
  count                = local.fast_executor_network_count
  cidr_block           = var.fast_executor_vpc_cidr
  enable_dns_support   = true
  enable_dns_hostnames = true
  tags                 = { Name = "ditto-fast-executor-vpc" }
}

# SOC 2 / Vanta: deliver ALL VPC flow logs to the account's shared security
# CloudWatch log group using the existing ditto-vpc-flow-log-delivery role.
data "aws_cloudwatch_log_group" "vpc_flow_logs" {
  count = local.fast_executor_network_count
  name  = "/ditto/security/vpc-flow-logs"
}

data "aws_iam_role" "vpc_flow_log_delivery" {
  count = local.fast_executor_network_count
  name  = "ditto-vpc-flow-log-delivery"
}

resource "aws_flow_log" "fast_executor" {
  count                    = local.fast_executor_network_count
  vpc_id                   = aws_vpc.fast_executor[0].id
  traffic_type             = "ALL"
  log_destination_type     = "cloud-watch-logs"
  log_destination          = data.aws_cloudwatch_log_group.vpc_flow_logs[0].arn
  iam_role_arn             = data.aws_iam_role.vpc_flow_log_delivery[0].arn
  max_aggregation_interval = 600
  tags                     = { Name = "ditto-fast-executor-vpc-flow-logs" }
}

# The VPC's AWS-created default security group is left as AWS made it; the
# instance uses only the group below.

resource "aws_internet_gateway" "fast_executor" {
  count  = local.fast_executor_network_count
  vpc_id = aws_vpc.fast_executor[0].id
  tags   = { Name = "ditto-fast-executor-igw" }
}

resource "aws_subnet" "fast_executor" {
  count                   = local.fast_executor_network_count
  vpc_id                  = aws_vpc.fast_executor[0].id
  cidr_block              = var.fast_executor_vpc_cidr
  availability_zone       = var.fast_executor_availability_zone
  map_public_ip_on_launch = false
  tags                    = { Name = local.fast_executor_subnet_name }
}

resource "aws_route_table" "fast_executor" {
  count  = local.fast_executor_network_count
  vpc_id = aws_vpc.fast_executor[0].id
  tags   = { Name = "ditto-fast-executor-egress" }
}

resource "aws_route" "fast_executor_egress" {
  count                  = local.fast_executor_network_count
  route_table_id         = aws_route_table.fast_executor[0].id
  destination_cidr_block = "0.0.0.0/0"
  gateway_id             = aws_internet_gateway.fast_executor[0].id
}

resource "aws_route_table_association" "fast_executor" {
  count          = local.fast_executor_network_count
  subnet_id      = aws_subnet.fast_executor[0].id
  route_table_id = aws_route_table.fast_executor[0].id
}

resource "aws_security_group" "fast_executor" {
  count       = local.fast_executor_network_count
  name        = local.fast_executor_security_group_name
  description = "Fast executor: HTTPS 443 in (Caddy, bearer enforced); HTTP/HTTPS egress only."
  vpc_id      = aws_vpc.fast_executor[0].id
  tags        = { Name = local.fast_executor_security_group_name }
}

# The only inbound rule: TCP 443 to Caddy. No SSH; operators use SSM.
resource "aws_vpc_security_group_ingress_rule" "fast_executor_https" {
  for_each          = var.enable_fast_executor_network ? toset(var.fast_executor_ingress_cidrs) : toset([])
  security_group_id = aws_security_group.fast_executor[0].id
  description       = "HTTPS to Caddy (bearer enforced)"
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
  cidr_ipv4         = each.key
}

# apt, NVIDIA and Docker repositories, PyPI, Hippius Hub, Hugging Face, Docker
# Hub, the certificate authority, S3, Secrets Manager and SSM. DNS and Amazon
# Time Sync use the VPC resolver and link-local addresses that security groups
# do not filter.
resource "aws_vpc_security_group_egress_rule" "fast_executor" {
  for_each          = var.enable_fast_executor_network ? toset(["80", "443"]) : toset([])
  security_group_id = aws_security_group.fast_executor[0].id
  description       = "TCP ${each.key} egress"
  ip_protocol       = "tcp"
  from_port         = tonumber(each.key)
  to_port           = tonumber(each.key)
  cidr_ipv4         = "0.0.0.0/0"
}

# The executor's stable public address. gcp-platform's fast_executor_ipv4
# points the DNS-only record at it; aws-fast-executor associates it with the
# current instance, so replacing or restarting the host never changes it.
resource "aws_eip" "fast_executor" {
  count      = local.fast_executor_network_count
  domain     = "vpc"
  tags       = { Name = local.fast_executor_address_name }
  depends_on = [aws_internet_gateway.fast_executor]

  lifecycle {
    # Releasing it would hand the published address back to AWS while DNS
    # still names it.
    prevent_destroy = true
  }
}

output "fast_executor_public_ip" {
  description = "The executor's Elastic IP: gcp-platform's fast_executor_ipv4. Empty when disabled."
  value       = var.enable_fast_executor_network ? aws_eip.fast_executor[0].public_ip : ""
}

output "fast_executor_subnet_id" {
  description = "Subnet aws-fast-executor launches into (found there by Name). Empty when disabled."
  value       = var.enable_fast_executor_network ? aws_subnet.fast_executor[0].id : ""
}

output "fast_executor_security_group_id" {
  description = "The HTTPS-only group aws-fast-executor attaches (found there by Name). Empty when disabled."
  value       = var.enable_fast_executor_network ? aws_security_group.fast_executor[0].id : ""
}
