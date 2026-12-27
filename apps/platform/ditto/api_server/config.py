"""Resolved configuration for the API server process."""

from __future__ import annotations

import math
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from ipaddress import IPv4Network, IPv6Network
from pathlib import Path
from typing import Literal
from urllib.parse import parse_qs, urlparse

from ditto.api_models.inference_concurrency_settings import (
    DEFAULT_CHAT_GLOBAL_CONCURRENCY,
    DEFAULT_CHAT_PER_TICKET_CONCURRENCY,
    DEFAULT_CHAT_PER_VALIDATOR_CONCURRENCY,
    DEFAULT_CHAT_REQUEST_BUDGET,
    DEFAULT_CHAT_TOKEN_BUDGET,
    DEFAULT_EMBEDDING_GLOBAL_CONCURRENCY,
    DEFAULT_EMBEDDING_PER_TICKET_CONCURRENCY,
    DEFAULT_EMBEDDING_PER_VALIDATOR_CONCURRENCY,
    MAX_CHAT_CONCURRENCY,
    MAX_CHAT_REQUEST_BUDGET,
    MAX_CHAT_TOKEN_BUDGET,
    MAX_EMBEDDING_GLOBAL_CONCURRENCY,
)
from ditto.api_server.admin_auth import (
    DEFAULT_ADMIN_SIGNED_TOKEN_MAX_TTL_SECONDS,
    AdminOperatorToken,
    check_admin_auth_config,
    parse_admin_allowed_cidrs_from_env,
    parse_admin_operator_tokens_from_env,
    parse_admin_signed_token_max_ttl_from_env,
    parse_admin_signing_keys_from_env,
)
from ditto.api_server.ath_review_queue_slo_config import (
    AthReviewQueueSloConfig,
    parse_ath_review_queue_slo_config_from_env,
)
from ditto.api_server.bounty_credits import DittoBountyCreditsConfig
from ditto.api_server.datapipeline import (
    DataPipelineConfig,
    parse_data_pipeline_config_from_env,
)
from ditto.api_server.ditto_link import DittoLinkConfig
from ditto.api_server.embedding import (
    EmbeddingConfig,
    parse_embedding_config_from_env,
)
from ditto.api_server.errors import ApiServerConfigError
from ditto.api_server.github_link import GithubLinkConfig
from ditto.api_server.model_training_competition import DittoTrainingCreditsConfig
from ditto.api_server.pricing import PricingConfig, parse_pricing_config_from_env
from ditto.api_server.private_benchmark_preparation import (
    PrivatePreparationConfig,
    check_private_preparation_config,
    parse_private_preparation_config,
)
from ditto.api_server.source_review_queue_slo_config import (
    SourceReviewQueueSloConfig,
    parse_source_review_queue_slo_config_from_env,
)
from ditto.api_server.storage import StorageConfig, parse_storage_config_from_env
from ditto.api_server.validator_names import (
    ValidatorNamesConfig,
    parse_validator_names_config_from_env,
)
from ditto.chain import ChainConfig, parse_chain_config_from_env
from ditto.db import PostgresConfig, parse_postgres_config_from_env
from ditto.first_seen_log import (
    FirstSeenSigner,
    parse_ed25519_public_key,
    parse_ed25519_seed,
)
from ditto_screening_protocol.treasury import TreasuryEmissionPolicy
from ditto_screening_protocol.treasury_approval import (
    TreasuryPolicyApproval,
    verify_policy_approval,
    verify_public_signature,
)

# Substrate SS58 base58 alphabet, 47-48 chars. Same shape Pydantic
# enforces on the wire; mirrored here so a bad payment address fails
# boot instead of running with a placeholder.
_SS58_RE = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{47,48}$")


DEFAULT_CAPACITY_EVENT_RETENTION_DAYS = 30
# Floor for a non-zero window so a typo cannot erase incident-review history.
MIN_CAPACITY_EVENT_RETENTION_DAYS = 7
# Transport cap on a request body with no tighter route cap. 32 MiB matches the
# largest body any endpoint accepts today (a validator's transcript) and clears
# the 16 MiB canonical private-v2 publication receipt an admin registers. The
# floor keeps a typo from refusing every ordinary JSON request.
DEFAULT_REQUEST_BODY_MAX_BYTES = 32 << 20
MIN_REQUEST_BODY_MAX_BYTES = 1 << 20
# Anonymous public reads admitted at once (SN-531). Normal dashboard traffic
# runs 2-3 uncached reads at a time; the 30-connection prod pool keeps at least
# 22 for validators, screeners, Backroom and health. Default on.
DEFAULT_PUBLIC_READ_MAX_IN_FLIGHT = 8
DEFAULT_PUBLIC_READ_QUEUE_SECONDS = 2.0


@dataclass(frozen=True)
class ScreenerAuthConfig:
    """Credentials accepted by the platform-operated screener endpoints."""

    hotkey: str | None
    """Dedicated screener SS58 hotkey. It does not need an on-chain permit."""

    api_token: str | None
    """Legacy fleet-wide bearer token paired with ``hotkey``."""

    legacy_bearer_enabled: bool = True
    """Accept ``api_token`` for ``hotkey``; per-node tokens are unaffected."""

    controller_api_token: str | None = None
    """Least-privilege token allowed to reconcile nodes and capacity only."""

    bootstrap_ttl_seconds: int = 600
    """Lifetime of a single-use node registration capability."""

    node_token_ttl_seconds: int = 6 * 60 * 60
    """Lifetime of a rotating per-node bearer token."""

    node_reauth_max_dormancy_seconds: int = 30 * 24 * 60 * 60
    """How long an on-demand node may sleep past its bearer expiry and still
    rotate with that bearer plus a fresh hotkey signature; ``0`` disables it."""

    controller_lease_seconds: int = 180
    """Fencing lease renewed by the single normal capacity writer."""

    capacity_event_retention_days: int = DEFAULT_CAPACITY_EVENT_RETENTION_DAYS
    """Age past which capacity audit events are pruned; ``0`` keeps them all."""

    capability_auth_mode: Literal["compat", "enforce"] = "compat"
    """Whether capability-protected screener endpoints still accept unscoped
    bearers (``compat``) or require capability-scoped tokens (``enforce``)."""

    capability_signing_key: str | None = None
    """Optional dedicated HMAC-SHA256 signing key for screener capability tokens
    (min 32 chars). Falls back to ``controller_api_token`` when unset."""

    @property
    def enabled(self) -> bool:
        return self.hotkey is not None and self.api_token is not None

    @property
    def legacy_bearer_accepted(self) -> bool:
        return self.legacy_bearer_enabled and self.enabled

    @property
    def effective_capability_signing_key(self) -> str | None:
        return self.capability_signing_key or self.controller_api_token


@dataclass(frozen=True)
class ValidatorCompatibilityConfig:
    """Minimum validator build accepted at the scoring-ticket boundary."""

    minimum_software_version: str | None
    minimum_protocol_version: int
    heartbeat_max_age_seconds: int
    require_source_free_screened_images: bool = False
    """When true, refuse scoring tickets to validators that do not advertise
    ``fresh_verified`` ``source_free_screened_images=true`` and never serve
    source tarball URLs on validator artifact routes. Default off."""


@dataclass(frozen=True)
class InferenceProxyConfig:
    """Platform-owned OpenRouter proxy and ticket budget limits."""

    enabled: bool
    required: bool
    public_base_url: str
    openrouter_api_key: str | None
    perplexity_api_key: str | None
    upstream_url: str
    allowed_models: tuple[str, ...]
    provider: str
    routing_mode: str
    request_budget: int
    token_budget: int
    embedding_upstream_url: str
    embedding_fallback_url: str
    embedding_model: str
    embedding_profile: str
    embedding_provider: str
    embedding_dimensions: int
    embedding_request_budget: int
    embedding_token_budget: int
    embedding_per_ticket_concurrency: int
    embedding_per_validator_concurrency: int
    embedding_global_concurrency: int
    embedding_per_ticket_requests_per_minute: int
    embedding_per_validator_requests_per_minute: int
    embedding_global_requests_per_minute: int
    embedding_request_body_bytes: int
    embedding_response_body_bytes: int
    per_ticket_concurrency: int
    per_validator_concurrency: int
    global_concurrency: int
    per_ticket_requests_per_minute: int
    per_validator_requests_per_minute: int
    global_requests_per_minute: int
    request_body_bytes: int
    response_body_bytes: int
    timeout_seconds: float
    max_output_tokens: int
    discovery_url_template: str = (
        "https://openrouter.ai/api/v1/models/{model}/endpoints"
    )
    discovery_interval_seconds: int = 300
    route_speed_weight: float = 0.65
    route_cost_weight: float = 0.25
    route_exploration_weight: float = 0.10
    route_ewma_alpha: float = 0.20
    route_min_tool_accuracy: float = 0.55
    route_min_composite: float = 0.15
    route_min_calibration_samples: int = 60
    route_exploration_ticket_budget: int = 3
    route_max_error_rate: float = 0.25
    route_max_timeout_rate: float = 0.15
    route_cooldown_seconds: int = 30
    reviewed_calibration_manifest_sha256: str | None = None
    # Decision-lane grant stamps. Never read from env: the operator's
    # ``decision_lane`` board overlays them (``apply_settings``). ``None`` and
    # zeros are "lane not granted", which is the pre-lane grant exactly.
    decision_model: str | None = None
    decision_input_microusd_per_mtok: int = 0
    decision_request_budget: int = 0
    decision_token_budget: int = 0
    # Dedicated POST /seed lane grant stamps (SN-508). Overlaid from the
    # operator's ``seed_lane`` board (``apply_settings``).
    seed_model: str | None = None
    seed_billing_mode: str = "platform"
    seed_prompt_microusd_per_mtok: int = 0
    seed_completion_microusd_per_mtok: int = 0
    seed_cost_ceiling_microusd: int = 0
    seed_request_budget: int = 0
    seed_token_budget: int = 0
    # The board's ``scored_provider_routing``; never read from env. The chat
    # endpoint resolves the canary mode per ticket before the provider call.
    scored_provider_routing: str = "throughput"
    run_cost_ceiling_microusd: int | None = None
    """Per-run ledger-cost ceiling stamped on new grants (#3271); overlaid from
    the inference concurrency board, never an env var."""
    cost_ceiling_mode: str = "off"
    """``off`` / ``shadow`` / ``enforce``; overlaid from the board."""
    embedding_price_microusd_per_token: float = 0.004
    """Embedding list price stamped on new grants: $0.004 per 1M input tokens,
    the catalog price the proxy has always settled embeddings at."""


