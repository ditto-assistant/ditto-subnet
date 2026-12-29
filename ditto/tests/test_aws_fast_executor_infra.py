"""Contracts for the inert AWS fast executor root and its bootstrap identity.

The stack, aws-bootstrap, gcp-platform's DNS record and the boot script name
the same secrets, role and tags in several places. These checks fail when one
drifts, when a grant widens, when a CI role gains any ingress grant, or when
the boot path starts handling a secret value somewhere other than prepare.py.
prepare.py's crash-safe model promotion is exercised here too.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[2]
TF = REPO / "infra" / "terraform"
ROOT = TF / "stacks" / "aws-fast-executor"
MAIN = (ROOT / "main.tf").read_text()
VARS = (ROOT / "variables.tf").read_text()
USER_DATA = (ROOT / "user-data.sh.tftpl").read_text()
LOCK = (ROOT / "files" / "model-pull-requirements.txt").read_text()
BOOTSTRAP = (TF / "stacks" / "aws-bootstrap" / "main.tf").read_text()
IDENTITY = (TF / "stacks" / "aws-bootstrap" / "fast-executor-identity.tf").read_text()
NETWORK = (TF / "stacks" / "aws-bootstrap" / "fast-executor-network.tf").read_text()
DNS = (TF / "stacks" / "gcp-platform" / "fast-executor-dns.tf").read_text()
WORKFLOW = (REPO / ".github" / "workflows" / "infra-plan-apply.yml").read_text()
INFRA_CI = (REPO / ".github" / "workflows" / "infra-ci.yml").read_text()

SECRET_NAMES = {
    "ditto-fast-executor/hippius-registry-read",
    "ditto-fast-executor/api-key",
}
DOCPOINTER_MODELS = ["ditto/qwen3-emb-0.6b", "ditto/qwen3-emb-docpointer-q1"]


def _load_prepare():
    spec = importlib.util.spec_from_file_location(
        "fast_executor_prepare", ROOT / "files" / "prepare.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


prepare = _load_prepare()


def _default(text: str, variable: str) -> str:
    block = re.search(rf'variable "{variable}" \{{(.*?)\n\}}', text, re.S)
    assert block, variable
    match = re.search(r"default\s*=\s*(\S+)", block.group(1))
    assert match, variable
    return match.group(1).strip('"')


def _policy(text: str, name: str) -> str:
    start = text.index(f'data "aws_iam_policy_document" "{name}" {{')
    end = text.index("\n}\n", start)
    return text[start:end]


def _statements(document: str) -> dict[str, str]:
    parts = re.split(r"\n  (?:statement|dynamic \"statement\") \{", document)[1:]
    out = {}
    for part in parts:
        sid = re.search(r'sid\s+= "([\w${}.]+)"', part)
        assert sid, part
        out[sid.group(1)] = part
    return out


def _apply_role_statements() -> dict[str, str]:
    """The infra-apply role's own statements: its inline document plus the fast
    executor's managed policy (split out for IAM's inline size limit). The plan
    document it also inherits is added where a check needs every grant."""
    return _statements(_policy(BOOTSTRAP, "apply")) | _statements(
        _policy(BOOTSTRAP, "apply_fast_executor")
    )


def test_the_fast_executor_managed_policy_is_attached_to_the_apply_role() -> None:
    assert (
        "policy      = data.aws_iam_policy_document.apply_fast_executor.json"
        in BOOTSTRAP
    )
    attach = BOOTSTRAP[
        BOOTSTRAP.index(
            'resource "aws_iam_role_policy_attachment" "github_apply_fast_executor"'
        ) :
    ]
    attach = attach[: attach.index("\n}\n")]
    assert "role       = aws_iam_role.github_apply.name" in attach
    assert "aws_iam_policy.github_apply_fast_executor.arn" in attach
    # No fast-executor grant is left in, or duplicated into, the inline document.
    assert not [
        sid for sid in _statements(_policy(BOOTSTRAP, "apply")) if "FastExecutor" in sid
    ]
    # The apply role can't edit that policy: its only IAM write is PassRole.
    # Every grant counts, including the plan document the inline policy
    # inherits through source_policy_documents.
    inherited = _statements(_policy(BOOTSTRAP, "plan"))
    writes = {
        a
        for body in [*_apply_role_statements().values(), *inherited.values()]
        if 'effect    = "Deny"' not in body and 'effect = "Deny"' not in body
        # condition keys (variable = "iam:PassedToService") are not actions
        for a in re.findall(r'(?<!variable = )"(iam:[A-Za-z]+)"', body)
    }
    assert writes <= {
        "iam:PassRole",
        "iam:GetRole",
        "iam:GetInstanceProfile",
        "iam:ListRolePolicies",
        "iam:ListAttachedRolePolicies",
        "iam:ListInstanceProfilesForRole",
    }, writes


# --- inert by default -------------------------------------------------------


def test_every_switch_defaults_off() -> None:
    assert _default(VARS, "enable_fast_executor_secrets") == "false"
    assert _default(VARS, "enable_fast_executor") == "false"
    assert _default(IDENTITY, "enable_fast_executor_identity") == "false"
    assert _default(NETWORK, "enable_fast_executor_network") == "false"
    assert _default(DNS, "fast_executor_hostname") == ""
    assert _default(DNS, "fast_executor_ipv4") == ""
    assert "local.executor_count" in MAIN and "count = local.executor_count" in MAIN


def test_root_creates_no_iam_and_no_secret_value() -> None:
    assert 'resource "aws_iam_' not in MAIN
    for path in ROOT.rglob("*.tf"):
        text = path.read_text()
        assert '"aws_secretsmanager_secret_version"' not in text, path
        assert 'resource "aws_iam_' not in text, path
    assert 'data "aws_iam_instance_profile" "executor"' in MAIN
    assert "self.role_name == local.role_name" in MAIN
    assert 'role_name = "ditto-fast-executor"' in MAIN


# --- one set of names everywhere ------------------------------------------------


def test_secret_names_match_the_bootstrap_grants() -> None:
    stack = set(re.findall(r'name\s+= "(ditto-fast-executor/[a-z-]+)"', MAIN))
    assert stack == SECRET_NAMES
    arns = re.search(r"fast_executor_secret_arns = \[(.*?)\n  \]", BOOTSTRAP, re.S)
    assert arns
    assert (
        set(re.findall(r'"(ditto-fast-executor/[a-z-]+)"', arns.group(1)))
        == SECRET_NAMES
    )
    # Exactly Secrets Manager's 6-character suffix, never a trailing wildcard.
    assert ":secret:${name}-??????" in arns.group(1)
    assert 'fast_executor_role_name = "ditto-fast-executor"' in BOOTSTRAP
    assert _default(VARS, "instance_profile_name") == "ditto-fast-executor"


def test_instance_role_reads_only_its_secrets_and_boot_code() -> None:
    statements = _statements(_policy(IDENTITY, "fast_executor_secrets"))
    assert list(statements) == ["ReadTheTwoExecutorSecrets", "ReadExecutorBootCode"]
    body = statements["ReadTheTwoExecutorSecrets"]
    assert 'actions   = ["secretsmanager:GetSecretValue"]' in body
    assert "resources = local.fast_executor_secret_arns" in body
    code = statements["ReadExecutorBootCode"]
    assert 'actions   = ["s3:GetObject"]' in code
    assert '"arn:aws:s3:::${local.fast_executor_files_bucket}/code/*"' in code
    assert 'resource "aws_iam_role_policy_attachment" "fast_executor_ssm"' in IDENTITY
    assert IDENTITY.count("policy_arn") == 1
    assert '"arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"' in IDENTITY


# --- CI roles -----------------------------------------------------------------


def test_ci_roles_never_handle_a_secret_value() -> None:
    plan = _statements(_policy(BOOTSTRAP, "plan"))
    deny = plan["NeverHandleSecretValues"]
    assert 'effect = "Deny"' in deny
    assert 'resources = ["*"]' in deny
    for action in (
        "GetSecretValue",
        "BatchGetSecretValue",
        "PutSecretValue",
        "UpdateSecret",
        "UpdateSecretVersionStage",
        "RotateSecret",
    ):
        assert f'"secretsmanager:{action}"' in deny, action
    # The apply document inherits the plan document, deny included.
    assert (
        "source_policy_documents = [data.aws_iam_policy_document.plan.json]"
        in BOOTSTRAP
    )
    meta = plan["ReadFastExecutorSecretMetadata"]
    assert set(re.findall(r'"(secretsmanager:\w+)"', meta)) == {
        "secretsmanager:DescribeSecret",
        "secretsmanager:GetResourcePolicy",
    }
    assert "resources = local.fast_executor_secret_arns" in meta


def test_apply_role_manages_only_the_two_containers() -> None:
    apply = _apply_role_statements()
    allows = {
        sid: body
        for sid, body in apply.items()
        if '"secretsmanager:' in body and '"Deny"' not in body
    }
    assert set(allows) == {
        "CreateFastExecutorSecretContainers",
        "ManageFastExecutorSecretContainers",
    }
    for body in allows.values():
        assert "resources = local.fast_executor_secret_arns" in body
    create = allows["CreateFastExecutorSecretContainers"]
    assert set(re.findall(r'"(secretsmanager:\w+)"', create)) == {
        "secretsmanager:CreateSecret"
    }
    assert '"aws:RequestTag/stack"' in create
    manage = allows["ManageFastExecutorSecretContainers"]
    assert set(re.findall(r'"(secretsmanager:\w+)"', manage)) == {
        "secretsmanager:DeleteSecret",
        "secretsmanager:TagResource",
        "secretsmanager:UntagResource",
    }


def test_apply_role_cannot_write_or_retrust_the_executor_identity() -> None:
    apply = _apply_role_statements()
    deny = apply["NeverWriteFastExecutorIdentity"]
    assert 'effect = "Deny"' in deny
    assert "resources = local.fast_executor_iam" in deny
    for action in (
        "iam:CreateRole",
        "iam:DeleteRole",
        "iam:UpdateAssumeRolePolicy",
        "iam:PutRolePolicy",
    ):
        assert f'"{action}"' in deny, action
    passrole = apply["PassHostRolesToEc2"]
    assert "role/${local.fast_executor_role_name}" in passrole
    assert '"iam:PassedToService"' in passrole and '"ec2.amazonaws.com"' in passrole


def test_the_executor_role_rides_only_the_reviewed_launch_shape() -> None:
    apply = _apply_role_statements()
    launch = apply["NeverLaunchFastExecutorRole${statement.key}"]
    assert 'effect    = "Deny"' in launch
    assert 'actions   = ["ec2:RunInstances"]' in launch
    assert 'resources = ["${local.ec2_arn}:instance/*"]' in launch
    assert '"ec2:InstanceProfile"' in launch
    assert "values   = [local.fast_executor_profile_arn]" in launch
    assert "for_each = local.fast_executor_launch_shape" in launch
    shape = re.search(r"fast_executor_launch_shape = \{(.*?)\n  \}", BOOTSTRAP, re.S)
    assert shape
    rules = re.findall(r"(\w+)\s+= \{ test = ", shape.group(1))
    assert set(rules) == {"OutsideItsStack", "WithoutImdsV2", "PastOneHop"}
    body = shape.group(1)
    assert (
        'variable = "aws:RequestTag/stack", '
        "values = [local.fast_executor_stack_tag]" in body
    )
    assert 'variable = "ec2:MetadataHttpTokens", values = ["required"]' in body
    assert (
        'test = "NumericGreaterThan", '
        'variable = "ec2:MetadataHttpPutResponseHopLimit", values = ["1"]' in body
    )
    assert (
        "fast_executor_profile_arn = local.fast_executor_iam[1]" in BOOTSTRAP
        and ":instance-profile/${local.fast_executor_role_name}" in BOOTSTRAP
    )
    attach = apply["NeverAttachFastExecutorRole"]
    assert 'effect    = "Deny"' in attach
    assert '"ec2:AssociateIamInstanceProfile"' in attach
    assert '"ec2:ReplaceIamInstanceProfileAssociation"' in attach
    assert '"ec2:NewInstanceProfile"' in attach
    # The root launches exactly that shape (modules/compute/aws defaults).
    assert "metadata_hop_limit                   = 1" in MAIN
    module = (TF / "modules" / "compute" / "aws" / "main.tf").read_text()
    assert 'http_tokens                 = "required"' in module
    assert 'stack  = "aws-fast-executor"' in (ROOT / "versions.tf").read_text()


def test_the_plan_role_can_launch_pass_or_write_nothing() -> None:
    # The plan role's environment has no required reviewer, so it must not
    # reach any path that runs code with a host role.
    plan = _policy(BOOTSTRAP, "plan")
    for action in (
        "iam:PassRole",
        "ec2:RunInstances",
        "ec2:AssociateIamInstanceProfile",
        "ec2:ModifyInstanceAttribute",
        "s3:*",
    ):
        assert f'"{action}"' not in plan, action
    writes = {
        sid: body
        for sid, body in _statements(plan).items()
        if re.search(r'"s3:(Put|Delete)', body)
    }
    assert set(writes) == {"HoldRootLocks"}
    assert "resources = local.lock_keys" in writes["HoldRootLocks"]
    # And only infra-apply's exact subject can assume the apply role.
    subject = 'apply_subject = "repo:${local.repository}:environment:infra-apply"'
    assert subject in BOOTSTRAP
    trust = 'data.aws_iam_policy_document.github_assume["apply"].json'
    assert f"assume_role_policy   = {trust}" in BOOTSTRAP


def test_the_root_is_selectable_and_tested_in_ci() -> None:
    assert "aws-fast-executor]" in WORKFLOW
    assert WORKFLOW.count("aws-generator-scorer|aws-screener|aws-fast-executor)") == 2
    assert "- infra/terraform/stacks/aws-fast-executor" in INFRA_CI
    assert "matrix.root == 'infra/terraform/stacks/aws-fast-executor'" in INFRA_CI


def test_no_ci_role_can_authorize_ingress() -> None:
    # The one inbound rule is the administrator-applied bootstrap's own
    # resource; the CI roles have no ingress grant of any kind.
    assert "AuthorizeSecurityGroupIngress" not in BOOTSTRAP
    assert "AuthorizeSecurityGroupIngress" not in MAIN
    assert 'resource "aws_vpc_security_group_ingress_rule"' not in MAIN
    assert 'resource "aws_security_group"' not in MAIN
    apply = _apply_role_statements()
    launch = apply["LaunchIntoFastExecutorNetwork"]
    assert 'actions = ["ec2:RunInstances"]' in launch
    assert "aws_subnet.fast_executor[0].arn" in launch
    assert "aws_security_group.fast_executor[0].arn" in launch
    # RunInstances never carries request tags on an existing subnet or group,
    # so a request-tag condition here denies every launch (apply run
    # 46744624754: UnauthorizedOperation on the security group).
    assert "condition" not in launch


def test_bootstrap_network_opens_only_tcp_443() -> None:
    rules = re.findall(
        r'resource "aws_vpc_security_group_ingress_rule" "(\w+)" \{(.*?)\n\}',
        NETWORK,
        re.S,
    )
    assert [name for name, _ in rules] == ["fast_executor_https"]
    body = rules[0][1]
    assert 'ip_protocol       = "tcp"' in body
    assert "from_port         = 443" in body and "to_port           = 443" in body
    assert "cidr_ipv4         = each.key" in body
    assert "toset(var.fast_executor_ingress_cidrs)" in body
    # Sources are IPv4 CIDRs only, and the switch defaults off.
    assert '!strcontains(cidr, ":")' in NETWORK
    assert _default(NETWORK, "enable_fast_executor_network") == "false"
    egress = re.search(
        r'resource "aws_vpc_security_group_egress_rule" "fast_executor" \{(.*?)\n\}',
        NETWORK,
        re.S,
    )
    assert egress and 'toset(["80", "443"])' in egress.group(1)
    # The root finds exactly these, by name and the bootstrap's own tag.
    assert '"ditto-fast-executor-subnet"' in NETWORK
    assert '"ditto-fast-executor-https"' in NETWORK
    # The subnet, the HTTPS group and the Elastic IP.
    assert MAIN.count('values = ["aws-bootstrap"]') == 3
    assert 'values = ["ditto-fast-executor-subnet"]' in MAIN
    assert 'values = ["ditto-fast-executor-https"]' in MAIN


def test_code_bucket_names_match_and_ci_holds_no_wider_s3() -> None:
    bucket = '"ditto-fast-executor-files-${var.aws_account_id}"'
    assert MAIN.count(bucket) == 2  # the bucket and the user-data input
    assert (
        'fast_executor_files_bucket = "ditto-fast-executor-files-${local.account_id}"'
        in BOOTSTRAP
    )
    apply = _apply_role_statements()
    manage = apply["ManageFastExecutorFilesBucket"]
    # Bucket configuration only: s3:* on the bucket ARN reaches no object.
    assert 'resources = ["arn:aws:s3:::${local.fast_executor_files_bucket}"]' in manage
    write = apply["WriteFastExecutorBootObjects"]
    assert "resources = local.fast_executor_boot_objects" in write
    assert "s3:*" not in write
    objects = re.search(r"fast_executor_boot_objects = \[(.*?)\n  \]", BOOTSTRAP, re.S)
    names = '["prepare.py", "cpm_server.py", "docpointer_server.py", "config.json"]'
    assert objects and f"for name in {names}" in objects.group(1)
    exact = '"arn:aws:s3:::${local.fast_executor_files_bucket}/code/${name}"'
    assert exact in objects.group(1)
    # Exactly the objects the root uploads.
    assert 'key          = "code/${each.key}"' in MAIN
    for name in ("prepare.py", "cpm_server.py", "docpointer_server.py"):
        assert re.search(rf'"{re.escape(name)}"\s+= file\(', MAIN), name
    assert re.search(r'"config\.json"\s+= jsonencode\(local\.executor_config\)', MAIN)
    no_wildcard = [
        body
        for sid, body in apply.items()
        if "${local.fast_executor_files_bucket}/*" in body
    ]
    assert no_wildcard == []
    for name in ("block_public_acls", "block_public_policy", "restrict_public_buckets"):
        assert f"{name}" in MAIN


# --- boot path ----------------------------------------------------------------


def test_lock_pins_every_wheel_by_hash() -> None:
    lines = [line for line in LOCK.splitlines() if line and not line.startswith("#")]
    assert lines
    for line in lines:
        assert re.fullmatch(
            r"[a-z0-9-]+==[0-9][^ ]* --hash=sha256:[0-9a-f]{64}", line
        ), line
    # Every pull is an anonymous Hugging Face Hub API call: the Harbor client
    # (hippius-hub) is gone with the registry it logged in to.
    assert not any(line.startswith("hippius-hub==") for line in lines)
    assert any(line.startswith("boto3==") for line in lines)
    assert any(line.startswith("huggingface-hub==") for line in lines)
    assert "--require-hashes --no-deps --only-binary=:all:" in USER_DATA


def _heredoc(name: str) -> str:
    start = USER_DATA.index(f"<<'{name}'")
    return USER_DATA[start : USER_DATA.index(f"\n{name}\n", start)]


def test_only_caddy_publishes_a_port_and_model_servers_are_internal_only() -> None:
    assert re.findall(r"^\s*-p \S+", USER_DATA, re.M) == ["  -p 443:443/tcp"]
    for name, alias in (
        ("DITTO_VLLM_EOF", '"$alias"'),
        ("DITTO_CPM_EOF", "cpm"),
        ("DITTO_DOCPOINTER_EOF", "docpointer"),
    ):
        body = _heredoc(name)
        assert f"--network ditto-fast-executor-internal --network-alias {alias}" in body
        assert body.count("--network ") == 1
        assert "--health-cmd" in body
    assert "ditto-fast-executor-executor vllm executor" in _heredoc(
        "DITTO_EXECUTOR_EOF"
    )
    assert "ditto-fast-executor-embed embed tools_head" in _heredoc("DITTO_EMBED_EOF")
    assert set(prepare.UPSTREAMS.values()) == {
        "vllm:8000",
        "embed:8000",
        "cpm:8000",
        "docpointer:8000",
    }
    assert prepare.INTERNAL_NETWORK == "ditto-fast-executor-internal"


def test_each_unit_cleans_up_the_container_its_script_starts() -> None:
    # The unit's ExecStartPre/ExecStop name ditto-fast-executor-<script>; each
    # run-<script>.sh must start a container with exactly that name, or a
    # leftover container blocks the next start.
    loop = re.search(r"\nfor script in ([a-z ]+); do\n", USER_DATA)
    assert loop
    scripts = loop.group(1).split()
    assert scripts == ["executor", "embed", "cpm", "docpointer", "caddy"]
    assert 'container="ditto-fast-executor-$script"' in USER_DATA
    assert "ExecStartPre=-/usr/bin/docker rm -f $container" in USER_DATA
    assert "ExecStop=/usr/bin/docker stop -t 30 $container" in USER_DATA
    started = {
        "executor": re.search(r"run-vllm\.sh (\S+) ", _heredoc("DITTO_EXECUTOR_EOF")),
        "embed": re.search(r"run-vllm\.sh (\S+) ", _heredoc("DITTO_EMBED_EOF")),
        "cpm": re.search(r"--name (\S+) ", _heredoc("DITTO_CPM_EOF")),
        "docpointer": re.search(r"--name (\S+) ", _heredoc("DITTO_DOCPOINTER_EOF")),
        "caddy": re.search(r"--name (\S+) ", _heredoc("DITTO_CADDY_EOF")),
    }
    for script, match in started.items():
        assert match, script
        assert match.group(1) == f"ditto-fast-executor-{script}", script


def test_vllm_reads_the_key_into_its_environment_never_argv() -> None:
    vllm = _heredoc("DITTO_VLLM_EOF")
    assert 'export VLLM_API_KEY="$(cat /run/secrets/executor-api-key)"' in vllm
    # Only the Python servers' --api-key-file (a path) appears; never the key.
    assert set(re.findall(r"--api-key\S*", USER_DATA)) == {"--api-key-file"}
    # Not in Docker metadata either: no -e/--env carries it.
    assert "-e VLLM_API_KEY" not in USER_DATA and "--env" not in USER_DATA
    for name in ("DITTO_CPM_EOF", "DITTO_DOCPOINTER_EOF"):
        body = _heredoc(name)
        assert "--api-key-file /run/secrets/executor-api-key" in body
        assert (
            "/run/ditto-fast-executor/api-key:/run/secrets/executor-api-key:ro" in body
        )
        assert "--read-only" in body


def test_servers_get_the_serving_contract_and_an_explicit_memory_split() -> None:
    executor = _heredoc("DITTO_EXECUTOR_EOF")
    for flag in (
        "--served-model-name '${served_model_name}'",
        "--max-model-len '${max_model_len}'",
        "--enable-auto-tool-choice --tool-call-parser qwen3_coder "
        "--enable-prompt-tokens-details",
        """--default-chat-template-kwargs '{"enable_thinking": false}'""",
        "--kv-cache-memory-bytes '${executor_kv_cache_bytes}'",
        "--gpu-memory-utilization '${executor_gpu_memory_utilization}'",
    ):
        assert flag in executor, flag
    embed = _heredoc("DITTO_EMBED_EOF")
    for flag in (
        "--runner pooling --convert embed",
        "--language-model-only",
        """--pooler-config '{"pooling_type": "LAST", "use_activation": true}'""",
        "--max-model-len 512",
        "--kv-cache-memory-bytes '${embed_kv_cache_bytes}'",
        "--gpu-memory-utilization 0.2",
    ):
        assert flag in embed, flag
    assert "--disable-uvicorn-access-log" in _heredoc("DITTO_VLLM_EOF")
    assert "--language-model-only" in executor
    assert """--limit-mm-per-prompt '{"image": 8, "video": 0}'""" in executor
    assert "--enable-log-requests" not in USER_DATA
    cpm = _heredoc("DITTO_CPM_EOF")
    assert "--dtype bfloat16 --gpu-memory-gib '${cpm_gpu_memory_gib}'" in cpm
    docpointer = _heredoc("DITTO_DOCPOINTER_EOF")
    for flag in (
        "--model '${docpointer_base_served_name}=/models/base'",
        "--model '${docpointer_query_served_name}=/models/query'",
        "--dtype bfloat16 --gpu-memory-gib '${docpointer_gpu_memory_gib}'",
        # A hard host-memory cap: the host has little RAM beside three vLLMs.
        "--memory '${docpointer_host_memory_mib}m' "
        "--memory-swap '${docpointer_host_memory_mib}m'",
        '-v "$models/docpointer_base/current:/models/base:ro"',
        '-v "$models/docpointer_query/current:/models/query:ro"',
    ):
        assert flag in docpointer, flag


def test_boot_code_is_fetched_and_checked_against_pinned_hashes() -> None:
    fetch = _heredoc("DITTO_FETCH_EOF")
    assert '"prepare.py": "${prepare_py_sha256}"' in fetch
    assert '"cpm_server.py": "${cpm_server_py_sha256}"' in fetch
    assert '"docpointer_server.py": "${docpointer_server_py_sha256}"' in fetch
    assert '"config.json": "${config_json_sha256}"' in fetch
    assert "hashlib.sha256(body).hexdigest() != digest" in fetch
    # The checked config is what prepare.py reads.
    assert (
        'install -m 0644 "$lib_dir/config.json" "$config_dir/config.json"' in USER_DATA
    )
    assert "config_json_b64" not in USER_DATA
    assert (
        'prepare_py_sha256                = sha256(local.boot_code["prepare.py"])'
        in MAIN
    )
    assert (
        'cpm_server_py_sha256             = sha256(local.boot_code["cpm_server.py"])'
        in MAIN
    )
    assert "content      = each.value" in MAIN
    for name in ("docpointer_server.py", "config.json"):
        key = name.replace(".", "_")
        assert re.search(
            rf'{key}_sha256\s+= sha256\(local\.boot_code\["{re.escape(name)}"\]\)', MAIN
        ), name


def test_boot_script_never_sees_a_secret_value() -> None:
    # Values are read only by prepare.py at runtime, through the instance role.
    assert "secretsmanager" not in USER_DATA
    assert "get-secret-value" not in USER_DATA
    assert "--password" not in USER_DATA


# --- prepare.py ---------------------------------------------------------------

KEY = "k" * 40


def test_caddyfile_requires_the_bearer_and_forwards_exact_routes() -> None:
    rendered = prepare.caddyfile("executor.example.com", KEY, DOCPOINTER_MODELS)
    assert rendered.index("@unauthorized") < rendered.index("@embeddings_too_large")
    # Caddy runs the first matching handle in written order: the size check,
    # then the doc pointer's body match, then the tools head's plain route.
    assert (
        rendered.index("@embeddings_too_large")
        < rendered.index("@docpointer")
        < rendered.index("@route0")
    )
    assert rendered.rindex("respond 404") > rendered.rindex("@health_docpointer")
    assert f'not header Authorization "Bearer {KEY}"' in rendered
    for index, (method, path, name) in enumerate(prepare.ROUTES):
        block = rendered[rendered.index(f"@route{index} {{") :]
        block = block[: block.index("\n\t}\n\n", block.index("handle @route"))]
        assert f"method {method}\n" in block and f"path {path}\n" in block
        assert f"reverse_proxy {prepare.UPSTREAMS[name]} {{" in block
        assert "health_uri /health" in block
    assert [(m, p) for m, p, _ in prepare.ROUTES] == [
        ("POST", "/v1/chat/completions"),
        ("GET", "/v1/models"),
        ("POST", "/v1/embeddings"),
        ("POST", "/v1/cpm/pack"),
    ]
    for name in ("executor", "embeddings", "cpm", "docpointer"):
        assert f"path /health/{name}\n" in rendered
    assert rendered.count("rewrite * /health") == 4
    assert rendered.count("reverse_proxy") == len(prepare.ROUTES) + 1 + 4
    docpointer = rendered[rendered.index("\t@docpointer {") :]
    docpointer = docpointer[
        : docpointer.index("\n\t}\n\n", docpointer.index("handle @"))
    ]
    assert "method POST\n" in docpointer and "path /v1/embeddings\n" in docpointer
    assert (
        "expression `{http.request.body}.matches("
        'r\'"model"\\s*:\\s*"(ditto/qwen3-emb-0\\.6b|ditto/qwen3-emb-docpointer-q1)"\')`'
        in docpointer
    )
    assert "reverse_proxy docpointer:8000 {" in docpointer
    too_large = rendered[rendered.index("\t@embeddings_too_large {") :]
    too_large = too_large[: too_large.index("respond 413")]
    assert (
        f"header_regexp Content-Length {prepare.CONTENT_LENGTH_OVER_CAP}" in too_large
    )
    assert "max_size 20MB" in rendered
    assert "max_size 4MB" in docpointer
    assert (
        "disable_http_challenge" in rendered
        and "auto_https disable_redirects" in rendered
    )
    assert "admin off" in rendered


def test_caddyfile_routes_embeddings_to_docpointer_without_tools_head_v1() -> None:
    v2_models = ["ditto/qwen3-emb-docpointer-v2", "ditto/qwen3-emb-toolshead-v2"]
    rendered = prepare.caddyfile(
        "executor.example.com", KEY, v2_models, enable_tools_head_v1=False
    )
    assert "embed:8000" not in rendered
    assert "reverse_proxy docpointer:8000 {" in rendered
    health_embed = rendered[rendered.index("@health_embeddings {") :]
    end = health_embed.index("\n\t}\n\n", health_embed.index("handle @"))
    assert "reverse_proxy docpointer:8000" in health_embed[:end]


@pytest.mark.parametrize(
    "key",
    [
        "short",
        "x" * 31,
        "has space" + "x" * 32,
        'quote"' + "x" * 32,
        "star*" + "x" * 32,
        "{brace}" + "x" * 32,
    ],
)
def test_caddyfile_rejects_unsafe_keys_without_echoing_them(key: str) -> None:
    with pytest.raises(prepare.PrepareError) as error:
        prepare.caddyfile("executor.example.com", key, DOCPOINTER_MODELS)
    assert key not in str(error.value)


@pytest.mark.parametrize(
    "hostname", ["", "Executor.Example.com", "localhost", "a..b.com", "x.com:443"]
)
def test_caddyfile_rejects_bad_hostnames(hostname: str) -> None:
    with pytest.raises(prepare.PrepareError):
        prepare.caddyfile(hostname, KEY, DOCPOINTER_MODELS)


def test_the_size_check_matches_only_bodies_over_the_cap() -> None:
    over = re.compile(prepare.CONTENT_LENGTH_OVER_CAP)
    for length in (
        "4000001",
        "4000010",
        "4000100",
        "4001000",
        "4010000",
        "4100000",
        "4999999",
        "5000000",
        "9999999",
        "10000000",
        "123456789",
    ):
        assert over.fullmatch(length), length
    # Caddy's 4MB cap admits a body of exactly 4,000,000 bytes.
    for length in ("0", "3999999", "4000000", "400000", "64000"):
        assert not over.fullmatch(length), length


def test_the_doc_pointer_match_is_exact_and_safe() -> None:
    line = prepare.docpointer_matcher(DOCPOINTER_MODELS)
    pattern = re.search(r"matches\(r'(.*)'\)`", line)
    assert pattern
    match = re.compile(pattern.group(1)).search  # RE2 and Python agree here
    assert match('{"model": "ditto/qwen3-emb-0.6b", "input": ["a"]}')
    assert match('{"input":["a"],"model":"ditto/qwen3-emb-docpointer-q1"}')
    for body in (
        '{"model": "ditto/qwen35-tools-head-t08", "input": ["a"]}',
        '{"model": "ditto/qwen3-emb-0x6b"}',  # the dot is literal
        '{"model": "ditto/qwen3-emb-0.6b-v2"}',  # no prefix match
        # Input text naming the model: its quotes are escaped inside a string.
        '{"model": "t", "input": ["{\\"model\\": \\"ditto/qwen3-emb-0.6b\\"}"]}',
    ):
        assert not match(body), body
    for names in ([], ["a", "a"], ["it's"], ["a b"], ["a`b"], ["a)|.*(b"]):
        with pytest.raises(prepare.PrepareError):
            prepare.docpointer_matcher(names)


def test_the_boot_reads_only_the_api_key_secret() -> None:
    # Every pull is anonymous: the Hippius read key's container stays in
    # place (aws-bootstrap still grants it) but nothing on the host reads it.
    source = (ROOT / "files" / "prepare.py").read_text()
    assert source.count("_secret(client, config[") == 1
    assert 'config["api_key_secret_id"]' in source
    assert "hippius_secret_id" not in source and "hippius_secret_id" not in MAIN
    assert "hippius_hub" not in source and "login(" not in source


def test_embedding_checkpoint_must_be_qwen3(tmp_path: Path) -> None:
    config = {"architectures": ["Qwen3ForCausalLM"], "model_type": "qwen3"}
    (tmp_path / "config.json").write_text(json.dumps(config))
    prepare.check_embedding_checkpoint(tmp_path)
    for bad in (
        {**config, "model_type": "qwen3_5"},
        {**config, "architectures": ["Qwen3_5ForCausalLM"]},
        {"model_type": "qwen3"},
    ):
        (tmp_path / "config.json").write_text(json.dumps(bad))
        with pytest.raises(prepare.PrepareError, match="Qwen3 embedding"):
            prepare.check_embedding_checkpoint(tmp_path)


def test_the_doc_pointer_pulls_are_pinned_file_by_file(tmp_path: Path) -> None:
    config = {"architectures": ["Qwen3ForCausalLM"], "model_type": "qwen3"}
    (tmp_path / "config.json").write_text(json.dumps(config))
    for name in prepare.EMBEDDING_FILES[1:]:
        (tmp_path / name).write_text(name)
    digest = {
        name: hashlib.sha256((tmp_path / name).read_bytes()).hexdigest()
        for name in prepare.EMBEDDING_FILES
    }
    spec = {"kind": "qwen3_embedding", "sha256": digest}
    prepare.check_for(spec, {"models": {}})(tmp_path)
    (tmp_path / "model.safetensors").write_text("re-pushed")
    with pytest.raises(prepare.PrepareError, match="pinned sha256"):
        prepare.check_for(spec, {"models": {}})(tmp_path)
    unpinned = {k: v for k, v in digest.items() if k != "tokenizer.json"}
    with pytest.raises(prepare.PrepareError, match="not all pinned"):
        prepare.check_for({**spec, "sha256": unpinned}, {"models": {}})


def test_sharded_doc_pointer_pulls_are_pinned_file_by_file(tmp_path: Path) -> None:
    config = {"architectures": ["Qwen3Model"], "model_type": "qwen3"}
    (tmp_path / "config.json").write_text(json.dumps(config))
    for name in prepare.EMBEDDING_BASE_FILES[1:]:
        (tmp_path / name).write_text(name)
    shards = ("model-00001-of-00002.safetensors", "model-00002-of-00002.safetensors")
    for shard in shards:
        (tmp_path / shard).write_text(shard)
    index = {"weight_map": {"w1": shards[0], "w2": shards[1]}}
    (tmp_path / "model.safetensors.index.json").write_text(json.dumps(index))
    files = (*prepare.EMBEDDING_BASE_FILES, "model.safetensors.index.json", *shards)
    digest = {
        name: hashlib.sha256((tmp_path / name).read_bytes()).hexdigest()
        for name in files
    }
    spec = {"kind": "qwen3_embedding", "sha256": digest}
    prepare.check_for(spec, {"models": {}})(tmp_path)
    missing_shard = {k: v for k, v in digest.items() if k != shards[1]}
    with pytest.raises(prepare.PrepareError, match="shards are not all pinned"):
        prepare.check_for({**spec, "sha256": missing_shard}, {"models": {}})(tmp_path)
    (tmp_path / "model.safetensors").write_text("stale")
    with pytest.raises(prepare.PrepareError, match="mixes model.safetensors"):
        prepare.check_for(spec, {"models": {}})(tmp_path)


def test_every_model_is_pinned_by_sha256_in_terraform() -> None:
    # Tags on a public hub can be re-pushed: every pull, Hippius or Hugging
    # Face, checks every file it fetches against a reviewed pin.
    exec_model = re.search(
        r"var\.enable_executor \? \{\n(.*?)\n\s*\} : \{\},", MAIN, re.S
    )
    assert exec_model
    tools_v1 = re.search(r"tools_head_v1_models = \{\n(.*?)\n  \}\n", MAIN, re.S)
    assert tools_v1
    cpm_models = re.search(
        r"var\.enable_tools_head_v1 \? local\.tools_head_v1_models : \{\},"
        r"\n\s*\{\n(.*?)\n\s*\},",
        MAIN,
        re.S,
    )
    assert cpm_models
    v1_models = re.search(r"docpointer_v1_models = \{\n(.*?)\n  \}\n", MAIN, re.S)
    assert v1_models
    v2_models = re.search(r"docpointer_v2_models = \{\n(.*?)\n  \}\n", MAIN, re.S)
    assert v2_models
    lines = [
        line.strip()
        for block in (
            exec_model.group(1),
            tools_v1.group(1),
            cpm_models.group(1),
            v1_models.group(1),
            v2_models.group(1),
        )
        for line in block.splitlines()
        if line.strip()
    ]
    assert [line.split()[0] for line in lines] == [
        "executor",
        "tools_head",
        "cpm",
        "cpm_base",
        "docpointer_base",
        "docpointer_query",
        "docpointer_v2",
        "tools_head_v2",
    ]
    for line in lines:
        assert "sha256 = " in line, line
        assert 'kind = "qwen35"' not in line, line  # the unpinned kind is gone
    for variable, count in (
        ("executor_model_sha256", 14),
        ("tools_head_sha256", 10),
        ("docpointer_query_sha256", 10),
        ("docpointer_v2_sha256", 10),
        ("tools_head_v2_sha256", 10),
    ):
        block = re.search(
            rf'variable "{variable}" \{{.*?default = \{{(.*?)\n  \}}', VARS, re.S
        )
        assert block, variable
        names = re.findall(r'"([\w./-]+)"\s+= "[0-9a-f]{64}"', block.group(1))
        assert "config.json" in names and len(names) == count, variable
    base = re.search(r"docpointer_base_sha256 = \{(.*?)\n  \}", MAIN, re.S)
    assert base
    base_names = set(re.findall(r'"([\w./-]+)"\s+= "[0-9a-f]{64}"', base.group(1)))
    assert set(prepare.EMBEDDING_FILES) <= base_names and len(base_names) == 10
    assert (
        '"model.safetensors"                 = '
        '"0437e45c94563b09e13cb7a64478fc406947a93cb34a7e05870fc8dcd48e23fd"' in MAIN
    )
    assert (
        'docpointer_base_revision   = "97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3"'
        in MAIN
    )


def test_checkpoint_must_be_qwen35_with_weights(tmp_path: Path) -> None:
    (tmp_path / "config.json").write_text(
        json.dumps({"architectures": ["Qwen3_5ForCausalLM"]})
    )
    with pytest.raises(prepare.PrepareError, match="safetensors"):
        prepare.check_checkpoint(tmp_path)
    (tmp_path / "model.safetensors").write_bytes(b"")
    prepare.check_checkpoint(tmp_path)
    (tmp_path / "config.json").write_text(
        json.dumps({"architectures": ["Qwen3ForCausalLM"]})
    )
    with pytest.raises(prepare.PrepareError, match="Qwen3.5"):
        prepare.check_checkpoint(tmp_path)
    (tmp_path / "config.json").write_text("{")
    with pytest.raises(prepare.PrepareError, match="config.json"):
        prepare.check_checkpoint(tmp_path)


BASE_REVISION = "2fc06364715b967f1860aea9cf38778875588b17"


def _span_adapter(path: Path, **overrides) -> None:
    adapter = {"peft_type": "LORA", "use_dora": False, "revision": BASE_REVISION}
    meta = {"head": "slots", "count": True, "k": 12, "max_span": 96}
    adapter.update(overrides.pop("adapter", {}))
    meta.update(overrides.pop("meta", {}))
    (path / "adapter_config.json").write_text(json.dumps(adapter))
    (path / "head_meta.json").write_text(json.dumps(meta))
    (path / "adapter_model.safetensors").write_bytes(b"")
    (path / "span_head.safetensors").write_bytes(b"")


def test_span_adapter_must_match_the_pinned_base_and_head(tmp_path: Path) -> None:
    _span_adapter(tmp_path)
    prepare.check_span_adapter(tmp_path, BASE_REVISION)
    with pytest.raises(prepare.PrepareError, match="another base"):
        prepare.check_span_adapter(tmp_path, "0" * 40)
    _span_adapter(tmp_path, meta={"count": False})
    with pytest.raises(prepare.PrepareError, match="count head"):
        prepare.check_span_adapter(tmp_path, BASE_REVISION)
    _span_adapter(tmp_path, adapter={"use_dora": True})
    with pytest.raises(prepare.PrepareError, match="plain LoRA"):
        prepare.check_span_adapter(tmp_path, BASE_REVISION)
    _span_adapter(tmp_path)
    (tmp_path / "span_head.safetensors").unlink()
    with pytest.raises(prepare.PrepareError, match="span_head"):
        prepare.check_span_adapter(tmp_path, BASE_REVISION)


def test_the_cpm_pull_is_pinned_file_by_file(tmp_path: Path) -> None:
    # cpm_server.py's recall rule belongs to one checkpoint: the CPM pull
    # checks every file it loads against variables.tf cpm_sha256.
    _span_adapter(tmp_path)
    digest = {
        name: hashlib.sha256((tmp_path / name).read_bytes()).hexdigest()
        for name in prepare.SPAN_ADAPTER_FILES
    }
    base = {"revision": BASE_REVISION}
    spec = {"kind": "span_adapter", "base": "cpm_base", "sha256": digest}
    config = {"models": {"cpm_base": base, "cpm": spec}}
    prepare.check_for(spec, config)(tmp_path)
    (tmp_path / "span_head.safetensors").write_bytes(b"re-pushed")
    with pytest.raises(prepare.PrepareError, match="pinned sha256"):
        prepare.check_for(spec, config)(tmp_path)
    for pins in ({}, {k: v for k, v in digest.items() if k != "head_meta.json"}):
        with pytest.raises(prepare.PrepareError, match="not all pinned"):
            prepare.check_for({**spec, "sha256": pins}, config)


def test_terraform_pins_the_cpm_revision_files() -> None:
    block = re.search(r'variable "cpm_sha256" \{.*?default = \{(.*?)\n  \}', VARS, re.S)
    assert block
    names = set(re.findall(r'"([\w.-]+)"\s+= "[0-9a-f]{64}"', block.group(1)))
    assert names == set(prepare.SPAN_ADAPTER_FILES)
    assert 'default     = "v3-r32-warm"' in VARS
    assert "sha256 = var.cpm_sha256" in MAIN


def _server_with(tmp_path: Path, **rule) -> Path:
    """A copy of cpm_server.py whose RECALL_RULE has `rule` merged in."""
    source = (ROOT / "files" / "cpm_server.py").read_text()
    current = prepare.read_recall_rule(ROOT / "files" / "cpm_server.py")
    start = source.index("RECALL_RULE: dict[str, str | int | float] = {")
    end = source.index("\n}\n", start) + 3
    replaced = (
        source[:start]
        + f"RECALL_RULE: dict[str, str | int | float] = { ({**current, **rule})!r}\n"
        + source[end:]
    )
    path = tmp_path / "cpm_server.py"
    path.write_text(replaced)
    return path


CPM_SPEC = {
    "source": "hippius",
    "kind": "span_adapter",
    "repository": _default(VARS, "cpm_repository"),
    "revision": _default(VARS, "cpm_revision"),
    "rule_sha256": _default(VARS, "cpm_rule_sha256"),
}


def test_terraform_pins_the_servers_rule_beside_the_cpm_revision() -> None:
    # The pin is a literal reviewed with cpm_revision, never derived from the
    # file, and the shipped server matches it.
    server = ROOT / "files" / "cpm_server.py"
    rule = prepare.read_recall_rule(server)
    assert rule["checkpoint"] == f"{CPM_SPEC['repository']}:{CPM_SPEC['revision']}"
    assert prepare.canonical_sha256(rule) == CPM_SPEC["rule_sha256"]
    assert "rule_sha256 = var.cpm_rule_sha256" in MAIN
    assert re.fullmatch(r"[0-9a-f]{64}", CPM_SPEC["rule_sha256"])
    prepare.check_cpm_rule(CPM_SPEC, server)


def test_a_new_cpm_revision_without_its_rule_fails_closed() -> None:
    server = ROOT / "files" / "cpm_server.py"
    for spec in (
        {**CPM_SPEC, "revision": "recall-r60-m4-t6"},
        {**CPM_SPEC, "repository": "ditto/other-cpm"},
    ):
        with pytest.raises(prepare.PrepareError, match="another CPM revision"):
            prepare.check_cpm_rule(spec, server)


def test_a_retuned_rule_without_a_new_pin_fails_closed(tmp_path: Path) -> None:
    retuned = _server_with(tmp_path, margin=-5.0)
    with pytest.raises(prepare.PrepareError, match="does not match the rule pinned"):
        prepare.check_cpm_rule(CPM_SPEC, retuned)
    # A new pin for the retuned rule is accepted, and the old server is then
    # refused under it: the binding fails closed in both directions.
    repinned = {
        **CPM_SPEC,
        "rule_sha256": prepare.canonical_sha256(prepare.read_recall_rule(retuned)),
    }
    prepare.check_cpm_rule(repinned, retuned)
    with pytest.raises(prepare.PrepareError, match="does not match the rule pinned"):
        prepare.check_cpm_rule(repinned, ROOT / "files" / "cpm_server.py")


def test_the_rule_check_needs_a_pin_and_a_literal_rule(tmp_path: Path) -> None:
    server = ROOT / "files" / "cpm_server.py"
    for pin in (None, "", "0" * 63, "A" * 64):
        with pytest.raises(prepare.PrepareError, match="no pinned"):
            prepare.check_cpm_rule({**CPM_SPEC, "rule_sha256": pin}, server)
    computed = tmp_path / "computed.py"
    computed.write_text("RECALL_RULE = dict(top_m=4)\n")
    with pytest.raises(prepare.PrepareError, match="not a literal"):
        prepare.check_cpm_rule(CPM_SPEC, computed)
    twice = tmp_path / "twice.py"
    twice.write_text("RECALL_RULE = {}\nRECALL_RULE = {}\n")
    with pytest.raises(prepare.PrepareError, match="once"):
        prepare.check_cpm_rule(CPM_SPEC, twice)
    with pytest.raises(prepare.PrepareError, match="cannot read"):
        prepare.check_cpm_rule(CPM_SPEC, tmp_path / "missing.py")


def _no_pull(*_args: object) -> None:
    raise AssertionError("nothing may be pulled here")


def test_every_boot_checks_the_rule_before_any_pull(
    models_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = {"models": {"cpm": {**CPM_SPEC, "revision": "recall-r60-m4-t6"}}}
    monkeypatch.setattr(prepare, "hub_fetch", _no_pull)
    with pytest.raises(prepare.PrepareError, match="another CPM revision"):
        prepare.install_models(config, ROOT / "files" / "cpm_server.py")
    assert not models_dir.exists() or not any(models_dir.iterdir())


def test_pins_are_part_of_the_model_identity() -> None:
    spec: dict[str, Any] = {
        "source": "hippius",
        "kind": "span_adapter",
        "repository": "ditto/qwen35-cpm-span",
        "revision": "recall-r48-m4-t6",
        "sha256": {"a.json": "1" * 64, "b.safetensors": "2" * 64},
    }

    def ident(**changes) -> str:
        models = {"cpm": {**spec, **changes}}
        ((_, _, value, _),) = prepare.model_plan({"models": models})
        return value

    base = ident()
    assert base.startswith("hippius:ditto/qwen35-cpm-span:recall-r48-m4-t6:sha256=")
    # Same repository and revision, other pins: another identity, so a pull
    # completed under the old pins is never recovered without new checks.
    assert ident(sha256={**spec["sha256"], "b.safetensors": "3" * 64}) != base
    assert ident(sha256={"a.json": "1" * 64}) != base
    # Key order does not matter (canonical JSON).
    assert ident(sha256=dict(reversed(list(spec["sha256"].items())))) == base
    # Unpinned models keep the plain identity.
    assert ident(sha256=None) == "hippius:ditto/qwen35-cpm-span:recall-r48-m4-t6"
    hf = {
        "source": "huggingface",
        "kind": "qwen35_pinned",
        "repository": "Qwen/x",
        "revision": "c0ffee",
    }
    hf_pinned = {**hf, "sha256": {"a": "1" * 64}}
    ((_, _, plain, _),) = prepare.model_plan({"models": {"base": hf}})
    ((_, _, pinned, _),) = prepare.model_plan({"models": {"base": hf_pinned}})
    assert plain == "huggingface:Qwen/x@c0ffee"
    assert pinned.startswith(plain + ":sha256=")


@pytest.mark.usefixtures("models_dir")
def test_changed_pins_miss_recovery_and_are_checked() -> None:
    spec = {
        "source": "huggingface",
        "kind": "qwen35_pinned",
        "repository": "Qwen/x",
        "revision": "c0ffee",
        "sha256": {"config.json": "1" * 64},
    }
    ((key, _, old, _),) = prepare.model_plan({"models": {"base": spec}})
    prepare.install(key, old, _writer("OLD"), _accept)
    repinned = {**spec, "sha256": {"config.json": "2" * 64}}
    ((_, _, new, _),) = prepare.model_plan({"models": {"base": repinned}})
    assert not prepare.recover(key, new)
    assert prepare.recover(key, old)


def test_pinned_hashes_are_enforced(tmp_path: Path) -> None:
    (tmp_path / "a.json").write_text("{}")
    good = hashlib.sha256(b"{}").hexdigest()
    prepare.check_hashes(tmp_path, {"a.json": good})
    with pytest.raises(prepare.PrepareError, match="pinned sha256"):
        prepare.check_hashes(tmp_path, {"a.json": "0" * 64})
    with pytest.raises(prepare.PrepareError, match="missing b.json"):
        prepare.check_hashes(tmp_path, {"a.json": good, "b.json": good})
    with pytest.raises(prepare.PrepareError, match="no file hashes"):
        prepare.check_hashes(tmp_path, {})


def test_terraform_pins_every_base_file_and_the_adapter_base() -> None:
    pinned = re.search(r"cpm_base_sha256 = \{(.*?)\n  \}", MAIN, re.S)
    assert pinned
    names = set(re.findall(r'"([\w.-]+)"\s+= "[0-9a-f]{64}"', pinned.group(1)))
    assert "model.safetensors-00001-of-00001.safetensors" in names
    assert {"config.json", "tokenizer.json", "tokenizer_config.json"} <= names
    assert len(names) == 10
    assert f'cpm_base_revision   = "{BASE_REVISION}"' in MAIN
    assert 'kind = "qwen35_pinned"' in MAIN and 'base = "cpm_base"' in MAIN


# --- crash-safe model promotion ----------------------------------------------------


@pytest.fixture
def models_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(prepare, "MODELS_DIR", tmp_path / "models")
    return tmp_path / "models"


class _Writer:
    """A fetch that writes one weights file and counts its calls."""

    def __init__(self, content: str) -> None:
        self.content = content
        self.calls: list[Path] = []

    def __call__(self, staging: Path) -> None:
        self.calls.append(staging)
        (staging / "weights.safetensors").write_text(self.content)


def _writer(content: str) -> _Writer:
    return _Writer(content)


def _current(models: Path, key: str = "m") -> str:
    return (models / key / "current" / "weights.safetensors").read_text()


def _accept(_: Path) -> None:
    """A check that passes."""


def _never(_: Path) -> None:
    raise AssertionError("a complete revision must not be downloaded again")


def test_install_promotes_and_prunes_the_old_revision(models_dir: Path) -> None:
    assert prepare.install("m", "rev:a", _writer("A"), _accept)
    assert _current(models_dir) == "A"
    old = os.readlink(models_dir / "m" / "current")

    def fetch(staging: Path) -> None:
        # While the new revision downloads, the old one is untouched and live.
        assert _current(models_dir) == "A"
        assert (models_dir / "m" / old).is_dir()
        (staging / "weights.safetensors").write_text("B")

    assert prepare.install("m", "rev:b", fetch, _accept)
    assert _current(models_dir) == "B"
    assert sorted(p.name for p in (models_dir / "m").iterdir()) == sorted(
        ["current", os.readlink(models_dir / "m" / "current")]
    )
    assert not prepare.install("m", "rev:b", _never, _accept)


def test_a_failed_check_leaves_the_current_model_in_place(models_dir: Path) -> None:
    prepare.install("m", "rev:a", _writer("A"), _accept)

    def refuse(_: Path) -> None:
        raise prepare.PrepareError("not a checkpoint")

    with pytest.raises(prepare.PrepareError):
        prepare.install("m", "rev:b", _writer("B"), refuse)
    assert _current(models_dir) == "A"
    assert not [p for p in (models_dir / "m").iterdir() if p.name.startswith(".")]


def test_a_crash_between_commit_and_promotion_recovers_without_a_download(
    models_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepare.install("m", "rev:a", _writer("A"), _accept)
    real_point = prepare._point

    def crash(*_: object) -> None:
        raise SystemExit("host lost power")

    monkeypatch.setattr(prepare, "_point", crash)
    with pytest.raises(SystemExit):
        prepare.install("m", "rev:b", _writer("B"), _accept)
    # The old model is still current and intact; the new one is committed.
    assert _current(models_dir) == "A"
    monkeypatch.setattr(prepare, "_point", real_point)
    # Next boot: promoted from disk, no download, old revision pruned.
    assert not prepare.install("m", "rev:b", _never, _accept)
    assert _current(models_dir) == "B"
    assert len(list((models_dir / "m").iterdir())) == 2


def test_a_crash_mid_download_keeps_the_old_model(
    models_dir: Path,
) -> None:
    prepare.install("m", "rev:a", _writer("A"), _accept)

    def dies(staging: Path) -> None:
        (staging / "weights.safetensors").write_text("partial")
        raise KeyboardInterrupt  # killed mid-pull

    with pytest.raises(KeyboardInterrupt):
        prepare.install("m", "rev:b", dies, _accept)
    assert _current(models_dir) == "A"
    # A later boot downloads rev:b afresh and promotes it.
    fetch = _writer("B")
    assert prepare.install("m", "rev:b", fetch, _accept)
    assert _current(models_dir) == "B" and len(fetch.calls) == 1


def test_present_models_are_not_pulled_again(
    models_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = {
        "models": {
            "executor": {
                "source": "hippius",
                "kind": "qwen35_pinned",
                "repository": "ditto/x",
                "revision": "v3",
            }
        }
    }
    ident = "hippius:ditto/x:v3"
    prepare.install("executor", ident, _writer("E"), _accept)
    monkeypatch.setattr(prepare, "hub_fetch", _no_pull)
    monkeypatch.setattr(prepare, "hub_home", _no_pull)
    prepare.install_models(config)
    assert _current(models_dir, "executor") == "E"


class _FakeHub:
    """Stands in for huggingface_hub: records each snapshot_download call."""

    def __init__(self, fail: Exception | None = None) -> None:
        self.calls: list[tuple[tuple, dict]] = []
        self.fail = fail

    def snapshot_download(self, *args, **kwargs) -> str:
        self.calls.append((args, kwargs))
        if self.fail:
            raise self.fail
        return str(kwargs["local_dir"])


@pytest.mark.parametrize(
    ("source", "endpoint"),
    [("hippius", "https://hub.hippius.com"), ("huggingface", "https://huggingface.co")],
)
def test_pulls_are_anonymous_hub_api_downloads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str, endpoint: str
) -> None:
    hub = _FakeHub()
    monkeypatch.setitem(sys.modules, "huggingface_hub", hub)
    prepare.hub_fetch(source, "ditto/x", "q1-merged")(tmp_path)
    ((args, kwargs),) = hub.calls
    assert args == ("ditto/x",)
    assert kwargs == {
        "revision": "q1-merged",
        "endpoint": endpoint,
        "token": False,  # never a stored or ambient token
        "allow_patterns": prepare.HF_ALLOW_PATTERNS,
        "local_dir": tmp_path,
    }


def test_a_failed_pull_is_a_fixed_prepare_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = _FakeHub(fail=RuntimeError("401 for https://x/?token=secret-123"))
    monkeypatch.setitem(sys.modules, "huggingface_hub", hub)
    with pytest.raises(prepare.PrepareError) as error:
        prepare.hub_fetch("hippius", "ditto/x", "v3")(tmp_path)
    assert str(error.value) == "pull of ditto/x@v3 failed (RuntimeError)"


def test_hub_home_is_private_and_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(prepare, "STATE_DIR", tmp_path / "state")
    monkeypatch.setenv("HF_HOME", "/elsewhere")
    with prepare.hub_home() as home:
        assert os.environ["HF_HOME"] == str(home)
        assert os.environ["HF_HUB_DISABLE_TELEMETRY"] == "1"
        assert home.parent == tmp_path / "state" and home.is_dir()
    assert not home.exists()
    assert os.environ["HF_HOME"] == "/elsewhere"


def test_model_keys_must_be_directory_safe() -> None:
    spec = {"source": "hippius", "repository": "a/b", "revision": "c"}
    bad = {"models": {"../x": spec}}
    with pytest.raises(prepare.PrepareError, match="safe directory"):
        prepare.model_plan(bad)


# --- docker networks ---------------------------------------------------------


def test_network_create_failure_is_a_fixed_prepare_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        assert kwargs.get("check") is False
        return subprocess.CompletedProcess(command, 1, b"", b"daemon says secret-ish")

    monkeypatch.setattr(prepare.subprocess, "run", run)
    with pytest.raises(prepare.PrepareError) as error:
        prepare.ensure_networks()
    assert str(error.value) == (
        "cannot create docker network ditto-fast-executor-internal"
    )
    assert calls[1] == [
        "docker",
        "network",
        "create",
        "--internal",
        "ditto-fast-executor-internal",
    ]


def test_private_files_are_owner_read_only(tmp_path: Path) -> None:
    target = tmp_path / "api-key"
    prepare.write_private(target, KEY)
    assert target.read_text() == KEY
    assert target.stat().st_mode & 0o777 == 0o400


# --- DNS ----------------------------------------------------------------------------


def test_dns_record_accepts_only_dotted_quad_ipv4() -> None:
    pattern = re.search(r'can\(regex\("(.*?)", var\.fast_executor_ipv4\)\)', DNS)
    assert pattern, "fast_executor_ipv4 is validated with an IPv4 regex"
    ipv4 = re.compile(pattern.group(1).replace("\\\\", "\\"))
    for ok in ("203.0.113.7", "0.0.0.0", "255.255.255.255", "10.118.3.4"):
        assert ipv4.fullmatch(ok), ok
    for bad in ("2a00:1450:4001:81b::200e", "::1", "256.1.1.1", "1.2.3", "01.2.3.4"):
        assert not ipv4.fullmatch(bad), bad
    assert "can(cidrhost(" not in DNS


def test_the_executor_address_is_a_bootstrap_elastic_ip_ci_can_only_move() -> None:
    # A stable address: replacing or restarting the instance never changes
    # what gcp-platform's DNS-only record names.
    eip = NETWORK[NETWORK.index('resource "aws_eip" "fast_executor"') :]
    eip = eip[: eip.index("\n}\n")]
    assert 'domain     = "vpc"' in eip
    assert "tags       = { Name = local.fast_executor_address_name }" in eip
    assert "prevent_destroy = true" in eip
    assert 'output "fast_executor_public_ip"' in NETWORK
    apply = _apply_role_statements()
    owned = apply["AssociateFastExecutorAddress"]
    assert 'actions   = ["ec2:AssociateAddress", "ec2:DisassociateAddress"]' in owned
    assert "elastic-ip/${aws_eip.fast_executor[0].allocation_id}" in owned
    instance = apply["AssociateFastExecutorAddressToItsInstance"]
    assert 'actions   = ["ec2:AssociateAddress"]' in instance
    assert '"aws:ResourceTag/stack"' in instance
    assert "values   = [local.fast_executor_stack_tag]" in instance
    eni = apply["AssociateFastExecutorAddressInItsSubnet"]
    assert '"ec2:Subnet"' in eni
    assert "values   = [aws_subnet.fast_executor[0].arn]" in eni
    # No CI role can allocate, release or re-tag an address.
    for action in ("ec2:AllocateAddress", "ec2:ReleaseAddress", "ec2:*"):
        assert f'"{action}"' not in BOOTSTRAP


def test_the_executor_publishes_the_bootstrap_elastic_ip() -> None:
    eip = MAIN[MAIN.index('data "aws_eip" "executor"') :]
    eip = eip[: eip.index("\n}\n")]
    assert 'values = ["ditto-fast-executor-ip"]' in eip
    assert 'values = ["aws-bootstrap"]' in eip
    assoc = MAIN[MAIN.index('resource "aws_eip_association" "executor"') :]
    assoc = assoc[: assoc.index("\n}\n")]
    assert "allocation_id = data.aws_eip.executor[0].id" in assoc
    assert "instance_id   = module.executor[0].id" in assoc
    # This root never allocates or releases an address of its own.
    assert 'resource "aws_eip" ' not in MAIN
    outputs = (ROOT / "outputs.tf").read_text()
    assert "aws_eip_association.executor[0].public_ip" in outputs
