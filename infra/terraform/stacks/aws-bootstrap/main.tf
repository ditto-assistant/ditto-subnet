###############################################################################
# One-time AWS bootstrap for the protected infrastructure workflow.
#
# Owns the Terraform state bucket (imported after create-state-bucket.sh), the
# GitHub Actions OIDC provider, and two roles that infra-plan-apply.yml
# assumes: a plan role (read state, refresh managed resources, take the lock)
# and an apply role (scoped mutation of the aws-generator-scorer,
# aws-screener and aws-fast-executor roots). It also owns the generator
# scorer's instance identity (generator-scorer-identity.tf), the on-demand
# screener's two identities (screener.tf) and the fast executor's instance
# identity and network (fast-executor-identity.tf, fast-executor-network.tf),
# so no CI root can change which roles GCP trusts, who may start the screener,
# which role may read the executor's secrets, or open any ingress. There are
# no long-lived AWS keys. Apply locally as an SSO administrator; this root is
# deliberately not selectable in the workflow, since it creates the identity
# that authorizes the workflow itself.
#
# Trust boundary. Only a job in GitHub environment infra-apply can assume the
# apply role (exact OIDC subject below), and that environment deploys only
# protected main, needs a required reviewer, and applies only the exact saved
# plan of the current main commit. The apply role can launch a host with a
# host role (PassHostRolesToEc2 and the launch grants). User data is not an
# IAM condition key, so whoever launches the instance decides the code that
# runs with its role. A reviewed apply is therefore trusted with what each
# host role can do: GCP federation for the scorer and screener node, and the
# fast executor's two secret values. The plan role (no required reviewer) can
# launch nothing, pass no role and write no object but its lock.
###############################################################################

terraform {
  required_version = ">= 1.10.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }
}

locals {
  account_id   = "339713011188"
  region       = "us-east-1"
  state_bucket = "ditto-subnet-tfstate-${local.account_id}"
  repository   = "ditto-assistant/ditto-subnet"

  # Exact GitHub environment subjects, matching the GCP WIF conditions the
  # same workflow already uses (gcp-gamma-custody-bootstrap).
  plan_subject  = "repo:${local.repository}:environment:infra-plan"
  apply_subject = "repo:${local.repository}:environment:infra-apply"

  # Roots this workflow may plan/apply in AWS. Each name is the root's
  # directory, its state prefix, and the `stack` default tag its provider puts
  # on every resource it creates; the CI roles' state and EC2 grants are keyed
  # on these names and nothing else.
  ci_roots = ["aws-generator-scorer", "aws-screener", "aws-fast-executor"]

  scorer_role_name  = "ditto-generator-scorer"
  scorer_ssm_bucket = "ditto-generator-scorer-ssm-${local.account_id}"

  # Created by this root (screener.tf), only referenced by aws-screener.
  screener_node_role_name = "ditto-screener-node"
  screener_wake_role_name = "ditto-screener-capacity-wake"
  screener_stack_tag      = "aws-screener"

  # Created by this root (fast-executor-identity.tf), only referenced by
  # aws-fast-executor. That root creates the two secret containers under these
  # exact names; "-??????" matches only Secrets Manager's 6-character suffix.
  fast_executor_role_name = "ditto-fast-executor"
  fast_executor_stack_tag = "aws-fast-executor"
  # aws-fast-executor's boot code and config (prepare.py, cpm_server.py,
  # docpointer_server.py, config.json): too large for EC2 user data, so that
  # root uploads them here and the host checks each object against the
  # SHA-256 its user data pins.
  fast_executor_files_bucket = "ditto-fast-executor-files-${local.account_id}"
  fast_executor_secret_arns = [
    for name in ["ditto-fast-executor/hippius-registry-read", "ditto-fast-executor/api-key"] :
    "arn:aws:secretsmanager:${local.region}:${local.account_id}:secret:${name}-??????"
  ]
}