@dataclass(frozen=True)
class EfficiencyBonusConfig:
    """Platform-side relative token-efficiency bonus (bench_version >= 7).

    See :mod:`ditto.api_server.efficiency` and
    ``docs/relative-efficiency-bonus.md``. Everything is default-off: with
    ``enabled=False`` no snapshot is computed, no bonus row is written, and
    every API field stays null — v6-and-earlier behavior is byte-identical
    either way because the bonus never applies below bench_version 7.
    """

    enabled: bool = False
    """Master switch (``DITTO_EFFICIENCY_BONUS_ENABLED``). Turns on cohort
    snapshotting, frozen bonus assignment, and public API exposure."""

    fold_enabled: bool = False
    """Expose ``effective_composite`` on the validator scoring ledger
    (``DITTO_EFFICIENCY_BONUS_FOLD_ENABLED``). Default off: the validator
    weight fold lives in ditto-subnet and must ship its own consensus change
    before consuming the field; until then the ledger stays byte-identical."""

    cap: float = 0.05
    """Tier-1 maximum bonus fraction ``B_max`` (``DITTO_EFFICIENCY_BONUS_CAP``)
    — the curve's value at the P25 frontier. Default 5%; hard ceiling 10%
    enforced at boot and by DB check."""

    deep_cap: float = 0.10
    """Tier-2 saturation cap (``DITTO_EFFICIENCY_BONUS_DEEP_CAP``): the flat
    bonus at or below the deep frontier. Bounded ``cap <= deep_cap <= 0.10``
    at boot and by DB check, so the whole curve stays inside the agreed 5-10%
    envelope."""

    deep_frontier_ratio: float = 0.5
    """Deep frontier as a fraction of P25
    (``DITTO_EFFICIENCY_BONUS_DEEP_FRONTIER_RATIO``), in (0, 1). Below
    ``ratio x P25`` the bonus saturates flat at ``deep_cap`` — deliberately
    no extra reward for racing toward zero tokens."""

    factor_alpha: float = 0.25
    """Exponent for the bounded v3 efficiency factor
    (``DITTO_EFFICIENCY_BONUS_FACTOR_ALPHA``), in ``(0, 1]``. Values below
    one soften cost differences before the minimum/maximum clamps apply."""

    minimum_factor: float = 0.85
    """Lower clamp for a factor-curve envelope
    (``DITTO_EFFICIENCY_BONUS_MINIMUM_FACTOR``), in ``(0, 1]``."""

    maximum_factor: float = 1.10
    """Upper clamp for a factor-curve envelope
    (``DITTO_EFFICIENCY_BONUS_MAXIMUM_FACTOR``), in ``[1, 100]``.
    Curve v4 does not apply this bound."""

    cohort_size: int = 25
    """Top-N quality-qualified agents forming a cohort
    (``DITTO_EFFICIENCY_BONUS_COHORT_SIZE``)."""

    min_cohort: int = 8
    """Activation gate ``N_min`` (``DITTO_EFFICIENCY_BONUS_MIN_COHORT``):
    below this deduped cohort size no bonus is awarded (spec default 8)."""

    epoch_hours: int = 24
    """Length of one efficiency epoch in hours
    (``DITTO_EFFICIENCY_BONUS_EPOCH_HOURS``); fixed UTC windows."""

    quality_floor: float = 0.0
    """Static composite floor ``Q_min`` fallback
    (``DITTO_EFFICIENCY_BONUS_QUALITY_FLOOR``); superseded upward by the
    previous active cohort's median composite once one exists."""

    memory_floor: float = 0.0
    """Static memory-mean floor ``M_min`` fallback
    (``DITTO_EFFICIENCY_BONUS_MEMORY_FLOOR``); superseded upward by 0.8 x the
    previous active cohort's median memory_mean once one exists."""


DEFAULT_FIRST_SEEN_CHECKPOINT_INTERVAL_SECONDS = 300
MIN_FIRST_SEEN_CHECKPOINT_INTERVAL_SECONDS = 10


@dataclass(frozen=True)
class FirstSeenLogConfig:
    """Signed append-only first-seen commitment log knobs (SN-521).

    Every feature flag lands default OFF: with ``enabled=False`` no log entry
    is written on upload, no checkpoint publisher task starts, and behavior is
    identical to before. Signing reuses either an explicit config-provided
    Ed25519 seed (``DITTO_FIRST_SEEN_LOG_SIGNING_KEY``) or Platform's existing
    moderation role key (``DITTO_MODERATION_AUDIT_SIGNING_KEY``) with strict
    cryptographic domain separation — no new secrets infrastructure.
    """

    enabled: bool = False
    """Master switch (``DITTO_FIRST_SEEN_LOG_ENABLED``) for upload commitment
    logging and periodic signed Merkle checkpoint publication."""

    authority_enabled: bool = False
    """Separate switch (``DITTO_FIRST_SEEN_AUTHORITY_ENABLED``) letting
    ``unreleased_copy`` and the generator copy check treat the first-seen log
    as the authority for "uploaded strictly before"."""

    first_seen_chain_anchor: bool = False
    """Stub flag (``DITTO_FIRST_SEEN_CHAIN_ANCHOR``), default OFF. On-chain
    anchoring is not implemented yet; enabling raises ``NotImplementedError``
    in the anchor hook."""

    checkpoint_interval_seconds: int = DEFAULT_FIRST_SEEN_CHECKPOINT_INTERVAL_SECONDS
    """Interval in seconds between periodic signed Merkle checkpoints
    (``DITTO_FIRST_SEEN_CHECKPOINT_INTERVAL_SECONDS``)."""

    signing_key_hex: str | None = None
    """32-byte Ed25519 signing seed (hex). Never logged or returned."""

    previous_public_keys_hex: tuple[str, ...] = ()
    """Rotated prior Ed25519 public keys (hex) kept for historical verification."""

    owner_hmac_key_hex: str | None = None
    """Optional 32-byte HMAC key (hex) for ``owner_commitment``; derived via
    HKDF-SHA256 from ``signing_key_hex`` when unset."""

    signing_key_source: str = "none"
    """Non-secret provenance label: ``first_seen_env``, ``moderation_audit_env``,
    or ``none``."""

    def build_signer(self) -> FirstSeenSigner | None:
        if not self.signing_key_hex:
            return None
        return FirstSeenSigner.from_seeds(
            self.signing_key_hex,
            owner_hmac_key_hex=self.owner_hmac_key_hex,
            previous_public_keys_hex=self.previous_public_keys_hex,
        )

    def published_public_keys_hex(self) -> list[str]:
        """Public Ed25519 keys trusted for verifying checkpoints and entries."""
        keys: list[str] = []
        if self.signing_key_hex:
            try:
                signer = self.build_signer()
            except ValueError:
                signer = None
            if signer is not None:
                return signer.published_public_keys_hex()
        for item in self.previous_public_keys_hex:
            cleaned = item.strip().lower()
            if cleaned and cleaned not in keys:
                keys.append(cleaned)
        return keys


