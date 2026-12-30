"""Env-driven config for the screener worker.

Frozen dataclass + ``parse_screener_config_from_env`` builder, matching the
validator's convention (``SCREENER_*`` / ``NETUID`` env). The worker is a
standalone process; it talks to the platform only over the ``/screener/*`` HTTP
API and drives the local Docker daemon for the build gate. Nothing here imports
the DB.
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field

from ditto_screener.errors import ScreenerConfigError
from ditto_screener.review_provider import (
    REVIEW_INFERENCE_PROVIDERS,
    default_review_base_url,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ScreenerConfig:
    """Configuration for one screener worker instance."""

    # --- Platform API (HTTP-decoupled; the worker calls the platform, even on
    # localhost, exactly as any external screener would) ---
    platform_api_url: str
    """Base URL of the platform API, e.g. ``http://localhost:8000``."""

    api_token: str = field(repr=False)
    """Bearer token shared only with the platform's screener endpoints."""

    # --- Identity / chain ---
    screener_hotkey: str
    """Dedicated screener SS58 hotkey matching the loaded signing keypair.

    The platform explicitly allowlists this public key; it does not need an
    on-chain validator permit and should not hold funds.
    """

    wallet_name: str | None
    """bittensor wallet name to load the signing hotkey from (if used)."""

    wallet_hotkey: str | None
    """bittensor wallet hotkey name (paired with ``wallet_name``)."""

    screener_mnemonic: str | None = field(repr=False)
    """Legacy env-var signing source (deprecated). Prefer node_credential_file,
    screener_mnemonic_file, or a host wallet."""

    node_id: str | None
    """Provider-neutral enrolled node identity, or null for legacy workers."""

    instance_id: str | None
    """Stable per-process heartbeat identity; distinct workers share one node."""

    node_provider: str | None
    """Capacity provider recorded during enrollment."""

    node_provider_resource_id: str | None
    """Opaque provider workload/instance identity recorded during enrollment."""

    node_credential_file: str | None
    """Mode-0600 rotating credential store for an enrolled worker."""

    netuid: int
    """Subnet netuid (118 for Ditto)."""

    # --- Build gate (Docker) ---
    docker_bin: str
    """Path/name of the docker CLI the gate shells out to."""

    docker_host: str | None
    """Explicit operator-owned Docker endpoint (normally a rootless socket)."""

    require_rootless_docker: bool
    """Fail closed before a build unless Docker advertises rootless mode."""

    build_timeout_seconds: float
    """Hard cap on a single ``docker build`` (cold dependency builds are slow).

    Defaults to 45 minutes. Keep this at or below the platform's screening lease
    window: the worker clamps a build to the remaining lease, so a cap larger
    than the lease can never be used in full, while a cap smaller than a
    legitimate slow image build false-fails it as a build timeout."""

    run_timeout_seconds: float
    """Hard cap on the container serve, health, and optional private audit."""

    image_build_memory: str
    """Memory/swap cap for the untrusted Docker image build (e.g. ``8g``).

    Compilers and linkers can need substantially more memory than the finished
    harness.  This separate, bounded envelope keeps the container contract
    language-neutral without granting the built image a larger runtime budget.
    """

    gh_token_file: str | None
    """Deprecated / retained for config compatibility only. It was the BuildKit
    ``gh_token`` secret for the once-private ``ditto-harness`` dep; that repo is
    now public, and mounting any credential into a submission-controlled build is
    an exfiltration vector, so ``_build`` no longer consumes this. Leave unset."""

    pids_limit: int
    """``docker run --pids-limit`` for the smoke container."""

    health_path: str
    """Harness health path to probe (contract: ``/health``)."""

    container_port: int
    """Port the harness serves on inside the container (contract: ``8080``)."""

    seed_path: str
    """Harness seeding path to probe after health (contract: ``/seed``)."""

    seed_probe_mode: str
    """How the post-health ``/seed`` probe participates: ``off``, ``shadow``,
    or ``enforce``.

    Screening proves the image builds and answers ``/health``; scoring starts at
    ``/seed``. An image that boots but cannot persist state passes screening
    today, fails on every validator's first seeding wave, and lands on an
    operator as a deferred ticket. ``shadow`` records that signal without
    changing any outcome; ``enforce`` turns it into a deterministic contract
    failure with an actionable reason."""

    seed_probe_timeout_seconds: float
    """Deadline for the single post-health ``/seed`` probe."""

    tool_catalog_probe_mode: str
    """How the full-size tool-catalog probe participates: ``off``, ``shadow``,
    or ``enforce``.

    For a submission screened at bench v18 or later, one scorer-shaped ``/run``
    offers a catalog of the contract's maximum size and the isolated fake
    gateway measures the model requests the harness forwards. A harness that
    copies the whole catalog into each request overflows the scoring model's
    context window on every scored case with a large catalog (DITTO-2564).
    ``shadow`` records the measurement and any overflow as evidence without
    changing the outcome; ``enforce`` rejects an overflow with
    ``tool-catalog-context-overflow``."""

    tool_catalog_probe_timeout_seconds: float
    """Deadline for the single tool-catalog ``/run``."""

    v13_runtime_receipts_mode: str
    """``off`` (default) or ``shadow`` for bounded, non-decisive v13 probes.

    The shadow observations are evidence-presence receipts only. They do not
    satisfy the policy's runtime or private-verification decision bar.
    """

    smoke_env: tuple[tuple[str, str], ...]
    """Env vars injected (``docker run -e K=V``) into the serve-smoke container.

    The fake gateway appends locked provider settings after these values. This
    tuple remains available for unrelated boot-time variables
    needed before ``/health`` binds. Defaults to a placeholder OpenRouter key for
    older reference harnesses; no real provider credential is ever injected."""

    max_tarball_bytes: int
    """Reject an artifact larger than this before building. It is a download DoS
    bound and MUST be >= the platform's upload cap (``DITTO_MAX_TARBALL_SIZE_BYTES``,
    default 20 MiB) — a smaller value here false-fails a tarball the platform
    legitimately accepted. Defaults to the platform's 20 MiB; raise both together."""

    # --- Cadence / limits ---
    poll_seconds: float
    """Seconds to sleep between queue sweeps when the queue was empty."""

    queue_limit: int
    """Max agents to pull from ``/screener/queue`` per sweep."""

    http_timeout_seconds: float
    """Per-request timeout for platform HTTP calls + artifact download."""

    policy_manifest_file: str | None
    """Private rotating policy manifest. ``None`` activates production v7."""

    review_journal_file: str | None
    """Mode-0600 append-only journal for quarantine/inconclusive outcomes."""

    source_review_api_key_file: str | None
    """Root-controlled review-gateway key file (OpenRouter or Ditto Inference)."""

    review_inference_provider: str
    """``openrouter`` or ``ditto``: which OpenAI-compatible gateway every review
    layer (L1, L2, L3, L4) calls with the key above."""

    source_review_model: str
    source_review_base_url: str
    source_review_timeout_seconds: float
    source_review_max_steps: int
    source_review_max_read_bytes: int
    source_review_max_completion_tokens: int
    """Per-turn L1 completion budget; must fit a whole policy-v10 sweep."""
    source_review_reasoning_effort: str
    adjudicator_mode: str
    """``off``/``shadow``/``enforce`` for the automated clear/reject court."""
    adjudicator_model: str
    adjudicator_max_steps: int
    adjudicator_timeout_seconds: float
    review_concern_hold_count: int
    """Substantiated concerns that hold a budget-terminated review."""
    review_clear_min_notes: int
    """Cleared notes required to admit one on positive coverage."""
    static_preflight_v2_mode: str
    """V2 detector rollout: legacy authority in off/shadow, v2 in enforce."""
    static_preflight_audit_file: str | None
    """Mode-0600 private v1/v2 reachability and causality journal."""

    l2_review_mode: str
    l2_review_model: str
    l2_review_provider: str
    l2_fallback_models: tuple[str, ...]
    l3_review_enabled: bool
    l3_review_model: str
    l3_review_provider: str
    l2_analyzer_image: str
    l2_workspace_root: str | None
    l2_cache_dir: str
    l2_audit_journal_file: str
    l2_timeout_seconds: float
    l2_max_steps: int
    l2_max_input_tokens: int
    l2_max_output_tokens: int
    l2_max_completion_tokens: int
    l2_max_cost_usd: float
    l2_analyst_reasoning_effort: str
    l2_critic_reasoning_effort: str
    l2_cache_ttl_seconds: float
    l2_audit_retention_days: int
    review_settings_cache_file: str
    review_settings_max_stale_seconds: int
    idle_exit_seconds: float | None = None
    """Exit with ``IDLE_EXIT_STATUS`` after this long without screening work, so
    an on-demand host can power itself off. Checked only between sweeps, when no
    claim is in flight. ``None`` (the default) keeps polling forever."""
    l2_always_escalate: bool = False
    scorer_capabilities_url: str | None = None
    expected_scorer_revision: str | None = None
    require_signed_runtime_lease: bool = False
    """Send every L1 result through L2/L3, even a certified low-risk clear.

    Seeded from ``SCREENER_L2_ALWAYS_ESCALATE``; a bound reviewer revision can
    only turn it on for one posture (the integrity double-check), never off.
    """
    signed_runtime_lease_max_age_seconds: int = 300
    """Oldest signed cohort observation accepted, measured at claim receipt."""
    adjudicator_max_completion_tokens: int | None = None
    """L4-only output cap; None inherits the existing L2 completion cap."""
    l2_max_completion_request_seconds: float | None = None
    """Per-turn L2/L3 wall-clock cap; None derives it from the completion budget."""
    probe_review_key_file: str | None = None
    """Node-local Router key for the report-only probe reviewer; None disables it."""
    probe_review_base_url: str = "https://router.heyditto.ai/v1"
    """OpenAI-compatible gateway the probe reviewer calls with that key."""
    probe_review_model: str = "anthropic/claude-sonnet-5.5"
    """Model the probe reviewer requests."""
    build_backend: str = "local"
    """``local`` (default) builds with the local Docker daemon; ``cathedral``
    builds inside a Cathedral sealed room and saves a build receipt."""
    cathedral_api_url: str = "https://api.polaris.computer"
    cathedral_api_key_file: str | None = None
    """Path to the Cathedral API key; read at use, never logged."""
    cathedral_team_id: str | None = None
    """Optional Cathedral team UUID sent via ``X-Cathedral-Team``."""
    cathedral_template: str = "sealed-4x8"
    cathedral_builder_image: str = "docker:27-dind"
    cathedral_builder_digest: str = (
        "sha256:d2dc198f7d839eae26b5a9cb0e7cdc4e2c97d9cb4ea66dbeb0a4c0c7f0b165f8"
    )
    """The builder digest the room must report; the receipt checker pins it too."""
    cathedral_build_memory: str = "7g"
    cathedral_max_spend_usd: float = 0.5
    cathedral_receipt_dir: str = "/opt/ditto/screener/state/build-receipts"
    cathedral_tenancy: str = "shared"
    """``shared`` (default for Phase 0 smoke) or ``dedicated`` (required for SN118
    production scoring/builds on reserved AMD SEV-SNP hotels)."""
    cathedral_dedicated_hotel: str | None = None
    """Assigned dedicated hotel ID when ``cathedral_tenancy == 'dedicated'``."""
    cathedral_disk_gib: int | None = None
    """Optional Cathedral room rootfs disk size in GiB (50..100); None uses
    Cathedral's default (50 GiB)."""
    screener_mnemonic_file: str | None = None
    """Mode-0600 file containing the signing mnemonic (preferred over env)."""

    def signing_source_present(self) -> bool:
        """Whether a usable signing key source is configured."""
        return (
            bool(self.node_credential_file)
            or bool(self.screener_mnemonic_file)
            or bool(self.wallet_name and self.wallet_hotkey)
            or bool(self.screener_mnemonic)
        )


