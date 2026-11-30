"""Contracts for the inert AWS fast executor root and its bootstrap identity.

The stack, aws-bootstrap, gcp-platform's DNS record and the boot script name
the same secrets, role and tags in several places. These checks fail when one
drifts, when a grant widens, or when the boot path starts handling a secret
value somewhere other than prepare.py.
"""

from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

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
DNS = (TF / "stacks" / "gcp-platform" / "fast-executor-dns.tf").read_text()
WORKFLOW = (REPO / ".github" / "workflows" / "infra-plan-apply.yml").read_text()
INFRA_CI = (REPO / ".github" / "workflows" / "infra-ci.yml").read_text()

SECRET_NAMES = {
    "ditto-fast-executor/hippius-registry-read",
    "ditto-fast-executor/api-key",
}
# sha256 of hippius_hub-0.7.2-cp38-abi3-manylinux_2_17_x86_64.manylinux2014_x86_64.whl
# as published on PyPI.
HIPPIUS_HUB_WHEEL_SHA256 = (
    "41469938fa3e504bae7c1f31ae067e01c9f09f1fedd62bda6089166151e69b0a"
)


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


# --- inert by default -------------------------------------------------------


def test_every_switch_defaults_off() -> None:
    assert _default(VARS, "enable_fast_executor_secrets") == "false"
    assert _default(VARS, "enable_fast_executor") == "false"
    assert _default(IDENTITY, "enable_fast_executor_identity") == "false"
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


def test_instance_role_reads_only_the_two_secrets() -> None:
    statements = _statements(_policy(IDENTITY, "fast_executor_secrets"))
    assert list(statements) == ["ReadTheTwoExecutorSecrets"]
    body = statements["ReadTheTwoExecutorSecrets"]
    assert 'actions   = ["secretsmanager:GetSecretValue"]' in body
    assert "resources = local.fast_executor_secret_arns" in body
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
    apply = _statements(_policy(BOOTSTRAP, "apply"))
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
    apply = _statements(_policy(BOOTSTRAP, "apply"))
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


def test_the_root_is_selectable_and_tested_in_ci() -> None:
    assert "aws-fast-executor]" in WORKFLOW
    assert WORKFLOW.count("aws-generator-scorer|aws-screener|aws-fast-executor)") == 2
    assert "- infra/terraform/stacks/aws-fast-executor" in INFRA_CI
    assert "matrix.root == 'infra/terraform/stacks/aws-fast-executor'" in INFRA_CI


# --- boot path ----------------------------------------------------------------


def test_lock_pins_every_wheel_by_hash() -> None:
    lines = [line for line in LOCK.splitlines() if line and not line.startswith("#")]
    assert lines
    for line in lines:
        assert re.fullmatch(
            r"[a-z0-9-]+==[0-9][^ ]* --hash=sha256:[0-9a-f]{64}", line
        ), line
    assert f"hippius-hub==0.7.2 --hash=sha256:{HIPPIUS_HUB_WHEEL_SHA256}" in lines
    assert any(line.startswith("boto3==") for line in lines)
    assert "--require-hashes --no-deps --only-binary=:all:" in USER_DATA


def test_only_caddy_publishes_a_port_and_vllm_is_internal_only() -> None:
    assert re.findall(r"^\s*-p \S+", USER_DATA, re.M) == ["  -p 443:443/tcp"]
    vllm = USER_DATA[
        USER_DATA.index("<<'DITTO_VLLM_EOF'") : USER_DATA.index("\nDITTO_VLLM_EOF\n")
    ]
    assert "--network ditto-fast-executor-internal --network-alias vllm" in vllm
    assert vllm.count("--network ") == 1
    for flag in (
        "--enable-auto-tool-choice",
        "--tool-call-parser qwen3_coder",
        '--served-model-name "$1"',
        '--max-model-len "$2"',
        '--api-key "$(cat /run/secrets/executor-api-key)"',
    ):
        assert flag in vllm, flag
    assert prepare.INTERNAL_NETWORK == "ditto-fast-executor-internal"
    assert prepare.VLLM_UPSTREAM == "vllm:8000"


def test_boot_script_never_sees_a_secret_value() -> None:
    # Values are read only by prepare.py at runtime, through the instance role.
    assert "secretsmanager" not in USER_DATA
    assert "get-secret-value" not in USER_DATA
    assert "--password" not in USER_DATA


# --- prepare.py ---------------------------------------------------------------

KEY = "k" * 40


def test_caddyfile_requires_the_bearer_on_every_route() -> None:
    rendered = prepare.caddyfile("executor.example.com", KEY)
    assert (
        rendered.index("@unauthorized")
        < rendered.index("@api")
        < rendered.index("respond 404")
    )
    assert f'not header Authorization "Bearer {KEY}"' in rendered
    assert "path /v1/chat/completions /v1/models" in rendered
    assert (
        "disable_http_challenge" in rendered
        and "auto_https disable_redirects" in rendered
    )
    assert "admin off" in rendered
    assert "reverse_proxy vllm:8000" in rendered
    assert rendered.count("reverse_proxy") == 1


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
        prepare.caddyfile("executor.example.com", key)
    assert key not in str(error.value)


@pytest.mark.parametrize(
    "hostname", ["", "Executor.Example.com", "localhost", "a..b.com", "x.com:443"]
)
def test_caddyfile_rejects_bad_hostnames(hostname: str) -> None:
    with pytest.raises(prepare.PrepareError):
        prepare.caddyfile(hostname, KEY)


def test_hippius_credentials_parse_and_fail_without_echoing() -> None:
    assert prepare.hippius_credentials(
        '{"username": " robot$ditto+x ", "password": "p"}'
    ) == (
        "robot$ditto+x",
        "p",
    )
    for raw in (
        "not json secret-123",
        '["secret-123"]',
        '{"username": "u"}',
        '{"password": "secret-123"}',
    ):
        with pytest.raises(prepare.PrepareError) as error:
            prepare.hippius_credentials(raw)
        assert "secret-123" not in str(error.value)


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


def test_private_files_are_owner_read_only(tmp_path: Path) -> None:
    target = tmp_path / "api-key"
    prepare.write_private(target, KEY)
    assert target.read_text() == KEY
    assert target.stat().st_mode & 0o777 == 0o400