@dataclass(frozen=True)
class ApiServerConfig:
    """Resolved configuration for the API server process.

    Composition over flattening: ``postgres``, ``chain``, ``pricing``,
    and ``storage`` carry their own typed dataclasses so the same
    sub-configs feed validator daemon + smoke scripts unchanged.
    """

    host: str
    """Interface to bind. ``0.0.0.0`` for compose / cloud, ``127.0.0.1`` locally."""

    port: int
    """TCP port. Defaults to 8000; Pylon shifts to 8001 in compose."""

    log_level: str
    """Root logger level. One of the stdlib level names (``DEBUG``, ``INFO``,
    ``WARNING``, ``ERROR``, ``CRITICAL``)."""

    commit_hash: str
    """Git revision the process was built from, or ``"unknown"`` outside a checkout.

    Resolved by :mod:`ditto.api_server.__main__` via ``git rev-parse HEAD``
    before the FastAPI app is built, so :func:`create_api_server` can stash
    it on ``app.state.commit_hash`` for the ``/health`` endpoint.
    """

    upload_payment_address: str
    """Ditto-controlled SS58 receive address for upload fees
    (``DITTO_UPLOAD_PAYMENT_ADDRESS``). Required at boot."""

    postgres: PostgresConfig
    """Connection parameters for the platform database."""

    chain: ChainConfig
    """Pylon + subtensor settings for chain reads."""

    pricing: PricingConfig
    """CoinGecko oracle + upload-fee parameters."""

    storage: StorageConfig
    """S3-compatible object store parameters for uploaded tarballs."""

    embedding: EmbeddingConfig
    """Code-embedding client parameters. Disabled by default (no
    ``CODE_EMBEDDER_URL``), so the platform runs unchanged until an operator points
    it at a self-hosted TEI service."""

    data_pipeline: DataPipelineConfig
    """Generate-service client parameters. Disabled by default (no
    ``DATA_PIPELINE_URL``); when set, the platform generates one dataset per
    submission at job-ready and pins (seed, dataset_sha256, run_size) on the
    agent."""

    screener_auth: ScreenerAuthConfig
    """Dedicated signer and bearer token for the platform-operated screener."""

    validator_names: ValidatorNamesConfig
    """Optional, background-only Taostats display-name decoration."""

    validator_compatibility: ValidatorCompatibilityConfig
    """Validator release and heartbeat requirements for scoring tickets."""

    treasury_shadow_policy: TreasuryEmissionPolicy | None = None
    """Optional public proposal for finalized shadow observation, never funding."""

    treasury_shadow_approval: TreasuryPolicyApproval | None = None
    treasury_approved_policy_digest: str | None = None
    treasury_approved_collector_policy_digest: str | None = None
    """Optional offline proposal proof and immutable public digest; no funding."""
    treasury_weight_enforcement: bool = False
    """Explicit deploy opt-in; signed complete fleet and epoch proof still required."""

    private_preparation: PrivatePreparationConfig = field(
        default_factory=PrivatePreparationConfig
    )

    inference_proxy: InferenceProxyConfig = field(
        default_factory=lambda: InferenceProxyConfig(
            enabled=False,
            required=False,
            public_base_url="http://localhost:8000",
            openrouter_api_key=None,
            perplexity_api_key=None,
            upstream_url="https://openrouter.ai/api/v1/chat/completions",
            allowed_models=(
                "qwen/qwen3-32b",
                "openai/gpt-oss-20b",
                "z-ai/glm-5.3-flash",
            ),
            provider="nebius",
            routing_mode="aggregate_throughput",
            request_budget=DEFAULT_CHAT_REQUEST_BUDGET,
            token_budget=DEFAULT_CHAT_TOKEN_BUDGET,
            embedding_upstream_url="https://openrouter.ai/api/v1/embeddings",
            embedding_fallback_url="https://api.perplexity.ai/v1/embeddings",
            embedding_model="perplexity/pplx-embed-v1-0.6b",
            embedding_profile="dittobench-v7-openrouter-pplx-embed-v1-0.6b-768-v1",
            embedding_provider="Perplexity",
            embedding_dimensions=768,
            embedding_request_budget=100_000,
            embedding_token_budget=1_000_000_000,
            embedding_per_ticket_concurrency=(DEFAULT_EMBEDDING_PER_TICKET_CONCURRENCY),
            embedding_per_validator_concurrency=(
                DEFAULT_EMBEDDING_PER_VALIDATOR_CONCURRENCY
            ),
            embedding_global_concurrency=DEFAULT_EMBEDDING_GLOBAL_CONCURRENCY,
            embedding_per_ticket_requests_per_minute=10_000,
            embedding_per_validator_requests_per_minute=40_000,
            embedding_global_requests_per_minute=100_000,
            embedding_request_body_bytes=1 << 20,
            embedding_response_body_bytes=16 << 20,
            per_ticket_concurrency=DEFAULT_CHAT_PER_TICKET_CONCURRENCY,
            per_validator_concurrency=DEFAULT_CHAT_PER_VALIDATOR_CONCURRENCY,
            global_concurrency=DEFAULT_CHAT_GLOBAL_CONCURRENCY,
            per_ticket_requests_per_minute=1920,
            per_validator_requests_per_minute=7680,
            global_requests_per_minute=23040,
            request_body_bytes=4 << 20,
            response_body_bytes=2 << 20,
            timeout_seconds=90.0,
            max_output_tokens=32_768,
        )
    )
    """Dark-launchable, platform-owned ticket inference proxy."""

    admin_api_token: str | None = None
    """Legacy shared bearer token for private Backroom/operator admin endpoints."""

    admin_legacy_bearer_enabled: bool = True
    """Accept ``admin_api_token`` during rolling rollout; set false to retire it."""

    admin_signing_keys: Mapping[str, str] = field(default_factory=dict)
    """Active HMAC-SHA256 signing keys (``kid -> secret``) for short-lived
    actor-bound ``ditto-admin-v1`` tokens (``DITTO_ADMIN_SIGNING_KEYS`` /
    ``DITTO_ADMIN_SIGNING_KEY``)."""

    admin_signed_token_max_ttl_seconds: int = DEFAULT_ADMIN_SIGNED_TOKEN_MAX_TTL_SECONDS
    """Maximum lifetime ``(exp - iat)`` accepted for signed admin tokens
    (``DITTO_ADMIN_SIGNED_TOKEN_MAX_TTL_SECONDS``)."""

    admin_operator_tokens: tuple[AdminOperatorToken, ...] = ()
    """Per-operator named bearer credentials with optional expiry
    (``DITTO_ADMIN_OPERATOR_TOKENS``)."""

    admin_allowed_cidrs: tuple[IPv4Network | IPv6Network, ...] = ()
    """Optional IPv4/IPv6 CIDR allowlist enforced on ``/admin/*`` before token
    validation (``DITTO_ADMIN_ALLOWED_CIDRS``)."""

    mac_compute_reporter_token: str | None = None
    """Bearer token (>= 32 characters) that lets Ditto's Compute Router report Mac
    job results, and nothing else. Unset leaves the reporting endpoint off."""

    cathedral_eval_worker_token: str | None = None
    """Bearer token the Cathedral eval worker presents to lease, submit results
    and report infra failures (docs/design/cathedral-eval-offload.md). Unset
    disables the worker endpoints (503)."""

    generator_scorer_token: str | None = None
    """Bearer token the trusted generator-competition scorer presents to lease
    packs and post panel results. Unset disables the scorer endpoints (503)."""

    model_context_scorer_token: str | None = None
    """Bearer token the trusted CPM (model_context) scorer presents to lease
    runs and post results (``DITTO_MODEL_CONTEXT_SCORER_TOKEN``). Unset
    disables the scorer endpoints (503). Never logged."""

    model_training_scorer_token: str | None = None
    """Bearer token the trusted model_training GPU trainer/scorer presents to
    lease runs and post results (``DITTO_MODEL_TRAINING_SCORER_TOKEN``). Unset
    disables the scorer endpoints (503). Never logged."""

    model_training_credits: DittoTrainingCreditsConfig = field(
        default_factory=DittoTrainingCreditsConfig
    )
    """Live Ditto Credits admission fee billing adapter for model_training
    (off by default; fails closed when unconfigured)."""

    ditto_link: DittoLinkConfig = field(
        default_factory=lambda: DittoLinkConfig(
            enabled=False,
            issuer="https://api.heyditto.ai",
            client_id=None,
            client_secret=None,
            redirect_url="",
            return_url="https://dittobench.ai/#/reviews",
        )
    )
    """Sign in with Ditto relying-party settings; disabled until configured."""

    github_link: GithubLinkConfig = field(default_factory=GithubLinkConfig)
    """Server-side GitHub OAuth; disabled until an identity-only app is configured."""

    alpha_airdrop_policy: str | None = None
    bounty_live_funding_enabled: bool = False
    """Allow publishing/claiming live-funded bounties with Finney chain fee
    verification and custody/manual-reconciled payouts
    (``DITTO_BOUNTY_LIVE_FUNDING_ENABLED``). Off by default until explicit
    operator authorization."""

    bounty_award_funding_coldkey: str | None = None
    """Configured SS58 coldkey (or proxy ``real``) expected as the source of
    live bounty award transfers (``DITTO_BOUNTY_AWARD_FUNDING_COLDKEY``).
    Refunds verify against each revision's ``fee_escrow_coldkey``; awards
    verify against this coldkey and fail closed when unset."""

    bounty_credits: DittoBountyCreditsConfig = field(
        default_factory=DittoBountyCreditsConfig
    )
    """Live Ditto credits bounty payout adapter settings (off by default).
    Controlled by ``DITTO_BOUNTY_CREDITS_ENABLED``,
    ``DITTO_BOUNTY_CREDITS_GRANT_URL``, and ``DITTO_BOUNTY_CREDITS_API_TOKEN``;
    fails closed on dispatch when credentials or URL are unconfigured."""

    dashboard_enabled: bool = True
    """Serve the public dashboard SPA (``dashboard/index.html``) at ``/``.

    On by default so the platform doubles as the transparency front door
    (same-origin with the public read API — no CORS / separate host needed).
    Set ``DITTO_DASHBOARD_ENABLED=false`` to run headless (API only)."""

    dashboard_wandb_url: str = "https://wandb.ai/"
    """Public wandb project URL injected into the served dashboard's
    ``ditto:wandb-url`` meta tag (``DITTO_DASHBOARD_WANDB_URL``), e.g.
    ``https://wandb.ai/<entity>/ditto-sn118``. The committed HTML ships a bare
    default so the link still resolves before the project exists."""

    top5_backoff_base: int = 2
    """Base interval, in tempos (1 tempo = 360 blocks ≈ 72 min), between top-5
    shared-seed rescore rounds while the champion's reign is fresh
    (``TOP5_RESCORE_BACKOFF_BASE``). The gap grows as an exponential backoff over
    the reign -- ``min(base * 2**floor(reign_tempos / K), cap)`` -- so a fresh or
    contested king is rescored densely and a settled leader sparsely. Set ``0``
    to disable the lane entirely. Platform-authoritative (the subnet just retries
    and swallows not-due rejections), so this is not a cross-repo consensus knob;
    every validator still gets the same due decision because the platform is the
    single arbiter."""

    top5_backoff_doubling_tempos: int = 20
    """How many reign-tempos the interval holds at ``base`` before each doubling
    (``K`` in the backoff; ``TOP5_RESCORE_BACKOFF_K``). At the default ``20`` the
    densest rounds are front-loaded across the first ~20 tempos (~24 h), matching
    the king-source-reveal window (#277/#278) so the crown is hardened on the most
    shared seeds exactly as the code becomes public."""

    top5_backoff_cap: int = 8
    """Ceiling on the round interval in tempos (``TOP5_RESCORE_BACKOFF_CAP``). The
    backoff never reaches zero rate: a champion whose interval flatlines at the
    cap is itself the signal that the field has gone stagnant."""

    conversation_shadow_enabled: bool = False
    """Admit top-five Astra conversation assessments; never changes reward scores."""

    efficiency_bonus: EfficiencyBonusConfig = field(
        default_factory=EfficiencyBonusConfig
    )
    """Relative token-efficiency bonus knobs (bench_version >= 7); default-off."""

    source_review_queue_slo: SourceReviewQueueSloConfig = field(
        default_factory=SourceReviewQueueSloConfig
    )
    """Observability-only overdue thresholds for the ordinary source-review
    queue-age SLO (ditto-subnet#2042). The env parser ships defaults (SN-499)."""

    ath_review_queue_slo: AthReviewQueueSloConfig = field(
        default_factory=AthReviewQueueSloConfig
    )
    """Observability-only overdue thresholds for the ATH-hold and copy-review
    queue-age SLO (ditto-subnet#2042, slice 2). The env parser ships per-class
    defaults (SN-499)."""

    source_emission_confirmation_enabled: bool = True
    """Allow verified payout attribution to arm the embargo; collection stays on."""

    treasury_ledger_sampler_enabled: bool = True
    """Record one public Gamma collector reading per epoch (read-only chain state)."""

    public_rate_limit_per_minute: int = 0
    """Per-client-IP read-tier requests per minute on unauthenticated /
    wallet-signed routes (``DITTO_PUBLIC_RATE_LIMIT_PER_MINUTE``).
    ``0``, the default, disables the read tier (and leaves the middleware
    uninstalled when ``expensive_write_rate_limit_per_minute`` is also ``0``).
    See :mod:`ditto.api_server.middleware.public_rate_limit`."""

    expensive_write_rate_limit_per_minute: int = 0
    """Per-client-IP write-tier (``POST``/``PUT``/``PATCH``/``DELETE``)
    requests per minute on unauthenticated / wallet-signed expensive routes
    (``DITTO_EXPENSIVE_WRITE_RATE_LIMIT_PER_MINUTE``). ``0``, the default,
    derives a tighter write cap from ``public_rate_limit_per_minute`` when that
    read cap is positive, or leaves the limiter disabled when both are ``0``.
    See :mod:`ditto.api_server.middleware.public_rate_limit`."""

    public_read_max_in_flight: int = DEFAULT_PUBLIC_READ_MAX_IN_FLIGHT
    """Concurrent uncached anonymous ``GET`` reads under ``/api/v1/public/`` and
    ``/api/v1/generator/`` (``DITTO_PUBLIC_READ_MAX_IN_FLIGHT``). The applied
    cap is also held to half the database pool. ``0`` disables the gate. See
    :mod:`ditto.api_server.middleware.public_read_admission` (SN-531)."""

    public_read_queue_seconds: float = DEFAULT_PUBLIC_READ_QUEUE_SECONDS
    """How long a gated read may wait for a slot before it is answered ``503``
    (``DITTO_PUBLIC_READ_QUEUE_SECONDS``)."""

    request_body_max_bytes: int = DEFAULT_REQUEST_BODY_MAX_BYTES
    """Byte cap on any request body without a tighter route cap
    (``DITTO_REQUEST_BODY_MAX_BYTES``). See
    :mod:`ditto.api_server.middleware.request_body_limit`."""

    first_seen_log: FirstSeenLogConfig = field(default_factory=FirstSeenLogConfig)
    """Signed append-only first-seen commitment log knobs (SN-521); default-off."""

    popi_operator_proof_mode: Literal["record", "require"] = "record"
    """What a PoPI admin write without a verified Backroom operator proof does
    (``DITTO_POPI_OPERATOR_PROOF_MODE``). ``"record"`` accepts it and raises a
    watcher event; ``"require"`` also refuses it. Host setting only: an admin
    route could be used by the same caller the proof is there to stop."""
    transcript_auth_mode: Literal["enforce", "compat"] = "enforce"
    """Authentication posture for validator transcript PUT uploads
    (``DITTO_TRANSCRIPT_AUTH_MODE``). ``"enforce"`` (default) requires fresh
    signed ``X-Validator-Transcript-*`` proof headers and one-time nonce
    consumption before reading the body. ``"compat"`` is an emergency rollback
    toggle that allows completely unsigned legacy uploads while still strictly
    verifying any request that supplies any proof header."""

    heartbeat_require_nonce: bool = False
    """Reject validator and screener heartbeats missing a one-time nonce
    (``DITTO_HEARTBEAT_REQUIRE_NONCE``). Default off for rolling coexistence;
    flip true once the validator and screener fleets emit nonces."""


_VALID_LOG_LEVELS = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}

_TRUTHY = {"1", "true", "yes", "on"}


