"""FastAPI app factory.

Per-test instantiation (no module-level ``app =`` global) keeps
``dependency_overrides`` isolated across tests.
"""

from __future__ import annotations

import html
import logging
import os
import re
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import replace
from pathlib import Path

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response

import ditto
from ditto.api_server.admin_auth import is_valid_admin_authorization
from ditto.api_server.bounty_claims import SimulatedBountyFeeVerifier
from ditto.api_server.bounty_deadlines import BountyDeadlineSweeper
from ditto.api_server.bounty_settlement import SimulatedTransferExecutor
from ditto.api_server.burn_settings import BurnSettingsResolver
from ditto.api_server.clean_board import CleanBoardSettingsResolver
from ditto.api_server.competition_improvement_job import CompetitionImprovementJob
from ditto.api_server.config import (
    ApiServerConfig,
    parse_api_server_config_from_env,
)
from ditto.api_server.confirmation_profile_installation import (
    installed_confirmation_verification_profiles,
)
from ditto.api_server.continual_retest_settings import ContinualRetestSettingsResolver
from ditto.api_server.copy_hold_court import CopyHoldCourt
from ditto.api_server.dashboard_seo import (
    CRAWLABLE_PAGE_PATHS,
    DOC_CACHE_CONTROL,
    HTML_CACHE_CONTROL,
    STATIC_DOC_CACHE_CONTROL,
    inject_live_seo,
    llms_full_txt,
    llms_txt,
    load_seo_snapshot,
    public_origin,
    public_page_redirect_location,
    robots_txt,
    sitemap_xml,
)
from ditto.api_server.datapipeline import create_generator
from ditto.api_server.ditto_link import DittoLinkClient
from ditto.api_server.dueling_slice_archive import DuelingSliceArchiver
from ditto.api_server.edge_lane import ObjectBytesCache
from ditto.api_server.edge_lane_settings import EdgeLaneSettingsResolver
from ditto.api_server.efficiency import EfficiencyStateMaterializer
from ditto.api_server.efficiency_settings import (
    DEFAULT_SETTINGS_TTL_SECONDS,
    EfficiencyBonusSettingsResolver,
)
from ditto.api_server.embedding import create_embedder
from ditto.api_server.emission_allocation import EmissionAllocationResolver
from ditto.api_server.emission_eligibility import EmissionEligibilityResolver
from ditto.api_server.endpoints import (
    admin_airdrops_router,
    admin_api_saturation_router,
    admin_artifact_release_settings_router,
    admin_ath_review_queue_slo_router,
    admin_ath_rulings_router,
    admin_attestation_router,
    admin_benchmark_rollout_router,
    admin_burn_settings_router,
    admin_claim_provenance_router,
    admin_clean_board_settings_router,
    admin_competition_improvement_router,
    admin_confirmation_bundles_router,
    admin_confirmation_score_voids_router,
    admin_confirmation_seed_anchors_router,
    admin_continual_retest_settings_router,
    admin_copy_court_router,
    admin_copy_review_router,
    admin_database_backup_router,
    admin_ditto_links_router,
    admin_dueling_router,
    admin_dueling_slice_archive_router,
    admin_edge_lane_settings_router,
    admin_efficiency_bonus_settings_router,
    admin_emission_allocation_router,
    admin_emission_eligibility_router,
    admin_first_seen_router,
    admin_gamma_route_router,
    admin_generator_competition_router,
    admin_generator_rounds_router,
    admin_generator_single_pass_router,
    admin_harness_memory_router,
    admin_hotkey_bans_router,
    admin_inference_admission_router,
    admin_inference_concurrency_settings_router,
    admin_inference_observability_router,
    admin_inference_routes_router,
    admin_l2_report_canary_router,
    admin_leaderboard_router,
    admin_lease_revocations_router,
    admin_miner_fees_router,
    admin_model_context_router,
    admin_model_training_router,
    admin_outlier_escalation_router,
    admin_owner_router,
    admin_provider_outages_router,
    admin_quarantine_router,
    admin_queue_policy_settings_router,
    admin_quorum_integrity_router,
    admin_registration_freshness_router,
    admin_retirement_router,
    admin_scoring_lease_settings_router,
    admin_scoring_readiness_router,
    admin_screener_capacity_router,
    admin_screener_fanout_shadow_router,
    admin_screener_policy_activation_router,
    admin_screener_review_settings_router,
    admin_screening_infra_retry_router,
    admin_screening_review_cost_router,
    admin_source_review_queue_slo_router,
    admin_submission_deposit_address_router,
    admin_submission_fee_buyback_router,
    admin_submission_settings_router,
    admin_traces_router,
    admin_track_share_settings_router,
    admin_transcript_mirror_settings_router,
    admin_transform_audit_router,
    admin_treasury_quote_router,
    admin_treasury_receipts_router,
    admin_treasury_settings_router,
    admin_unreleased_copy_router,
    admin_upload_payments_router,
    admin_v13_private_generation_router,
    admin_v13_scorer_cohort_router,
    admin_validation_retry_router,
    admin_validator_capacity_router,
    admin_validator_request_outcomes_router,
    admin_validator_slot_settings_router,
    admin_validator_weights_router,
    admin_watcher_events_router,
    attestation_router,
    bounties_admin_router,
    bounties_claims_router,
    bounties_public_router,
    contributor_cla_router,
    ditto_callback_challenge_router,
    feedback_track_router,
    generator_router,
    generator_scorer_router,
    health_router,
    inference_router,
    metrics_router,
    miner_auth_router,
    miner_avatars_router,
    miner_ditto_link_router,
    miner_github_link_router,
    miner_mcp_router,
    miner_me_router,
    miner_seed_billing_router,
    model_context_router,
    model_context_scorer_router,
    model_training_router,
    model_training_scorer_router,
    name_claims_router,
    public_dueling_router,
    public_first_seen_router,
    public_router,
    public_submission_fee_buyback_router,
    retrieval_router,
    scoring_router,
    screener_l2_report_canary_router,
    screener_router,
    upload_router,
    validator_confirmation_router,
    validator_generator_round,
    validator_private_dataset,
    validator_router,
)
from ditto.api_server.endpoints import admin_edge_lane as admin_edge_lane_endpoints
from ditto.api_server.endpoints import (
    admin_readmissions as admin_readmissions_endpoints,
)
from ditto.api_server.endpoints import cathedral_eval as cathedral_eval_endpoints
from ditto.api_server.endpoints import edge as edge_endpoints
from ditto.api_server.endpoints import readmission as readmission_endpoints
from ditto.api_server.endpoints import screener as screener_endpoints
from ditto.api_server.endpoints import upload as upload_endpoints
from ditto.api_server.endpoints import validator as validator_endpoints
from ditto.api_server.endpoints.admin_benchmark_canary import (
    router as admin_benchmark_canary_router,
)
from ditto.api_server.endpoints.admin_cathedral_eval import (
    router as admin_cathedral_eval_router,
)
from ditto.api_server.endpoints.admin_conversation import (
    router as admin_conversation_router,
)
from ditto.api_server.endpoints.admin_edge_lane import router as admin_edge_lane_router
from ditto.api_server.endpoints.admin_mac_compute import (
    router as admin_mac_compute_router,
)
from ditto.api_server.endpoints.admin_operator_diagnostic import (
    router as admin_operator_diagnostic_router,
)
from ditto.api_server.endpoints.admin_popi import router as admin_popi_router
from ditto.api_server.endpoints.admin_popi_contributions import (
    public_router as public_popi_contributions_router,
)
from ditto.api_server.endpoints.admin_popi_contributions import (
    router as admin_popi_contributions_router,
)
from ditto.api_server.endpoints.admin_upload_credits import (
    router as admin_upload_credits_router,
)
from ditto.api_server.endpoints.edge import router as edge_router
from ditto.api_server.endpoints.mac_compute import router as mac_compute_router
from ditto.api_server.endpoints.public_popi import router as public_popi_router
from ditto.api_server.endpoints.screener_conversation import (
    router as screener_conversation_router,
)
from ditto.api_server.endpoints.v13_official_control import (
    router as admin_v13_official_control_router,
)
from ditto.api_server.endpoints.verification_replay import (
    admin_router as admin_verification_replay_router,
)
from ditto.api_server.endpoints.verification_replay import (
    screener_router as screener_verification_replay_router,
)
from ditto.api_server.errors import ApiServerConfigError, ApiServerLifespanError
from ditto.api_server.first_seen_publisher import FirstSeenCheckpointPublisher
from ditto.api_server.gc_tuning import apply_gc_tuning, parse_gc_tuning_from_env
from ditto.api_server.generator_round_reservation import (
    GeneratorRoundReservationResolver,
)
from ditto.api_server.generator_rounds import GeneratorRoundLoop
from ditto.api_server.github_link import GithubLinkClient
from ditto.api_server.inference_concurrency_settings import (
    InferenceConcurrencySettingsResolver,
)
from ditto.api_server.inference_routing import ProviderRouteRefresher
from ditto.api_server.ledger_pin import LedgerPinLoop, LedgerPinMaterializer
from ditto.api_server.middleware import (
    PublicCacheMiddleware,
    PublicRateLimitMiddleware,
    PublicReadAdmission,
    PublicReadAdmissionMiddleware,
    RequestBodyLimitMiddleware,
    RequestIDMiddleware,
    SizedGZipMiddleware,
    effective_public_read_limit,
    register_exception_handlers,
)
from ditto.api_server.middleware.public_cache import compute_etag, if_none_match
from ditto.api_server.middleware.public_read_admission import (
    CONTROL_PLANE_QUEUE_SECONDS,
    control_plane_read_limit,
)
from ditto.api_server.miner_avatar import MAX_AVATAR_BYTES
from ditto.api_server.model_context_competition import ModelContextLoop
from ditto.api_server.model_training_competition import (
    LiveCreditChargeExecutor,
    ModelTrainingLoop,
)
from ditto.api_server.no_store import NoStoreMiddleware
from ditto.api_server.outage_sweep import OutageVoidSweeper
from ditto.api_server.payment_verifier import create_payment_verifier
from ditto.api_server.pricing import create_price_oracle
from ditto.api_server.queue_policy_settings import QueuePolicySettingsResolver
from ditto.api_server.runtime_profiles import RuntimeProfileStore
from ditto.api_server.scoring_lease_settings import ScoringLeaseSettingsResolver
from ditto.api_server.screener_capacity_event_janitor import (
    ScreenerCapacityEventJanitor,
)
from ditto.api_server.screener_policy_activation import (
    ScreenerPolicyActivationResolver,
)
from ditto.api_server.source_emission_collector import SourceEmissionCollector
from ditto.api_server.storage import create_storage_client
from ditto.api_server.terminal_failure_sweep import TerminalFailureSweeper
from ditto.api_server.track_share_settings import TrackShareSettingsResolver
from ditto.api_server.unreleased_copy_sentinel import UnreleasedCopySentinel
from ditto.api_server.validator_names import create_validator_names
from ditto.api_server.validator_nonce_janitor import ValidatorNonceJanitor
from ditto.api_server.validator_slot_settings import ValidatorSlotSettingsResolver
from ditto.chain import create_chain_client
from ditto.db import create_db_engine, create_session_maker

