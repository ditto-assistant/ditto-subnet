"""Prepare the fast executor on every boot (ditto-fast-executor-prepare.service).

Runs as root in the hash-locked venv the first boot installs. It:

1. reads the endpoint API key from Secrets Manager through the instance role
   and writes it, and a Caddyfile that requires it, to root-only files on
   /run (tmpfs, so neither survives a reboot);
2. when the configured revision is not already on disk, reads the read-only
   Hippius Hub key and pulls that revision with hippius-hub into the model
   directory, then refuses it unless it is a Qwen3.5 checkpoint vLLM can load;
3. creates the two Docker networks the containers use.

No secret value is printed, logged, passed on a command line, or written to
persistent disk. The Hippius login lives in a temporary HOME that is deleted
as soon as the pull finishes. Every error message is a fixed string.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

CONFIG = Path("/etc/ditto-fast-executor/config.json")
RUN_DIR = Path("/run/ditto-fast-executor")
STATE_DIR = Path("/var/lib/ditto-fast-executor")
MODEL_DIR = STATE_DIR / "model"
COMPLETE = ".ditto-pull-complete"

INTERNAL_NETWORK = "ditto-fast-executor-internal"
EDGE_NETWORK = "ditto-fast-executor-edge"
VLLM_UPSTREAM = "vllm:8000"

# The key is embedded in a Caddyfile header matcher, so it is restricted to
# characters that need no quoting there (no space, quote, brace or '*').
API_KEY_RE = re.compile(r"[A-Za-z0-9._~-]{32,256}")
HOSTNAME_RE = re.compile(r"([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}")
# vLLM v0.32.0 registers both (vllm/model_executor/models/registry.py).
QWEN35_ARCHITECTURES = frozenset(
    {"Qwen3_5ForCausalLM", "Qwen3_5ForConditionalGeneration"}
)


class PrepareError(Exception):
    """A failure whose message is safe to log (never contains a secret)."""


def caddyfile(hostname: str, api_key: str) -> str:
    """Render the edge config: TLS on 443 only, bearer first, two routes."""
    if not HOSTNAME_RE.fullmatch(hostname):
        raise PrepareError("config hostname is not a lowercase DNS name")
    if not API_KEY_RE.fullmatch(api_key):
        raise PrepareError("api key is not 32-256 characters of [A-Za-z0-9._~-]")
    return (
        "# Rendered at boot by prepare.py; root-only on tmpfs. Holds the bearer.\n"
        "{\n"
        "\tadmin off\n"
        # Only 443 is published: no HTTP listener, no :80 redirect.
        "\tauto_https disable_redirects\n"
        "}\n"
        "\n"
        f"{hostname} {{\n"
        "\t# TLS-ALPN-01 on 443; the security group does not open 80.\n"
        "\ttls {\n"
        "\t\tissuer acme {\n"
        "\t\t\tdisable_http_challenge\n"
        "\t\t}\n"
        "\t}\n"
        "\n"
        "\trequest_body {\n"
        "\t\tmax_size 4MB\n"
        "\t}\n"
        "\n"
        "\t# Every path needs the exact bearer: an unauthenticated caller gets\n"
        "\t# a 401 from Caddy and never reaches vLLM.\n"
        f'\t@unauthorized not header Authorization "Bearer {api_key}"\n'
        "\thandle @unauthorized {\n"
        "\t\trespond 401\n"
        "\t}\n"
        "\n"
        "\t# The backend's two routes. vLLM's other routes (/health, /metrics,\n"
        "\t# /tokenize, /v1/completions, ...) are not forwarded.\n"
        "\t@api {\n"
        "\t\tmethod GET POST\n"
        "\t\tpath /v1/chat/completions /v1/models\n"
        "\t}\n"
        "\thandle @api {\n"
        f"\t\treverse_proxy {VLLM_UPSTREAM}\n"
        "\t}\n"
        "\n"
        "\thandle {\n"
        "\t\trespond 404\n"
        "\t}\n"
        "}\n"
    )


def hippius_credentials(raw: str) -> tuple[str, str]:
    """Parse the Hippius secret: JSON {"username": ..., "password": ...}."""
    try:
        value = json.loads(raw)
    except ValueError:
        raise PrepareError("hippius secret is not JSON") from None
    if not isinstance(value, dict):
        raise PrepareError("hippius secret is not a JSON object")
    username, password = value.get("username"), value.get("password")
    if not isinstance(username, str) or not username.strip():
        raise PrepareError("hippius secret has no username")
    if not isinstance(password, str) or not password:
        raise PrepareError("hippius secret has no password")
    return username.strip(), password


def check_checkpoint(model_dir: Path) -> None:
    """Refuse a pull that is not a Qwen3.5 checkpoint with weights."""
    try:
        config = json.loads((model_dir / "config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise PrepareError("pulled revision has no readable config.json") from None
    architectures = config.get("architectures") if isinstance(config, dict) else None
    if not isinstance(architectures, list) or not QWEN35_ARCHITECTURES & set(
        architectures
    ):
        raise PrepareError(
            "pulled revision is not a Qwen3.5 checkpoint "
            f"(architectures must include one of {sorted(QWEN35_ARCHITECTURES)})"
        )
    if not any(model_dir.glob("*.safetensors")):
        raise PrepareError("pulled revision has no .safetensors weights")


def write_private(path: Path, content: str) -> None:
    """Write a root-only (0400) file atomically."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        os.fchmod(fd, 0o400)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _secret(client, secret_id: str, label: str) -> str:
    from botocore.exceptions import BotoCoreError, ClientError

    try:
        response = client.get_secret_value(SecretId=secret_id)
    except ClientError as error:
        code = error.response.get("Error", {}).get("Code", "unknown")
        raise PrepareError(
            f"cannot read the {label} secret ({code}); is its value set?"
        ) from None
    except BotoCoreError:
        raise PrepareError(
            f"cannot reach Secrets Manager for the {label} secret"
        ) from None
    value = response.get("SecretString")
    if not isinstance(value, str) or not value:
        raise PrepareError(f"the {label} secret has no string value")
    return value