def parse_api_server_config_from_env(commit_hash: str) -> ApiServerConfig:
    """Build an :class:`ApiServerConfig` from ``API_*`` env vars plus
    the postgres + chain + pricing + storage sub-config parsers. Call
    :func:`check_config` after to validate ranges + set membership.

    Raises:
        ApiServerConfigError: When ``API_PORT`` is not parseable as int
            or ``DITTO_UPLOAD_PAYMENT_ADDRESS`` is unset.
    """
    host = os.environ.get("API_HOST", "0.0.0.0")
    raw_port = os.environ.get("API_PORT", "8000")
    log_level = os.environ.get("API_LOG_LEVEL", "INFO").upper()

    try:
        port = int(raw_port)
    except ValueError as e:
        raise ApiServerConfigError(
            f"API_PORT must be an integer, got {raw_port!r}"
        ) from e

    upload_payment_address = os.environ.get("DITTO_UPLOAD_PAYMENT_ADDRESS")
    if not upload_payment_address:
        raise ApiServerConfigError(
            "DITTO_UPLOAD_PAYMENT_ADDRESS must be set to a Ditto-controlled "
            "SS58 receive address"
        )
    if not _SS58_RE.fullmatch(upload_payment_address):
        raise ApiServerConfigError(
            "DITTO_UPLOAD_PAYMENT_ADDRESS does not look like an SS58 address; "
            "got a value that fails the base58 / length check"
        )

    dashboard_enabled = (
        os.environ.get("DITTO_DASHBOARD_ENABLED", "true").strip().lower() in _TRUTHY
    )
    dashboard_wandb_url = os.environ.get(
        "DITTO_DASHBOARD_WANDB_URL", "https://wandb.ai/"
    )
    screener_hotkey = os.environ.get("SCREENER_HOTKEY") or None
    screener_api_token = os.environ.get("SCREENER_API_TOKEN") or None
    screener_legacy_bearer_enabled = (
        os.environ.get("SCREENER_LEGACY_BEARER_ENABLED", "true").strip().lower()
        in _TRUTHY
    )
    screener_controller_api_token = (
        os.environ.get("SCREENER_CONTROLLER_API_TOKEN") or None
    )
    screener_capability_auth_mode_raw = (
        os.environ.get("SCREENER_CAPABILITY_AUTH_MODE", "compat").strip().lower()
    )
    if screener_capability_auth_mode_raw not in {"compat", "enforce"}:
        raise ApiServerConfigError(
            "SCREENER_CAPABILITY_AUTH_MODE must be 'compat' or 'enforce'"
        )
    screener_capability_auth_mode: Literal["compat", "enforce"] = (
        "enforce" if screener_capability_auth_mode_raw == "enforce" else "compat"
    )
    screener_capability_signing_key = (
        os.environ.get("SCREENER_CAPABILITY_SIGNING_KEY") or None
    )
    try:
        screener_bootstrap_ttl_seconds = int(
            os.environ.get("SCREENER_BOOTSTRAP_TTL_SECONDS", "600")
        )
        screener_node_token_ttl_seconds = int(
            os.environ.get("SCREENER_NODE_TOKEN_TTL_SECONDS", str(6 * 60 * 60))
        )
        screener_controller_lease_seconds = int(
            os.environ.get("SCREENER_CONTROLLER_LEASE_SECONDS", "180")
        )
        screener_node_reauth_max_dormancy_seconds = int(
            os.environ.get(
                "SCREENER_NODE_REAUTH_MAX_DORMANCY_SECONDS", str(30 * 24 * 60 * 60)
            )
        )
    except ValueError as error:
        raise ApiServerConfigError(
            "screener bootstrap, node token, controller lease, and node reauth "
            "durations must be integers"
        ) from error
    try:
        screener_capacity_event_retention_days = int(
            os.environ.get(
                "SCREENER_CAPACITY_EVENT_RETENTION_DAYS",
                str(DEFAULT_CAPACITY_EVENT_RETENTION_DAYS),
            )
        )
    except ValueError as error:
        raise ApiServerConfigError(
            "SCREENER_CAPACITY_EVENT_RETENTION_DAYS must be an integer"
        ) from error
    if screener_capacity_event_retention_days != 0 and (
        screener_capacity_event_retention_days < MIN_CAPACITY_EVENT_RETENTION_DAYS
    ):
        raise ApiServerConfigError(
            "SCREENER_CAPACITY_EVENT_RETENTION_DAYS must be 0 (keep all) or at "
            f"least {MIN_CAPACITY_EVENT_RETENTION_DAYS}"
        )
    minimum_validator_version = (
        os.environ.get("DITTO_MIN_VALIDATOR_SOFTWARE_VERSION", "0.7.0").strip() or None
    )
    require_source_free_screened_images = (
        os.environ.get("DITTO_VALIDATOR_REQUIRE_SOURCE_FREE_SCREENED_IMAGES", "false")
        .strip()
        .lower()
        in _TRUTHY
    )
    try:
        minimum_validator_protocol = int(
            os.environ.get("DITTO_MIN_VALIDATOR_PROTOCOL_VERSION", "4")
        )
        validator_heartbeat_max_age = int(
            os.environ.get("DITTO_VALIDATOR_HEARTBEAT_MAX_AGE_SECONDS", "300")
        )
    except ValueError as error:
        raise ApiServerConfigError(
            "validator compatibility protocol and heartbeat age must be integers"
        ) from error
    inference_enabled = (
        os.environ.get("DITTO_INFERENCE_PROXY_ENABLED", "false").strip().lower()
        in _TRUTHY
    )
    try:
        inference_proxy = InferenceProxyConfig(
            enabled=inference_enabled,
            required=(
                os.environ.get("DITTO_INFERENCE_PROXY_REQUIRED", "false")
                .strip()
                .lower()
                in _TRUTHY
            ),
            public_base_url=os.environ.get(
                "DITTO_INFERENCE_PUBLIC_BASE_URL", "http://localhost:8000"
            ).rstrip("/"),
            openrouter_api_key=os.environ.get("OPENROUTER_API_KEY") or None,
            perplexity_api_key=os.environ.get("PERPLEXITY_API_KEY") or None,
            upstream_url=os.environ.get(
                "DITTO_INFERENCE_UPSTREAM_URL",
                "https://openrouter.ai/api/v1/chat/completions",
            ),
            allowed_models=tuple(
                model.strip()
                for model in os.environ.get(
                    "DITTO_INFERENCE_ALLOWED_MODELS",
                    "qwen/qwen3-32b,openai/gpt-oss-20b,z-ai/glm-5.3-flash",
                ).split(",")
                if model.strip()
            ),
            provider=os.environ.get("DITTO_INFERENCE_PROVIDER", "nebius").strip(),
            routing_mode=os.environ.get(
                "DITTO_INFERENCE_ROUTING_MODE", "aggregate_throughput"
            ).strip(),
            request_budget=DEFAULT_CHAT_REQUEST_BUDGET,
            token_budget=DEFAULT_CHAT_TOKEN_BUDGET,
            embedding_upstream_url=os.environ.get(
                "DITTO_EMBEDDING_UPSTREAM_URL",
                "https://openrouter.ai/api/v1/embeddings",
            ),
            embedding_fallback_url=os.environ.get(
                "DITTO_EMBEDDING_FALLBACK_URL",
                "https://api.perplexity.ai/v1/embeddings",
            ),
            embedding_model=os.environ.get(
                "DITTO_EMBEDDING_MODEL", "perplexity/pplx-embed-v1-0.6b"
            ).strip(),
            embedding_profile=os.environ.get(
                "DITTO_EMBEDDING_PROFILE",
                "dittobench-v7-openrouter-pplx-embed-v1-0.6b-768-v1",
            ).strip(),
            embedding_provider=os.environ.get(
                "DITTO_EMBEDDING_PROVIDER", "Perplexity"
            ).strip(),
            embedding_dimensions=int(
                os.environ.get("DITTO_EMBEDDING_DIMENSIONS", "768")
            ),
            embedding_request_budget=int(
                os.environ.get("DITTO_EMBEDDING_REQUEST_BUDGET", "100000")
            ),
            embedding_token_budget=int(
                os.environ.get("DITTO_EMBEDDING_TOKEN_BUDGET", "1000000000")
            ),
            embedding_per_ticket_concurrency=(DEFAULT_EMBEDDING_PER_TICKET_CONCURRENCY),
            embedding_per_validator_concurrency=(
                DEFAULT_EMBEDDING_PER_VALIDATOR_CONCURRENCY
            ),
            embedding_global_concurrency=DEFAULT_EMBEDDING_GLOBAL_CONCURRENCY,
            embedding_per_ticket_requests_per_minute=int(
                os.environ.get("DITTO_EMBEDDING_TICKET_RPM", "10000")
            ),
            embedding_per_validator_requests_per_minute=int(
                os.environ.get("DITTO_EMBEDDING_VALIDATOR_RPM", "40000")
            ),
            embedding_global_requests_per_minute=int(
                os.environ.get("DITTO_EMBEDDING_GLOBAL_RPM", "100000")
            ),
            embedding_request_body_bytes=int(
                os.environ.get("DITTO_EMBEDDING_REQUEST_BODY_BYTES", str(1 << 20))
            ),
            embedding_response_body_bytes=int(
                os.environ.get("DITTO_EMBEDDING_RESPONSE_BODY_BYTES", str(16 << 20))
            ),
            per_ticket_concurrency=DEFAULT_CHAT_PER_TICKET_CONCURRENCY,
            per_validator_concurrency=DEFAULT_CHAT_PER_VALIDATOR_CONCURRENCY,
            global_concurrency=DEFAULT_CHAT_GLOBAL_CONCURRENCY,
            per_ticket_requests_per_minute=int(
                os.environ.get("DITTO_INFERENCE_TICKET_RPM", "1920")
            ),
            per_validator_requests_per_minute=int(
                os.environ.get("DITTO_INFERENCE_VALIDATOR_RPM", "7680")
            ),
            global_requests_per_minute=int(
                os.environ.get("DITTO_INFERENCE_GLOBAL_RPM", "23040")
            ),
            request_body_bytes=int(
                os.environ.get("DITTO_INFERENCE_REQUEST_BODY_BYTES", str(4 << 20))
            ),
            response_body_bytes=int(
                os.environ.get("DITTO_INFERENCE_RESPONSE_BODY_BYTES", str(2 << 20))
            ),
            timeout_seconds=float(
                os.environ.get("DITTO_INFERENCE_TIMEOUT_SECONDS", "90")
            ),
            max_output_tokens=int(
                os.environ.get("DITTO_INFERENCE_MAX_OUTPUT_TOKENS", "32768")
            ),
            discovery_url_template=os.environ.get(
                "DITTO_INFERENCE_DISCOVERY_URL_TEMPLATE",
                "https://openrouter.ai/api/v1/models/{model}/endpoints",
            ),
            discovery_interval_seconds=int(
                os.environ.get("DITTO_INFERENCE_DISCOVERY_INTERVAL_SECONDS", "300")
            ),
            route_speed_weight=float(
                os.environ.get("DITTO_INFERENCE_ROUTE_SPEED_WEIGHT", "0.65")
            ),
            route_cost_weight=float(
                os.environ.get("DITTO_INFERENCE_ROUTE_COST_WEIGHT", "0.25")
            ),
            route_exploration_weight=float(
                os.environ.get("DITTO_INFERENCE_ROUTE_EXPLORATION_WEIGHT", "0.10")
            ),
            route_ewma_alpha=float(
                os.environ.get("DITTO_INFERENCE_ROUTE_EWMA_ALPHA", "0.20")
            ),
            route_min_tool_accuracy=float(
                os.environ.get("DITTO_INFERENCE_ROUTE_MIN_TOOL_ACCURACY", "0.55")
            ),
            route_min_composite=float(
                os.environ.get("DITTO_INFERENCE_ROUTE_MIN_COMPOSITE", "0.15")
            ),
            route_min_calibration_samples=int(
                os.environ.get("DITTO_INFERENCE_ROUTE_MIN_CALIBRATION_SAMPLES", "60")
            ),
            route_exploration_ticket_budget=int(
                os.environ.get("DITTO_INFERENCE_ROUTE_EXPLORATION_TICKETS", "3")
            ),
            route_max_error_rate=float(
                os.environ.get("DITTO_INFERENCE_ROUTE_MAX_ERROR_RATE", "0.25")
            ),
            route_max_timeout_rate=float(
                os.environ.get("DITTO_INFERENCE_ROUTE_MAX_TIMEOUT_RATE", "0.15")
            ),
            route_cooldown_seconds=int(
                os.environ.get("DITTO_INFERENCE_ROUTE_COOLDOWN_SECONDS", "30")
            ),
            reviewed_calibration_manifest_sha256=(
                os.environ.get("DITTO_INFERENCE_REVIEWED_CALIBRATION_MANIFEST_SHA256")
                or None
            ),
        )
    except ValueError as error:
        raise ApiServerConfigError("inference proxy limits must be numeric") from error

    try:
        efficiency_bonus = EfficiencyBonusConfig(
            enabled=(
                os.environ.get("DITTO_EFFICIENCY_BONUS_ENABLED", "false")
                .strip()
                .lower()
                in _TRUTHY
            ),
            fold_enabled=(
                os.environ.get("DITTO_EFFICIENCY_BONUS_FOLD_ENABLED", "false")
                .strip()
                .lower()
                in _TRUTHY
            ),
            cap=float(os.environ.get("DITTO_EFFICIENCY_BONUS_CAP", "0.05")),
            deep_cap=float(os.environ.get("DITTO_EFFICIENCY_BONUS_DEEP_CAP", "0.10")),
            deep_frontier_ratio=float(
                os.environ.get("DITTO_EFFICIENCY_BONUS_DEEP_FRONTIER_RATIO", "0.5")
            ),
            factor_alpha=float(
                os.environ.get("DITTO_EFFICIENCY_BONUS_FACTOR_ALPHA", "0.25")
            ),
            minimum_factor=float(
                os.environ.get("DITTO_EFFICIENCY_BONUS_MINIMUM_FACTOR", "0.85")
            ),
            maximum_factor=float(
                os.environ.get("DITTO_EFFICIENCY_BONUS_MAXIMUM_FACTOR", "1.10")
            ),
            cohort_size=int(os.environ.get("DITTO_EFFICIENCY_BONUS_COHORT_SIZE", "25")),
            min_cohort=int(os.environ.get("DITTO_EFFICIENCY_BONUS_MIN_COHORT", "8")),
            epoch_hours=int(os.environ.get("DITTO_EFFICIENCY_BONUS_EPOCH_HOURS", "24")),
            quality_floor=float(
                os.environ.get("DITTO_EFFICIENCY_BONUS_QUALITY_FLOOR", "0")
            ),
            memory_floor=float(
                os.environ.get("DITTO_EFFICIENCY_BONUS_MEMORY_FLOOR", "0")
            ),
        )
    except ValueError as error:
        raise ApiServerConfigError("efficiency bonus knobs must be numeric") from error

    try:
        top5_backoff_base = int(os.environ.get("TOP5_RESCORE_BACKOFF_BASE", "2"))
        top5_backoff_doubling_tempos = int(
            os.environ.get("TOP5_RESCORE_BACKOFF_K", "20")
        )
        top5_backoff_cap = int(os.environ.get("TOP5_RESCORE_BACKOFF_CAP", "8"))
    except ValueError as error:
        raise ApiServerConfigError(
            "TOP5_RESCORE_BACKOFF_BASE / _K / _CAP must be integer tempos"
        ) from error
    if top5_backoff_base < 0:
        raise ApiServerConfigError("TOP5_RESCORE_BACKOFF_BASE must be non-negative")
    if top5_backoff_doubling_tempos < 1:
        raise ApiServerConfigError("TOP5_RESCORE_BACKOFF_K must be >= 1")
    if top5_backoff_cap < max(1, top5_backoff_base):
        raise ApiServerConfigError("TOP5_RESCORE_BACKOFF_CAP must be >= max(1, base)")

    try:
        public_rate_limit_per_minute = int(
            os.environ.get("DITTO_PUBLIC_RATE_LIMIT_PER_MINUTE", "0")
        )
    except ValueError as error:
        raise ApiServerConfigError(
            "DITTO_PUBLIC_RATE_LIMIT_PER_MINUTE must be an integer"
        ) from error
    if public_rate_limit_per_minute < 0:
        raise ApiServerConfigError(
            "DITTO_PUBLIC_RATE_LIMIT_PER_MINUTE must be non-negative (0 disables)"
        )

    try:
        expensive_write_rate_limit_per_minute = int(
            os.environ.get("DITTO_EXPENSIVE_WRITE_RATE_LIMIT_PER_MINUTE", "0")
        )
    except ValueError as error:
        raise ApiServerConfigError(
            "DITTO_EXPENSIVE_WRITE_RATE_LIMIT_PER_MINUTE must be an integer"
        ) from error
    if expensive_write_rate_limit_per_minute < 0:
        raise ApiServerConfigError(
            "DITTO_EXPENSIVE_WRITE_RATE_LIMIT_PER_MINUTE must be non-negative "
            "(0 uses read-derived default or disables)"
        )

    try:
        public_read_max_in_flight = int(
            os.environ.get(
                "DITTO_PUBLIC_READ_MAX_IN_FLIGHT",
                str(DEFAULT_PUBLIC_READ_MAX_IN_FLIGHT),
            )
        )
        public_read_queue_seconds = float(
            os.environ.get(
                "DITTO_PUBLIC_READ_QUEUE_SECONDS",
                str(DEFAULT_PUBLIC_READ_QUEUE_SECONDS),
            )
        )
    except ValueError as error:
        raise ApiServerConfigError(
            "DITTO_PUBLIC_READ_MAX_IN_FLIGHT must be an integer and "
            "DITTO_PUBLIC_READ_QUEUE_SECONDS a number"
        ) from error
    if public_read_max_in_flight < 0:
        raise ApiServerConfigError(
            "DITTO_PUBLIC_READ_MAX_IN_FLIGHT must be non-negative (0 disables)"
        )
    if not 0 <= public_read_queue_seconds <= 30:
        raise ApiServerConfigError(
            "DITTO_PUBLIC_READ_QUEUE_SECONDS must be between 0 and 30"
        )

    try:
        request_body_max_bytes = int(
            os.environ.get(
                "DITTO_REQUEST_BODY_MAX_BYTES", str(DEFAULT_REQUEST_BODY_MAX_BYTES)
            )
        )
    except ValueError as error:
        raise ApiServerConfigError(
            "DITTO_REQUEST_BODY_MAX_BYTES must be an integer"
        ) from error
    if request_body_max_bytes < MIN_REQUEST_BODY_MAX_BYTES:
        raise ApiServerConfigError(
            "DITTO_REQUEST_BODY_MAX_BYTES must be at least "
            f"{MIN_REQUEST_BODY_MAX_BYTES}"
        )

    raw_popi_operator_proof_mode = (
        os.environ.get("DITTO_POPI_OPERATOR_PROOF_MODE", "record").strip().lower()
    )
    if raw_popi_operator_proof_mode not in {"record", "require"}:
        raise ApiServerConfigError(
            "DITTO_POPI_OPERATOR_PROOF_MODE must be 'record' or 'require'"
        )
    popi_operator_proof_mode: Literal["record", "require"] = (
        "require" if raw_popi_operator_proof_mode == "require" else "record"
    )
    raw_transcript_auth_mode = (
        os.environ.get("DITTO_TRANSCRIPT_AUTH_MODE", "enforce").strip().lower()
    )
    if raw_transcript_auth_mode not in {"enforce", "compat"}:
        raise ApiServerConfigError(
            "DITTO_TRANSCRIPT_AUTH_MODE must be 'enforce' or 'compat'"
        )
    transcript_auth_mode: Literal["enforce", "compat"] = (
        "enforce" if raw_transcript_auth_mode == "enforce" else "compat"
    )

    treasury_policy = parse_treasury_shadow_policy()
    treasury_approval, treasury_approved_digest, collector_policy_digest = (
        parse_treasury_shadow_approval(treasury_policy)
    )
    treasury_mode = os.environ.get("DITTO_TREASURY_WEIGHT_ENFORCEMENT", "false")
    if treasury_mode not in {"true", "false"}:
        raise ApiServerConfigError("invalid treasury weight enforcement mode")
    if treasury_mode == "true" and treasury_approval is None:
        raise ApiServerConfigError(
            "treasury weight enforcement requires offline approval"
        )
    return ApiServerConfig(
        conversation_shadow_enabled=os.environ.get(
            "DITTO_CONVERSATION_SHADOW_ENABLED", "false"
        )
        .strip()
        .lower()
        in _TRUTHY,
        source_emission_confirmation_enabled=(
            os.environ.get("DITTO_SOURCE_EMISSION_CONFIRMATION_ENABLED", "true").lower()
            in _TRUTHY
        ),
        treasury_ledger_sampler_enabled=(
            os.environ.get("DITTO_TREASURY_LEDGER_SAMPLER_ENABLED", "true").lower()
            in _TRUTHY
        ),
        treasury_shadow_policy=treasury_policy,
        treasury_shadow_approval=treasury_approval,
        treasury_approved_policy_digest=treasury_approved_digest,
        treasury_approved_collector_policy_digest=collector_policy_digest,
        treasury_weight_enforcement=treasury_mode == "true",
        host=host,
        port=port,
        log_level=log_level,
        commit_hash=commit_hash,
        upload_payment_address=upload_payment_address,
        postgres=parse_postgres_config_from_env(),
        chain=parse_chain_config_from_env(),
        pricing=parse_pricing_config_from_env(),
        storage=parse_storage_config_from_env(),
        embedding=parse_embedding_config_from_env(),
        data_pipeline=parse_data_pipeline_config_from_env(),
        private_preparation=parse_private_preparation_config(),
        screener_auth=ScreenerAuthConfig(
            hotkey=screener_hotkey,
            api_token=screener_api_token,
            legacy_bearer_enabled=screener_legacy_bearer_enabled,
            controller_api_token=screener_controller_api_token,
            bootstrap_ttl_seconds=screener_bootstrap_ttl_seconds,
            node_token_ttl_seconds=screener_node_token_ttl_seconds,
            node_reauth_max_dormancy_seconds=screener_node_reauth_max_dormancy_seconds,
            controller_lease_seconds=screener_controller_lease_seconds,
            capacity_event_retention_days=screener_capacity_event_retention_days,
            capability_auth_mode=screener_capability_auth_mode,
            capability_signing_key=screener_capability_signing_key,
        ),
        validator_names=parse_validator_names_config_from_env(),
        validator_compatibility=ValidatorCompatibilityConfig(
            minimum_software_version=minimum_validator_version,
            minimum_protocol_version=minimum_validator_protocol,
            heartbeat_max_age_seconds=validator_heartbeat_max_age,
            require_source_free_screened_images=require_source_free_screened_images,
        ),
        inference_proxy=inference_proxy,
        admin_api_token=os.environ.get("DITTO_ADMIN_API_TOKEN") or None,
        admin_legacy_bearer_enabled=(
            os.environ.get("DITTO_ADMIN_LEGACY_BEARER_ENABLED", "true").strip().lower()
            in _TRUTHY
        ),
        admin_signing_keys=parse_admin_signing_keys_from_env(),
        admin_signed_token_max_ttl_seconds=parse_admin_signed_token_max_ttl_from_env(),
        admin_operator_tokens=parse_admin_operator_tokens_from_env(),
        admin_allowed_cidrs=parse_admin_allowed_cidrs_from_env(),
        generator_scorer_token=os.environ.get("DITTO_GENERATOR_SCORER_TOKEN") or None,
        mac_compute_reporter_token=(
            os.environ.get("DITTO_MAC_COMPUTE_REPORTER_TOKEN") or None
        ),
        cathedral_eval_worker_token=(
            os.environ.get("DITTO_CATHEDRAL_EVAL_WORKER_TOKEN") or None
        ),
        model_context_scorer_token=(
            os.environ.get("DITTO_MODEL_CONTEXT_SCORER_TOKEN") or None
        ),
        model_training_scorer_token=(
            os.environ.get("DITTO_MODEL_TRAINING_SCORER_TOKEN") or None
        ),
        model_training_credits=parse_model_training_credits_config_from_env(),
        ditto_link=parse_ditto_link_config_from_env(),
        github_link=parse_github_link_config_from_env(),
        alpha_airdrop_policy=os.environ.get("DITTO_ALPHA_AIRDROP_POLICY"),
        bounty_live_funding_enabled=(
            os.environ.get("DITTO_BOUNTY_LIVE_FUNDING_ENABLED", "false").strip().lower()
            in _TRUTHY
        ),
        bounty_award_funding_coldkey=(
            os.environ.get("DITTO_BOUNTY_AWARD_FUNDING_COLDKEY", "").strip() or None
        ),
        bounty_credits=parse_bounty_credits_config_from_env(),
        dashboard_enabled=dashboard_enabled,
        dashboard_wandb_url=dashboard_wandb_url,
        top5_backoff_base=top5_backoff_base,
        top5_backoff_doubling_tempos=top5_backoff_doubling_tempos,
        top5_backoff_cap=top5_backoff_cap,
        efficiency_bonus=efficiency_bonus,
        source_review_queue_slo=parse_source_review_queue_slo_config_from_env(),
        ath_review_queue_slo=parse_ath_review_queue_slo_config_from_env(),
        public_rate_limit_per_minute=public_rate_limit_per_minute,
        expensive_write_rate_limit_per_minute=expensive_write_rate_limit_per_minute,
        public_read_max_in_flight=public_read_max_in_flight,
        public_read_queue_seconds=public_read_queue_seconds,
        request_body_max_bytes=request_body_max_bytes,
        first_seen_log=parse_first_seen_log_config_from_env(),
        popi_operator_proof_mode=popi_operator_proof_mode,
        transcript_auth_mode=transcript_auth_mode,
        heartbeat_require_nonce=(
            os.environ.get("DITTO_HEARTBEAT_REQUIRE_NONCE", "false").strip().lower()
            in _TRUTHY
        ),
    )