logger = logging.getLogger(__name__)

# The dashboard SPA lives at the repo root (source checkout on the deployed VM)
# and is built with Vite (`npm run build` in dashboard/, done by update.sh at
# deploy time). It is not packaged into the wheel, so a missing build just
# disables the route.
_DASHBOARD_DIST = Path(__file__).resolve().parents[2] / "dashboard" / "dist"
_DASHBOARD_FILE = _DASHBOARD_DIST / "index.html"
_DASHBOARD_ASSETS = _DASHBOARD_DIST / "assets"
_WANDB_META_RE = re.compile(r'(<meta name="ditto:wandb-url" content=")[^"]*(")')


PLATFORM_ROLE = "platform"
RELAY_ROLE = "relay"


def _process_role() -> str:
    """Which subset of the API this process serves (``DITTO_ROLE``).

    The inference proxy and validator heartbeat ingest share one event loop in
    a single fork-mode uvicorn process. Proxy load therefore delays heartbeat
    ingest, which lets ``seen_at``/``benchmark_capacity`` go stale, which makes
    the platform force-expire live validator leases and destroy healthy
    in-flight benchmark runs. The proxy can kill the runs it is serving.

    ``relay`` mounts only ``/health``, ``/metrics``, and the inference plane, so
    it can be deployed as a separate process on its own host. That severs the
    shared loop -- which is the actual causal mechanism -- while keeping one
    codebase, one set of queries, one schema, and one migration history. There
    is no second implementation to keep byte-identical, because there is no
    second implementation.

    Unknown values fail boot rather than defaulting. Silently falling back to
    ``platform`` would mean a typo in the relay's environment quietly serves the
    full admin and upload surface from a host provisioned to be a proxy.
    """
    role = os.environ.get("DITTO_ROLE", PLATFORM_ROLE).strip().lower() or PLATFORM_ROLE
    if role not in {PLATFORM_ROLE, RELAY_ROLE}:
        raise ApiServerConfigError(
            f"DITTO_ROLE must be {PLATFORM_ROLE!r} or {RELAY_ROLE!r}, got {role!r}"
        )
    return role


def _platform_background_tasks_enabled() -> bool:
    """Keep singleton loops on the primary while a standby serves the same API."""
    value = os.environ.get("DITTO_PLATFORM_BACKGROUND_TASKS", "true").strip().lower()
    if value not in {"true", "false"}:
        raise ApiServerConfigError(
            "DITTO_PLATFORM_BACKGROUND_TASKS must be 'true' or 'false'"
        )
    return value == "true"


# Multipart framing around a file part: boundaries, part headers, and the small
# signed form fields that travel beside the tarball or avatar.
_UPLOAD_FORM_OVERHEAD_BYTES = 1 << 20
_AVATAR_FORM_OVERHEAD_BYTES = 64 << 10


def _request_body_route_limits() -> tuple[tuple[str, int], ...]:
    """Per-route body caps, each derived from the endpoint's own check.

    Every other route gets ``config.request_body_max_bytes``. A route listed
    here reads no more before it authenticates than its contract allows; the
    multipart routes leave room for framing so the endpoint's exact file-size
    check still answers a file just over its cap.
    """
    return (
        (
            r"/api/v1/upload/agent",
            upload_endpoints.MAX_TARBALL_SIZE_BYTES + _UPLOAD_FORM_OVERHEAD_BYTES,
        ),
        (r"/api/v1/miner-avatars", MAX_AVATAR_BYTES + _AVATAR_FORM_OVERHEAD_BYTES),
        (r"/api/v1/me/avatar", MAX_AVATAR_BYTES + _AVATAR_FORM_OVERHEAD_BYTES),
        (
            r"/api/v1/validator/agent/[^/]+/transcript/[^/]+",
            validator_endpoints.TRANSCRIPT_MAX_BYTES,
        ),
        (r"/api/v1/validator/heartbeat", validator_endpoints.HEARTBEAT_MAX_BYTES),
        (
            r"/api/v1/validator/receipt-diagnostics",
            validator_endpoints.RECEIPT_DIAGNOSTICS_MAX_BYTES,
        ),
        (
            r"/api/v1/validator/weight-submission-receipt",
            validator_endpoints.WEIGHT_RECEIPT_MAX_BYTES,
        ),
        (r"/api/v1/screener/heartbeat", screener_endpoints.HEARTBEAT_MAX_BYTES),
        # Ditto Edge node protocol (SN-481): small signed control documents,
        # and challenge answers of at most one 256 KiB range.
        (r"/api/v1/edge/challenges/[^/]+", edge_endpoints.ANSWER_MAX_BYTES),
        (
            r"/api/v1/edge/(?:nodes|nodes/me/leave|poll|ack)",
            edge_endpoints.CONTROL_MAX_BYTES,
        ),
        (r"/api/v1/admin/edge/objects", admin_edge_lane_endpoints.INGEST_MAX_BYTES),
        # Cathedral eval offload: one attested bundle (statement, per-case
        # results and Cathedral evidence), and small signed verdict reports.
        (
            r"/api/v1/cathedral-eval/leases/[^/]+/result",
            cathedral_eval_endpoints.RESULT_BODY_MAX_BYTES,
        ),
        (
            r"/api/v1/validator/cathedral-eval/verdicts",
            cathedral_eval_endpoints.VERDICTS_MAX_BYTES,
        ),
    )


