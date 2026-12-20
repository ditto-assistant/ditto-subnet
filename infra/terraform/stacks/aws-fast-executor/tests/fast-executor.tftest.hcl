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
  mock_data "aws_subnet" {
    defaults = {
      id                = "subnet-0123456789abcdef0"
      vpc_id            = "vpc-0123456789abcdef0"
      availability_zone = "us-east-1a"
    }
  }
  mock_data "aws_security_group" {
    defaults = {
      id = "sg-0123456789abcdef0"
    }
  }
  mock_data "aws_eip" {
    defaults = {
      id        = "eipalloc-0123456789abcdef0"
      public_ip = "203.0.113.10"
    }
  }
}

# Test-file variables override prod.auto.tfvars, so every run starts from the
# disabled defaults whatever production intent says.
variables {
  enable_fast_executor_secrets    = false
  enable_fast_executor            = false
  size                            = "gpu-l4"
  executor_hostname               = "executor.test.heyditto.ai"
  enable_executor                 = true
  enable_docpointer_v1            = true
  enable_tools_head_v1            = true
  enable_docpointer_v2            = false
  executor_kv_cache_gib           = 4
  executor_gpu_memory_utilization = 0.5
  docpointer_gpu_memory_gib       = 2.5
  docpointer_host_memory_gib      = 2.5
  cpm_gpu_memory_gib              = 4
}