def parse_treasury_shadow_policy() -> TreasuryEmissionPolicy | None:
    """Public known-field proposal only; absence performs no collector RPC reads."""
    raw = os.environ.get("DITTO_TREASURY_SHADOW_POLICY_JSON", "").strip()
    if not raw:
        return None
    if len(raw.encode()) > 8192:
        raise ApiServerConfigError("treasury shadow policy exceeds 8192 bytes")
    try:
        return TreasuryEmissionPolicy.model_validate_json(raw)
    except ValueError:
        # Do not echo arbitrary operator input into boot logs.
        raise ApiServerConfigError("invalid public treasury shadow policy") from None


def parse_treasury_shadow_approval(
    proposal: TreasuryEmissionPolicy | None,
) -> tuple[TreasuryPolicyApproval | None, str | None, str | None]:
    path = os.environ.get("DITTO_TREASURY_SHADOW_APPROVAL_FILE", "").strip()
    expected = os.environ.get("DITTO_TREASURY_APPROVED_POLICY_DIGEST", "").strip()
    collector_expected = os.environ.get(
        "DITTO_TREASURY_COLLECTOR_POLICY_DIGEST", ""
    ).strip()
    if not path and not expected and not collector_expected:
        return None, None, None
    if not path or not expected or not collector_expected or proposal is None:
        raise ApiServerConfigError(
            "treasury approval requires file, immutable digests and public proposal"
        )
    try:
        with Path(path).open("rb") as stream:
            raw = stream.read(8193)
        if len(raw) > 8192:
            raise ValueError("approval exceeds bound")
        approval = TreasuryPolicyApproval.model_validate_json(raw)
        verified = verify_policy_approval(
            approval,
            expected_policy_digest=expected,
            expected_collector_policy_digest=collector_expected,
            verify_signature=verify_public_signature,
        )
        if verified != proposal:
            raise ValueError("approval differs from observer proposal")
    except (OSError, ValueError):
        # Paths, arbitrary file contents and crypto errors do not enter boot logs.
        raise ApiServerConfigError(
            "invalid offline treasury proposal approval"
        ) from None
    return approval, expected, collector_expected


