"""Prepare the fast executor on every boot (ditto-fast-executor-prepare.service).

Runs as root in the hash-locked venv the first boot installs. It:

1. reads the endpoint API key from Secrets Manager through the instance role
   and writes it, and a Caddyfile that requires it, to root-only files on
   /run (tmpfs, so neither survives a reboot);
2. installs every configured model that is not already on disk: the three
   Hippius Hub revisions (executor, tools head, CPM span adapter, whose files
   are pinned by SHA-256) with the read-only Hippius key, and the CPM
   adapter's public base from Hugging Face at a pinned commit with pinned file
   hashes. Each pull is checked before it
   is promoted, and promotion never removes the model in use (install());
3. creates the two Docker networks the containers use.

No secret value is printed, logged, passed on a command line, or written to
persistent disk. The Hippius login lives in a temporary HOME that is deleted
as soon as the pulls finish. Every error message is a fixed string.
"""

from __future__ import annotations

import ast
import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

CONFIG = Path("/etc/ditto-fast-executor/config.json")
# Written by the first boot from the code bucket after its SHA-256 check.
CPM_SERVER = Path("/usr/local/lib/ditto-fast-executor/cpm_server.py")
RUN_DIR = Path("/run/ditto-fast-executor")
STATE_DIR = Path("/var/lib/ditto-fast-executor")
MODELS_DIR = STATE_DIR / "models"
COMPLETE = ".ditto-pull-complete"
CURRENT = "current"

INTERNAL_NETWORK = "ditto-fast-executor-internal"
EDGE_NETWORK = "ditto-fast-executor-edge"
# Network alias:port of each container on the internal network.
UPSTREAMS = {"executor": "vllm:8000", "embeddings": "embed:8000", "cpm": "cpm:8000"}
# The only routes Caddy forwards: method, path, upstream. Everything else,
# including every vLLM route not listed (/metrics, /tokenize, /v1/completions,
# /pooling, ...), is a 404 from Caddy.
ROUTES = (
    ("POST", "/v1/chat/completions", "executor"),
    ("GET", "/v1/models", "executor"),
    ("POST", "/v1/embeddings", "embeddings"),
    ("POST", "/v1/cpm/pack", "cpm"),
)
# Authenticated readiness, one per server: GET /health/<name> -> /health.
HEALTH = ("executor", "embeddings", "cpm")

# The key is embedded in a Caddyfile header matcher, so it is restricted to
# characters that need no quoting there (no space, quote, brace or '*').
API_KEY_RE = re.compile(r"[A-Za-z0-9._~-]{32,256}")
HOSTNAME_RE = re.compile(r"([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}")
SLUG_RE = re.compile(r"[A-Za-z0-9._-]{1,200}")
SHA256_RE = re.compile(r"[0-9a-f]{64}")
# vLLM v0.32.0 registers both (vllm/model_executor/models/registry.py).
QWEN35_ARCHITECTURES = frozenset(
    {"Qwen3_5ForCausalLM", "Qwen3_5ForConditionalGeneration"}
)
SPAN_ADAPTER_FILES = (
    "adapter_config.json",
    "adapter_model.safetensors",
    "span_head.safetensors",
    "head_meta.json",
)
HF_ALLOW_PATTERNS = ["*.json", "*.safetensors", "merges.txt", "*.jinja"]


class PrepareError(Exception):
    """A failure whose message is safe to log (never contains a secret)."""


def caddyfile(hostname: str, api_key: str) -> str:
    """Render the edge config: TLS on 443 only, bearer first, exact routes."""
    if not HOSTNAME_RE.fullmatch(hostname):
        raise PrepareError("config hostname is not a lowercase DNS name")
    if not API_KEY_RE.fullmatch(api_key):
        raise PrepareError("api key is not 32-256 characters of [A-Za-z0-9._~-]")
    proxy = (
        "\t\treverse_proxy {upstream} {{\n"
        "\t\t\thealth_uri /health\n"
        "\t\t\thealth_interval 15s\n"
        "\t\t\thealth_timeout 5s\n"
        "\t\t\ttransport http {{\n"
        "\t\t\t\tdial_timeout 5s\n"
        "\t\t\t\tresponse_header_timeout {timeout}\n"
        "\t\t\t}}\n"
        "\t\t}}\n"
    )
    routes = ""
    for index, (method, path, name) in enumerate(ROUTES):
        timeout = "300s" if name == "executor" else "60s"
        routes += (
            f"\t@route{index} {{\n\t\tmethod {method}\n\t\tpath {path}\n\t}}\n"
            f"\thandle @route{index} {{\n"
            + proxy.format(upstream=UPSTREAMS[name], timeout=timeout)
            + "\t}\n\n"
        )
    for name in HEALTH:
        routes += (
            f"\t@health_{name} {{\n\t\tmethod GET\n\t\tpath /health/{name}\n\t}}\n"
            f"\thandle @health_{name} {{\n"
            "\t\trewrite * /health\n"
            f"\t\treverse_proxy {UPSTREAMS[name]}\n"
            "\t}\n\n"
        )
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
        "\t# a 401 from Caddy and never reaches a model server.\n"
        f'\t@unauthorized not header Authorization "Bearer {api_key}"\n'
        "\thandle @unauthorized {\n"
        "\t\trespond 401\n"
        "\t}\n"
        "\n" + routes + "\thandle {\n"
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


