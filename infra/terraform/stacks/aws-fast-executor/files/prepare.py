"""Prepare the fast executor on every boot (ditto-fast-executor-prepare.service).

Runs as root in the hash-locked venv the first boot installs. It:

1. reads the endpoint API key from Secrets Manager through the instance role
   and writes it, and a Caddyfile that requires it, to root-only files on
   /run (tmpfs, so neither survives a reboot);
2. installs every configured model that is not already on disk, each pulled
   anonymously through the Hugging Face Hub API and checked file by file
   against its pinned SHA-256: the Hippius Hub revisions (executor, tools
   head, CPM span adapter, doc pointer query encoder) from the public `ditto`
   project at https://hub.hippius.com, and the public bases (the CPM
   adapter's, the doc pointer's) from Hugging Face at pinned commits. Each
   pull is checked before it is promoted, and promotion never removes the
   model in use (install());
3. creates the two Docker networks the containers use.

The pulls need no credential: Hippius retires its Harbor registry, and the
login the old client used, on 2026-12-15. No secret value is printed, logged,
passed on a command line, or written to persistent disk. Every error message
is a fixed string.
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
# Anonymous Hugging Face Hub API endpoints, one per model source.
HUB_ENDPOINTS = {
    "hippius": "https://hub.hippius.com",
    "huggingface": "https://huggingface.co",
}
RUN_DIR = Path("/run/ditto-fast-executor")
STATE_DIR = Path("/var/lib/ditto-fast-executor")
MODELS_DIR = STATE_DIR / "models"
COMPLETE = ".ditto-pull-complete"
CURRENT = "current"

INTERNAL_NETWORK = "ditto-fast-executor-internal"
EDGE_NETWORK = "ditto-fast-executor-edge"
# Network alias:port of each container on the internal network.
UPSTREAMS = {
    "executor": "vllm:8000",
    "embeddings": "embed:8000",
    "cpm": "cpm:8000",
    "docpointer": "docpointer:8000",
}
# The only routes Caddy forwards: method, path, upstream. Everything else,
# including every vLLM route not listed (/metrics, /tokenize, /v1/completions,
# /pooling, ...), is a 404 from Caddy. POST /v1/embeddings goes to the doc
# pointer server when the body's "model" is one of its served names
# (caddyfile() adds that route first) and to the tools head otherwise.
ROUTES = (
    ("POST", "/v1/chat/completions", "executor"),
    ("GET", "/v1/models", "executor"),
    ("POST", "/v1/embeddings", "embeddings"),
    ("POST", "/v1/cpm/pack", "cpm"),
)
# Authenticated readiness, one per server: GET /health/<name> -> /health.
HEALTH = ("executor", "embeddings", "cpm", "docpointer")

# The key is embedded in a Caddyfile header matcher, so it is restricted to
# characters that need no quoting there (no space, quote, brace or '*').
API_KEY_RE = re.compile(r"[A-Za-z0-9._~-]{32,256}")
HOSTNAME_RE = re.compile(r"([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}")
SLUG_RE = re.compile(r"[A-Za-z0-9._-]{1,200}")
# A Content-Length over 4,000,000 bytes: request_body's 4MB cap admits a body
# of exactly 4MB. RE2 has no lookahead, so 4,000,001-4,999,999 is spelled out.
CONTENT_LENGTH_OVER_CAP = (
    "^(?:[1-9][0-9]{7,}|[5-9][0-9]{6}"
    "|4(?:[1-9][0-9]{5}|0[1-9][0-9]{4}|00[1-9][0-9]{3}|000[1-9][0-9]{2}"
    "|0000[1-9][0-9]|00000[1-9]))$"
)
# A served model name: safe unquoted inside the Caddyfile's CEL raw string.
SERVED_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,199}")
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
# Every file the servers load matches one of these; nothing else is pulled.
HF_ALLOW_PATTERNS = ["*.json", "*.safetensors", "merges.txt", "*.jinja"]
# Qwen3-Embedding checkpoints served by docpointer_server.py: the files it
# loads, every one of which must be pinned.
QWEN3_EMBEDDING_ARCHITECTURES = frozenset({"Qwen3ForCausalLM", "Qwen3Model"})
EMBEDDING_BASE_FILES = (
    "config.json",
    "tokenizer.json",
    "tokenizer_config.json",
    "vocab.json",
    "merges.txt",
)
EMBEDDING_FILES = (
    "config.json",
    "model.safetensors",
    "tokenizer.json",
    "tokenizer_config.json",
    "vocab.json",
    "merges.txt",
)


class PrepareError(Exception):
    """A failure whose message is safe to log (never contains a secret)."""


def docpointer_matcher(names: list[str]) -> str:
    """A CEL body matcher for the doc pointer's served names.

    It matches `"model": "<name>"` with the closing quote, so a longer name
    never matches. Inside a JSON string every quote is escaped, so input text
    that merely mentions a name cannot match either. Reading the body for the
    match is bounded by request_body max_size, and Caddy 2.11 answers a body
    over it with 502 rather than 413 on this path. So caddyfile() answers a
    declared Content-Length over 4 MB with 413 before any body is read;
    only a chunked body over the cap still gets 502.
    """
    if not names or len(set(names)) != len(names):
        raise PrepareError("doc pointer served names must be distinct and non-empty")
    for name in names:
        if not SERVED_NAME_RE.fullmatch(name):
            raise PrepareError("a doc pointer served name has unsafe characters")
    alternatives = "|".join(name.replace(".", r"\.") for name in names)
    return (
        "\t\texpression `{http.request.body}.matches("
        f'r\'"model"\\s*:\\s*"({alternatives})"\')`\n'
    )


def caddyfile(
    hostname: str,
    api_key: str,
    docpointer_models: list[str],
    *,
    enable_tools_head_v1: bool = True,
) -> str:
    """Render the edge config: TLS on 443 only, bearer first, exact routes."""
    if not HOSTNAME_RE.fullmatch(hostname):
        raise PrepareError("config hostname is not a lowercase DNS name")
    if not API_KEY_RE.fullmatch(api_key):
        raise PrepareError("api key is not 32-256 characters of [A-Za-z0-9._~-]")
    body_match = docpointer_matcher(docpointer_models)
    upstreams = dict(UPSTREAMS)
    if not enable_tools_head_v1:
        # When the retired v1 embed container is disabled, Tools Head v2 lives
        # inside docpointer_server, so both /v1/embeddings and /health/embeddings
        # target docpointer:8000.
        upstreams["embeddings"] = UPSTREAMS["docpointer"]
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
    # Caddy runs handle blocks with named matchers in the order written, and
    # only the first that matches: the doc pointer's body match precedes the
    # tools head's plain POST /v1/embeddings, and an oversized body is refused
    # before either reads it.
    routes = (
        "\t@embeddings_too_large {\n\t\tmethod POST\n\t\tpath /v1/embeddings\n"
        f"\t\theader_regexp Content-Length {CONTENT_LENGTH_OVER_CAP}\n"
        "\t}\n\thandle @embeddings_too_large {\n\t\trespond 413\n\t}\n\n"
        "\t@docpointer {\n\t\tmethod POST\n\t\tpath /v1/embeddings\n"
        + body_match
        + "\t}\n\thandle @docpointer {\n"
        + "\t\trequest_body {\n\t\t\tmax_size 4MB\n\t\t}\n"
        + proxy.format(upstream=upstreams["docpointer"], timeout="60s")
        + "\t}\n\n"
    )
    for index, (method, path, name) in enumerate(ROUTES):
        timeout = "300s" if name == "executor" else "60s"
        body_cap = (
            ""
            if name == "executor"
            else "\t\trequest_body {\n\t\t\tmax_size 4MB\n\t\t}\n"
        )
        routes += (
            f"\t@route{index} {{\n\t\tmethod {method}\n\t\tpath {path}\n\t}}\n"
            f"\thandle @route{index} {{\n"
            + body_cap
            + proxy.format(upstream=upstreams[name], timeout=timeout)
            + "\t}\n\n"
        )
    for name in HEALTH:
        routes += (
            f"\t@health_{name} {{\n\t\tmethod GET\n\t\tpath /health/{name}\n\t}}\n"
            f"\thandle @health_{name} {{\n"
            "\t\trewrite * /health\n"
            f"\t\treverse_proxy {upstreams[name]}\n"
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
        "\t\tmax_size 20MB\n"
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


def check_embedding_checkpoint(
    model_dir: Path, pinned: dict[str, str] | None = None
) -> None:
    """Refuse a doc pointer pull that is not a Qwen3 (embedding) checkpoint."""
    try:
        config = json.loads((model_dir / "config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise PrepareError("pulled revision has no readable config.json") from None
    architectures = config.get("architectures") if isinstance(config, dict) else None
    if (
        not isinstance(architectures, list)
        or not QWEN3_EMBEDDING_ARCHITECTURES & set(architectures)
        or config.get("model_type") != "qwen3"
    ):
        raise PrepareError("pulled revision is not a Qwen3 embedding checkpoint")
    index_path = model_dir / "model.safetensors.index.json"
    has_single = (model_dir / "model.safetensors").is_file()
    if has_single and index_path.is_file():
        raise PrepareError(
            "pulled revision mixes model.safetensors with model.safetensors.index.json"
        )
    if not has_single and index_path.is_file():
        try:
            index = json.loads(index_path.read_text(encoding="utf-8"))
            weight_map = index.get("weight_map") if isinstance(index, dict) else None
            shards = (
                set(weight_map.values())
                if isinstance(weight_map, dict) and weight_map
                else set()
            )
        except (OSError, ValueError):
            raise PrepareError(
                "pulled revision has an unreadable model.safetensors.index.json"
            ) from None
        if not shards or not all(isinstance(s, str) for s in shards):
            raise PrepareError(
                "pulled revision has an invalid model.safetensors.index.json"
            )
        if pinned is not None and not shards <= set(pinned):
            raise PrepareError(
                "doc pointer revision shards are not all pinned by sha256"
            )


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
def hub_home():
    """A private, empty HF_HOME for one boot's pulls, deleted on exit.

    huggingface_hub reads HF_HOME when it is imported, so this is entered
    before the first import. It holds only download caches (no token: every
    pull is anonymous) and lives on the root volume, not tmpfs, because a
    chunk cache can be large.
    """
    STATE_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    home = Path(tempfile.mkdtemp(dir=STATE_DIR, prefix=".hf-home-"))
    saved = {k: os.environ.get(k) for k in ("HF_HOME", "HF_HUB_DISABLE_TELEMETRY")}
    try:
        os.environ["HF_HOME"] = str(home)
        os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
        yield home
    finally:
        shutil.rmtree(home, ignore_errors=True)
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _guarded(label: str, pull: Callable[[], None]) -> None:
    try:
        pull()
    except PrepareError:
        raise
    except Exception as error:
        # Only the exception type: a library message could quote a request.
        raise PrepareError(f"pull of {label} failed ({type(error).__name__})") from None


def hub_fetch(source: str, repository: str, revision: str):
    """An anonymous Hugging Face Hub API pull of one revision (a tag or a
    commit) from `source`'s endpoint, limited to HF_ALLOW_PATTERNS."""
    endpoint = HUB_ENDPOINTS[source]

    def fetch(staging: Path) -> None:
        from huggingface_hub import snapshot_download

        _guarded(
            f"{repository}@{revision}",
            lambda: snapshot_download(
                repository,
                revision=revision,
                endpoint=endpoint,
                token=False,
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
    """The check a pull must pass before promotion. Every kind pins its files
    by SHA-256: tags on a public hub can be re-pushed, so the pins, not the
    tag, decide what is served."""
    kind = spec["kind"]
    pinned = spec.get("sha256") or {}
    if kind == "span_adapter":
        base = config["models"][spec["base"]]
        # cpm_server.py's decoding rule belongs to one checkpoint: every file
        # it loads is pinned, so a re-pushed tag fails closed.
        if not set(SPAN_ADAPTER_FILES) <= set(pinned):
            raise PrepareError("CPM revision files are not all pinned by sha256")
        return lambda path: (
            check_span_adapter(path, base["revision"]),
            check_hashes(path, pinned),
        )
    if kind == "qwen35_pinned":
        return lambda path: (check_checkpoint(path), check_hashes(path, pinned))
    if kind == "qwen3_embedding":
        has_single = "model.safetensors" in pinned
        has_sharded = "model.safetensors.index.json" in pinned and any(
            name.endswith(".safetensors") for name in pinned
        )
        if not (
            set(EMBEDDING_BASE_FILES) <= set(pinned) and (has_single or has_sharded)
        ):
            raise PrepareError(
                "doc pointer revision files are not all pinned by sha256"
            )
        return lambda path: (
            check_embedding_checkpoint(path, pinned),
            check_hashes(path, pinned),
        )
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


def install_models(config: dict, cpm_server: Path = CPM_SERVER) -> None:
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
    if not missing:
        return
    with hub_home():
        for key, source, ident, spec in missing:
            fetch = hub_fetch(source, spec["repository"], spec["revision"])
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
    rendered = caddyfile(
        config["hostname"],
        api_key,
        config["docpointer_models"],
        enable_tools_head_v1=config.get("enable_tools_head_v1", True),
    )
    write_private(RUN_DIR / "api-key", api_key)
    write_private(RUN_DIR / "Caddyfile", rendered)

    MODELS_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    install_models(config)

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