def _require(name: str, value: str) -> str:
    if not value:
        raise ScreenerConfigError(f"{name} is required")
    return value


def _parse_choice(name: str, default: str, allowed: tuple[str, ...]) -> str:
    value = os.environ.get(name, default).strip().lower()
    if value not in allowed:
        raise ValueError(f"{name} must be one of {', '.join(allowed)}")
    return value


def _parse_float(name: str, default: str) -> float:
    raw = os.environ.get(name, default)
    try:
        return float(raw)
    except ValueError as e:
        raise ScreenerConfigError(f"{name} must be a number, got {raw!r}") from e


def _parse_int(name: str, default: str) -> int:
    raw = os.environ.get(name, default)
    try:
        return int(raw)
    except ValueError as e:
        raise ScreenerConfigError(f"{name} must be an integer, got {raw!r}") from e


def _parse_optional_int(name: str) -> int | None:
    raw = os.environ.get(name)
    return None if raw is None or not raw.strip() else _parse_int(name, raw)


def _parse_optional_float(name: str) -> float | None:
    raw = os.environ.get(name)
    return None if raw is None or not raw.strip() else _parse_float(name, raw)


def _parse_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    normalized = raw.strip().casefold()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ScreenerConfigError(f"{name} must be a boolean, got {raw!r}")