def parse_ditto_link_config_from_env() -> DittoLinkConfig:
    """``DITTO_LINK_*``: Sign in with Ditto as a relying party. Off by default."""
    enabled = os.environ.get("DITTO_LINK_ENABLED", "false").strip().lower() in _TRUTHY
    try:
        timeout_seconds = float(os.environ.get("DITTO_LINK_TIMEOUT_SECONDS", "10"))
    except ValueError as error:
        raise ApiServerConfigError(
            "DITTO_LINK_TIMEOUT_SECONDS must be numeric"
        ) from error
    return DittoLinkConfig(
        enabled=enabled,
        issuer=os.environ.get("DITTO_LINK_ISSUER", "https://api.heyditto.ai")
        .strip()
        .rstrip("/"),
        client_id=os.environ.get("DITTO_LINK_CLIENT_ID", "").strip() or None,
        client_secret=os.environ.get("DITTO_LINK_CLIENT_SECRET", "").strip() or None,
        redirect_url=os.environ.get("DITTO_LINK_REDIRECT_URL", "").strip(),
        return_url=os.environ.get(
            "DITTO_LINK_RETURN_URL", "https://dittobench.ai/#/reviews"
        ).strip(),
        scopes=os.environ.get("DITTO_LINK_SCOPES", "openid email").strip()
        or "openid email",
        allow_spend_scope=(
            os.environ.get("DITTO_LINK_ALLOW_SPEND_SCOPE", "false").strip().lower()
            in _TRUTHY
        ),
        timeout_seconds=timeout_seconds,
        callback_challenge_token=os.environ.get(
            "DITTO_CALLBACK_CHALLENGE_TOKEN", ""
        ).strip()
        or None,
    )


def check_ditto_link_config(config: DittoLinkConfig) -> None:
    if not config.enabled:
        return
    if not config.client_id or not config.client_secret:
        raise ApiServerConfigError(
            "DITTO_LINK_CLIENT_ID and DITTO_LINK_CLIENT_SECRET are required when "
            "DITTO_LINK_ENABLED is true"
        )
    for name, value in (
        ("DITTO_LINK_ISSUER", config.issuer),
        ("DITTO_LINK_REDIRECT_URL", config.redirect_url),
        ("DITTO_LINK_RETURN_URL", config.return_url),
    ):
        if not value.startswith("https://") and not value.startswith(
            "http://localhost"
        ):
            raise ApiServerConfigError(f"{name} must be an https URL")
    if not 1 <= config.timeout_seconds <= 60:
        raise ApiServerConfigError(
            "DITTO_LINK_TIMEOUT_SECONDS must be between 1 and 60"
        )


def parse_bounty_credits_config_from_env() -> DittoBountyCreditsConfig:
    """``DITTO_BOUNTY_CREDITS_*``: live Ditto credits bounty payouts. Off by default."""
    enabled = (
        os.environ.get("DITTO_BOUNTY_CREDITS_ENABLED", "false").strip().lower()
        in _TRUTHY
    )
    try:
        timeout_seconds = float(
            os.environ.get("DITTO_BOUNTY_CREDITS_TIMEOUT_SECONDS", "10")
        )
    except ValueError as error:
        raise ApiServerConfigError(
            "DITTO_BOUNTY_CREDITS_TIMEOUT_SECONDS must be numeric"
        ) from error
    grant_url = (
        os.environ.get("DITTO_BOUNTY_CREDITS_GRANT_URL", "").strip().rstrip("/") or None
    )
    api_token = os.environ.get("DITTO_BOUNTY_CREDITS_API_TOKEN", "").strip() or None
    return DittoBountyCreditsConfig(
        enabled=enabled,
        grant_url=grant_url,
        api_token=api_token,
        timeout_seconds=timeout_seconds,
    )


def parse_model_training_credits_config_from_env() -> DittoTrainingCreditsConfig:
    """``DITTO_MODEL_TRAINING_CREDITS_*``: live Ditto Credits admission fee billing."""
    enabled = (
        os.environ.get("DITTO_MODEL_TRAINING_CREDITS_ENABLED", "false").strip().lower()
        in _TRUTHY
    )
    try:
        timeout_seconds = float(
            os.environ.get("DITTO_MODEL_TRAINING_CREDITS_TIMEOUT_SECONDS", "10")
        )
    except ValueError as error:
        raise ApiServerConfigError(
            "DITTO_MODEL_TRAINING_CREDITS_TIMEOUT_SECONDS must be numeric"
        ) from error
    if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
        raise ApiServerConfigError(
            "DITTO_MODEL_TRAINING_CREDITS_TIMEOUT_SECONDS must be finite and positive"
        )
    charge_url = (
        os.environ.get("DITTO_MODEL_TRAINING_CREDITS_CHARGE_URL", "")
        .strip()
        .rstrip("/")
        or None
    )
    api_token = (
        os.environ.get("DITTO_MODEL_TRAINING_CREDITS_API_TOKEN", "").strip() or None
    )
    return DittoTrainingCreditsConfig(
        enabled=enabled,
        charge_url=charge_url,
        api_token=api_token,
        timeout_seconds=timeout_seconds,
    )


def check_bounty_credits_config(config: DittoBountyCreditsConfig) -> None:
    if config.grant_url is not None:
        try:
            parsed = urlparse(config.grant_url)
            local_http = parsed.scheme == "http" and parsed.hostname in {
                "localhost",
                "127.0.0.1",
                "::1",
            }
            allowed = bool(parsed.hostname) and (parsed.scheme == "https" or local_http)
        except ValueError:
            allowed = False
        if not allowed:
            raise ApiServerConfigError(
                "DITTO_BOUNTY_CREDITS_GRANT_URL must be an https URL"
            )
    if not 1 <= config.timeout_seconds <= 60:
        raise ApiServerConfigError(
            "DITTO_BOUNTY_CREDITS_TIMEOUT_SECONDS must be between 1 and 60"
        )