# --- checks --------------------------------------------------------------------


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


def check_span_adapter(model_dir: Path, base_revision: str) -> None:
    """Refuse a CPM pull that is not a LoRA plus a slots/count span head
    trained on the pinned base revision (cpm_server.py loads exactly this)."""
    for name in SPAN_ADAPTER_FILES:
        if not (model_dir / name).is_file():
            raise PrepareError(f"CPM revision has no {name}")
    try:
        adapter = json.loads((model_dir / "adapter_config.json").read_text())
        meta = json.loads((model_dir / "head_meta.json").read_text())
    except (OSError, ValueError):
        raise PrepareError("CPM revision metadata is not JSON") from None
    if adapter.get("peft_type") != "LORA" or adapter.get("use_dora"):
        raise PrepareError("CPM adapter is not a plain LoRA")
    if adapter.get("revision") != base_revision:
        raise PrepareError("CPM adapter was trained on another base revision")
    if meta.get("head") != "slots" or meta.get("count") is not True:
        raise PrepareError("CPM head is not a slots head with a count head")


def check_hashes(model_dir: Path, sha256: dict[str, str]) -> None:
    """Every pinned file is present with its pinned SHA-256."""
    if not sha256:
        raise PrepareError("no file hashes are pinned for this download")
    for name, want in sorted(sha256.items()):
        digest = hashlib.sha256()
        try:
            with (model_dir / name).open("rb") as handle:
                for block in iter(lambda: handle.read(1 << 20), b""):
                    digest.update(block)
        except OSError:
            raise PrepareError(f"download is missing {name}") from None
        if digest.hexdigest() != want:
            raise PrepareError(f"{name} does not match its pinned sha256")


def canonical_sha256(value: object) -> str:
    """SHA-256 of `value` as canonical JSON (sorted keys, no spaces)."""
    canonical = json.dumps(value, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def read_recall_rule(server: Path) -> dict:
    """cpm_server.py's RECALL_RULE literal, read with ast (never imported)."""
    try:
        tree = ast.parse(server.read_text(encoding="utf-8"))
    except (OSError, SyntaxError, ValueError):
        raise PrepareError("cannot read cpm_server.py") from None
    found: list[ast.expr | None] = []
    for node in tree.body:
        targets: list[ast.expr]
        value: ast.expr | None
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign):
            targets, value = [node.target], node.value
        else:
            continue
        if any(isinstance(t, ast.Name) and t.id == "RECALL_RULE" for t in targets):
            found.append(value)
    literal = found[0] if len(found) == 1 else None
    if literal is None:
        raise PrepareError("cpm_server.py does not define RECALL_RULE once")
    try:
        rule = ast.literal_eval(literal)
    except ValueError:
        raise PrepareError("cpm_server.py's RECALL_RULE is not a literal") from None
    if not isinstance(rule, dict) or not all(isinstance(k, str) for k in rule):
        raise PrepareError("cpm_server.py's RECALL_RULE is not a mapping")
    return rule


def check_cpm_rule(spec: dict, server: Path) -> None:
    """Refuse a CPM revision unless cpm_server.py's decoding rule is the one
    pinned for it. The pin (variables.tf cpm_rule_sha256) is reviewed beside
    cpm_revision and never derived from the deployed file, so changing either
    the revision or the rule alone fails closed."""
    want = spec.get("rule_sha256")
    if not isinstance(want, str) or not SHA256_RE.fullmatch(want):
        raise PrepareError("CPM revision has no pinned cpm_server.py rule sha256")
    rule = read_recall_rule(server)
    if rule.get("checkpoint") != f"{spec['repository']}:{spec['revision']}":
        raise PrepareError(
            "cpm_server.py's decoding rule belongs to another CPM revision"
        )
    if canonical_sha256(rule) != want:
        raise PrepareError(
            "cpm_server.py's decoding rule does not match the rule pinned "
            "for this CPM revision"
        )