provider "aws" {
  region              = local.region
  allowed_account_ids = [local.account_id]

  default_tags {
    tags = {
      system = "sn118"
      stack  = "aws-bootstrap"
    }
  }
}

# --- state bucket -----------------------------------------------------------

import {
  to = aws_s3_bucket.state
  id = local.state_bucket
}

import {
  to = aws_s3_bucket_ownership_controls.state
  id = local.state_bucket
}

import {
  to = aws_s3_bucket_public_access_block.state
  id = local.state_bucket
}

import {
  to = aws_s3_bucket_versioning.state
  id = local.state_bucket
}

import {
  to = aws_s3_bucket_server_side_encryption_configuration.state
  id = local.state_bucket
}

resource "aws_s3_bucket" "state" {
  bucket = local.state_bucket
  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_s3_bucket_ownership_controls" "state" {
  bucket = aws_s3_bucket.state.id
  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_public_access_block" "state" {
  bucket                  = aws_s3_bucket.state.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_versioning" "state" {
  bucket = aws_s3_bucket.state.id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "state" {
  bucket = aws_s3_bucket.state.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

# Old state versions are kept for recovery but not forever.
resource "aws_s3_bucket_lifecycle_configuration" "state" {
  bucket = aws_s3_bucket.state.id
  rule {
    id     = "expire-noncurrent-state"
    status = "Enabled"
    filter {}
    noncurrent_version_expiration {
      noncurrent_days = 90
    }
    abort_incomplete_multipart_upload {
      days_after_initiation = 1
    }
  }
  depends_on = [aws_s3_bucket_versioning.state]
}

data "aws_iam_policy_document" "state_tls" {
  statement {
    sid     = "DenyInsecureTransport"
    effect  = "Deny"
    actions = ["s3:*"]
    resources = [
      aws_s3_bucket.state.arn,
      "${aws_s3_bucket.state.arn}/*",
    ]
    principals {
      type        = "*"
      identifiers = ["*"]
    }
    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
}

resource "aws_s3_bucket_policy" "state" {
  bucket     = aws_s3_bucket.state.id
  policy     = data.aws_iam_policy_document.state_tls.json
  depends_on = [aws_s3_bucket_public_access_block.state]
}

# --- GitHub OIDC --------------------------------------------------------------

# IAM validates GitHub's token signing certificate through its own trust store,
# so no thumbprint is pinned here.
resource "aws_iam_openid_connect_provider" "github" {
  url            = "https://token.actions.githubusercontent.com"
  client_id_list = ["sts.amazonaws.com"]
}

data "aws_iam_policy_document" "github_assume" {
  for_each = {
    plan  = local.plan_subject
    apply = local.apply_subject
  }
  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]
    principals {
      type        = "Federated"
      identifiers = [aws_iam_openid_connect_provider.github.arn]
    }
    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:aud"
      values   = ["sts.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:sub"
      values   = [each.value]
    }
  }
}

resource "aws_iam_role" "github_plan" {
  name                 = "ditto-subnet-infra-plan"
  description          = "infra-plan-apply.yml plan job (GitHub environment infra-plan): read state and managed resources, take the state lock."
  assume_role_policy   = data.aws_iam_policy_document.github_assume["plan"].json
  max_session_duration = 3600
}

resource "aws_iam_role" "github_apply" {
  name                 = "ditto-subnet-infra-apply"
  description          = "infra-plan-apply.yml apply job (GitHub environment infra-apply, required reviewers): scoped mutation of AWS roots."
  assume_role_policy   = data.aws_iam_policy_document.github_assume["apply"].json
  max_session_duration = 3600
}

# --- shared permission fragments ----------------------------------------------

locals {
  state_keys = [for root in local.ci_roots : "${aws_s3_bucket.state.arn}/${root}/terraform.tfstate"]
  lock_keys  = [for key in local.state_keys : "${key}.tflock"]
  scorer_iam = ["arn:aws:iam::${local.account_id}:role/${local.scorer_role_name}", "arn:aws:iam::${local.account_id}:instance-profile/${local.scorer_role_name}"]
  # Roles whose trust decides who GCP federates or who may start the screener.
  federated_role_arns = [
    "arn:aws:iam::${local.account_id}:role/${local.scorer_role_name}",
    "arn:aws:iam::${local.account_id}:role/${local.screener_node_role_name}",
    "arn:aws:iam::${local.account_id}:role/${local.screener_wake_role_name}",
  ]
  # The screener node identity: read and pass only, never written by CI.
  screener_node_iam = [
    "arn:aws:iam::${local.account_id}:role/${local.screener_node_role_name}",
    "arn:aws:iam::${local.account_id}:instance-profile/${local.screener_node_role_name}",
  ]
  # The fast executor identity: read and pass only, never written by CI.
  fast_executor_iam = [
    "arn:aws:iam::${local.account_id}:role/${local.fast_executor_role_name}",
    "arn:aws:iam::${local.account_id}:instance-profile/${local.fast_executor_role_name}",
  ]
  fast_executor_profile_arn = local.fast_executor_iam[1]
  # The only objects aws-fast-executor writes to its code bucket.
  fast_executor_boot_objects = [
    for name in ["prepare.py", "cpm_server.py", "docpointer_server.py", "config.json"] :
    "arn:aws:s3:::${local.fast_executor_files_bucket}/code/${name}"
  ]
  # A launch carrying the fast executor's profile is refused unless it has
  # the reviewed shape (aws-fast-executor/main.tf and modules/compute/aws):
  # its own stack tag, IMDSv2 required and a hop limit of 1, so no container
  # on the host can reach the role's credentials.
  fast_executor_launch_shape = {
    OutsideItsStack = { test = "StringNotEquals", variable = "aws:RequestTag/stack", values = [local.fast_executor_stack_tag] }
    WithoutImdsV2   = { test = "StringNotEquals", variable = "ec2:MetadataHttpTokens", values = ["required"] }
    PastOneHop      = { test = "NumericGreaterThan", variable = "ec2:MetadataHttpPutResponseHopLimit", values = ["1"] }
  }
  public_amis = [
    "arn:aws:ssm:${local.region}::parameter/aws/service/debian/*",
    "arn:aws:ssm:${local.region}::parameter/aws/service/canonical/*",
  ]

  # Each CI root's provider default_tags put stack = <root> on every resource
  # it creates; the apply role's EC2 grants are keyed on exactly these values.
  ci_stack_tags = local.ci_roots
  ec2_arn       = "arn:aws:ec2:${local.region}:${local.account_id}"
  # EC2 create call -> resource types it must tag with a stack tag.
  tag_on_create = {
    CreateVpc                    = ["vpc"]
    CreateDhcpOptions            = ["dhcp-options"]
    CreateSubnet                 = ["subnet"]
    CreateInternetGateway        = ["internet-gateway"]
    CreateRouteTable             = ["route-table"]
    CreateSecurityGroup          = ["security-group"]
    AuthorizeSecurityGroupEgress = ["security-group-rule"]
    RunInstances                 = ["instance", "volume"]
  }
}

data "aws_iam_policy_document" "plan" {
  statement {
    sid       = "ListRootState"
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.state.arn]
    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = [for root in local.ci_roots : "${root}/*"]
    }
  }
  statement {
    sid       = "ReadRootState"
    actions   = ["s3:GetObject"]
    resources = local.state_keys
  }
  statement {
    sid       = "HoldRootLocks"
    actions   = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"]
    resources = local.lock_keys
  }
  statement {
    sid       = "DescribeEc2"
    actions   = ["ec2:Describe*"]
    resources = ["*"]
    condition {
      test     = "StringEquals"
      variable = "aws:RequestedRegion"
      values   = [local.region]
    }
  }
  statement {
    sid = "ReadHostIdentities"
    actions = [
      "iam:GetRole",
      "iam:GetInstanceProfile",
      "iam:ListRolePolicies",
      "iam:ListAttachedRolePolicies",
      "iam:ListInstanceProfilesForRole",
    ]
    resources = concat(local.scorer_iam, local.screener_node_iam, local.fast_executor_iam)
  }
  statement {
    sid       = "ReadScorerTransferBucket"
    actions   = ["s3:Get*", "s3:ListBucket"]
    resources = ["arn:aws:s3:::${local.scorer_ssm_bucket}"]
  }
  statement {
    sid       = "ResolvePublicAmis"
    actions   = ["ssm:GetParameter", "ssm:GetParameters"]
    resources = local.public_amis
  }
  statement {
    sid     = "ReadFastExecutorFilesBucket"
    actions = ["s3:Get*", "s3:ListBucket"]
    resources = [
      "arn:aws:s3:::${local.fast_executor_files_bucket}",
      "arn:aws:s3:::${local.fast_executor_files_bucket}/*",
    ]
  }
  # Refresh of aws-fast-executor's two secret containers: metadata only.
  statement {
    sid       = "ReadFastExecutorSecretMetadata"
    actions   = ["secretsmanager:DescribeSecret", "secretsmanager:GetResourcePolicy"]
    resources = local.fast_executor_secret_arns
  }
  # Terraform never needs a secret value: aws-fast-executor manages empty
  # containers and an operator sets the values out of band. Neither CI role
  # (apply inherits this document) may read, write or restage any value in the
  # account, so a later widening cannot hand a workflow run a secret directly.
  # The fast executor host reads its two values with its own role; launching
  # it is a reviewed apply (trust boundary, top of this file).
  statement {
    sid    = "NeverHandleSecretValues"
    effect = "Deny"
    actions = [
      "secretsmanager:GetSecretValue", "secretsmanager:BatchGetSecretValue",
      "secretsmanager:PutSecretValue", "secretsmanager:UpdateSecret",
      "secretsmanager:UpdateSecretVersionStage", "secretsmanager:RotateSecret",
    ]
    resources = ["*"]
  }
}