def check_config(config: ApiServerConfig) -> None:
    """Validate port range + log-level set membership.

    Raises:
        ApiServerConfigError: When ``port`` is outside ``1..65535`` or
            ``log_level`` is not a stdlib level name.
    """
    check_private_preparation_config(config.private_preparation)
    check_ditto_link_config(config.ditto_link)
    check_bounty_credits_config(config.bounty_credits)
    check_github_link_config(config.github_link)
    check_first_seen_log_config(config.first_seen_log)
    if not 1 <= config.port <= 65535:
        raise ApiServerConfigError(f"port out of range: {config.port}")
    if config.log_level not in _VALID_LOG_LEVELS:
        raise ApiServerConfigError(
            f"log_level must be one of {sorted(_VALID_LOG_LEVELS)}; "
            f"got {config.log_level!r}"
        )
    if config.public_rate_limit_per_minute < 0:
        raise ApiServerConfigError(
            "DITTO_PUBLIC_RATE_LIMIT_PER_MINUTE must be non-negative (0 disables)"
        )
    if config.expensive_write_rate_limit_per_minute < 0:
        raise ApiServerConfigError(
            "DITTO_EXPENSIVE_WRITE_RATE_LIMIT_PER_MINUTE must be non-negative "
            "(0 uses read-derived default or disables)"
        )
    if config.popi_operator_proof_mode not in {"record", "require"}:
        raise ApiServerConfigError(
            "DITTO_POPI_OPERATOR_PROOF_MODE must be 'record' or 'require'"
        )
    if config.transcript_auth_mode not in {"enforce", "compat"}:
        raise ApiServerConfigError(
            "DITTO_TRANSCRIPT_AUTH_MODE must be 'enforce' or 'compat'"
        )
    auth = config.screener_auth
    # The hotkey alone still attests Platform-finalized screens, so it may stand
    # without the shared bearer once that bearer is switched off.
    if (auth.hotkey is None) != (auth.api_token is None) and (
        auth.hotkey is None or auth.legacy_bearer_enabled
    ):
        raise ApiServerConfigError(
            "SCREENER_HOTKEY and SCREENER_API_TOKEN must be set together unless "
            "SCREENER_LEGACY_BEARER_ENABLED=false leaves SCREENER_HOTKEY alone"
        )
    if auth.hotkey is not None and not _SS58_RE.fullmatch(auth.hotkey):
        raise ApiServerConfigError("SCREENER_HOTKEY is not a valid SS58 address")
    if config.bounty_award_funding_coldkey is not None and not _SS58_RE.fullmatch(
        config.bounty_award_funding_coldkey
    ):
        raise ApiServerConfigError(
            "DITTO_BOUNTY_AWARD_FUNDING_COLDKEY is not a valid SS58 address"
        )
    if auth.api_token is not None and len(auth.api_token) < 32:
        raise ApiServerConfigError("SCREENER_API_TOKEN must be at least 32 characters")
    if auth.controller_api_token is not None and len(auth.controller_api_token) < 32:
        raise ApiServerConfigError(
            "SCREENER_CONTROLLER_API_TOKEN must be at least 32 characters"
        )
    if auth.capability_auth_mode not in {"compat", "enforce"}:
        raise ApiServerConfigError(
            "SCREENER_CAPABILITY_AUTH_MODE must be 'compat' or 'enforce'"
        )
    if (
        auth.capability_signing_key is not None
        and len(auth.capability_signing_key) < 32
    ):
        raise ApiServerConfigError(
            "SCREENER_CAPABILITY_SIGNING_KEY must be at least 32 characters"
        )
    if (
        auth.capability_auth_mode == "enforce"
        and auth.effective_capability_signing_key is None
    ):
        raise ApiServerConfigError(
            "SCREENER_CAPABILITY_AUTH_MODE=enforce requires "
            "SCREENER_CAPABILITY_SIGNING_KEY or SCREENER_CONTROLLER_API_TOKEN"
        )
    if not 60 <= auth.bootstrap_ttl_seconds <= 3600:
        raise ApiServerConfigError(
            "SCREENER_BOOTSTRAP_TTL_SECONDS must be between 60 and 3600"
        )
    if not 900 <= auth.node_token_ttl_seconds <= 86_400:
        raise ApiServerConfigError(
            "SCREENER_NODE_TOKEN_TTL_SECONDS must be between 900 and 86400"
        )
    if not 0 <= auth.node_reauth_max_dormancy_seconds <= 90 * 24 * 60 * 60:
        raise ApiServerConfigError(
            "SCREENER_NODE_REAUTH_MAX_DORMANCY_SECONDS must be between 0 and 7776000"
        )
    if not 60 <= auth.controller_lease_seconds <= 900:
        raise ApiServerConfigError(
            "SCREENER_CONTROLLER_LEASE_SECONDS must be between 60 and 900"
        )
    check_admin_auth_config(config)
    if (
        config.mac_compute_reporter_token is not None
        and len(config.mac_compute_reporter_token) < 32
    ):
        raise ApiServerConfigError(
            "DITTO_MAC_COMPUTE_REPORTER_TOKEN must be at least 32 characters"
        )
    if (
        config.cathedral_eval_worker_token is not None
        and len(config.cathedral_eval_worker_token) < 32
    ):
        raise ApiServerConfigError(
            "DITTO_CATHEDRAL_EVAL_WORKER_TOKEN must be at least 32 characters"
        )
    if (
        config.generator_scorer_token is not None
        and len(config.generator_scorer_token) < 32
    ):
        raise ApiServerConfigError(
            "DITTO_GENERATOR_SCORER_TOKEN must be at least 32 characters"
        )
    if (
        config.model_context_scorer_token is not None
        and len(config.model_context_scorer_token) < 32
    ):
        raise ApiServerConfigError(
            "DITTO_MODEL_CONTEXT_SCORER_TOKEN must be at least 32 characters"
        )
    if (
        config.model_training_scorer_token is not None
        and len(config.model_training_scorer_token) < 32
    ):
        raise ApiServerConfigError(
            "DITTO_MODEL_TRAINING_SCORER_TOKEN must be at least 32 characters"
        )
    names = config.validator_names
    if (names.url is None) != (names.api_key is None):
        raise ApiServerConfigError(
            "DITTO_TAOSTATS_VALIDATOR_NAMES_URL and DITTO_TAOSTATS_API_KEY "
            "must be set together"
        )
    if names.url is not None:
        parsed = urlparse(names.url)
        query = parse_qs(parsed.query)
        if (
            parsed.scheme != "https"
            or parsed.hostname != "api.taostats.io"
            or parsed.port not in {None, 443}
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path != "/api/dtao/validator/available/v1"
            or query.get("netuid") != ["118"]
        ):
            raise ApiServerConfigError(
                "DITTO_TAOSTATS_VALIDATOR_NAMES_URL must use the documented "
                "https://api.taostats.io/api/dtao/validator/available/v1"
                "?netuid=118 endpoint"
            )
    if not 0.1 <= names.timeout_seconds <= 5.0:
        raise ApiServerConfigError(
            "DITTO_TAOSTATS_TIMEOUT_SECONDS must be between 0.1 and 5"
        )
    if names.retry_seconds < 60:
        raise ApiServerConfigError("DITTO_TAOSTATS_RETRY_SECONDS must be at least 60")
    if names.refresh_seconds < names.retry_seconds:
        raise ApiServerConfigError(
            "DITTO_TAOSTATS_REFRESH_SECONDS must be at least the retry interval"
        )
    if names.max_stale_seconds < names.refresh_seconds:
        raise ApiServerConfigError(
            "DITTO_TAOSTATS_MAX_STALE_SECONDS must be at least the refresh interval"
        )
    compatibility = config.validator_compatibility
    if compatibility.minimum_protocol_version < 1:
        raise ApiServerConfigError(
            "DITTO_MIN_VALIDATOR_PROTOCOL_VERSION must be at least 1"
        )
    if compatibility.heartbeat_max_age_seconds < 30:
        raise ApiServerConfigError(
            "DITTO_VALIDATOR_HEARTBEAT_MAX_AGE_SECONDS must be at least 30"
        )
    if compatibility.minimum_software_version is not None and not re.fullmatch(
        r"\d+\.\d+\.\d+", compatibility.minimum_software_version
    ):
        raise ApiServerConfigError(
            "DITTO_MIN_VALIDATOR_SOFTWARE_VERSION must be a stable X.Y.Z release"
        )
    inference = config.inference_proxy
    if inference.routing_mode not in {"aggregate_throughput", "adaptive"}:
        raise ApiServerConfigError(
            "DITTO_INFERENCE_ROUTING_MODE must be aggregate_throughput or adaptive"
        )
    if inference.enabled and inference.openrouter_api_key is None:
        raise ApiServerConfigError(
            "OPENROUTER_API_KEY is required when the inference proxy is enabled"
        )
    if inference.required and not inference.enabled:
        raise ApiServerConfigError(
            "inference proxy must be enabled before it can be required"
        )
    if not inference.allowed_models or len(inference.allowed_models) > 4:
        raise ApiServerConfigError("inference model allowlist must contain 1-4 models")
    upstream = urlparse(inference.upstream_url)
    if (
        upstream.scheme != "https"
        or upstream.hostname != "openrouter.ai"
        or upstream.path != "/api/v1/chat/completions"
    ):
        raise ApiServerConfigError(
            "inference upstream must be OpenRouter chat completions"
        )
    embedding_upstream = urlparse(inference.embedding_upstream_url)
    if (
        embedding_upstream.scheme != "https"
        or embedding_upstream.hostname != "openrouter.ai"
        or embedding_upstream.path != "/api/v1/embeddings"
    ):
        raise ApiServerConfigError("embedding upstream must be OpenRouter embeddings")
    embedding_fallback = urlparse(inference.embedding_fallback_url)
    if (
        embedding_fallback.scheme != "https"
        or embedding_fallback.hostname != "api.perplexity.ai"
        or embedding_fallback.path != "/v1/embeddings"
    ):
        raise ApiServerConfigError("embedding fallback must be Perplexity embeddings")
    if (
        inference.embedding_model != "perplexity/pplx-embed-v1-0.6b"
        or inference.embedding_profile
        != "dittobench-v7-openrouter-pplx-embed-v1-0.6b-768-v1"
        or inference.embedding_provider != "Perplexity"
        or inference.embedding_dimensions != 768
    ):
        raise ApiServerConfigError("v7 embedding identity is not the reviewed contract")
    public_base = urlparse(inference.public_base_url)
    if public_base.scheme not in {"http", "https"} or not public_base.netloc:
        raise ApiServerConfigError("inference public base URL must be absolute")
    limits = (
        inference.request_budget,
        inference.token_budget,
        inference.per_ticket_concurrency,
        inference.per_validator_concurrency,
        inference.global_concurrency,
        inference.per_ticket_requests_per_minute,
        inference.per_validator_requests_per_minute,
        inference.global_requests_per_minute,
        inference.request_body_bytes,
        inference.response_body_bytes,
        inference.max_output_tokens,
        inference.embedding_request_budget,
        inference.embedding_token_budget,
        inference.embedding_per_ticket_concurrency,
        inference.embedding_per_validator_concurrency,
        inference.embedding_global_concurrency,
        inference.embedding_per_ticket_requests_per_minute,
        inference.embedding_per_validator_requests_per_minute,
        inference.embedding_global_requests_per_minute,
        inference.embedding_request_body_bytes,
        inference.embedding_response_body_bytes,
    )
    if any(value < 1 for value in limits):
        raise ApiServerConfigError("inference proxy limits must be positive")
    if inference.discovery_interval_seconds < 30:
        raise ApiServerConfigError(
            "inference provider discovery interval must be at least 30 seconds"
        )
    if "{model}" not in inference.discovery_url_template:
        raise ApiServerConfigError("inference discovery URL must contain {model}")
    discovery = urlparse(inference.discovery_url_template.replace("{model}", "model"))
    if discovery.scheme != "https" or discovery.hostname != "openrouter.ai":
        raise ApiServerConfigError("inference discovery must use OpenRouter HTTPS")
    route_weights = (
        inference.route_speed_weight,
        inference.route_cost_weight,
        inference.route_exploration_weight,
    )
    if any(weight < 0 for weight in route_weights) or sum(route_weights) <= 0:
        raise ApiServerConfigError(
            "inference route weights must be non-negative and non-zero"
        )
    if not 0 < inference.route_ewma_alpha <= 1:
        raise ApiServerConfigError("inference route EWMA alpha must be in (0, 1]")
    if not 0 <= inference.route_min_tool_accuracy <= 1:
        raise ApiServerConfigError(
            "inference route tool-accuracy floor must be in [0, 1]"
        )
    if not 0 <= inference.route_min_composite <= 1:
        raise ApiServerConfigError("inference route composite floor must be in [0, 1]")
    if inference.route_min_calibration_samples < 1:
        raise ApiServerConfigError(
            "inference route calibration sample floor must be positive"
        )
    if inference.route_exploration_ticket_budget < 0:
        raise ApiServerConfigError(
            "inference route exploration budget cannot be negative"
        )
    if not 0 <= inference.route_max_error_rate <= 1:
        raise ApiServerConfigError("inference route error ceiling must be in [0, 1]")
    if not 0 <= inference.route_max_timeout_rate <= 1:
        raise ApiServerConfigError("inference route timeout ceiling must be in [0, 1]")
    if inference.route_cooldown_seconds < 1:
        raise ApiServerConfigError("inference route cooldown must be positive")
    if inference.reviewed_calibration_manifest_sha256 is not None and not re.fullmatch(
        r"[0-9a-f]{64}", inference.reviewed_calibration_manifest_sha256
    ):
        raise ApiServerConfigError(
            "reviewed inference calibration manifest must be lowercase sha256"
        )
    if not (
        inference.per_ticket_concurrency
        <= inference.per_validator_concurrency
        <= inference.global_concurrency
        <= MAX_CHAT_CONCURRENCY
    ):
        raise ApiServerConfigError(
            "inference concurrency must be ordered ticket <= validator <= global "
            f"<= {MAX_CHAT_CONCURRENCY}"
        )
    if not (
        inference.embedding_per_ticket_concurrency
        <= inference.embedding_per_validator_concurrency
        <= inference.embedding_global_concurrency
        <= MAX_EMBEDDING_GLOBAL_CONCURRENCY
    ):
        raise ApiServerConfigError(
            "embedding concurrency must be ordered ticket <= validator <= global "
            f"<= {MAX_EMBEDDING_GLOBAL_CONCURRENCY}"
        )
    if not (
        inference.per_ticket_requests_per_minute
        <= inference.per_validator_requests_per_minute
        <= inference.global_requests_per_minute
        <= 100_000
    ):
        raise ApiServerConfigError(
            "inference request rates must be ordered ticket <= validator <= global"
        )
    if not (
        inference.embedding_per_ticket_requests_per_minute
        <= inference.embedding_per_validator_requests_per_minute
        <= inference.embedding_global_requests_per_minute
        <= 100_000
    ):
        raise ApiServerConfigError(
            "embedding request rates must be ordered ticket <= validator <= global"
        )
    # Imported rather than repeated: the boot bound and the operator board's
    # ceiling are the same bound, and a board that accepts a number the boot
    # check would have rejected is a board that bricks the next restart.
    if (
        inference.request_budget > MAX_CHAT_REQUEST_BUDGET
        or inference.token_budget > MAX_CHAT_TOKEN_BUDGET
        or inference.request_body_bytes > 8 << 20
        or inference.response_body_bytes > 8 << 20
        or inference.max_output_tokens > 65_536
    ):
        raise ApiServerConfigError("inference proxy limit exceeds its safety bound")
    if (
        inference.embedding_request_budget > 100_000
        or inference.embedding_token_budget > 1_000_000_000
        or inference.embedding_request_body_bytes > 1 << 20
        or inference.embedding_response_body_bytes > 16 << 20
    ):
        raise ApiServerConfigError("embedding proxy limit exceeds its safety bound")
    if not 1 <= inference.timeout_seconds <= 95:
        raise ApiServerConfigError("inference timeout must be between 1 and 95 seconds")
    efficiency = config.efficiency_bonus
    if efficiency.fold_enabled and not efficiency.enabled:
        raise ApiServerConfigError(
            "efficiency bonus must be enabled before its fold exposure can be"
        )
    if not 0.0 < efficiency.cap <= 0.10:
        raise ApiServerConfigError("DITTO_EFFICIENCY_BONUS_CAP must be in (0, 0.10]")
    if not efficiency.cap <= efficiency.deep_cap <= 0.10:
        raise ApiServerConfigError(
            "DITTO_EFFICIENCY_BONUS_DEEP_CAP must satisfy cap <= deep_cap <= 0.10"
        )
    if not 0.0 < efficiency.deep_frontier_ratio < 1.0:
        raise ApiServerConfigError(
            "DITTO_EFFICIENCY_BONUS_DEEP_FRONTIER_RATIO must be in (0, 1)"
        )
    if not 0.0 < efficiency.factor_alpha <= 1.0:
        raise ApiServerConfigError(
            "DITTO_EFFICIENCY_BONUS_FACTOR_ALPHA must be in (0, 1]"
        )
    if not 0.0 < efficiency.minimum_factor <= 1.0:
        raise ApiServerConfigError(
            "DITTO_EFFICIENCY_BONUS_MINIMUM_FACTOR must be in (0, 1]"
        )
    if not 1.0 <= efficiency.maximum_factor <= 100.0:
        raise ApiServerConfigError(
            "DITTO_EFFICIENCY_BONUS_MAXIMUM_FACTOR must be in [1, 100]"
        )
    if efficiency.minimum_factor > efficiency.maximum_factor:
        raise ApiServerConfigError(
            "DITTO_EFFICIENCY_BONUS_MINIMUM_FACTOR must not exceed "
            "DITTO_EFFICIENCY_BONUS_MAXIMUM_FACTOR"
        )
    if efficiency.min_cohort < 2:
        raise ApiServerConfigError(
            "DITTO_EFFICIENCY_BONUS_MIN_COHORT must be at least 2"
        )
    if efficiency.cohort_size < efficiency.min_cohort:
        raise ApiServerConfigError(
            "DITTO_EFFICIENCY_BONUS_COHORT_SIZE must be at least the minimum cohort"
        )
    if efficiency.epoch_hours < 1:
        raise ApiServerConfigError(
            "DITTO_EFFICIENCY_BONUS_EPOCH_HOURS must be at least 1"
        )
    if not 0.0 <= efficiency.quality_floor <= 1.0:
        raise ApiServerConfigError(
            "DITTO_EFFICIENCY_BONUS_QUALITY_FLOOR must be in [0, 1]"
        )
    if not 0.0 <= efficiency.memory_floor <= 1.0:
        raise ApiServerConfigError(
            "DITTO_EFFICIENCY_BONUS_MEMORY_FLOOR must be in [0, 1]"
        )


