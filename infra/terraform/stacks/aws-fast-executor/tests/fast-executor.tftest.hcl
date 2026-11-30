mock_provider "aws" {
  mock_data "aws_ssm_parameter" {
    defaults = {
      value = "ami-0123456789abcdef0"
    }
  }
  mock_data "aws_iam_instance_profile" {
    defaults = {
      role_name = "ditto-fast-executor"
    }
  }
}

variables {
  executor_hostname = "executor.example.com"
}

run "merging_creates_nothing" {
  command = plan
  variables {
    executor_hostname = ""
  }

  assert {
    condition = (
      length(aws_secretsmanager_secret.executor) + length(data.aws_iam_instance_profile.executor) +
      length(aws_vpc.executor) + length(aws_security_group.executor) + length(module.executor) +
      length(aws_vpc_security_group_ingress_rule.executor_https) + length(aws_vpc_security_group_egress_rule.executor)
    ) == 0
    error_message = "The root must create nothing until an owner enables it."
  }
  assert {
    condition = (
      output.fast_executor_base_url == "" && output.fast_executor_public_ip == "" &&
      output.fast_executor_api_key_secret_name == "" && output.fast_executor_instance_id == ""
    )
    error_message = "Disabled outputs are empty."
  }
}

run "phase_one_creates_only_empty_secret_containers" {
  command = plan
  variables {
    enable_fast_executor_secrets = true
  }

  assert {
    condition = toset([for secret in aws_secretsmanager_secret.executor : secret.name]) == toset([
      "ditto-fast-executor/hippius-registry-read",
      "ditto-fast-executor/api-key",
    ])
    error_message = "Exactly the two secret names aws-bootstrap grants the instance role."
  }
  assert {
    condition     = length(module.executor) + length(aws_vpc.executor) == 0
    error_message = "Phase 1 bills no compute."
  }
  assert {
    condition     = alltrue([for secret in aws_secretsmanager_secret.executor : secret.recovery_window_in_days == 7])
    error_message = "A deleted container stays recoverable for a week."
  }
  assert {
    condition     = output.fast_executor_api_key_secret_name == "ditto-fast-executor/api-key"
    error_message = "The runbook reads the API key's container name from this output."
  }
}

run "phase_two_requires_the_secret_containers" {
  command = plan
  variables {
    enable_fast_executor = true
  }
  expect_failures = [aws_vpc.executor]
}

run "phase_two_requires_a_hostname" {
  command = plan
  variables {
    enable_fast_executor_secrets = true
    enable_fast_executor         = true
    executor_hostname            = ""
  }
  expect_failures = [aws_vpc.executor]
}

run "enabled_executor_shape" {
  command = plan
  variables {
    enable_fast_executor_secrets = true
    enable_fast_executor         = true
  }

  assert {
    condition     = module.executor[0].hostname == "ditto-fast-executor"
    error_message = "One host with its logical name."
  }
  assert {
    condition     = data.aws_iam_instance_profile.executor[0].name == "ditto-fast-executor"
    error_message = "The root reads the bootstrap-created profile by name; it never creates one."
  }
  # Ingress is exactly TCP 443; egress exactly 80 and 443.
  assert {
    condition = alltrue([
      for rule in aws_vpc_security_group_ingress_rule.executor_https :
      rule.ip_protocol == "tcp" && rule.from_port == 443 && rule.to_port == 443
    ]) && length(aws_vpc_security_group_ingress_rule.executor_https) == 1
    error_message = "The only inbound rule is TCP 443."
  }
  assert {
    condition     = toset(keys(aws_vpc_security_group_egress_rule.executor)) == toset(["80", "443"])
    error_message = "Egress is HTTP/HTTPS only."
  }
  assert {
    condition     = !aws_subnet.executor[0].map_public_ip_on_launch
    error_message = "Only the instance asks for a public address."
  }
  assert {
    condition     = output.fast_executor_base_url == "https://executor.example.com/v1"
    error_message = "DITTO_EXECUTOR_BASE_URL is https://<hostname>/v1."
  }
  assert {
    condition     = output.fast_executor_model == "ditto/qwen35-2b-codemode-executor-v1"
    error_message = "DITTO_EXECUTOR_MODEL is the served model name."
  }
}

run "user_data_serves_the_contract" {
  command = plan
  variables {
    enable_fast_executor_secrets = true
    enable_fast_executor         = true
  }

  # EC2 rejects user data over 16 KiB before base64; keep a margin.
  assert {
    condition     = length(base64gzip(local.user_data)) * 3 / 4 < 12288
    error_message = "Compressed user data must stay under 12 KiB (EC2's limit is 16 KiB)."
  }
  assert {
    condition = alltrue([for flag in [
      "--served-model-name \"$1\"", "--max-model-len \"$2\"", "--enable-auto-tool-choice",
      "--tool-call-parser qwen3_coder", "--api-key \"$(cat /run/secrets/executor-api-key)\"",
      "'ditto/qwen35-2b-codemode-executor-v1' '16384'",
    ] : strcontains(local.user_data, flag)])
    error_message = "vLLM gets the served name, context length, tool parser and a file-sourced API key."
  }
  assert {
    condition     = strcontains(local.user_data, "'${var.vllm_image}'") && strcontains(local.user_data, "'${var.caddy_image}'")
    error_message = "Both containers run the digest-pinned images."
  }
  # vLLM publishes no port; Caddy publishes only 443.
  assert {
    condition     = length(regexall("-p [0-9]", local.user_data)) == 1 && strcontains(local.user_data, "-p 443:443/tcp")
    error_message = "Only Caddy's 443 is published on the host."
  }
  assert {
    condition     = strcontains(local.user_data, "--require-hashes --no-deps --only-binary=:all:") && strcontains(local.user_data, "hippius-hub==0.7.2 --hash=sha256:")
    error_message = "hippius-hub 0.7.2 and its dependencies install only from hash-pinned wheels."
  }
  assert {
    condition     = !strcontains(local.user_data, "GetSecretValue") && !strcontains(local.user_data, "--password")
    error_message = "The boot script never handles a secret value; prepare.py reads them at runtime."
  }
}

run "rejects_a_profile_for_another_role" {
  command = plan
  variables {
    enable_fast_executor_secrets = true
    enable_fast_executor         = true
  }

  override_data {
    target = data.aws_iam_instance_profile.executor[0]
    values = {
      role_name = "attacker-chosen"
    }
  }

  expect_failures = [data.aws_iam_instance_profile.executor]
}

run "rejects_an_unpinned_image" {
  command = plan
  variables {
    vllm_image = "docker.io/vllm/vllm-openai:latest"
  }
  expect_failures = [var.vllm_image]
}

run "rejects_an_ipv6_or_empty_ingress_list" {
  command = plan
  variables {
    ingress_cidrs = []
  }
  expect_failures = [var.ingress_cidrs]
}