data "aws_iam_policy_document" "apply" {
  # Everything the plan role reads, plus the state object itself.
  source_policy_documents = [data.aws_iam_policy_document.plan.json]

  statement {
    sid       = "WriteRootState"
    actions   = ["s3:PutObject"]
    resources = local.state_keys
  }

  # EC2 mutation is scoped by the `stack` default tag each CI root puts on
  # everything it creates (versions.tf default_tags). A resource is created
  # only when the request carries one of those tags, and an existing resource
  # is changed only when it already carries one, so the role cannot terminate,
  # modify, open or delete unrelated instances, VPCs or security groups in
  # us-east-1. No statement grants ingress: the one inbound rule (the fast
  # executor's TCP 443) is this root's, in fast-executor-network.tf.
  dynamic "statement" {
    for_each = local.tag_on_create
    content {
      sid       = "CreateTagged${statement.key}"
      actions   = ["ec2:${statement.key}"]
      resources = [for type in statement.value : "${local.ec2_arn}:${type}/*"]
      condition {
        test     = "StringEquals"
        variable = "aws:RequestTag/stack"
        values   = local.ci_stack_tags
      }
    }
  }

  # Tag-on-create needs CreateTags, limited to those create calls.
  statement {
    sid       = "TagOnCreate"
    actions   = ["ec2:CreateTags"]
    resources = ["${local.ec2_arn}:*/*"]
    condition {
      test     = "StringEquals"
      variable = "ec2:CreateAction"
      values   = keys(local.tag_on_create)
    }
  }

  # Everything that touches an existing resource, including the parent VPC,
  # subnet and security group a create or launch names, requires the tag.
  statement {
    sid = "MutateTaggedStackResources"
    actions = [
      "ec2:CreateSubnet", "ec2:CreateRouteTable", "ec2:CreateSecurityGroup",
      "ec2:RunInstances", "ec2:AuthorizeSecurityGroupEgress",
      "ec2:DeleteVpc", "ec2:ModifyVpcAttribute",
      "ec2:AssociateDhcpOptions", "ec2:DeleteDhcpOptions",
      "ec2:DeleteSubnet", "ec2:ModifySubnetAttribute",
      "ec2:DeleteInternetGateway", "ec2:AttachInternetGateway", "ec2:DetachInternetGateway",
      "ec2:DeleteRouteTable", "ec2:CreateRoute", "ec2:DeleteRoute", "ec2:ReplaceRoute",
      "ec2:AssociateRouteTable", "ec2:DisassociateRouteTable",
      "ec2:DeleteSecurityGroup", "ec2:RevokeSecurityGroupEgress", "ec2:RevokeSecurityGroupIngress",
      "ec2:ModifySecurityGroupRules", "ec2:UpdateSecurityGroupRuleDescriptionsEgress",
      "ec2:CreateTags", "ec2:DeleteTags",
      "ec2:TerminateInstances", "ec2:StartInstances", "ec2:StopInstances",
      "ec2:ModifyInstanceAttribute", "ec2:ModifyInstanceMetadataOptions", "ec2:ModifyInstanceCreditSpecification",
      "ec2:AssociateIamInstanceProfile", "ec2:ReplaceIamInstanceProfileAssociation", "ec2:DisassociateIamInstanceProfile",
      "ec2:ModifyVolume",
    ]
    resources = ["*"]
    condition {
      test     = "StringEquals"
      variable = "aws:ResourceTag/stack"
      values   = local.ci_stack_tags
    }
    condition {
      test     = "StringEquals"
      variable = "aws:RequestedRegion"
      values   = [local.region]
    }
  }

  # RunInstances also authorizes the image and the network interface it
  # creates. Images come only from the publishers modules/compute/aws resolves
  # through SSM: Debian (136693071363) and Canonical (099720109477).
  # ec2:Owner can be the alias "amazon" even when DescribeImages returns a
  # numeric publisher ID. ResourceAccount compares the actual owning account
  # and preserves this two-publisher boundary without admitting all Amazon AMIs.
  statement {
    sid       = "LaunchPublishedImages"
    actions   = ["ec2:RunInstances"]
    resources = ["arn:aws:ec2:${local.region}::image/*"]
    condition {
      test     = "StringEquals"
      variable = "aws:ResourceAccount"
      values   = ["136693071363", "099720109477"]
    }
  }
  # The primary interface RunInstances creates is untagged when IAM evaluates
  # the launch, so this grant cannot carry a stack-tag condition, and an
  # aws:ResourceTag...IfExists condition would match every untagged ENI in the
  # region anyway. Residual: a launch request may name an existing, unattached
  # ENI anywhere in us-east-1 as the new instance's interface (bringing that
  # ENI's subnet and security groups). That instance must still be created
  # with a CI stack tag, from a Debian or Canonical image, with at most a host
  # role (PassHostRolesToEc2), and becomes a tagged resource this role can
  # terminate. This grant reaches no ENI API other than RunInstances, so it
  # cannot modify, detach or delete an ENI. Neither CI root names an existing
  # ENI.
  statement {
    sid       = "LaunchNetworkInterface"
    actions   = ["ec2:RunInstances"]
    resources = ["${local.ec2_arn}:network-interface/*"]
  }

  # A new security group's default allow-all egress rule is created by AWS
  # untagged; Terraform revokes it. Revoke also authorizes the group itself,
  # which must carry a stack tag (MutateTaggedStackResources). The role can
  # put that tag on a security group only while creating it (TagOnCreate);
  # nothing lets it tag an existing group into scope, so these revokes reach
  # only groups this role created. No grant here covers ingress.
  statement {
    sid       = "RevokeUntaggedDefaultRules"
    actions   = ["ec2:RevokeSecurityGroupEgress", "ec2:RevokeSecurityGroupIngress"]
    resources = ["${local.ec2_arn}:security-group-rule/*"]
  }

  # Every host identity is created by this root as an administrator
  # (generator-scorer-identity.tf, screener.tf). GCP federation trusts every
  # session of the scorer and screener node role names, and the wake role's
  # trust decides which Google identity may start the screener, so CI must not
  # be able to choose any of their trust policies, either by rewriting one or
  # by deleting and recreating the role. The apply role only reads the host
  # roles and profiles (ReadHostIdentities) and passes the two host roles to
  # EC2; every IAM write on any of them is denied explicitly, so a later
  # widening elsewhere in this policy cannot restore one.
  statement {
    sid       = "NeverRetrustFederatedRoles"
    effect    = "Deny"
    actions   = ["iam:UpdateAssumeRolePolicy"]
    resources = local.federated_role_arns
  }

  # The screener identities belong to this root alone. Nothing here allows
  # writing them; the explicit deny keeps a later widening from doing so.
  statement {
    sid    = "NeverManageScreenerIdentity"
    effect = "Deny"
    actions = [
      "iam:Create*", "iam:Delete*", "iam:Put*", "iam:Attach*", "iam:Detach*",
      "iam:Update*", "iam:Tag*", "iam:Untag*",
      "iam:AddRoleToInstanceProfile", "iam:RemoveRoleFromInstanceProfile",
      "iam:SetDefaultPolicyVersion",
    ]
    resources = concat(local.screener_node_iam, [
      "arn:aws:iam::${local.account_id}:role/${local.screener_wake_role_name}",
    ])
  }

  # Each host role (generator scorer, screener node, fast executor) may be
  # passed to EC2 only. The wake role is never passable. Passing a role to an
  # instance hands it to that instance's code, which the launch request
  # chooses: this is the trust boundary at the top of this file.
  statement {
    sid     = "PassHostRolesToEc2"
    actions = ["iam:PassRole"]
    resources = [
      "arn:aws:iam::${local.account_id}:role/${local.scorer_role_name}",
      "arn:aws:iam::${local.account_id}:role/${local.screener_node_role_name}",
      "arn:aws:iam::${local.account_id}:role/${local.fast_executor_role_name}",
    ]
    condition {
      test     = "StringEquals"
      variable = "iam:PassedToService"
      values   = ["ec2.amazonaws.com"]
    }
  }

  # The scorer identity: no IAM write on the role or profile, so CI can
  # neither retrust it nor delete and recreate it with a trust of its choosing.
  statement {
    sid    = "NeverWriteScorerIdentity"
    effect = "Deny"
    actions = [
      "iam:CreateRole", "iam:DeleteRole", "iam:UpdateRole", "iam:UpdateRoleDescription",
      "iam:UpdateAssumeRolePolicy", "iam:TagRole", "iam:UntagRole",
      "iam:PutRolePolicy", "iam:DeleteRolePolicy", "iam:AttachRolePolicy", "iam:DetachRolePolicy",
      "iam:PutRolePermissionsBoundary", "iam:DeleteRolePermissionsBoundary",
      "iam:CreateInstanceProfile", "iam:DeleteInstanceProfile",
      "iam:AddRoleToInstanceProfile", "iam:RemoveRoleFromInstanceProfile",
      "iam:TagInstanceProfile", "iam:UntagInstanceProfile",
    ]
    resources = local.scorer_iam
  }

  statement {
    sid     = "ManageScorerTransferBucket"
    actions = ["s3:*"]
    resources = [
      "arn:aws:s3:::${local.scorer_ssm_bucket}",
      "arn:aws:s3:::${local.scorer_ssm_bucket}/*",
    ]
  }
}