def parse_github_link_config_from_env() -> GithubLinkConfig:
    enabled = os.environ.get("GITHUB_LINK_ENABLED", "false").strip().lower() in _TRUTHY
    # A disabled feature's unused timeout never blocks startup.
    timeout = 10.0
    if enabled:
        try:
            timeout = float(
                os.environ.get("GITHUB_LINK_TIMEOUT_SECONDS", "").strip() or "10"
            )
        except ValueError as error:
            raise ApiServerConfigError(
                "GITHUB_LINK_TIMEOUT_SECONDS must be numeric"
            ) from error
    return GithubLinkConfig(
        enabled=enabled,
        client_id=os.environ.get("GITHUB_LINK_CLIENT_ID", "").strip() or None,
        client_secret=os.environ.get("GITHUB_LINK_CLIENT_SECRET", "").strip() or None,
        redirect_url=os.environ.get("GITHUB_LINK_REDIRECT_URL", "").strip(),
        timeout_seconds=timeout,
    )


def check_github_link_config(config: GithubLinkConfig) -> None:
    if not config.enabled:
        return
    from urllib.parse import urlsplit

    try:
        parts = urlsplit(config.redirect_url)
        _ = parts.port  # urlsplit defers numeric/range validation until access.
        valid_origin = parts.scheme == "https" or (
            parts.scheme == "http"
            and parts.hostname in ("localhost", "127.0.0.1", "::1")
        )
        valid_path = parts.path == "/api/v1/miner-auth/github/callback"
        invalid_extra = bool(
            parts.username or parts.password or parts.query or parts.fragment
        )
        # Requests compare Origin with this value; an IDNA-invalid host must
        # fail startup rather than every consent request.
        _ = config.origin
    except (ValueError, UnicodeError):
        raise ApiServerConfigError("GITHUB_LINK_REDIRECT_URL is invalid") from None
    if not config.client_id or not config.client_secret:
        raise ApiServerConfigError(
            "GITHUB_LINK_CLIENT_ID and GITHUB_LINK_CLIENT_SECRET are required "
            "when linking is enabled"
        )
    if not parts.hostname or not valid_origin or not valid_path or invalid_extra:
        raise ApiServerConfigError(
            "GITHUB_LINK_REDIRECT_URL must be the HTTPS callback (HTTP is "
            "allowed only on loopback)"
        )
    if not 1 <= config.timeout_seconds <= 60:
        raise ApiServerConfigError(
            "GITHUB_LINK_TIMEOUT_SECONDS must be between 1 and 60"
        )


def parse_first_seen_log_config_from_env() -> FirstSeenLogConfig:
    """Parse ``DITTO_FIRST_SEEN_*`` env knobs (all flags default OFF).

    Reuses ``DITTO_FIRST_SEEN_LOG_SIGNING_KEY`` when set, otherwise falls back
    to Platform's existing ``DITTO_MODERATION_AUDIT_SIGNING_KEY`` Ed25519 seed
    with strict domain separation so no new secret infrastructure is required.
    """
    enabled = (
        os.environ.get("DITTO_FIRST_SEEN_LOG_ENABLED", "false").strip().lower()
        in _TRUTHY
    )
    authority_enabled = (
        os.environ.get("DITTO_FIRST_SEEN_AUTHORITY_ENABLED", "false").strip().lower()
        in _TRUTHY
    )
    first_seen_chain_anchor = (
        os.environ.get("DITTO_FIRST_SEEN_CHAIN_ANCHOR", "false").strip().lower()
        in _TRUTHY
    )
    raw_interval = os.environ.get(
        "DITTO_FIRST_SEEN_CHECKPOINT_INTERVAL_SECONDS",
        str(DEFAULT_FIRST_SEEN_CHECKPOINT_INTERVAL_SECONDS),
    ).strip()
    try:
        checkpoint_interval_seconds = int(raw_interval)
    except ValueError as error:
        raise ApiServerConfigError(
            "DITTO_FIRST_SEEN_CHECKPOINT_INTERVAL_SECONDS must be an integer"
        ) from error

    dedicated_key = os.environ.get("DITTO_FIRST_SEEN_LOG_SIGNING_KEY", "").strip()
    moderation_key = os.environ.get("DITTO_MODERATION_AUDIT_SIGNING_KEY", "").strip()
    if dedicated_key:
        signing_key_hex: str | None = dedicated_key
        signing_key_source = "first_seen_env"
        raw_prev = os.environ.get("DITTO_FIRST_SEEN_LOG_PREVIOUS_PUBLIC_KEYS", "")
    elif moderation_key:
        signing_key_hex = moderation_key
        signing_key_source = "moderation_audit_env"
        raw_prev = os.environ.get(
            "DITTO_FIRST_SEEN_LOG_PREVIOUS_PUBLIC_KEYS",
            os.environ.get("DITTO_MODERATION_AUDIT_PREVIOUS_PUBLIC_KEYS", ""),
        )
    else:
        signing_key_hex = None
        signing_key_source = "none"
        raw_prev = os.environ.get("DITTO_FIRST_SEEN_LOG_PREVIOUS_PUBLIC_KEYS", "")

    previous_public_keys_hex = tuple(
        item.strip().lower() for item in raw_prev.split(",") if item.strip()
    )
    owner_hmac_key_hex = (
        os.environ.get("DITTO_FIRST_SEEN_LOG_OWNER_HMAC_KEY", "").strip() or None
    )
    return FirstSeenLogConfig(
        enabled=enabled,
        authority_enabled=authority_enabled,
        first_seen_chain_anchor=first_seen_chain_anchor,
        checkpoint_interval_seconds=checkpoint_interval_seconds,
        signing_key_hex=signing_key_hex,
        previous_public_keys_hex=previous_public_keys_hex,
        owner_hmac_key_hex=owner_hmac_key_hex,
        signing_key_source=signing_key_source,
    )


def check_first_seen_log_config(config: FirstSeenLogConfig) -> None:
    if config.checkpoint_interval_seconds < MIN_FIRST_SEEN_CHECKPOINT_INTERVAL_SECONDS:
        raise ApiServerConfigError(
            "DITTO_FIRST_SEEN_CHECKPOINT_INTERVAL_SECONDS must be at least "
            f"{MIN_FIRST_SEEN_CHECKPOINT_INTERVAL_SECONDS}"
        )
    if config.signing_key_hex:
        try:
            parse_ed25519_seed(config.signing_key_hex)
        except ValueError:
            raise ApiServerConfigError(
                "first-seen signing key must be a 32-byte (64-hex) Ed25519 seed"
            ) from None
    if config.owner_hmac_key_hex is not None:
        try:
            raw_hmac = bytes.fromhex(config.owner_hmac_key_hex)
        except ValueError:
            raise ApiServerConfigError(
                "DITTO_FIRST_SEEN_LOG_OWNER_HMAC_KEY must be 64 hex characters"
            ) from None
        if len(raw_hmac) != 32:
            raise ApiServerConfigError(
                "DITTO_FIRST_SEEN_LOG_OWNER_HMAC_KEY must be 32 bytes (64 hex)"
            )
    for key_hex in config.previous_public_keys_hex:
        try:
            parse_ed25519_public_key(key_hex)
        except ValueError:
            raise ApiServerConfigError(
                "first-seen previous public keys must be 32-byte (64-hex) Ed25519 keys"
            ) from None
    if not config.enabled:
        return
    if not config.signing_key_hex:
        raise ApiServerConfigError(
            "DITTO_FIRST_SEEN_LOG_ENABLED=true requires either "
            "DITTO_FIRST_SEEN_LOG_SIGNING_KEY or DITTO_MODERATION_AUDIT_SIGNING_KEY"
        )