run "merging_creates_nothing" {
  command = plan
  variables {
    executor_hostname = ""
  }

  assert {
    condition = (
      length(aws_secretsmanager_secret.executor) + length(data.aws_iam_instance_profile.executor) +
      length(data.aws_subnet.executor) + length(data.aws_security_group.executor) +
      length(data.aws_eip.executor) + length(aws_eip_association.executor) +
      length(aws_s3_bucket.code) + length(aws_s3_object.code) + length(module.executor)
    ) == 0
    error_message = "The root must create nothing until an owner enables it."
  }
  assert {
    condition = (
      output.fast_executor_base_url == "" && output.fast_executor_public_ip == "" &&
      output.fast_executor_api_key_secret_name == "" && output.fast_executor_instance_id == "" &&
      output.fast_executor_tools_head_model == "" && output.fast_executor_cpm_model == "" &&
      length(output.fast_executor_docpointer_models) == 0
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
    condition     = length(module.executor) + length(aws_s3_bucket.code) == 0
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
  expect_failures = [data.aws_subnet.executor]
}

run "phase_two_requires_a_hostname" {
  command = plan
  variables {
    enable_fast_executor_secrets = true
    enable_fast_executor         = true
    executor_hostname            = ""
  }
  expect_failures = [data.aws_subnet.executor]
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
  # The network is aws-bootstrap's, found by Name and the bootstrap's tag.
  assert {
    condition = alltrue([
      for f in data.aws_subnet.executor[0].filter : contains(["tag:Name", "tag:stack"], f.name)
      ]) && alltrue([
      for f in data.aws_security_group.executor[0].filter : contains(["group-name", "tag:stack"], f.name)
    ])
    error_message = "The subnet and group are looked up by name and stack tag only."
  }
  assert {
    condition     = aws_s3_bucket.code[0].bucket == "ditto-fast-executor-files-${var.aws_account_id}"
    error_message = "The code bucket is the one aws-bootstrap grants (fast_executor_files_bucket)."
  }
  assert {
    condition     = toset(keys(aws_s3_object.code)) == toset(["prepare.py", "cpm_server.py", "docpointer_server.py", "config.json"]) && alltrue([for o in aws_s3_object.code : startswith(o.key, "code/")])
    error_message = "Exactly the four boot files aws-bootstrap grants, under code/ (the instance role reads code/*)."
  }
  assert {
    condition     = aws_s3_object.code["config.json"].content == jsonencode(local.executor_config) && aws_s3_object.code["config.json"].content_type == "application/json"
    error_message = "The boot config rides the code bucket as JSON."
  }
  assert {
    condition     = aws_s3_bucket_public_access_block.code[0].block_public_policy && aws_s3_bucket_public_access_block.code[0].restrict_public_buckets
    error_message = "The code bucket is private."
  }
  assert {
    condition     = output.fast_executor_base_url == "https://executor.test.heyditto.ai/v1"
    error_message = "DITTO_EXECUTOR_BASE_URL is https://<hostname>/v1."
  }
  assert {
    condition     = output.fast_executor_model == "ditto/qwen35-2b-codemode-executor-v1"
    error_message = "DITTO_EXECUTOR_MODEL stays the served name the backend already uses."
  }
  assert {
    condition     = output.fast_executor_tools_head_model == "ditto/qwen35-tools-head-t08" && output.fast_executor_cpm_model == "ditto/qwen35-cpm-span-v2-r16-warm"
    error_message = "The embeddings and CPM model ids are published."
  }
  assert {
    condition     = jsonencode(output.fast_executor_docpointer_models) == jsonencode(["ditto/qwen3-emb-0.6b", "ditto/qwen3-emb-docpointer-q1"]) && jsonencode(local.executor_config.docpointer_models) == jsonencode(output.fast_executor_docpointer_models)
    error_message = "The doc pointer's served names (backend DocPointerBaseModel, DocPointerQueryModel) are published and routed."
  }
  assert {
    condition     = !contains(keys(local.executor_config), "hippius_secret_id") && local.executor_config.api_key_secret_id == "ditto-fast-executor/api-key"
    error_message = "The boot reads only the API key secret; every pull is anonymous."
  }
  assert {
    condition = (
      local.executor_config.models.executor.revision == "v5.1" &&
      local.executor_config.models.tools_head.revision == "t08-merged" &&
      local.executor_config.models.cpm.revision == "v2-r16-warm" &&
      local.executor_config.models.cpm.sha256["span_head.safetensors"] == "2a472fd876af360437ad6319a2b6fb0620624b61938eed2923c448496f2658d7" &&
      local.executor_config.models.cpm_base.revision == "2fc06364715b967f1860aea9cf38778875588b17" &&
      local.executor_config.models.docpointer_base.revision == "97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3" &&
      local.executor_config.models.docpointer_base.sha256["model.safetensors"] == "0437e45c94563b09e13cb7a64478fc406947a93cb34a7e05870fc8dcd48e23fd" &&
      local.executor_config.models.docpointer_query.revision == "q1-merged" &&
      local.executor_config.models.docpointer_query.sha256["model.safetensors"] == "45222fbf2236acfb9e86c02886882a94a05b512a8f1bcd6337f236b156eca0b3"
    )
    error_message = "The boot pulls executor v5.1, tools head t08-merged, CPM v2-r16-warm on its pinned base, and both doc pointer encoders, files pinned."
  }
  assert {
    condition     = alltrue([for m in values(local.executor_config.models) : length(m.sha256) > 0 && contains(["hippius", "huggingface"], m.source)])
    error_message = "Every model is pulled from a known hub with every file pinned."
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
      "--served-model-name 'ditto/qwen35-2b-codemode-executor-v1'", "--max-model-len '16384'",
      "--enable-auto-tool-choice --tool-call-parser qwen3_coder --enable-prompt-tokens-details",
      "--default-chat-template-kwargs '{\"enable_thinking\": false}'",
      "--kv-cache-memory-bytes '4294967296'", "--kv-cache-memory-bytes '536870912'",
      "--served-model-name 'ditto/qwen35-tools-head-t08'", "--runner pooling --convert embed",
      "--pooler-config '{\"pooling_type\": \"LAST\", \"use_activation\": true}'",
      "--model-name 'ditto/qwen35-cpm-span-v2-r16-warm'", "--gpu-memory-gib '4'",
      "--model 'ditto/qwen3-emb-0.6b=/models/base'", "--model 'ditto/qwen3-emb-docpointer-q1=/models/query'",
      "--gpu-memory-gib '2.5'", "--memory '2560m' --memory-swap '2560m'",
      "export VLLM_API_KEY=\"$(cat /run/secrets/executor-api-key)\"",
    ] : strcontains(local.user_data, flag)])
    error_message = "The four servers get their contract flags, the memory split, and a file-sourced key."
  }
  assert {
    condition     = !strcontains(local.user_data, "--api-key ") && !strcontains(local.user_data, "--api-key=")
    error_message = "The key is never a vLLM argument (argv is visible in /proc)."
  }
  assert {
    condition = (
      strcontains(local.user_data, sha256(file("${path.module}/files/prepare.py"))) &&
      strcontains(local.user_data, sha256(file("${path.module}/files/cpm_server.py"))) &&
      strcontains(local.user_data, sha256(file("${path.module}/files/docpointer_server.py"))) &&
      strcontains(local.user_data, sha256(jsonencode(local.executor_config)))
    )
    error_message = "The boot checks the three code files and the config against the reviewed SHA-256."
  }
  assert {
    condition     = strcontains(local.user_data, "'${var.vllm_image}'") && strcontains(local.user_data, "'${var.caddy_image}'")
    error_message = "Every container runs a digest-pinned image."
  }
  # Model servers publish no port; Caddy publishes only 443.
  assert {
    condition     = length(regexall("-p [0-9]", local.user_data)) == 1 && strcontains(local.user_data, "-p 443:443/tcp")
    error_message = "Only Caddy's 443 is published on the host."
  }
  assert {
    condition     = strcontains(local.user_data, "--require-hashes --no-deps --only-binary=:all:") && strcontains(local.user_data, "huggingface-hub==1.33.0 --hash=sha256:") && !strcontains(local.user_data, "hippius-hub")
    error_message = "huggingface_hub and its dependencies install only from hash-pinned wheels; the retired Harbor client is gone."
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

# The digest validation accepts the pinned defaults and a registry with a port.
run "accepts_pinned_images" {
  command = plan
  variables {
    vllm_image  = "registry.example.com:5000/vllm/vllm-openai@sha256:befccf0e7e4089aa23926bb6f887a85c0d46c2a99e6de5c5ffdf5cb7957c5b34"
    caddy_image = "docker.io/library/caddy@sha256:0c994536bddb66445885237f1a5dcc1916bccea922661c76b4e9fc24061f9b52"
  }
}

run "rejects_a_cpm_cap_out_of_range" {
  command = plan
  variables {
    cpm_gpu_memory_gib = 12
  }
  expect_failures = [var.cpm_gpu_memory_gib]
}

# The defaults, stated: 19.6 of 22 GiB at peak, and both start guards hold.
run "accepts_the_default_memory_split" {
  command = plan
  variables {
    enable_fast_executor_secrets = true
    enable_fast_executor         = true
    executor_kv_cache_gib        = 4
    embed_kv_cache_gib           = 0.5
    cpm_gpu_memory_gib           = 4
    docpointer_gpu_memory_gib    = 2.5
  }

  assert {
    condition     = strcontains(local.user_data, "--kv-cache-memory-bytes '4294967296'") && strcontains(local.user_data, "--gpu-memory-gib '4'") && strcontains(local.user_data, "--gpu-memory-gib '2.5'")
    error_message = "The default split reaches the servers."
  }
}

# A larger executor cache still fits: 20.6 of 22 GiB, starts 10.5 and 17.5.
run "accepts_a_larger_split_that_fits" {
  command = plan
  variables {
    executor_kv_cache_gib = 5
    embed_kv_cache_gib    = 0.5
    cpm_gpu_memory_gib    = 4
  }
}

# The executor's old 8 GiB cache no longer fits beside the doc pointer:
# with the other three at peak the tools head could not start (19.5 > 17.6).
run "rejects_the_old_executor_cache_beside_the_doc_pointer" {
  command = plan
  variables {
    executor_kv_cache_gib = 8
  }
  expect_failures = [var.cpm_gpu_memory_gib]
}

# A doc pointer cap that leaves the executor no room to start: 14 > 11 GiB.
run "rejects_a_doc_pointer_cap_that_starves_the_executor_start" {
  command = plan
  variables {
    docpointer_gpu_memory_gib = 6
  }
  expect_failures = [var.cpm_gpu_memory_gib]
}

run "rejects_a_doc_pointer_host_memory_cap_out_of_range" {
  command = plan
  variables {
    docpointer_host_memory_gib = 8
  }
  expect_failures = [var.docpointer_host_memory_gib]
}

run "rejects_a_doc_pointer_revision_without_its_weights_pinned" {
  command = plan
  variables {
    docpointer_query_sha256 = {
      "config.json" = "b5bf1f51fc45be473a54718cef92448d90a1be001bf9b9a44b8c7f10a19feaa9"
    }
  }
  expect_failures = [var.docpointer_query_sha256]
}

# The doc pointer's names must not shadow the tools head's: Caddy would route
# every tools-head request to the doc pointer.
run "rejects_a_doc_pointer_name_that_shadows_the_tools_head" {
  command = plan
  variables {
    docpointer_base_served_name = "ditto/qwen35-tools-head-t08"
  }
  expect_failures = [var.docpointer_query_served_name]
}

# Each value is in its own range, but together they need 24 + 8.1 GiB.
run "rejects_a_split_over_the_l4" {
  command = plan
  variables {
    executor_kv_cache_gib = 12
    embed_kv_cache_gib    = 4
    cpm_gpu_memory_gib    = 8
  }
  expect_failures = [var.cpm_gpu_memory_gib]
}

# 12 + 4 + 3 GiB: the two caches alone leave too little for weights.
run "rejects_caches_that_crowd_out_the_weights" {
  command = plan
  variables {
    executor_kv_cache_gib = 12
    embed_kv_cache_gib    = 4
    cpm_gpu_memory_gib    = 3
  }
  expect_failures = [var.cpm_gpu_memory_gib]
}

# Fits at peak (21.1 of 22 GiB), but with the tools head and CPM at peak the
# executor's vLLM could not find 0.5 of the device free to start.
run "rejects_a_split_the_executor_cannot_start_into" {
  command = plan
  variables {
    executor_kv_cache_gib = 1
    embed_kv_cache_gib    = 4
    cpm_gpu_memory_gib    = 8
  }
  expect_failures = [var.cpm_gpu_memory_gib]
}

run "rejects_a_hostname_outside_the_dns_zone" {
  command = plan
  variables {
    executor_hostname = "executor.example.com"
  }
  expect_failures = [var.executor_hostname]
}

run "rejects_another_aws_account" {
  command = plan
  variables {
    aws_account_id = "123456789012"
  }
  expect_failures = [var.aws_account_id]
}

run "pins_the_cpm_rule_beside_the_revision" {
  command = plan
  variables {
    enable_fast_executor_secrets = true
    enable_fast_executor         = true
  }

  assert {
    condition     = local.executor_config.models.cpm.rule_sha256 == "dde3f495ff4ec8ba34be309cc99da1c22542f7148a7fd0e95d6ed3904afa66e2"
    error_message = "The boot config carries the reviewed rule pin; prepare.py checks cpm_server.py against it."
  }
}

run "rejects_an_unhashed_cpm_rule_pin" {
  command = plan
  variables {
    cpm_rule_sha256 = "recall-r48-m4-t6"
  }
  expect_failures = [var.cpm_rule_sha256]
}

run "docpointer_v2_prod_shape" {
  command = plan
  variables {
    enable_fast_executor_secrets = true
    enable_fast_executor         = true
    enable_executor              = false
    enable_docpointer_v2         = true
    docpointer_gpu_memory_gib    = 12.5
    docpointer_host_memory_gib   = 4
  }

  assert {
    condition = jsonencode(output.fast_executor_docpointer_models) == jsonencode([
      "ditto/qwen3-emb-0.6b",
      "ditto/qwen3-emb-docpointer-q1",
      "ditto/qwen3-emb-docpointer-v2",
      "ditto/qwen3-emb-toolshead-v2",
    ])
    error_message = "DocPointer v2 publishes and routes all four embedding models."
  }
  assert {
    condition = (
      !contains(keys(local.executor_config.models), "executor") &&
      local.executor_config.models.docpointer_v2.revision == "v2-4b-merged" &&
      local.executor_config.models.docpointer_v2.sha256["model.safetensors.index.json"] == "dc1f9b1f04f580c196828b455251ec7f8f5d6521a90c9efeb03377ebc9945cee" &&
      local.executor_config.models.tools_head_v2.revision == "v2-0.6b-merged" &&
      local.executor_config.models.tools_head_v2.sha256["model.safetensors"] == "e7ff538e5e57f705320473aa908ab6355a2dec09c8708f9caad83ce6ec4cb777"
    )
    error_message = "DocPointer v2 and Tools Head v2 are pinned file-by-file, and the disabled executor is omitted."
  }
  assert {
    condition = (
      strcontains(local.user_data, "--model 'ditto/qwen3-emb-docpointer-v2=/models/v2'") &&
      strcontains(local.user_data, "--model 'ditto/qwen3-emb-toolshead-v2=/models/toolshead_v2'") &&
      strcontains(local.user_data, "--gpu-memory-gib '12.5'") &&
      strcontains(local.user_data, "--memory '4096m' --memory-swap '4096m'")
    )
    error_message = "DocPointer v2 mounts and serves both v2 encoders with the expanded GPU and host caps."
  }
}

run "rejects_docpointer_v2_with_executor" {
  command = plan
  variables {
    size                 = "gpu-l4"
    enable_executor      = true
    enable_docpointer_v2 = true
  }
  expect_failures = [var.enable_docpointer_v2]
}

run "allows_docpointer_v2_with_executor_on_l40s" {
  command = plan
  variables {
    enable_fast_executor_secrets = true
    enable_fast_executor         = true
    size                         = "gpu-l40s"
    enable_executor              = true
    enable_docpointer_v2         = true
    docpointer_gpu_memory_gib    = 12.5
    docpointer_host_memory_gib   = 4
  }

  assert {
    condition     = contains(keys(local.executor_config.models), "executor") && local.executor_config.models.executor.revision == "v5.1" && contains(keys(local.executor_config.models), "docpointer_v2") && strcontains(local.user_data, "NVIDIA L40S")
    error_message = "On gpu-l40s (48 GB L40S), executor v5.1 and DocPointer v2 run together with the NVIDIA L40S GPU check."
  }
}

run "latest_only_models_fit_on_l4" {
  command = plan
  variables {
    enable_fast_executor_secrets    = true
    enable_fast_executor            = true
    size                            = "gpu-l4"
    enable_executor                 = true
    enable_docpointer_v1            = false
    enable_tools_head_v1            = false
    enable_docpointer_v2            = true
    executor_kv_cache_gib           = 2
    executor_gpu_memory_utilization = 0.35
    docpointer_gpu_memory_gib       = 10
    docpointer_host_memory_gib      = 3
    cpm_gpu_memory_gib              = 3
  }

  assert {
    condition = (
      contains(keys(local.executor_config.models), "executor") &&
      contains(keys(local.executor_config.models), "docpointer_v2") &&
      contains(keys(local.executor_config.models), "tools_head_v2") &&
      contains(keys(local.executor_config.models), "cpm") &&
      !contains(keys(local.executor_config.models), "tools_head") &&
      !contains(keys(local.executor_config.models), "docpointer_base") &&
      !contains(keys(local.executor_config.models), "docpointer_query")
    )
    error_message = "Latest-only L4 config pulls only Executor v5.1, DocPointer v2, Tools Head v2, and CPM v2, omitting retired v1 checkpoints."
  }
  assert {
    condition = (
      jsonencode(output.fast_executor_docpointer_models) == jsonencode([
        "ditto/qwen3-emb-docpointer-v2",
        "ditto/qwen3-emb-toolshead-v2",
      ]) &&
      output.fast_executor_tools_head_model == "ditto/qwen3-emb-toolshead-v2" &&
      local.executor_config.enable_tools_head_v1 == false
    )
    error_message = "Latest-only L4 config routes only v2 embedding models and publishes Tools Head v2 as the active tools head."
  }
  assert {
    condition = (
      strcontains(local.user_data, "NVIDIA L4") &&
      !strcontains(local.user_data, "NVIDIA L40S") &&
      strcontains(local.user_data, "--gpu-memory-utilization '0.35'") &&
      strcontains(local.user_data, "--kv-cache-memory-bytes '2147483648'") &&
      !strcontains(local.user_data, "--model 'ditto/qwen3-emb-0.6b=/models/base'") &&
      strcontains(local.user_data, "--model 'ditto/qwen3-emb-docpointer-v2=/models/v2'") &&
      strcontains(local.user_data, "--model 'ditto/qwen3-emb-toolshead-v2=/models/toolshead_v2'")
    )
    error_message = "Latest-only L4 user data checks for NVIDIA L4, sets executor 2 GiB KV / 0.35 guard, and serves only v2 docpointer/tools-head models."
  }
}

run "rejects_disabling_all_docpointer_models" {
  command = plan
  variables {
    enable_docpointer_v1 = false
    enable_docpointer_v2 = false
  }
  expect_failures = [var.enable_docpointer_v2]
}

run "rejects_disabling_tools_head_v1_without_v2" {
  command = plan
  variables {
    enable_tools_head_v1 = false
    enable_docpointer_v2 = false
  }
  expect_failures = [var.enable_docpointer_v2]
}