resource "aws_iam_role_policy" "github_plan" {
  name   = "terraform-plan"
  role   = aws_iam_role.github_plan.id
  policy = data.aws_iam_policy_document.plan.json
}

resource "aws_iam_role_policy" "github_apply" {
  name   = "terraform-apply"
  role   = aws_iam_role.github_apply.id
  policy = data.aws_iam_policy_document.apply.json
}

# The fast executor's grants live in their own managed policy: together with
# everything above, the apply role's inline policy would pass IAM's
# 10,240-byte per-role inline limit. Its denies apply exactly as if inline,
# and the apply role has no IAM write that could edit this policy (its only
# IAM write is iam:PassRole).
data "aws_iam_policy_document" "apply_fast_executor" {
  # The fast executor's subnet and HTTPS group are this root's
  # (fast-executor-network.tf, stack = aws-bootstrap, outside every CI tag
  # scope). The CI role may name these two exact ARNs in a launch; it can
  # never modify, re-tag or delete them, and no CI grant authorizes ingress
  # anywhere. No aws:RequestTag condition here: RunInstances evaluates request
  # tags only on the resources it creates, never on an existing subnet or
  # group, so such a condition denies every launch. The instance itself must
  # still carry a CI stack tag (CreateTaggedRunInstances), and the executor's
  # instance profile only launches with stack = aws-fast-executor (the
  # NeverLaunchFastExecutorRole* denies below).
  dynamic "statement" {
    for_each = var.enable_fast_executor_network ? [1] : []
    content {
      sid     = "LaunchIntoFastExecutorNetwork"
      actions = ["ec2:RunInstances"]
      resources = [
        aws_subnet.fast_executor[0].arn,
        aws_security_group.fast_executor[0].arn,
      ]
    }
  }

  # The fast executor's Elastic IP is this root's too. The CI role may move
  # exactly that address onto an instance it launched with stack =
  # aws-fast-executor (or the network interface of one in the executor's
  # subnet), and take it off again; it has no AllocateAddress, ReleaseAddress
  # or tagging grant on it.
  dynamic "statement" {
    for_each = var.enable_fast_executor_network ? [1] : []
    content {
      sid       = "AssociateFastExecutorAddress"
      actions   = ["ec2:AssociateAddress", "ec2:DisassociateAddress"]
      resources = ["${local.ec2_arn}:elastic-ip/${aws_eip.fast_executor[0].allocation_id}"]
    }
  }

  dynamic "statement" {
    for_each = var.enable_fast_executor_network ? [1] : []
    content {
      sid       = "AssociateFastExecutorAddressToItsInstance"
      actions   = ["ec2:AssociateAddress"]
      resources = ["${local.ec2_arn}:instance/*"]
      condition {
        test     = "StringEquals"
        variable = "aws:ResourceTag/stack"
        values   = [local.fast_executor_stack_tag]
      }
    }
  }

  dynamic "statement" {
    for_each = var.enable_fast_executor_network ? [1] : []
    content {
      sid       = "AssociateFastExecutorAddressInItsSubnet"
      actions   = ["ec2:AssociateAddress", "ec2:DisassociateAddress"]
      resources = ["${local.ec2_arn}:network-interface/*"]
      condition {
        test     = "ArnEquals"
        variable = "ec2:Subnet"
        values   = [aws_subnet.fast_executor[0].arn]
      }
    }
  }

  # The fast executor identity (fast-executor-identity.tf) decides who reads
  # its two secrets: the same denies as the generator scorer's, so CI can
  # neither retrust it nor delete and recreate it with a trust of its choosing.
  statement {
    sid    = "NeverWriteFastExecutorIdentity"
    effect = "Deny"
    actions = [
      "iam:CreateRole", "iam:DeleteRole", "iam:UpdateRole", "iam:UpdateRoleDescription",
      "iam:UpdateAssumeRolePolicy", "iam:TagRole", "iam:UntagRole",
      "iam:PutRolePolicy", "iam:DeleteRolePolicy", "iam:AttachRolePolicy", "iam:DetachRolePolicy",
      "iam:PutRolePermissionsBoundary", "iam:DeleteRolePermissionsBoundary",
      "iam:CreateInstanceProfile", "iam:DeleteInstanceProfile",
      "iam:AddRoleToInstanceProfile", "iam:RemoveRoleFromInstanceProfile",
      "iam:TagInstanceProfile", "iam:UntagInstanceProfile",
    ]
    resources = local.fast_executor_iam
  }

  # The fast executor's role reaches EC2 only in the reviewed launch shape
  # (local.fast_executor_launch_shape), and never by attaching its profile to
  # an instance that already runs other code.
  dynamic "statement" {
    for_each = local.fast_executor_launch_shape
    content {
      sid       = "NeverLaunchFastExecutorRole${statement.key}"
      effect    = "Deny"
      actions   = ["ec2:RunInstances"]
      resources = ["${local.ec2_arn}:instance/*"]
      condition {
        test     = "ArnEquals"
        variable = "ec2:InstanceProfile"
        values   = [local.fast_executor_profile_arn]
      }
      condition {
        test     = statement.value.test
        variable = statement.value.variable
        values   = statement.value.values
      }
    }
  }
  statement {
    sid       = "NeverAttachFastExecutorRole"
    effect    = "Deny"
    actions   = ["ec2:AssociateIamInstanceProfile", "ec2:ReplaceIamInstanceProfileAssociation"]
    resources = ["*"]
    condition {
      test     = "ArnEquals"
      variable = "ec2:NewInstanceProfile"
      values   = [local.fast_executor_profile_arn]
    }
  }

  # aws-fast-executor's two secret containers, by exact name, and nothing
  # else in Secrets Manager. Creation must carry that root's stack tag. No
  # value API is allowed (NeverHandleSecretValues in the plan document).
  # Residual: CreateSecret itself can carry a SecretString; this root never
  # sends one (no aws_secretsmanager_secret_version), and a plan that did is
  # visible in the reviewed binary plan.
  statement {
    sid       = "CreateFastExecutorSecretContainers"
    actions   = ["secretsmanager:CreateSecret"]
    resources = local.fast_executor_secret_arns
    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/stack"
      values   = [local.fast_executor_stack_tag]
    }
  }
  statement {
    sid = "ManageFastExecutorSecretContainers"
    actions = [
      "secretsmanager:DeleteSecret",
      "secretsmanager:TagResource",
      "secretsmanager:UntagResource",
    ]
    resources = local.fast_executor_secret_arns
  }

  # aws-fast-executor's code bucket. It holds only source from this
  # repository, never a secret. Bucket configuration is the root's; object
  # writes reach exactly the two boot files, whose SHA-256 the reviewed user
  # data pins (the host refuses any other content). Reads come from the plan
  # document (ReadFastExecutorFilesBucket).
  statement {
    sid       = "ManageFastExecutorFilesBucket"
    actions   = ["s3:*"]
    resources = ["arn:aws:s3:::${local.fast_executor_files_bucket}"]
  }
  statement {
    sid = "WriteFastExecutorBootObjects"
    actions = [
      "s3:PutObject", "s3:PutObjectTagging", "s3:DeleteObjectTagging",
      "s3:DeleteObject", "s3:DeleteObjectVersion",
    ]
    resources = local.fast_executor_boot_objects
  }
}

resource "aws_iam_policy" "github_apply_fast_executor" {
  name        = "ditto-subnet-infra-apply-fast-executor"
  description = "aws-fast-executor grants for the infra-apply role (kept out of its inline policy for size)."
  policy      = data.aws_iam_policy_document.apply_fast_executor.json
}

resource "aws_iam_role_policy_attachment" "github_apply_fast_executor" {
  role       = aws_iam_role.github_apply.name
  policy_arn = aws_iam_policy.github_apply_fast_executor.arn
}

output "state_bucket" {
  description = "Backend bucket for every AWS root in this repository."
  value       = aws_s3_bucket.state.bucket
}

output "github_plan_role_arn" {
  description = "Assumed by the infra-plan job; referenced literally in infra-plan-apply.yml."
  value       = aws_iam_role.github_plan.arn
}

output "github_apply_role_arn" {
  description = "Assumed by the infra-apply job; referenced literally in infra-plan-apply.yml."
  value       = aws_iam_role.github_apply.arn
}
