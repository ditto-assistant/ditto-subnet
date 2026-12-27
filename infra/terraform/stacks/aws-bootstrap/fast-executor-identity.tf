###############################################################################
# Fast executor instance identity (infra/terraform/stacks/aws-fast-executor).
#
# The role and its instance profile live here, applied by an SSO
# administrator, and not in the CI-applied aws-fast-executor root. The role can
# read exactly two Secrets Manager values (the read-only Hippius registry key
# and the endpoint API key), so whoever can create or retrust it decides who
# gets them. The CI apply role may only read the role and profile and pass the
# role to EC2; main.tf NeverWriteFastExecutorIdentity denies it every IAM write
# on both, including delete-and-recreate, and the CI roles are denied every
# secret value read (NeverHandleSecretValues). Passing the role to EC2 lets
# the reviewed apply that launches the host read the values through it: that
# is main.tf's trust boundary, and NeverLaunchFastExecutorRole* and
# NeverAttachFastExecutorRole keep the role on the reviewed launch shape.
#
# aws-fast-executor creates the two empty secret containers under these exact
# names, reads the profile by name and checks that it wraps this role.
###############################################################################

variable "enable_fast_executor_identity" {
  description = "Create the fast executor's instance role and profile. Off by default so applying this root changes nothing for the executor."
  type        = bool
  default     = false
}

locals {
  fast_executor_identity_count = var.enable_fast_executor_identity ? 1 : 0
}

data "aws_iam_policy_document" "fast_executor_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ec2.amazonaws.com"]
    }
  }
}

# The secrets use the AWS managed aws/secretsmanager key, whose key policy lets
# any principal in the account decrypt through Secrets Manager once IAM allows
# GetSecretValue, so no KMS grant is needed.
data "aws_iam_policy_document" "fast_executor_secrets" {
  statement {
    sid       = "ReadTheTwoExecutorSecrets"
    actions   = ["secretsmanager:GetSecretValue"]
    resources = local.fast_executor_secret_arns
  }
  # The boot code aws-fast-executor uploads; the host checks each object's
  # SHA-256 against its user data before running it.
  statement {
    sid       = "ReadExecutorBootCode"
    actions   = ["s3:GetObject"]
    resources = ["arn:aws:s3:::${local.fast_executor_files_bucket}/code/*"]
  }
}

# SSM registration (operator access; the host has no SSH ingress), the two
# secret reads and the boot-code read above. Nothing else in AWS.
resource "aws_iam_role" "fast_executor" {
  count                = local.fast_executor_identity_count
  name                 = local.fast_executor_role_name
  description          = "Fast executor GPU host: SSM registration; reads its Hippius read key, endpoint API key and boot code."
  assume_role_policy   = data.aws_iam_policy_document.fast_executor_assume.json
  max_session_duration = 3600
}

resource "aws_iam_role_policy_attachment" "fast_executor_ssm" {
  count      = local.fast_executor_identity_count
  role       = aws_iam_role.fast_executor[0].name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

resource "aws_iam_role_policy" "fast_executor_secrets" {
  count  = local.fast_executor_identity_count
  name   = "read-fast-executor-secrets"
  role   = aws_iam_role.fast_executor[0].id
  policy = data.aws_iam_policy_document.fast_executor_secrets.json
}

resource "aws_iam_instance_profile" "fast_executor" {
  count = local.fast_executor_identity_count
  name  = local.fast_executor_role_name
  role  = aws_iam_role.fast_executor[0].name
}

output "fast_executor_role_name" {
  description = "Instance role that reads the fast executor's two secrets. Empty when disabled."
  value       = var.enable_fast_executor_identity ? aws_iam_role.fast_executor[0].name : ""
}

output "fast_executor_instance_profile_name" {
  description = "aws-fast-executor's instance_profile_name must equal it. Empty when disabled."
  value       = var.enable_fast_executor_identity ? aws_iam_instance_profile.fast_executor[0].name : ""
}