def _parse_env_pairs(name: str, default: str) -> tuple[tuple[str, str], ...]:
    """Parse ``K=V,K2=V2`` env-var pairs (for the smoke container's ``-e``)."""
    raw = os.environ.get(name, default)
    pairs: list[tuple[str, str]] = []
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        key, sep, value = item.partition("=")
        if not sep or not key:
            raise ScreenerConfigError(
                f"{name} must be comma-separated K=V pairs, got {item!r}"
            )
        pairs.append((key.strip(), value))
    return tuple(pairs)


def _parse_csv(name: str, default: str) -> tuple[str, ...]:
    return tuple(
        raw.strip() for raw in os.environ.get(name, default).split(",") if raw.strip()
    )


def _validate_cathedral(config: ScreenerConfig) -> None:
    """Refuse a Cathedral backend that cannot build or has a malformed recipe."""
    if not config.cathedral_api_key_file:
        raise ScreenerConfigError(
            "SCREENER_CATHEDRAL_API_KEY_FILE is required when "
            "SCREENER_BUILD_BACKEND=cathedral"
        )
    if not re.fullmatch(r"https?://[^\s/]+", config.cathedral_api_url):
        raise ScreenerConfigError(
            "SCREENER_CATHEDRAL_API_URL must be an http(s) origin without a path"
        )
    if config.cathedral_team_id is not None and not re.fullmatch(
        r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}",
        config.cathedral_team_id,
    ):
        raise ScreenerConfigError("SCREENER_CATHEDRAL_TEAM_ID must be a UUID")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", config.cathedral_template):
        raise ScreenerConfigError("SCREENER_CATHEDRAL_TEMPLATE is malformed")
    image = config.cathedral_builder_image
    if (
        "docker:" not in image
        or "dind" not in image
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/:@-]{0,199}", image)
    ):
        raise ScreenerConfigError(
            "SCREENER_CATHEDRAL_BUILDER_IMAGE must be a docker:*-dind image"
        )
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", config.cathedral_builder_digest):
        raise ScreenerConfigError(
            "SCREENER_CATHEDRAL_BUILDER_DIGEST must be sha256:<64 hex>"
        )
    # Embedded in the room's shell command, so it must be a plain size.
    if not re.fullmatch(r"[1-9][0-9]{0,5}[mg]", config.cathedral_build_memory):
        raise ScreenerConfigError(
            "SCREENER_CATHEDRAL_BUILD_MEMORY must look like 7g or 512m"
        )
    if not 0 < config.cathedral_max_spend_usd <= 100:
        raise ScreenerConfigError(
            "SCREENER_CATHEDRAL_MAX_SPEND_USD must be in (0, 100]"
        )
    if not os.path.isabs(config.cathedral_receipt_dir):
        raise ScreenerConfigError("SCREENER_CATHEDRAL_RECEIPT_DIR must be absolute")
    if config.cathedral_tenancy not in {"shared", "dedicated"}:
        raise ScreenerConfigError(
            "SCREENER_CATHEDRAL_TENANCY must be shared or dedicated"
        )
    if config.cathedral_tenancy == "dedicated":
        if not config.cathedral_dedicated_hotel or not re.fullmatch(
            r"[a-z0-9][a-z0-9_-]{0,63}", config.cathedral_dedicated_hotel
        ):
            raise ScreenerConfigError(
                "SCREENER_CATHEDRAL_DEDICATED_HOTEL is required and must be a "
                "valid hotel id when SCREENER_CATHEDRAL_TENANCY=dedicated"
            )
    elif config.cathedral_dedicated_hotel:
        raise ScreenerConfigError(
            "SCREENER_CATHEDRAL_DEDICATED_HOTEL requires "
            "SCREENER_CATHEDRAL_TENANCY=dedicated"
        )
    if config.cathedral_disk_gib is not None and not (
        50 <= config.cathedral_disk_gib <= 100
    ):
        raise ScreenerConfigError(
            "SCREENER_CATHEDRAL_DISK_GIB must be between 50 and 100"
        )