# --- crash-safe install ----------------------------------------------------------


def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _complete(directory: Path, ident: str) -> bool:
    try:
        return (directory / COMPLETE).read_text(encoding="utf-8").strip() == ident
    except OSError:
        return False


def _point(root: Path, target: str) -> None:
    """Atomically repoint root/current at root/<target> (rename over)."""
    link = root / CURRENT
    with contextlib.suppress(OSError):
        if os.readlink(link) == target:
            return
    tmp = root / f".{CURRENT}.tmp"
    tmp.unlink(missing_ok=True)
    os.symlink(target, tmp)
    os.replace(tmp, link)
    _fsync_dir(root)


def _prune(root: Path, keep: str) -> None:
    """Delete everything but `current` and the revision it points at."""
    for entry in root.iterdir():
        if entry.name in (CURRENT, keep):
            continue
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry, ignore_errors=True)
        else:
            entry.unlink(missing_ok=True)


def install(
    key: str,
    ident: str,
    fetch: Callable[[Path], None],
    check: Callable[[Path], None],
) -> bool:
    """Make MODELS_DIR/<key>/current a checked copy of `ident`.

    The new revision is fetched into a staging directory, checked, marked
    complete, renamed to its own directory, and only then does `current`
    move to it (one atomic rename). The revision in use is deleted only after
    that. A crash at any step leaves `current` on a complete model, and a
    revision already marked complete is promoted on the next boot without
    another download. Returns True when it fetched.
    """
    if not SLUG_RE.fullmatch(key):
        raise PrepareError("model key is not a safe directory name")
    root = MODELS_DIR / key
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if recover(key, ident):
        return False
    slug = hashlib.sha256(ident.encode()).hexdigest()[:16]
    final = root / slug
    staging = Path(tempfile.mkdtemp(dir=root, prefix=".staging-"))
    try:
        fetch(staging)
        check(staging)
        marker = staging / COMPLETE
        with marker.open("w", encoding="utf-8") as handle:
            handle.write(f"{ident}\n")
            handle.flush()
            os.fsync(handle.fileno())
        if final.exists():  # an earlier attempt that never completed
            shutil.rmtree(final)
        os.rename(staging, final)
        _fsync_dir(root)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    _point(root, slug)
    _prune(root, slug)
    return True


# --- pulls -----------------------------------------------------------------------


@contextlib.contextmanager
def hippius_login(username: str, password: str):
    """Log hippius-hub in under a private HOME, deleted on exit."""
    # RUN_DIR is tmpfs: an abrupt stop cannot leave the saved login on disk.
    home = Path(tempfile.mkdtemp(dir=RUN_DIR, prefix=".hippius-home-"))
    previous_home = os.environ.get("HOME")
    try:
        # hippius_hub resolves ~/.cache/hippius/hub when it is imported, so the
        # private HOME is set first. Its saved login (a 0600 file) is deleted
        # with that directory below.
        os.environ["HOME"] = str(home)
        os.environ["HIPPIUS_HUB_NO_UPDATE_CHECK"] = "1"
        os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
        import hippius_hub

        try:
            hippius_hub.login(username=username, password=password)
        except Exception as error:
            raise PrepareError(
                f"hippius-hub login failed ({type(error).__name__})"
            ) from None
        yield hippius_hub
    finally:
        shutil.rmtree(home, ignore_errors=True)
        if previous_home is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = previous_home


def _guarded(label: str, pull: Callable[[], None]) -> None:
    try:
        pull()
    except PrepareError:
        raise
    except Exception as error:
        # Only the exception type: a library message could quote a request.
        raise PrepareError(f"pull of {label} failed ({type(error).__name__})") from None


def hippius_fetch(client, repository: str, revision: str):
    def fetch(staging: Path) -> None:
        _guarded(
            f"{repository}:{revision}",
            lambda: client.snapshot_download(
                repo_id=repository, revision=revision, local_dir=staging
            ),
        )

    return fetch