def pull_model(repository: str, revision: str, username: str, password: str) -> None:
    """Pull one revision with hippius-hub into MODEL_DIR, all or nothing."""
    MODEL_DIR.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(dir=STATE_DIR, prefix=".model-"))
    home = Path(tempfile.mkdtemp(dir=STATE_DIR, prefix=".hippius-home-"))
    previous_home = os.environ.get("HOME")
    try:
        # hippius_hub resolves ~/.cache/hippius/hub when it is imported, so the
        # private HOME is set first. Its saved login (a 0600 file) is deleted
        # with that directory below.
        os.environ["HOME"] = str(home)
        os.environ["HIPPIUS_HUB_NO_UPDATE_CHECK"] = "1"
        os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
        import hippius_hub

        hippius_hub.login(username=username, password=password)
        hippius_hub.snapshot_download(
            repo_id=repository, revision=revision, local_dir=staging
        )
        check_checkpoint(staging)
        shutil.rmtree(MODEL_DIR, ignore_errors=True)
        os.replace(staging, MODEL_DIR)
        (MODEL_DIR / COMPLETE).write_text(
            f"{repository}:{revision}\n", encoding="utf-8"
        )
    except PrepareError:
        raise
    except Exception as error:
        # Only the exception type: a library message could quote a request.
        failure = type(error).__name__
        raise PrepareError(
            f"hippius-hub pull of {repository}:{revision} failed ({failure})"
        ) from None
    finally:
        shutil.rmtree(home, ignore_errors=True)
        shutil.rmtree(staging, ignore_errors=True)
        if previous_home is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = previous_home


def pulled_revision() -> str | None:
    try:
        return (MODEL_DIR / COMPLETE).read_text(encoding="utf-8").strip()
    except OSError:
        return None


def ensure_networks() -> None:
    for name, internal in ((INTERNAL_NETWORK, True), (EDGE_NETWORK, False)):
        if (
            subprocess.run(
                ["docker", "network", "inspect", name], capture_output=True, check=False
            ).returncode
            == 0
        ):
            continue
        command = ["docker", "network", "create"]
        if internal:
            # No route out: vLLM can reach Caddy and nothing else.
            command.append("--internal")
        subprocess.run([*command, name], check=True, capture_output=True)


def main() -> int:
    config = json.loads(CONFIG.read_text(encoding="utf-8"))
    import boto3

    client = boto3.client("secretsmanager", region_name=config["region"])

    RUN_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(RUN_DIR, 0o700)
    (RUN_DIR / "ready").unlink(missing_ok=True)

    api_key = _secret(client, config["api_key_secret_id"], "api key").strip()
    rendered = caddyfile(config["hostname"], api_key)
    write_private(RUN_DIR / "api-key", api_key)
    write_private(RUN_DIR / "Caddyfile", rendered)

    wanted = f"{config['model_repository']}:{config['model_revision']}"
    if pulled_revision() != wanted:
        username, password = hippius_credentials(
            _secret(client, config["hippius_secret_id"], "hippius")
        )
        pull_model(
            config["model_repository"], config["model_revision"], username, password
        )
        print(f"ditto-fast-executor-prepare: pulled {wanted}")
    else:
        print(f"ditto-fast-executor-prepare: {wanted} already present")

    ensure_networks()
    (RUN_DIR / "ready").write_text("ok\n", encoding="utf-8")
    print("ditto-fast-executor-prepare: ready")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except PrepareError as error:
        print(f"ditto-fast-executor-prepare: {error}", file=sys.stderr)
        sys.exit(1)