def _efficiency_settings_ttl_seconds() -> float:
    """TTL for the hot-swappable efficiency-bonus policy read cache.

    ``DITTO_EFFICIENCY_BONUS_SETTINGS_TTL_SECONDS`` overrides the default; a
    malformed or negative value falls back to the default rather than failing
    boot (the setting only bounds propagation latency, never correctness).
    """
    raw = os.environ.get("DITTO_EFFICIENCY_BONUS_SETTINGS_TTL_SECONDS")
    if raw is None:
        return DEFAULT_SETTINGS_TTL_SECONDS
    try:
        value = float(raw)
    except ValueError:
        return DEFAULT_SETTINGS_TTL_SECONDS
    return value if value >= 0 else DEFAULT_SETTINGS_TTL_SECONDS


def _render_dashboard(wandb_url: str) -> str | None:
    """Read the dashboard SPA and inject the public wandb project URL.

    Returns ``None`` (route is skipped) when the file is absent — e.g. a
    packaged/wheel install or a checkout where ``dashboard/dist`` was never
    built (``npm run build``). The ``api-base`` meta is left empty on purpose
    so the SPA falls back to its same-origin ``/api/v1`` default when the
    platform serves it.
    """
    try:
        page = _DASHBOARD_FILE.read_text(encoding="utf-8")
    except OSError:
        return None
    return _WANDB_META_RE.sub(
        lambda m: m.group(1) + html.escape(wandb_url, quote=True) + m.group(2),
        page,
        count=1,
    )


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    config: ApiServerConfig = app.state.config
    run_background_tasks = (
        _process_role() == PLATFORM_ROLE and _platform_background_tasks_enabled()
    )
    async with AsyncExitStack() as stack:
        try:
            engine = create_db_engine(config.postgres)
            stack.push_async_callback(engine.dispose)
            app.state.engine = engine
            app.state.session_maker = create_session_maker(engine)
            # Lease transactions hold ordinary pool connections. Preparation
            # commits independently and must not wait for that same pool when
            # every request already owns one of its connections.
            app.state.private_preparation_sessions = None
            if config.private_preparation.profile_sha256 is not None:
                preparation_engine = create_db_engine(
                    replace(config.postgres, pool_min_size=1, pool_max_size=2),
                    pool_name="preparation",
                )
                stack.push_async_callback(preparation_engine.dispose)
                app.state.private_preparation_sessions = create_session_maker(
                    preparation_engine
                )

            chain = await stack.enter_async_context(create_chain_client(config.chain))
            app.state.chain = chain

            price_oracle = create_price_oracle(config.pricing)
            stack.push_async_callback(price_oracle.aclose)
            app.state.price_oracle = price_oracle

            payment_verifier = create_payment_verifier(
                chain=chain,
                oracle=price_oracle,
                send_address=config.upload_payment_address,
            )
            app.state.payment_verifier = payment_verifier

            storage = await stack.enter_async_context(
                create_storage_client(config.storage)
            )
            app.state.storage = storage

            # Shadow router-track ledger relay: reads the ledger the offloaded
            # dittobench-api scorer publishes so validators can fold it via
            # GET /scoring/router-ledger. None (unconfigured) → the endpoint
            # serves an empty ledger, the safe shadow default (zero emission).
            from ditto.api_server.router_ledger_relay import (
                create_router_ledger_reader_from_env,
            )

            router_ledger_reader = (
                create_router_ledger_reader_from_env()
                if _process_role() == PLATFORM_ROLE
                else None
            )
            if router_ledger_reader is not None:
                stack.push_async_callback(router_ledger_reader.aclose)
            app.state.router_ledger_reader = router_ledger_reader

            from ditto.api_server.hippius import (
                create_hippius_client,
                parse_traces_hippius_config_from_env,
            )

            hippius = create_hippius_client()
            if hippius is not None:
                stack.push_async_callback(hippius.aclose)
            app.state.hippius = hippius

            # The inference trace archive (private ditto-subnet-traces bucket)
            # shares the Hippius credentials but not the bucket; None leaves
            # the /admin/traces endpoints answering 503 without affecting boot.
            traces_config = parse_traces_hippius_config_from_env()
            traces_hippius = (
                create_hippius_client(traces_config)
                if traces_config is not None
                else None
            )
            if traces_hippius is not None:
                stack.push_async_callback(traces_hippius.aclose)
            app.state.traces_hippius = traces_hippius

            embedder = create_embedder(config.embedding)
            stack.push_async_callback(embedder.aclose)
            app.state.embedder = embedder

            generator = create_generator(config.data_pipeline)
            stack.push_async_callback(generator.aclose)
            app.state.dataset_generator = generator

            inference_client = httpx.AsyncClient(
                timeout=httpx.Timeout(config.inference_proxy.timeout_seconds),
                follow_redirects=False,
                limits=httpx.Limits(
                    max_connections=config.inference_proxy.global_concurrency,
                    max_keepalive_connections=config.inference_proxy.global_concurrency,
                ),
            )
            stack.push_async_callback(inference_client.aclose)
            app.state.inference_client = inference_client
            provider_routes = ProviderRouteRefresher(
                config=config.inference_proxy,
                session_maker=app.state.session_maker,
                client=inference_client,
            )
            stack.push_async_callback(provider_routes.aclose)
            # Exactly ONE process may run discovery. The refresh loop upserts
            # InferenceRoutingPolicy and InferenceProviderRoute rows by hand --
            # `session.get` then `session.add` -- with no ON CONFLICT, no row
            # lock and no savepoint, all inside a single transaction per model.
            # Two copies racing it collide on the primary key, and because the
            # insert shares that transaction the whole model's refresh cycle is
            # discarded; the loop's handler logs only the exception type, so it
            # degrades silently. The unlocked read-modify-write on `status` can
            # also flap a route between discovered and offline, which feeds
            # selection's status filter.
            #
            # The relay does not need it: route selection reads Postgres per
            # request under `FOR UPDATE`, so there is no in-memory route cache
            # to keep warm. This makes the platform role the designated primary
            # for the one piece of background work that requires a singleton.
            if run_background_tasks:
                await provider_routes.start()
            app.state.inference_provider_routes = provider_routes

            nonce_janitor = ValidatorNonceJanitor(session_maker=app.state.session_maker)
            stack.push_async_callback(nonce_janitor.aclose)
            if run_background_tasks:
                await nonce_janitor.start()
            app.state.validator_nonce_janitor = nonce_janitor

            # Records bounty deadlines no request has touched. Requests apply
            # the same rule lazily, so only the platform role sweeps.
            bounty_deadlines = BountyDeadlineSweeper(
                session_maker=app.state.session_maker
            )
            stack.push_async_callback(bounty_deadlines.aclose)
            if run_background_tasks:
                await bounty_deadlines.start()
            app.state.bounty_deadline_sweeper = bounty_deadlines

            # Voids continual-retest samples whose serving grant shows a
            # provider outage (credit refusal, backpressure) after the circuit
            # has already closed. Singleton: one sweep per deployment, with an
            # advisory lock underneath.
            outage_void_sweeper = OutageVoidSweeper(
                session_maker=app.state.session_maker
            )
            stack.push_async_callback(outage_void_sweeper.aclose)
            if run_background_tasks:
                await outage_void_sweeper.start()
            app.state.outage_void_sweeper = outage_void_sweeper

            capacity_event_janitor = ScreenerCapacityEventJanitor(
                session_maker=app.state.session_maker,
                retention_days=config.screener_auth.capacity_event_retention_days,
            )
            stack.push_async_callback(capacity_event_janitor.aclose)
            if run_background_tasks:
                await capacity_event_janitor.start()
            app.state.screener_capacity_event_janitor = capacity_event_janitor

            # Catch-up for terminal artifact failure close-outs the
            # /validator/job/fail hook dropped, and rows stranded before it.
            terminal_failure_sweeper = TerminalFailureSweeper(
                session_maker=app.state.session_maker
            )
            stack.push_async_callback(terminal_failure_sweeper.aclose)
            if run_background_tasks:
                await terminal_failure_sweeper.start()
            app.state.terminal_failure_sweeper = terminal_failure_sweeper

            # Copy-hold triage court. Settings-gated: with no revision (or
            # mode off) each tick is a cheap no-op, so the loop runs on the
            # platform role unconditionally like the nonce janitor.
            copy_court = CopyHoldCourt(
                session_maker=app.state.session_maker,
                storage=getattr(app.state, "storage", None),
                app_state=app.state,
            )
            stack.push_async_callback(copy_court.aclose)
            if run_background_tasks:
                await copy_court.start()
            app.state.copy_hold_court = copy_court
            # Unreleased-copy signal, shadow mode: indexes artifacts and records
            # a score per agent; never holds, rejects or changes status.
            unreleased_copy = UnreleasedCopySentinel(
                session_maker=app.state.session_maker,
                storage=getattr(app.state, "storage", None),
                first_seen_authority_enabled=config.first_seen_log.authority_enabled,
            )
            stack.push_async_callback(unreleased_copy.aclose)
            if run_background_tasks:
                await unreleased_copy.start()
            app.state.unreleased_copy_sentinel = unreleased_copy
            # Old dueling slice bytes to private object storage. Off by default:
            # without a settings revision a tick is one settings read, plus an
            # hourly database size sample.
            slice_archiver = DuelingSliceArchiver(
                session_maker=app.state.session_maker,
                storage=getattr(app.state, "storage", None),
            )
            stack.push_async_callback(slice_archiver.aclose)
            if run_background_tasks:
                await slice_archiver.start()
            # Signed periodic Merkle root checkpoints for the first-seen log
            # (SN-521). Default OFF: inert until DITTO_FIRST_SEEN_LOG_ENABLED=true.
            first_seen_publisher = FirstSeenCheckpointPublisher(
                session_maker=app.state.session_maker,
                config=config.first_seen_log,
            )
            stack.push_async_callback(first_seen_publisher.aclose)
            if run_background_tasks and config.first_seen_log.enabled:
                await first_seen_publisher.start()
            app.state.first_seen_checkpoint_publisher = first_seen_publisher
            # Competition improvement metrics: measurement only. Reads every
            # source table and writes only its own competition_* tables.
            improvement = CompetitionImprovementJob(
                session_maker=app.state.session_maker
            )
            stack.push_async_callback(improvement.aclose)
            if run_background_tasks:
                await improvement.start()
            app.state.competition_improvement_job = improvement
            # The epoch pin must land at the chain boundary even when no
            # validator is reading; the request path pins on demand as well and
            # the table's unique key makes the race harmless. Singleton for the
            # same reason as the janitor: one loop per deployment is enough.
            ledger_pin_loop = LedgerPinLoop(
                app_state=app.state,
                session_maker=app.state.session_maker,
                materializer=app.state.ledger_pin_materializer,
            )
            stack.push_async_callback(ledger_pin_loop.aclose)
            if run_background_tasks:
                await ledger_pin_loop.start()
            app.state.ledger_pin_loop = ledger_pin_loop
            # Generator-competition rounds follow the chain's epoch counter.
            # Settings-gated: with mode off each tick is a settings read and
            # nothing else, so it runs on the platform role unconditionally.
            generator_round_loop = GeneratorRoundLoop(
                app_state=app.state, session_maker=app.state.session_maker
            )
            stack.push_async_callback(generator_round_loop.aclose)
            if run_background_tasks:
                await generator_round_loop.start()
                app.state.generator_round_loop = generator_round_loop
            # model_context (CPM) seasons and submission screening. Settings-
            # gated like the generator loop: with mode off a tick is one
            # settings read.
            model_context_loop = ModelContextLoop(
                app_state=app.state, session_maker=app.state.session_maker
            )
            stack.push_async_callback(model_context_loop.aclose)
            if run_background_tasks:
                await model_context_loop.start()
                app.state.model_context_loop = model_context_loop
            if app.state.config.model_training_credits.configured:
                mt_credit_executor = LiveCreditChargeExecutor(
                    app.state.config.model_training_credits
                )
                stack.push_async_callback(mt_credit_executor.aclose)
                app.state.model_training_credit_executor = mt_credit_executor
            else:
                app.state.model_training_credit_executor = None
            model_training_loop = ModelTrainingLoop(
                session_factory=app.state.session_maker,
                get_finalized_head=lambda: app.state.chain.get_finalized_block(),
            )
            stack.push_async_callback(model_training_loop.aclose)
            if run_background_tasks:
                await model_training_loop.start()
                app.state.model_training_loop = model_training_loop
            emission_collector = SourceEmissionCollector(
                app_state=app.state,
                session_maker=app.state.session_maker,
                confirmation_enabled=app.state.config.source_emission_confirmation_enabled,
            )
            stack.push_async_callback(emission_collector.aclose)
            if run_background_tasks:
                await emission_collector.start()
            app.state.source_emission_collector = emission_collector

            from ditto.api_server.treasury_ledger import TreasuryLedgerSampler

            treasury_ledger_sampler = TreasuryLedgerSampler(
                app_state=app.state,
                session_maker=app.state.session_maker,
                enabled=app.state.config.treasury_ledger_sampler_enabled,
            )
            stack.push_async_callback(treasury_ledger_sampler.aclose)
            if run_background_tasks:
                await treasury_ledger_sampler.start()
            app.state.treasury_ledger_sampler = treasury_ledger_sampler

            from ditto.api_server.treasury_manual_loop import TreasuryManualLoop

            app.state.treasury_manual_loop = TreasuryManualLoop(app.state)
            stack.push_async_callback(app.state.treasury_manual_loop.aclose)
            if run_background_tasks:
                await app.state.treasury_manual_loop.start()

            from ditto.api_server.gamma_route import GammaRouteLoop

            # Inert until an operator stores mode=dry_run; never signs.
            app.state.gamma_route_loop = GammaRouteLoop(app.state)
            stack.push_async_callback(app.state.gamma_route_loop.aclose)
            if run_background_tasks:
                await app.state.gamma_route_loop.start()

            from ditto.api_server.popi_council_loop import PopiCouncilLoop

            # Automated blind Multi-Model Council runner for Stage-1
            # gate-passing submissions. Inert when popi_settings.mode == "off"
            # or POPI_COUNCIL_API_KEY is unset; never auto-mints receipts.
            popi_council_loop = PopiCouncilLoop(
                session_maker=app.state.session_maker,
                storage=getattr(app.state, "storage", None),
            )
            app.state.popi_council_loop = popi_council_loop
            stack.push_async_callback(popi_council_loop.aclose)
            if run_background_tasks:
                await popi_council_loop.start()

            from ditto.api_server.sla_auto_credit_loop import SlaAutoCreditLoop

            # Automated >SLA wait upload-credit sweep for council-accepted,
            # unminted, undeclined paid agent submissions. Inert while
            # popi_settings.sla_auto_credit_enabled is False (default).
            sla_auto_credit_loop = SlaAutoCreditLoop(
                session_maker=app.state.session_maker,
            )
            app.state.sla_auto_credit_loop = sla_auto_credit_loop
            stack.push_async_callback(sla_auto_credit_loop.aclose)
            if run_background_tasks:
                await sla_auto_credit_loop.start()

            from ditto.api_server.popi_contribution_recheck import (
                ContributionRecheckLoop,
            )

            # Appends a daily check of open contributions and active receipts.
            # Never revokes, decides or changes a payout.
            contribution_recheck = ContributionRecheckLoop(
                session_maker=app.state.session_maker,
                github=app.state.github_link,
                chain=app.state.chain,
                netuid=app.state.config.chain.netuid,
            )
            stack.push_async_callback(contribution_recheck.aclose)
            if run_background_tasks:
                await contribution_recheck.start()

            validator_names = app.state.validator_names
            stack.push_async_callback(validator_names.aclose)
            # Built with the app (tests swap it); its pooled public lookup
            # client closes with the process.
            stack.push_async_callback(app.state.github_link.aclose)
            bounty_executor = getattr(app.state, "bounty_transfer_executor", None)
            bounty_executor_aclose = getattr(bounty_executor, "aclose", None)
            if callable(bounty_executor_aclose):
                stack.push_async_callback(bounty_executor_aclose)
            if run_background_tasks:
                await validator_names.start(app.state.session_maker)
            elif _process_role() == PLATFORM_ROLE:
                await validator_names.hydrate(app.state.session_maker)

        except Exception as e:
            raise ApiServerLifespanError(
                f"failed to open dependencies during startup: {e}"
            ) from e

        # Last, so the frozen generation holds the whole warmed-up startup heap.
        apply_gc_tuning(parse_gc_tuning_from_env())
        logger.info(
            f"api server ready on {config.host}:{config.port} "
            f"commit={config.commit_hash}"
        )
        yield
        logger.info("api server shutting down")


