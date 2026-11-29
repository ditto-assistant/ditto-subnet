terraform {
  required_version = ">= 1.10.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }

  backend "s3" {
    bucket       = "ditto-subnet-tfstate-339713011188"
    key          = "aws-vpc-flow-logs/terraform.tfstate"
    region       = "us-east-1"
    encrypt      = true
    use_lockfile = true
  }
}

locals {
  account_id = "339713011188"
  regions    = toset(["us-east-1", "us-east-2", "us-west-1", "us-west-2"])

  vpcs = merge(
    { for region, vpc in data.aws_vpc.default : "default-${region}" => { id = vpc.id, region = region } },
    { screener = { id = data.aws_vpc.screener.id, region = "us-east-1" } },
  )
}

provider "aws" {
  region              = "us-east-1"
  allowed_account_ids = [local.account_id]
}

data "aws_vpc" "default" {
  for_each = local.regions

  region  = each.key
  default = true
}

data "aws_vpc" "screener" {
  region = "us-east-1"

  tags = {
    Name  = "ditto-screener-aws-vpc"
    stack = "aws-screener"
  }
}

resource "aws_cloudwatch_log_group" "flow" {
  for_each = local.regions

  region            = each.key
  name              = "/ditto/security/vpc-flow-logs"
  retention_in_days = 400

  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_iam_role" "delivery" {
  name = "ditto-vpc-flow-log-delivery"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "vpc-flow-logs.amazonaws.com" }
      Action    = "sts:AssumeRole"
      Condition = {
        StringEquals = { "aws:SourceAccount" = local.account_id }
        ArnLike = {
          "aws:SourceArn" = [for region in local.regions : "arn:aws:ec2:${region}:${local.account_id}:vpc-flow-log/*"]
        }
      }
    }]
  })
}

resource "aws_iam_role_policy" "delivery" {
  name = "vpc-flow-log-delivery"
  role = aws_iam_role.delivery.name

  # AWS requires group creation permission for delivery. Scope it to the
  # same destinations Terraform creates, along with stream writes.
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = "logs:DescribeLogGroups"
        Resource = "*"
        Condition = {
          StringEquals = { "aws:RequestedRegion" = sort(tolist(local.regions)) }
        }
      },
      {
        Effect   = "Allow"
        Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = [for group in aws_cloudwatch_log_group.flow : "${group.arn}:log-stream:*"]
      },
      {
        Effect   = "Allow"
        Action   = ["logs:CreateLogGroup", "logs:DescribeLogStreams"]
        Resource = [for group in aws_cloudwatch_log_group.flow : group.arn]
      },
    ]
  })
}

resource "aws_flow_log" "vpc" {
  for_each = local.vpcs

  region                   = each.value.region
  vpc_id                   = each.value.id
  traffic_type             = "ALL"
  log_destination_type     = "cloud-watch-logs"
  log_destination          = aws_cloudwatch_log_group.flow[each.value.region].arn
  iam_role_arn             = aws_iam_role.delivery.arn
  max_aggregation_interval = 600

  depends_on = [aws_iam_role_policy.delivery]
}