def parse_screener_config_from_env() -> ScreenerConfig:
    """Build a :class:`ScreenerConfig` from ``SCREENER_*`` / ``NETUID`` env.

    Raises:
        ScreenerConfigError: when a required value is missing or no signing
            source is configured.
    """
    review_inference_provider = os.environ.get(
        "SCREENER_REVIEW_INFERENCE_PROVIDER", "openrouter"
    )
    config = ScreenerConfig(
        platform_api_url=_require(
            "SCREENER_PLATFORM_API_URL",
            os.environ.get("SCREENER_PLATFORM_API_URL", "http://localhost:8000"),
        ),
        api_token=_require(
            "SCREENER_API_TOKEN", os.environ.get("SCREENER_API_TOKEN", "")
        ),
        screener_hotkey=_require(
            "SCREENER_HOTKEY", os.environ.get("SCREENER_HOTKEY", "")
        ),
        wallet_name=os.environ.get("SCREENER_WALLET_NAME") or None,
        wallet_hotkey=os.environ.get("SCREENER_WALLET_HOTKEY") or None,
        screener_mnemonic=os.environ.get("SCREENER_MNEMONIC") or None,
        node_id=os.environ.get("SCREENER_NODE_ID") or None,
        instance_id=os.environ.get("SCREENER_INSTANCE_ID") or None,
        node_provider=os.environ.get("SCREENER_NODE_PROVIDER") or None,
        node_provider_resource_id=(
            os.environ.get("SCREENER_NODE_PROVIDER_RESOURCE_ID") or None
        ),
        node_credential_file=os.environ.get("SCREENER_NODE_CREDENTIAL_FILE") or None,
        netuid=_parse_int("NETUID", os.environ.get("NETUID", "118")),
        docker_bin=os.environ.get("SCREENER_DOCKER_BIN", "docker"),
        docker_host=(
            os.environ.get("SCREENER_DOCKER_HOST")
            or os.environ.get("DOCKER_HOST")
            or None
        ),
        # Managed screener deployments already use a dedicated rootless daemon.
        # A standalone worker must fail closed if it accidentally targets the
        # host's rootful Docker socket. Explicit opt-out is local-only.
        require_rootless_docker=_parse_bool("SCREENER_REQUIRE_ROOTLESS_DOCKER", True),
        build_timeout_seconds=_parse_float("SCREENER_BUILD_TIMEOUT_SECONDS", "2700"),
        run_timeout_seconds=_parse_float("SCREENER_RUN_TIMEOUT_SECONDS", "120"),
        image_build_memory=os.environ.get(
            "SCREENER_IMAGE_BUILD_MEMORY",
            # Additive rollout fallback for deployments that have not rendered
            # the more precise variable name yet.
            os.environ.get("SCREENER_BUILD_MEMORY", "8g"),
        ),
        gh_token_file=os.environ.get("SCREENER_GH_TOKEN_FILE") or None,
        pids_limit=_parse_int("SCREENER_PIDS_LIMIT", "512"),
        health_path=os.environ.get("SCREENER_HEALTH_PATH", "/health"),
        container_port=_parse_int("SCREENER_CONTAINER_PORT", "8080"),
        seed_path=os.environ.get("SCREENER_SEED_PATH", "/seed"),
        # Additive rollout: the probe observes and records by default. A
        # deployment promotes it to ``enforce`` only after its shadow record
        # shows the signal is stable.
        seed_probe_mode=_parse_choice(
            "SCREENER_SEED_PROBE_MODE", "shadow", ("off", "shadow", "enforce")
        ),
        seed_probe_timeout_seconds=_parse_float(
            "SCREENER_SEED_PROBE_TIMEOUT_SECONDS", "60"
        ),
        # Additive rollout, like the seed probe: an operator promotes it to
        # ``enforce`` once the shadow record shows no false overflow.
        tool_catalog_probe_mode=_parse_choice(
            "SCREENER_TOOL_CATALOG_PROBE_MODE", "shadow", ("off", "shadow", "enforce")
        ),
        tool_catalog_probe_timeout_seconds=_parse_float(
            "SCREENER_TOOL_CATALOG_PROBE_TIMEOUT_SECONDS", "60"
        ),
        v13_runtime_receipts_mode=_parse_choice(
            "SCREENER_V13_RUNTIME_RECEIPTS_MODE", "off", ("off", "shadow")
        ),
        smoke_env=_parse_env_pairs(
            # Compatibility key for older harness startup. The isolated fake
            # gateway separately locks provider traffic away from the internet.
            "SCREENER_SMOKE_ENV",
            "OPENROUTER_API_KEY=sk-screener-smoke",
        ),
        max_tarball_bytes=_parse_int(
            # Match the platform's default upload cap (20 MiB); a smaller value
            # false-fails legitimately-uploaded tarballs. Keep >= the platform cap.
            "SCREENER_MAX_TARBALL_BYTES",
            str(20 * 1024 * 1024),
        ),
        poll_seconds=_parse_float("SCREENER_POLL_SECONDS", "30"),
        idle_exit_seconds=_parse_optional_float("SCREENER_IDLE_EXIT_SECONDS"),
        queue_limit=_parse_int("SCREENER_QUEUE_LIMIT", "20"),
        http_timeout_seconds=_parse_float("SCREENER_HTTP_TIMEOUT_SECONDS", "60"),
        policy_manifest_file=os.environ.get("SCREENER_POLICY_MANIFEST_FILE") or None,
        review_journal_file=os.environ.get("SCREENER_REVIEW_JOURNAL_FILE") or None,
        source_review_api_key_file=(
            os.environ.get("SCREENER_SOURCE_REVIEW_API_KEY_FILE") or None
        ),
        review_inference_provider=review_inference_provider,
        source_review_model=os.environ.get(
            "SCREENER_SOURCE_REVIEW_MODEL", "openai/gpt-6-luna"
        ),
        source_review_base_url=os.environ.get("SCREENER_SOURCE_REVIEW_BASE_URL")
        or default_review_base_url(review_inference_provider),
        source_review_timeout_seconds=_parse_float(
            "SCREENER_SOURCE_REVIEW_TIMEOUT_SECONDS", "1800"
        ),
        source_review_max_steps=_parse_int("SCREENER_SOURCE_REVIEW_MAX_STEPS", "200"),
        source_review_max_read_bytes=_parse_int(
            "SCREENER_SOURCE_REVIEW_MAX_READ_BYTES", "8000000"
        ),
        source_review_max_completion_tokens=_parse_int(
            "SCREENER_SOURCE_REVIEW_MAX_COMPLETION_TOKENS", "8000"
        ),
        source_review_reasoning_effort=os.environ.get(
            "SCREENER_SOURCE_REVIEW_REASONING_EFFORT", "high"
        ),
        adjudicator_mode=os.environ.get("SCREENER_ADJUDICATOR_MODE", "off"),
        adjudicator_model=os.environ.get(
            "SCREENER_ADJUDICATOR_MODEL", "z-ai/glm-5.3-flash"
        ),
        adjudicator_max_steps=_parse_int("SCREENER_ADJUDICATOR_MAX_STEPS", "128"),
        adjudicator_timeout_seconds=_parse_float(
            "SCREENER_ADJUDICATOR_TIMEOUT_SECONDS", "600"
        ),
        review_concern_hold_count=_parse_int("SCREENER_REVIEW_CONCERN_HOLD_COUNT", "3"),
        review_clear_min_notes=_parse_int("SCREENER_REVIEW_CLEAR_MIN_NOTES", "3"),
        static_preflight_v2_mode=os.environ.get(
            "SCREENER_STATIC_PREFLIGHT_V2_MODE", "off"
        ),
        static_preflight_audit_file=(
            os.environ.get("SCREENER_STATIC_PREFLIGHT_AUDIT_FILE") or None
        ),
        l2_review_mode=os.environ.get("SCREENER_L2_REVIEW_MODE", "off"),
        l2_review_model=os.environ.get("SCREENER_L2_REVIEW_MODEL", "openai/gpt-6-sol"),
        l2_review_provider=os.environ.get(
            "SCREENER_L2_REVIEW_PROVIDER", review_inference_provider
        ),
        l2_fallback_models=_parse_csv("SCREENER_L2_FALLBACK_MODELS", "z-ai/glm-5.2"),
        l3_review_enabled=_parse_bool("SCREENER_L3_REVIEW_ENABLED", True),
        l3_review_model=os.environ.get("SCREENER_L3_REVIEW_MODEL", "openai/gpt-6-sol"),
        l3_review_provider=os.environ.get(
            "SCREENER_L3_REVIEW_PROVIDER", review_inference_provider
        ),
        l2_analyzer_image=os.environ.get(
            "SCREENER_L2_ANALYZER_IMAGE", "ditto-screener-l2-analyzer:active"
        ),
        l2_workspace_root=os.environ.get("SCREENER_L2_WORKSPACE_ROOT") or None,
        l2_cache_dir=os.environ.get(
            "SCREENER_L2_CACHE_DIR", "/opt/ditto/screener/state/l2-cache"
        ),
        l2_audit_journal_file=os.environ.get(
            "SCREENER_L2_AUDIT_JOURNAL_FILE",
            "/opt/ditto/screener/state/l2-audit.jsonl",
        ),
        l2_timeout_seconds=_parse_float("SCREENER_L2_TIMEOUT_SECONDS", "1800"),
        l2_max_steps=_parse_int("SCREENER_L2_MAX_STEPS", "256"),
        l2_max_input_tokens=_parse_int("SCREENER_L2_MAX_INPUT_TOKENS", "5000000"),
        l2_max_output_tokens=_parse_int("SCREENER_L2_MAX_OUTPUT_TOKENS", "1000000"),
        l2_max_completion_tokens=_parse_int(
            "SCREENER_L2_MAX_COMPLETION_TOKENS", "16000"
        ),
        l2_max_cost_usd=_parse_float("SCREENER_L2_MAX_COST_USD", "25.00"),
        l2_analyst_reasoning_effort=os.environ.get(
            "SCREENER_L2_ANALYST_REASONING_EFFORT", "model_default"
        ),
        l2_critic_reasoning_effort=os.environ.get(
            "SCREENER_L2_CRITIC_REASONING_EFFORT", "medium"
        ),
        l2_cache_ttl_seconds=_parse_float(
            "SCREENER_L2_CACHE_TTL_SECONDS", str(7 * 86_400)
        ),
        l2_audit_retention_days=_parse_int("SCREENER_L2_AUDIT_RETENTION_DAYS", "30"),
        review_settings_cache_file=os.environ.get(
            "SCREENER_REVIEW_SETTINGS_CACHE_FILE",
            "/opt/ditto/screener/state/review-settings.json",
        ),
        review_settings_max_stale_seconds=_parse_int(
            "SCREENER_REVIEW_SETTINGS_MAX_STALE_SECONDS", "900"
        ),
        l2_always_escalate=os.environ.get("SCREENER_L2_ALWAYS_ESCALATE", "")
        .strip()
        .lower()
        in {"1", "true", "yes", "on"},
        scorer_capabilities_url=os.environ.get("SCREENER_SCORER_CAPABILITIES_URL")
        or None,
        expected_scorer_revision=os.environ.get("SCREENER_EXPECTED_SCORER_REVISION")
        or None,
        require_signed_runtime_lease=_parse_bool(
            "SCREENER_REQUIRE_SIGNED_RUNTIME_LEASE", False
        ),
        signed_runtime_lease_max_age_seconds=_parse_int(
            "SCREENER_SIGNED_RUNTIME_LEASE_MAX_AGE_SECONDS", "300"
        ),
        adjudicator_max_completion_tokens=_parse_optional_int(
            "SCREENER_ADJUDICATOR_MAX_COMPLETION_TOKENS"
        ),
        l2_max_completion_request_seconds=_parse_optional_float(
            "SCREENER_L2_MAX_COMPLETION_REQUEST_SECONDS"
        ),
        probe_review_key_file=os.environ.get("SCREENER_PROBE_REVIEW_KEY_FILE") or None,
        probe_review_base_url=os.environ.get(
            "SCREENER_PROBE_REVIEW_BASE_URL", "https://router.heyditto.ai/v1"
        ),
        probe_review_model=os.environ.get(
            "SCREENER_PROBE_REVIEW_MODEL", "anthropic/claude-sonnet-5.5"
        ),
        build_backend=os.environ.get("SCREENER_BUILD_BACKEND", "local").strip(),
        cathedral_api_url=os.environ.get(
            "SCREENER_CATHEDRAL_API_URL", "https://api.polaris.computer"
        )
        .strip()
        .rstrip("/"),
        cathedral_api_key_file=os.environ.get("SCREENER_CATHEDRAL_API_KEY_FILE")
        or None,
        cathedral_team_id=(
            os.environ.get("SCREENER_CATHEDRAL_TEAM_ID", "").strip() or None
        ),
        cathedral_template=os.environ.get("SCREENER_CATHEDRAL_TEMPLATE", "sealed-4x8"),
        cathedral_builder_image=os.environ.get(
            "SCREENER_CATHEDRAL_BUILDER_IMAGE", "docker:27-dind"
        ),
        cathedral_builder_digest=os.environ.get(
            "SCREENER_CATHEDRAL_BUILDER_DIGEST",
            "sha256:d2dc198f7d839eae26b5a9cb0e7cdc4e2c97d9cb4ea66dbeb0a4c0c7f0b165f8",
        ),
        cathedral_build_memory=os.environ.get("SCREENER_CATHEDRAL_BUILD_MEMORY", "7g"),
        cathedral_max_spend_usd=_parse_float("SCREENER_CATHEDRAL_MAX_SPEND_USD", "0.5"),
        cathedral_receipt_dir=os.environ.get(
            "SCREENER_CATHEDRAL_RECEIPT_DIR",
            "/opt/ditto/screener/state/build-receipts",
        ),
        cathedral_tenancy=os.environ.get(
            "SCREENER_CATHEDRAL_TENANCY", "shared"
        ).strip(),
        cathedral_dedicated_hotel=(
            os.environ.get("SCREENER_CATHEDRAL_DEDICATED_HOTEL", "").strip() or None
        ),
        cathedral_disk_gib=_parse_optional_int("SCREENER_CATHEDRAL_DISK_GIB"),
        screener_mnemonic_file=(
            os.environ.get("SCREENER_MNEMONIC_FILE", "").strip() or None
        ),
    )
    if config.build_backend not in {"local", "cathedral"}:
        raise ScreenerConfigError("SCREENER_BUILD_BACKEND must be local or cathedral")
    if config.build_backend == "cathedral":
        _validate_cathedral(config)
    if not config.signing_source_present():
        raise ScreenerConfigError(
            "no signing key: set SCREENER_NODE_CREDENTIAL_FILE, "
            "SCREENER_MNEMONIC_FILE, SCREENER_WALLET_NAME + "
            "SCREENER_WALLET_HOTKEY, or SCREENER_MNEMONIC"
        )
    if config.screener_mnemonic:
        logger.warning(
            "SCREENER_MNEMONIC environment variable is deprecated; "
            "prefer SCREENER_NODE_CREDENTIAL_FILE, SCREENER_MNEMONIC_FILE, "
            "or a host bittensor wallet"
        )
    if len(config.api_token) < 32:
        raise ScreenerConfigError("SCREENER_API_TOKEN must be at least 32 characters")
    if not config.source_review_api_key_file:
        raise ScreenerConfigError(
            "SCREENER_SOURCE_REVIEW_API_KEY_FILE is required by screening policy v8"
        )
    if config.idle_exit_seconds is not None and not (
        60 <= config.idle_exit_seconds <= 86_400
    ):
        raise ScreenerConfigError(
            "SCREENER_IDLE_EXIT_SECONDS must be between 60 and 86400"
        )
    if not 1 <= config.source_review_max_steps <= 240:
        raise ScreenerConfigError(
            "SCREENER_SOURCE_REVIEW_MAX_STEPS must be between 1 and 240"
        )
    if not 32_000 <= config.source_review_max_read_bytes <= 16_000_000:
        raise ScreenerConfigError(
            "SCREENER_SOURCE_REVIEW_MAX_READ_BYTES must be between 32000 and 16000000"
        )
    if not 2_000 <= config.source_review_max_completion_tokens <= 32_000:
        raise ScreenerConfigError(
            "SCREENER_SOURCE_REVIEW_MAX_COMPLETION_TOKENS must be between "
            "2000 and 32000"
        )
    if config.source_review_reasoning_effort not in {"low", "medium", "high"}:
        raise ScreenerConfigError(
            "SCREENER_SOURCE_REVIEW_REASONING_EFFORT must be low, medium, or high"
        )
    if config.source_review_model not in {"openai/gpt-5.6-luna", "openai/gpt-6-luna"}:
        raise ScreenerConfigError(
            "SCREENER_SOURCE_REVIEW_MODEL must be openai/gpt-5.6-luna or "
            "openai/gpt-6-luna"
        )
    if not 60 <= config.source_review_timeout_seconds <= 3_600:
        raise ScreenerConfigError(
            "SCREENER_SOURCE_REVIEW_TIMEOUT_SECONDS must be between 60 and 3600"
        )
    if config.adjudicator_mode not in {"off", "shadow", "enforce"}:
        raise ScreenerConfigError(
            "SCREENER_ADJUDICATOR_MODE must be off, shadow, or enforce"
        )
    if config.adjudicator_model != "z-ai/glm-5.3-flash":
        raise ScreenerConfigError(
            "SCREENER_ADJUDICATOR_MODEL must be z-ai/glm-5.3-flash"
        )
    if not 1 <= config.adjudicator_max_steps <= 1_024:
        raise ScreenerConfigError(
            "SCREENER_ADJUDICATOR_MAX_STEPS must be between 1 and 1024"
        )
    if not 60 <= config.adjudicator_timeout_seconds <= 3_600:
        raise ScreenerConfigError(
            "SCREENER_ADJUDICATOR_TIMEOUT_SECONDS must be between 60 and 3600"
        )
    if config.adjudicator_max_completion_tokens is not None and not (
        1_000
        <= config.adjudicator_max_completion_tokens
        <= min(128_000, config.l2_max_output_tokens)
    ):
        raise ScreenerConfigError(
            "SCREENER_ADJUDICATOR_MAX_COMPLETION_TOKENS must be between 1000 "
            "and the L2 output budget"
        )
    if not 1 <= config.review_concern_hold_count <= 16:
        raise ScreenerConfigError(
            "SCREENER_REVIEW_CONCERN_HOLD_COUNT must be between 1 and 16"
        )
    if not 1 <= config.review_clear_min_notes <= 32:
        raise ScreenerConfigError(
            "SCREENER_REVIEW_CLEAR_MIN_NOTES must be between 1 and 32"
        )
    if config.static_preflight_v2_mode not in {"off", "shadow", "enforce"}:
        raise ScreenerConfigError(
            "SCREENER_STATIC_PREFLIGHT_V2_MODE must be off, shadow, or enforce"
        )
    if (
        config.static_preflight_v2_mode == "shadow"
        and config.static_preflight_audit_file is None
    ):
        raise ScreenerConfigError(
            "SCREENER_STATIC_PREFLIGHT_AUDIT_FILE is required in shadow mode"
        )
    if config.l2_review_mode not in {"off", "shadow", "enforce"}:
        raise ScreenerConfigError(
            "SCREENER_L2_REVIEW_MODE must be off, shadow, or enforce"
        )
    if not 1 <= config.signed_runtime_lease_max_age_seconds <= 3_600:
        raise ScreenerConfigError(
            "SCREENER_SIGNED_RUNTIME_LEASE_MAX_AGE_SECONDS must be between 1 and 3600"
        )
    if config.l2_review_model not in {
        "openai/gpt-5.6-terra",
        "openai/gpt-6-sol",
        "openai/gpt-6.1-terra",
        "openai/gpt-6.1-sol",
        "moonshotai/kimi-k3",
    }:
        raise ScreenerConfigError(
            "SCREENER_L2_REVIEW_MODEL must be openai/gpt-5.6-terra, "
            "openai/gpt-6-sol, openai/gpt-6.1-terra, openai/gpt-6.1-sol, "
            "or moonshotai/kimi-k3"
        )
    if config.review_inference_provider not in REVIEW_INFERENCE_PROVIDERS:
        raise ScreenerConfigError(
            "SCREENER_REVIEW_INFERENCE_PROVIDER must be openrouter or ditto"
        )
    if config.l2_review_provider != config.review_inference_provider:
        raise ScreenerConfigError(
            "SCREENER_L2_REVIEW_PROVIDER must match SCREENER_REVIEW_INFERENCE_PROVIDER"
        )
    if config.l2_fallback_models not in {
        ("z-ai/glm-5.2",),
        ("z-ai/glm-5.2", "openai/gpt-5.6-sol"),
    }:
        raise ScreenerConfigError(
            "SCREENER_L2_FALLBACK_MODELS must be z-ai/glm-5.2, optionally "
            "followed by openai/gpt-5.6-sol for legacy revisions"
        )
    if config.l3_review_model not in {
        "openai/gpt-5.6-sol",
        "openai/gpt-6-sol",
        "openai/gpt-6.1-terra",
        "openai/gpt-6.1-sol",
    }:
        raise ScreenerConfigError(
            "SCREENER_L3_REVIEW_MODEL must be openai/gpt-5.6-sol, "
            "openai/gpt-6-sol, openai/gpt-6.1-terra, or openai/gpt-6.1-sol"
        )
    if config.l3_review_provider != config.review_inference_provider:
        raise ScreenerConfigError(
            "SCREENER_L3_REVIEW_PROVIDER must match SCREENER_REVIEW_INFERENCE_PROVIDER"
        )
    if config.l2_analyzer_image != "ditto-screener-l2-analyzer:active":
        raise ScreenerConfigError(
            "SCREENER_L2_ANALYZER_IMAGE must be ditto-screener-l2-analyzer:active"
        )
    if config.scorer_capabilities_url or config.expected_scorer_revision:
        if not config.scorer_capabilities_url or not config.expected_scorer_revision:
            raise ScreenerConfigError(
                "scorer runtime evidence requires URL and revision"
            )
        if not re.fullmatch(r"[0-9a-f]{40}", config.expected_scorer_revision):
            raise ScreenerConfigError("SCREENER_EXPECTED_SCORER_REVISION must be a SHA")
    if config.l2_workspace_root is not None and not os.path.isabs(
        config.l2_workspace_root
    ):
        raise ScreenerConfigError("SCREENER_L2_WORKSPACE_ROOT must be absolute")
    if not 1 <= config.l2_max_steps <= 256:
        raise ScreenerConfigError("SCREENER_L2_MAX_STEPS must be between 1 and 256")
    if not 30 <= config.l2_timeout_seconds <= 3_600:
        raise ScreenerConfigError(
            "SCREENER_L2_TIMEOUT_SECONDS must be between 30 and 3600"
        )
    if not 1 <= config.l2_max_output_tokens <= 1_000_000:
        raise ScreenerConfigError(
            "SCREENER_L2_MAX_OUTPUT_TOKENS must be between 1 and 1000000"
        )
    if not 1 <= config.l2_max_completion_tokens <= config.l2_max_output_tokens:
        raise ScreenerConfigError(
            "SCREENER_L2_MAX_COMPLETION_TOKENS must be within the output budget"
        )
    if config.l2_max_completion_request_seconds is not None and not (
        30 <= config.l2_max_completion_request_seconds <= 600
    ):
        raise ScreenerConfigError(
            "SCREENER_L2_MAX_COMPLETION_REQUEST_SECONDS must be between 30 and 600"
        )
    if not 1 <= config.l2_max_input_tokens <= 5_000_000:
        raise ScreenerConfigError(
            "SCREENER_L2_MAX_INPUT_TOKENS must be between 1 and 5000000"
        )
    if not 0 < config.l2_max_cost_usd <= 25:
        raise ScreenerConfigError("SCREENER_L2_MAX_COST_USD must be in (0, 25]")
    if config.l2_analyst_reasoning_effort != "model_default":
        raise ScreenerConfigError(
            "SCREENER_L2_ANALYST_REASONING_EFFORT must be model_default"
        )
    if config.l2_critic_reasoning_effort not in {"low", "medium", "high"}:
        raise ScreenerConfigError(
            "SCREENER_L2_CRITIC_REASONING_EFFORT must be low, medium, or high"
        )
    if not 60 <= config.l2_cache_ttl_seconds <= 30 * 86_400:
        raise ScreenerConfigError(
            "SCREENER_L2_CACHE_TTL_SECONDS must be between 60 and 2592000"
        )
    if not 1 <= config.l2_audit_retention_days <= 365:
        raise ScreenerConfigError(
            "SCREENER_L2_AUDIT_RETENTION_DAYS must be between 1 and 365"
        )
    if not 60 <= config.review_settings_max_stale_seconds <= 86_400:
        raise ScreenerConfigError(
            "SCREENER_REVIEW_SETTINGS_MAX_STALE_SECONDS must be between 60 and 86400"
        )
    if os.environ.get("SCREENER_REMOTE_BUILD_MODE", "off") != "off":
        raise ScreenerConfigError(
            "SCREENER_REMOTE_BUILD_MODE is retired; only local screening is supported"
        )
    return config