def create_api_server(config: ApiServerConfig | None = None) -> FastAPI:
    """Build the FastAPI app, lifespan, middleware, handlers, and routers.

    When ``config`` is ``None``, falls back to
    :func:`parse_api_server_config_from_env` with ``commit_hash`` set to
    ``"unknown"`` so tests that do not exercise the git-rev path can
    skip resolving it.
    """
    if config is None:
        config = parse_api_server_config_from_env(commit_hash="unknown")

    app = FastAPI(
        title="Ditto API",
        version=ditto.__version__,
        openapi_url="/openapi.json",
        # `/docs` is the public subnet documentation page, so the generated API
        # explorer lives beside the API it describes.
        docs_url="/api/docs",
        swagger_ui_oauth2_redirect_url="/api/docs/oauth2-redirect",
        redoc_url=None,
        lifespan=_lifespan,
    )
    app.state.config = config
    app.state.commit_hash = config.commit_hash
    # Hot-swappable efficiency-bonus policy: the compute path resolves the
    # latest append-only revision through this resolver (short TTL), falling
    # back to the env seed (config.efficiency_bonus) when none exists. The DB
    # read uses app.state.session_maker (set in lifespan), so before lifespan —
    # or in unit tests without it — resolve() just returns the seed.
    app.state.efficiency_settings = EfficiencyBonusSettingsResolver(
        config.efficiency_bonus,
        ttl_seconds=_efficiency_settings_ttl_seconds(),
    )
    app.state.efficiency_materializer = EfficiencyStateMaterializer()
    # Epoch-pinned validator ledger: one immutable fold input per chain epoch.
    app.state.ledger_pin_materializer = LedgerPinMaterializer()
    # Operator-owned share of miner emission routed to the owner burn hotkey.
    # Served on the scoring ledger, so a change reaches the fleet on its next
    # poll instead of on a validator release.
    app.state.burn_settings = BurnSettingsResolver()
    # Clean-board partial burn (#2911): unattested paid slots pay part of
    # their share after a grace window. Disabled by default; shadow until on.
    app.state.clean_board_settings = CleanBoardSettingsResolver()
    # Ditto Edge shadow lane policy (SN-481). Off by default; no mode reaches
    # weights or emissions.
    app.state.edge_lane_settings = EdgeLaneSettingsResolver()
    app.state.edge_object_cache = ObjectBytesCache()
    # Operator-owned per-track emission split (memory / generator). Unset by
    # default, so the ledger omits it and validators keep their compiled split.
    app.state.track_share_settings = TrackShareSettingsResolver()
    # One typed-weights allocation (SN-350). Once written it owns burn_share
    # and the track map; the ledger reads both from this single cached row.
    app.state.emission_allocation = EmissionAllocationResolver()
    app.state.emission_eligibility = EmissionEligibilityResolver()
    app.state.continual_retest_settings = ContinualRetestSettingsResolver()
    app.state.queue_policy_settings = QueuePolicySettingsResolver()
    # Scheduled screening-policy activation: the required version rises to the
    # governing schedule's target when its activate_at passes, not at deploy
    # time, so miners get equal notice. Falls back to the floor version when
    # no activation is due (or in unit tests without a session maker).
    app.state.screener_policy_activation = ScreenerPolicyActivationResolver()
    app.state.inference_concurrency_settings = InferenceConcurrencySettingsResolver()
    # Operator-revisioned scoring lease TTL (#1156). Stamped only onto NEW
    # canonical and replacement tickets; falls back to the shipped 180 minutes.
    app.state.scoring_lease_settings = ScoringLeaseSettingsResolver()
    app.state.runtime_profiles = RuntimeProfileStore()
    # Exact public verification profiles are release assets. Provider
    # credentials never enter this registry; claim-time grants remain the only
    # authority to use Platform's reader, judge, and embedding lanes.
    app.state.confirmation_verification_profiles = (
        installed_confirmation_verification_profiles()
    )
    # Operator cap on concurrent benchmark slots per validator. Read at ticket
    # issue time; falls back to its conservative module default (cap 2) whenever
    # a revision cannot be read, so no failure path uncaps the fleet.
    app.state.validator_slot_settings = ValidatorSlotSettingsResolver()
    # Whether each validator's reserved generator-round slots are held back
    # right now (competition on and validator rounds enabled). Cached for the
    # same short TTL because the canonical issue path asks on every poll.
    app.state.generator_round_reservation = GeneratorRoundReservationResolver()
    # The object exists even when lifespan is skipped in unit tests. Its
    # snapshot path is synchronous and disabled by default; production lifespan
    # starts the optional background refresher without blocking API startup.
    app.state.validator_names = create_validator_names(config.validator_names)
    # Sign in with Ditto relying party. Inert (every route answers 503) until
    # DITTO_LINK_* names the DittoBench app; tests swap in a mock transport.
    app.state.ditto_link = DittoLinkClient(config.ditto_link)
    app.state.github_link = GithubLinkClient(config.github_link)
    # Bounties default to rehearsal funding only (no funds move). Setting
    # DITTO_BOUNTY_LIVE_FUNDING_ENABLED=true wires the Finney chain fee verifier
    # and off-VM manual-reconciled transfer executor alongside rehearsal.
    if config.alpha_airdrop_policy:
        from ditto.api_server.airdrop import default_executors
        from ditto.api_server.airdrop_live import CustodyPolicy, ManualAlpha

        if config.chain.netuid != 118:
            raise ValueError("manual alpha custody requires SN118")
        custody = ManualAlpha(
            CustodyPolicy.model_validate_json(config.alpha_airdrop_policy),
            lambda: app.state.chain,
        )
        app.state.airdrop_executors = {
            **default_executors(),
            ("alpha", "live"): custody,
        }
        app.state.airdrop_funding = {"alpha": custody}

    if config.bounty_live_funding_enabled:
        from ditto.api_server.bounty_credits import (
            DittoCreditsBountyTransferExecutor,
        )
        from ditto.api_server.bounty_live import (
            FinneyBountyFeeVerifier,
            HybridBountyFeeVerifier,
            HybridBountyTransferExecutor,
            ManualBountyTransferExecutor,
        )

        app.state.bounty_fee_verifier = HybridBountyFeeVerifier(
            simulated=SimulatedBountyFeeVerifier(),
            live=FinneyBountyFeeVerifier(
                lambda: app.state.chain, netuid=config.chain.netuid
            ),
        )
        live_credits = (
            DittoCreditsBountyTransferExecutor(config.bounty_credits)
            if config.bounty_credits.enabled
            else None
        )
        app.state.bounty_transfer_executor = HybridBountyTransferExecutor(
            simulated=SimulatedTransferExecutor(),
            live=ManualBountyTransferExecutor(
                lambda: app.state.chain,
                netuid=config.chain.netuid,
                award_funding_coldkey=config.bounty_award_funding_coldkey,
            ),
            live_credits=live_credits,
        )
    else:
        app.state.bounty_fee_verifier = SimulatedBountyFeeVerifier()
        app.state.bounty_transfer_executor = SimulatedTransferExecutor()

    # Starlette inserts each middleware at position 0, so the LAST
    # add_middleware call ends up outermost on the wire. RequestIDMiddleware
    # must be outermost so its contextvar is live for every downstream
    # middleware + handler + log line, including any future auth that
    # short-circuits before reaching the app. There is deliberately no auth
    # middleware: every endpoint authenticates itself through its own
    # dependency (ValidatorDep, the signed-nonce dependencies, AdminDep, the
    # screener dependencies), so a stack entry named for auth would only
    # suggest a gate that does not exist.
    # Gzip is inside the public cache: each identity/gzip representation is
    # built once and cached independently, so a 200KB operations cache HIT
    # does not burn CPU recompressing the same user-agnostic bytes.
    # Innermost: a private route's no-store reaches gzip and the public cache.
    app.add_middleware(NoStoreMiddleware)
    app.add_middleware(SizedGZipMiddleware, minimum_size=1000, compresslevel=6)
    # Anonymous public reads may hold at most a bounded share of the database
    # pool (SN-531). Innermost of the two public guards, so a read refused by
    # the per-client limit never queues for a slot. Inside the public cache, so
    # hits and single-flight followers never take a slot.
    public_read_limit = effective_public_read_limit(
        config.public_read_max_in_flight, config.postgres.pool_max_size
    )
    app.state.public_read_admission = None
    if public_read_limit > 0:
        # On app.state so the session-free Backroom saturation read can report
        # it even while the database pool is exhausted.
        app.state.public_read_admission = PublicReadAdmission(
            max_in_flight=public_read_limit,
            queue_timeout_seconds=config.public_read_queue_seconds,
        )
        app.add_middleware(
            PublicReadAdmissionMiddleware,
            admission=app.state.public_read_admission,
            control_plane=PublicReadAdmission(
                max_in_flight=control_plane_read_limit(config.postgres.pool_max_size),
                queue_timeout_seconds=CONTROL_PLANE_QUEUE_SECONDS,
                lane="control_plane",
            ),
            admin_token=config.admin_api_token,
            admin_authorizer=lambda header: is_valid_admin_authorization(
                header, app.state.config
            ),
        )
    # Per-client-IP tiered rate limit on unauthenticated / wallet-signed
    # expensive routes (ditto-subnet#447). Inside the public cache so cache
    # hits never spend a client's read budget; absent entirely when both knobs
    # are 0. Passing write_per_minute=None when only the read knob is positive
    # derives a tighter default write cap automatically; setting only the write
    # knob limits mutating requests without capping reads. Backroom's admin
    # bearer bypasses both tiers in constant time.
    if (
        config.public_rate_limit_per_minute > 0
        or config.expensive_write_rate_limit_per_minute > 0
    ):
        app.add_middleware(
            PublicRateLimitMiddleware,
            per_minute=config.public_rate_limit_per_minute,
            write_per_minute=config.expensive_write_rate_limit_per_minute or None,
            admin_token=config.admin_api_token,
        )
    # PublicCacheMiddleware wraps gzip. Cache hits skip both endpoint/DB work
    # and compression while request-id logging still records every request.
    app.add_middleware(PublicCacheMiddleware)
    from ditto.api_server.admin_activity import AdminActivityMiddleware

    app.add_middleware(AdminActivityMiddleware)
    # Bodies are bounded before anything reads them -- the admin audit, the
    # multipart spool, an endpoint's own check -- and just inside the request
    # id so a 413 still carries its correlation id (ditto-subnet#2770).
    app.add_middleware(
        RequestBodyLimitMiddleware,
        default_max_bytes=config.request_body_max_bytes,
        route_max_bytes=_request_body_route_limits(),
    )
    app.add_middleware(RequestIDMiddleware)

    register_exception_handlers(app)

    from ditto.api_server.endpoints.public_admin_activity import (
        router as activity_router,
    )
    from ditto.api_server.endpoints.public_treasury_activity import (
        router as treasury_activity_router,
    )

    app.include_router(health_router)
    app.include_router(metrics_router)
    if _process_role() == RELAY_ROLE:
        # The inference plane only. Nothing below this point is mounted, so a
        # relay host cannot serve uploads, scoring, the validator API, or any
        # admin surface even if it is reachable and holds valid credentials.
        # /health and /metrics stay so the load balancer and Prometheus scrape
        # the same paths on both roles.
        app.include_router(inference_router, prefix="/api/v1")
        return app
    app.include_router(activity_router, prefix="/api/v1")
    app.include_router(treasury_activity_router, prefix="/api/v1")
    from ditto.api_server.endpoints.public_treasury_allocation import (
        router as treasury_allocation_router,
    )

    app.include_router(treasury_allocation_router, prefix="/api/v1")
    from ditto.api_server.endpoints.public_submission_terms import (
        router as submission_terms_router,
    )

    app.include_router(submission_terms_router, prefix="/api/v1")
    from ditto.api_server.endpoints.public_treasury_ledger import (
        admin_router as admin_treasury_ledger_router,
    )
    from ditto.api_server.endpoints.public_treasury_ledger import (
        router as treasury_ledger_router,
    )

    app.include_router(treasury_ledger_router, prefix="/api/v1")
    app.include_router(admin_treasury_ledger_router, prefix="/api/v1")
    app.include_router(attestation_router, prefix="/api/v1")
    app.include_router(name_claims_router, prefix="/api/v1")
    app.include_router(miner_avatars_router, prefix="/api/v1")
    app.include_router(miner_auth_router, prefix="/api/v1")
    app.include_router(miner_me_router, prefix="/api/v1")
    app.include_router(miner_ditto_link_router, prefix="/api/v1")
    app.include_router(miner_seed_billing_router, prefix="/api/v1")
    app.include_router(miner_github_link_router, prefix="/api/v1")
    app.include_router(contributor_cla_router, prefix="/api/v1")
    app.include_router(bounties_public_router, prefix="/api/v1")
    app.include_router(bounties_admin_router, prefix="/api/v1")
    app.include_router(bounties_claims_router, prefix="/api/v1")
    app.include_router(feedback_track_router, prefix="/api/v1")
    app.include_router(miner_mcp_router)
    # Root path (no /api/v1): Ditto fetches the challenge at the origin root.
    app.include_router(ditto_callback_challenge_router)
    app.include_router(upload_router, prefix="/api/v1")
    app.include_router(readmission_endpoints.router, prefix="/api/v1")
    app.include_router(admin_readmissions_endpoints.router, prefix="/api/v1")
    app.include_router(admin_upload_credits_router, prefix="/api/v1")
    app.include_router(generator_router, prefix="/api/v1")
    app.include_router(generator_scorer_router, prefix="/api/v1")
    app.include_router(model_context_router, prefix="/api/v1")
    app.include_router(model_context_scorer_router, prefix="/api/v1")
    app.include_router(model_training_router, prefix="/api/v1")
    app.include_router(model_training_scorer_router, prefix="/api/v1")
    app.include_router(retrieval_router, prefix="/api/v1")
    app.include_router(validator_router, prefix="/api/v1")
    app.include_router(validator_private_dataset.router, prefix="/api/v1")
    app.include_router(validator_generator_round.router, prefix="/api/v1")
    app.include_router(validator_confirmation_router, prefix="/api/v1")
    app.include_router(inference_router, prefix="/api/v1")
    app.include_router(screener_router, prefix="/api/v1")
    app.include_router(screener_l2_report_canary_router, prefix="/api/v1")
    app.include_router(scoring_router, prefix="/api/v1")
    app.include_router(public_router, prefix="/api/v1")
    app.include_router(admin_artifact_release_settings_router, prefix="/api/v1")
    app.include_router(admin_transcript_mirror_settings_router, prefix="/api/v1")
    app.include_router(admin_attestation_router, prefix="/api/v1")
    app.include_router(admin_benchmark_rollout_router, prefix="/api/v1")
    app.include_router(admin_benchmark_canary_router, prefix="/api/v1")
    app.include_router(admin_operator_diagnostic_router, prefix="/api/v1")
    app.include_router(admin_queue_policy_settings_router, prefix="/api/v1")
    app.include_router(admin_screener_policy_activation_router, prefix="/api/v1")
    app.include_router(admin_v13_private_generation_router, prefix="/api/v1")
    app.include_router(admin_v13_official_control_router, prefix="/api/v1")
    app.include_router(admin_inference_admission_router, prefix="/api/v1")
    app.include_router(admin_v13_scorer_cohort_router, prefix="/api/v1")
    app.include_router(admin_inference_concurrency_settings_router, prefix="/api/v1")
    app.include_router(admin_scoring_lease_settings_router, prefix="/api/v1")
    app.include_router(admin_generator_competition_router, prefix="/api/v1")
    app.include_router(admin_model_context_router, prefix="/api/v1")
    app.include_router(admin_model_training_router, prefix="/api/v1")
    app.include_router(admin_generator_rounds_router, prefix="/api/v1")
    app.include_router(admin_generator_single_pass_router, prefix="/api/v1")
    app.include_router(admin_dueling_router, prefix="/api/v1")
    app.include_router(admin_ditto_links_router, prefix="/api/v1")
    app.include_router(public_dueling_router, prefix="/api/v1")
    app.include_router(public_first_seen_router, prefix="/api/v1")
    app.include_router(admin_first_seen_router, prefix="/api/v1")
    app.include_router(admin_inference_observability_router, prefix="/api/v1")
    app.include_router(admin_traces_router, prefix="/api/v1")
    app.include_router(admin_efficiency_bonus_settings_router, prefix="/api/v1")
    app.include_router(admin_inference_routes_router, prefix="/api/v1")
    app.include_router(admin_hotkey_bans_router, prefix="/api/v1")
    app.include_router(admin_watcher_events_router, prefix="/api/v1")
    app.include_router(admin_leaderboard_router, prefix="/api/v1")
    app.include_router(admin_validator_weights_router, prefix="/api/v1")
    app.include_router(admin_lease_revocations_router, prefix="/api/v1")
    app.include_router(admin_owner_router, prefix="/api/v1")
    app.include_router(admin_quarantine_router, prefix="/api/v1")
    app.include_router(admin_validation_retry_router, prefix="/api/v1")
    app.include_router(admin_confirmation_score_voids_router, prefix="/api/v1")
    app.include_router(admin_provider_outages_router, prefix="/api/v1")
    app.include_router(admin_retirement_router, prefix="/api/v1")
    app.include_router(admin_validator_slot_settings_router, prefix="/api/v1")
    app.include_router(admin_harness_memory_router, prefix="/api/v1")
    app.include_router(admin_validator_capacity_router, prefix="/api/v1")
    app.include_router(admin_validator_request_outcomes_router, prefix="/api/v1")
    app.include_router(admin_api_saturation_router, prefix="/api/v1")
    app.include_router(admin_scoring_readiness_router, prefix="/api/v1")
    app.include_router(admin_screener_review_settings_router, prefix="/api/v1")
    app.include_router(admin_screener_fanout_shadow_router, prefix="/api/v1")
    app.include_router(admin_l2_report_canary_router, prefix="/api/v1")
    app.include_router(admin_screener_capacity_router, prefix="/api/v1")
    app.include_router(admin_database_backup_router, prefix="/api/v1")
    app.include_router(admin_registration_freshness_router, prefix="/api/v1")
    app.include_router(admin_screening_infra_retry_router, prefix="/api/v1")
    app.include_router(admin_source_review_queue_slo_router, prefix="/api/v1")
    app.include_router(admin_ath_review_queue_slo_router, prefix="/api/v1")
    app.include_router(admin_outlier_escalation_router, prefix="/api/v1")
    app.include_router(admin_transform_audit_router, prefix="/api/v1")
    app.include_router(admin_quorum_integrity_router, prefix="/api/v1")
    app.include_router(admin_submission_settings_router, prefix="/api/v1")
    app.include_router(admin_submission_deposit_address_router, prefix="/api/v1")
    app.include_router(admin_submission_fee_buyback_router, prefix="/api/v1")
    app.include_router(public_submission_fee_buyback_router, prefix="/api/v1")
    app.include_router(admin_copy_review_router, prefix="/api/v1")
    app.include_router(admin_ath_rulings_router, prefix="/api/v1")
    app.include_router(admin_airdrops_router, prefix="/api/v1")
    app.include_router(admin_copy_court_router, prefix="/api/v1")
    app.include_router(admin_unreleased_copy_router, prefix="/api/v1")
    app.include_router(admin_upload_payments_router, prefix="/api/v1")
    app.include_router(admin_competition_improvement_router, prefix="/api/v1")
    app.include_router(admin_screening_review_cost_router, prefix="/api/v1")
    app.include_router(admin_confirmation_seed_anchors_router, prefix="/api/v1")
    app.include_router(admin_confirmation_bundles_router, prefix="/api/v1")
    app.include_router(admin_continual_retest_settings_router, prefix="/api/v1")
    app.include_router(admin_claim_provenance_router, prefix="/api/v1")
    app.include_router(admin_burn_settings_router, prefix="/api/v1")
    app.include_router(admin_gamma_route_router, prefix="/api/v1")
    app.include_router(admin_clean_board_settings_router, prefix="/api/v1")
    app.include_router(admin_dueling_slice_archive_router, prefix="/api/v1")
    app.include_router(admin_edge_lane_settings_router, prefix="/api/v1")
    app.include_router(admin_edge_lane_router, prefix="/api/v1")
    app.include_router(edge_router, prefix="/api/v1")
    # Cathedral eval offload (docs/design/cathedral-eval-offload.md); off by
    # default: the worker lease answers 204 until an operator sets a mode.
    app.include_router(admin_cathedral_eval_router, prefix="/api/v1")
    app.include_router(cathedral_eval_endpoints.worker_router, prefix="/api/v1")
    app.include_router(cathedral_eval_endpoints.validator_router, prefix="/api/v1")
    app.include_router(cathedral_eval_endpoints.public_router, prefix="/api/v1")
    # SN118 Proof of Product Improvement (PoPI / PoBI); default mode=off.
    app.include_router(admin_popi_router, prefix="/api/v1")
    app.include_router(admin_popi_contributions_router, prefix="/api/v1")
    app.include_router(public_popi_contributions_router, prefix="/api/v1")
    app.include_router(public_popi_router, prefix="/api/v1")
    # SN118 Shadow-Mode Mac Compute Sub-IM; default mode=shadow (0% live emissions).
    app.include_router(admin_mac_compute_router, prefix="/api/v1")
    app.include_router(mac_compute_router, prefix="/api/v1")
    app.include_router(admin_track_share_settings_router, prefix="/api/v1")
    app.include_router(admin_emission_allocation_router, prefix="/api/v1")
    app.include_router(admin_emission_eligibility_router, prefix="/api/v1")
    app.include_router(admin_treasury_settings_router, prefix="/api/v1")
    from ditto.api_server.endpoints.admin_treasury_runtime import (
        router as treasury_runtime_router,
    )

    app.include_router(treasury_runtime_router, prefix="/api/v1")
    from ditto.api_server.endpoints.admin_runtime_interface import (
        router as runtime_interface_router,
    )

    app.include_router(runtime_interface_router, prefix="/api/v1")
    app.include_router(admin_treasury_receipts_router, prefix="/api/v1")
    app.include_router(admin_treasury_quote_router, prefix="/api/v1")
    from ditto.api_server.endpoints.admin_treasury_manual import router as manual_router

    app.include_router(manual_router, prefix="/api/v1")
    from ditto.api_server.endpoints.admin_treasury_funding import (
        router as funding_router,
    )

    app.include_router(funding_router, prefix="/api/v1")
    app.include_router(admin_miner_fees_router, prefix="/api/v1")
    app.include_router(admin_conversation_router, prefix="/api/v1")
    app.include_router(screener_conversation_router, prefix="/api/v1")
    app.include_router(admin_verification_replay_router, prefix="/api/v1")
    app.include_router(screener_verification_replay_router, prefix="/api/v1")

    # Serve the public dashboard SPA same-origin at ``/`` so the platform is the
    # transparency front door (its ``/api/v1/public/*`` calls need no CORS). The
    # SPA shell is read at boot with the wandb link injected; live SEO (JSON-LD,
    # noscript standings, sitemap) is filled in per request. A missing file
    # just skips the route.
    if config.dashboard_enabled:
        dashboard_html = _render_dashboard(config.dashboard_wandb_url)
        if dashboard_html is None:
            logger.info(
                "dashboard SPA not found at %s; serving API only", _DASHBOARD_FILE
            )
        else:
            # The SPA shell is baked at boot (wandb URL). Live JSON-LD /
            # noscript standings are injected per request from a 30s snapshot
            # so crawlers see current ranks without a boot-stale HTML cache.
            # ETag is of the injected document: unchanged standings still 304.

            async def dashboard_response(request: Request) -> Response:
                origin = public_origin(request)
                snapshot = await load_seo_snapshot(request)
                body = inject_live_seo(
                    dashboard_html,
                    origin=origin,
                    path=request.url.path,
                    snapshot=snapshot,
                )
                etag = compute_etag(body.encode("utf-8"))
                headers = {
                    "Cache-Control": HTML_CACHE_CONTROL,
                    "ETag": etag,
                }
                if if_none_match(request.headers.get("if-none-match"), etag):
                    # The 200 this revalidates carries "Vary: Accept-Encoding"
                    # (added by the gzip layer); RFC 9110 §15.4.5 says the 304
                    # must repeat it. Set here only — on the shared 200 headers
                    # gzip's add_vary_header would append a duplicate.
                    return Response(
                        status_code=304,
                        headers={**headers, "Vary": "Accept-Encoding"},
                    )
                return HTMLResponse(content=body, headers=headers)

            @app.api_route(
                "/",
                methods=["GET", "HEAD"],
                include_in_schema=False,
                response_class=HTMLResponse,
                name="dashboard",
            )
            async def public_dashboard_response(request: Request) -> Response:
                # This handler is registered only for public HTML pages. API
                # routes, health, assets, and the miner sign-in use other handlers.
                location = public_page_redirect_location(request)
                if location is not None:
                    return RedirectResponse(location, status_code=301)
                return await dashboard_response(request)

            @app.get("/robots.txt", include_in_schema=False)
            async def dashboard_robots(request: Request) -> Response:
                return Response(
                    content=robots_txt(public_origin(request)),
                    media_type="text/plain; charset=utf-8",
                    headers={"Cache-Control": STATIC_DOC_CACHE_CONTROL},
                )

            @app.get("/sitemap.xml", include_in_schema=False)
            async def dashboard_sitemap(request: Request) -> Response:
                snapshot = await load_seo_snapshot(request)
                return Response(
                    content=sitemap_xml(public_origin(request), snapshot),
                    media_type="application/xml; charset=utf-8",
                    headers={"Cache-Control": DOC_CACHE_CONTROL},
                )

            @app.get("/llms.txt", include_in_schema=False)
            async def dashboard_llms(request: Request) -> Response:
                return Response(
                    content=llms_txt(public_origin(request)),
                    media_type="text/plain; charset=utf-8",
                    headers={"Cache-Control": STATIC_DOC_CACHE_CONTROL},
                )

            @app.get("/llms-full.txt", include_in_schema=False)
            async def dashboard_llms_full(request: Request) -> Response:
                return Response(
                    content=llms_full_txt(public_origin(request)),
                    media_type="text/plain; charset=utf-8",
                    headers={"Cache-Control": STATIC_DOC_CACHE_CONTROL},
                )

            # Crawlable page aliases (hash routes stay valid). A sitemap URL
            # has to be a real document path, not a fragment.
            for page_path in CRAWLABLE_PAGE_PATHS:
                app.add_api_route(
                    page_path,
                    public_dashboard_response,
                    methods=["GET", "HEAD"],
                    include_in_schema=False,
                    response_class=HTMLResponse,
                    name=f"dashboard_{page_path.strip('/').replace('/', '_')}",
                )
            # Documentation sections are named above. Any other path below /docs
            # still gets the shell, which canonicalizes it onto /docs, so an old
            # or mistyped deep link opens the docs rather than a JSON 404.
            app.add_api_route(
                "/docs/{section:path}",
                public_dashboard_response,
                methods=["GET", "HEAD"],
                include_in_schema=False,
                response_class=HTMLResponse,
                name="dashboard_docs_section",
            )
            app.add_api_route(
                "/reviews",
                dashboard_response,
                methods=["GET"],
                include_in_schema=False,
                response_class=HTMLResponse,
                name="dashboard_reviews",
            )

            # Backward-compatible plural URLs serve the SPA shell and normalize to
            # query-param popovers. Singular agent/miner URLs are dedicated views.
            for entity_kind in ("agents", "miners", "validators", "screeners"):
                app.add_api_route(
                    f"/{entity_kind}/{{entity_id}}",
                    public_dashboard_response,
                    methods=["GET", "HEAD"],
                    include_in_schema=False,
                    response_class=HTMLResponse,
                    name=f"dashboard_{entity_kind}",
                )
            for entity_kind in ("agent", "miner"):
                app.add_api_route(
                    f"/{entity_kind}/{{entity_id}}",
                    public_dashboard_response,
                    methods=["GET", "HEAD"],
                    include_in_schema=False,
                    response_class=HTMLResponse,
                    name=f"dashboard_{entity_kind}",
                )
            app.add_api_route(
                "/h/{handle}",
                public_dashboard_response,
                methods=["GET", "HEAD"],
                include_in_schema=False,
                response_class=HTMLResponse,
                name="dashboard_miner_handle",
            )

            if _DASHBOARD_ASSETS.is_dir():
                # Vite emits content-hashed bundles under dist/assets/ (safe to
                # cache forever); files copied through from public/assets/ (the
                # og:image PNG) keep their names, so they get a day, not a year.
                _hashed = re.compile(r"-[A-Za-z0-9_-]{8,}\.[a-z0-9]+$")

                @app.get(
                    "/assets/{asset_path:path}",
                    include_in_schema=False,
                    response_class=FileResponse,
                )
                async def dashboard_asset(asset_path: str) -> FileResponse:
                    resolved = (_DASHBOARD_ASSETS / asset_path).resolve()
                    if not (
                        resolved.is_relative_to(_DASHBOARD_ASSETS.resolve())
                        and resolved.is_file()
                    ):
                        raise HTTPException(status_code=404)
                    cache = (
                        "public, max-age=31536000, immutable"
                        if _hashed.search(resolved.name)
                        else "public, max-age=86400"
                    )
                    return FileResponse(resolved, headers={"Cache-Control": cache})

    return app