def huggingface_fetch(repository: str, revision: str):
    def fetch(staging: Path) -> None:
        os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
        from huggingface_hub import snapshot_download

        _guarded(
            f"{repository}@{revision}",
            lambda: snapshot_download(
                repository,
                revision=revision,
                allow_patterns=HF_ALLOW_PATTERNS,
                local_dir=staging,
            ),
        )

    return fetch


def model_plan(config: dict) -> list[tuple[str, str, str, dict]]:
    """(key, source, ident, spec) for every model, in install order."""
    plan = []
    for key, spec in sorted(config["models"].items()):
        if not SLUG_RE.fullmatch(key):
            raise PrepareError("model key is not a safe directory name")
        source = spec["source"]
        if source == "hippius":
            ident = f"hippius:{spec['repository']}:{spec['revision']}"
        elif source == "huggingface":
            ident = f"huggingface:{spec['repository']}@{spec['revision']}"
        else:
            raise PrepareError(f"model {key} has an unknown source")
        # The file pins are part of the identity: a revision completed under
        # other pins is not recovered, so new pins are always checked.
        if spec.get("sha256"):
            ident += f":sha256={canonical_sha256(spec['sha256'])[:16]}"
        plan.append((key, source, ident, spec))
    return plan


def check_for(spec: dict, config: dict) -> Callable[[Path], None]:
    kind = spec["kind"]
    if kind == "qwen35":
        return check_checkpoint
    if kind == "span_adapter":
        base = config["models"][spec["base"]]
        pinned = spec.get("sha256") or {}
        # cpm_server.py's decoding rule belongs to one checkpoint: every file
        # it loads is pinned, so a re-pushed tag fails closed.
        if not set(SPAN_ADAPTER_FILES) <= set(pinned):
            raise PrepareError("CPM revision files are not all pinned by sha256")
        return lambda path: (
            check_span_adapter(path, base["revision"]),
            check_hashes(path, pinned),
        )
    if kind == "qwen35_pinned":
        return lambda path: (check_checkpoint(path), check_hashes(path, spec["sha256"]))
    raise PrepareError("model has an unknown kind")


def recover(key: str, ident: str) -> bool:
    """Promote `ident` if it is already complete on disk (no download)."""
    root = MODELS_DIR / key
    slug = hashlib.sha256(ident.encode()).hexdigest()[:16]
    if not _complete(root / slug, ident):
        return False
    _point(root, slug)
    _prune(root, slug)
    return True


def install_models(
    config: dict, hippius_secret: Callable[[], str], cpm_server: Path = CPM_SERVER
) -> None:
    # Every boot, before any pull: the server's rule must be the CPM
    # revision's (a recovered revision skips check_for).
    for spec in config["models"].values():
        if spec["kind"] == "span_adapter":
            check_cpm_rule(spec, cpm_server)
    missing = []
    for key, source, ident, spec in model_plan(config):
        if recover(key, ident):
            print(f"ditto-fast-executor-prepare: {key} {ident} present")
        else:
            missing.append((key, source, ident, spec))
    for key, source, ident, spec in missing:
        if source != "huggingface":
            continue
        fetch = huggingface_fetch(spec["repository"], spec["revision"])
        install(key, ident, fetch, check_for(spec, config))
        print(f"ditto-fast-executor-prepare: installed {key} {ident}")
    hippius = [item for item in missing if item[1] == "hippius"]
    if not hippius:
        return
    username, password = hippius_credentials(hippius_secret())
    with hippius_login(username, password) as client:
        for key, _, ident, spec in hippius:
            fetch = hippius_fetch(client, spec["repository"], spec["revision"])
            install(key, ident, fetch, check_for(spec, config))
            print(f"ditto-fast-executor-prepare: installed {key} {ident}")


# --- runtime files and networks ----------------------------------------------------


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


def ensure_networks() -> None:
    for name, internal in ((INTERNAL_NETWORK, True), (EDGE_NETWORK, False)):
        inspect = subprocess.run(
            ["docker", "network", "inspect", name], capture_output=True, check=False
        )
        if inspect.returncode == 0:
            continue
        command = ["docker", "network", "create"]
        if internal:
            # No route out: the model servers can reach Caddy and nothing else.
            command.append("--internal")
        created = subprocess.run([*command, name], capture_output=True, check=False)
        if created.returncode != 0:
            raise PrepareError(f"cannot create docker network {name}")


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

    MODELS_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    install_models(
        config, lambda: _secret(client, config["hippius_secret_id"], "hippius")
    )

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
