"""Cathedral eval offload on Platform (``docs/design/cathedral-eval-offload.md``).

Platform owns the knob, the leases, the stored bundles and their verdicts.
Every path here is default-off: with ``mode = off`` (the seeded row, and the
reading of a missing row) the worker lease endpoint answers 204 and nothing
else changes.

Lanes:

- ``shadow``: one Cathedral replicate per agent that validators are also
  scoring (a validator ticket in the last ``SHADOW_LOOKBACK``), on that
  ticket's seed, dataset and dueling slice so the diff is paired. Never
  weight-eligible.
- ``canary`` / ``cutover``: up to ``replicates_per_agent`` (default
  ``REPLICATES = 3``; ``1..3`` under PoPI ``enforce`` mode) weight-eligible
  replicates on fresh deterministic seeds. ``canary`` leases only
  ``canary_agent_ids``; ``cutover`` prioritizes any ``canary_agent_ids`` and
  then drains all eligible active-bench ``evaluating`` agents in FIFO order.
  Verified weight-eligible bundles record their attested ``Score`` row,
  finalize ``evaluating -> scored`` once the replicate count is met, and are
  referenced from the ledger entry (``cathedral_bundle_sha256s``). When
  ``popi_settings.disable_dueling_seasons`` is enabled and no open dueling
  season exists, both ``shadow`` and ``canary`` / ``cutover`` lease cleanly
  with ``season_id=None`` and ``slice_sha256=None``.

No automatic retry (``docs/no-automatic-retries.md``): a failed, rejected or
expired lease stays terminal and still counts toward its agent's replicate
budget, so the issuer never re-leases it on its own.
"""

from __future__ import annotations

import base64
import hashlib
import importlib.metadata
import logging
import math
import secrets
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Final
from uuid import UUID

from fastapi import HTTPException, Request
from sqlalchemy import exists, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_models.agent_status import AgentStatus
from ditto.api_models.cathedral_eval import (
    CATHEDRAL_VERIFIER_PROTOCOL,
    CathedralAttestationRow,
    CathedralEvalSettingsUpdate,
    CathedralEvalSettingsValues,
    CathedralEvalSettingsView,
    CathedralLeaseRequeueRequest,
    CathedralLeaseRequeueResponse,
    CathedralShadowDiffRow,
    CathedralShadowSummary,
    lease_requeue_confirmation,
    settings_confirmation,
)
from ditto.api_models.ticket_status import (
    DIAGNOSTIC_LEASE_PURPOSES,
    TicketPurpose,
    TicketStatus,
)
from ditto.db.models import (
    Agent,
    BenchmarkDataset,
    CathedralEvalAttestation,
    CathedralEvalLease,
    CathedralEvalLeaseRequeue,
    CathedralEvalSettings,
    CathedralEvalSettingsAudit,
    CathedralEvalValidatorVerdict,
    InferenceGrant,
    Score,
    ValidatorHeartbeat,
    ValidatorTicket,
)
from ditto.db.queries.benchmark_rollout import active_bench_version
from ditto.db.queries.inference import (
    ensure_inference_grant,
    revoke_ticket_inference,
)
from ditto_cathedral_attestation import (
    LeasePublic,
    RunnerPolicy,
    VerificationError,
    bundle_sha256,
    verify_bundle,
)
from ditto_screening_protocol.dueling import is_dueling_bench_version

if TYPE_CHECKING:
    from ditto.api_server.config import InferenceProxyConfig
    from ditto.api_server.storage import S3StorageClient

logger = logging.getLogger(__name__)

SETTINGS_ID: Final = 1
LEASE_TTL: Final = timedelta(hours=4)
"""A scored run takes up to 180 minutes (design §11) plus room setup."""
IMAGE_URL_TTL: Final = timedelta(hours=1)
SHADOW_LOOKBACK: Final = timedelta(days=7)
SHADOW_CANDIDATE_SCAN: Final = 32
CUTOVER_CANDIDATE_SCAN: Final = 64
REPLICATES: Final = 3
LEDGER_REFS_MAX: Final = 64
"""The ledger field's bound (#3820)."""
HEARTBEAT_FRESHNESS: Final = timedelta(minutes=15)
"""Median of three keeps its meaning: three rooms, three seeds (design §7)."""
ACTIVE_STATUSES: Final = ("issued", "running")
REQUEUEABLE_STATUSES: Final = ("infra_failed", "expired")
MAX_REPLICATE_INDEX: Final = 15
LEASE_LOCK_KEY: Final = "ditto:cathedral-eval-lease:v1"
RUNNER_PREFIX: Final = "cathedral-runner:"
ROOM_INPUT_SCHEMA: Final = "ditto.sn118.cathedral_room_input.v1"
EXCHANGE_MAX_AGE: Final = timedelta(minutes=2)
DETAIL_MAX: Final = 2000


def _verifier_version() -> str:
    try:
        return importlib.metadata.version("ditto-cathedral-attestation")[:32]
    except importlib.metadata.PackageNotFoundError:  # pragma: no cover - dev tree
        return "unknown"


VERIFIER_VERSION: Final = _verifier_version()


def cathedral_now(request: Request) -> datetime:
    """Platform's clock for this lane; tests pin ``app.state.cathedral_clock``."""
    clock = getattr(request.app.state, "cathedral_clock", None)
    return clock() if clock is not None else datetime.now(UTC)


# ─── Settings ────────────────────────────────────────────────────────────────


def _values(row: CathedralEvalSettings | None) -> CathedralEvalSettingsValues:
    if row is None:
        return CathedralEvalSettingsValues()
    return CathedralEvalSettingsValues.model_validate(
        {
            "mode": row.mode,
            "canary_agent_ids": list(row.canary_agent_ids or []),
            "max_concurrent_rooms": row.max_concurrent_rooms,
            "dedicated_hotel_id": row.dedicated_hotel_id,
            "validator_fallback": row.validator_fallback,
            "fallback_after_minutes": row.fallback_after_minutes,
            "score_diff_z": row.score_diff_z,
            "runner_policy": row.runner_policy,
            "shadow_sample_per_hour": row.shadow_sample_per_hour,
            "replicates_per_agent": row.replicates_per_agent,
        }
    )


def effective_replicates(values: CathedralEvalSettingsValues, popi_mode: str) -> int:
    """Effective weight-eligible replicates per agent.

    Legacy KOTH always uses ``REPLICATES`` (3). Under PoPI ``enforce`` mode,
    operators may lower ``replicates_per_agent`` (e.g. to 1) for fast
    single-pass Stage-1 qualification.
    """
    if popi_mode == "enforce":
        return max(1, min(REPLICATES, int(values.replicates_per_agent)))
    return REPLICATES


async def load_settings(
    session: AsyncSession, *, for_update: bool = False
) -> tuple[CathedralEvalSettingsValues, CathedralEvalSettings | None]:
    stmt = select(CathedralEvalSettings).where(CathedralEvalSettings.id == SETTINGS_ID)
    if for_update:
        stmt = stmt.with_for_update()
    row = await session.scalar(stmt)
    return _values(row), row


async def current_mode(session: AsyncSession) -> str:
    """One primary-key scalar: the hot-path read for ledger and public status."""
    mode = await session.scalar(
        select(CathedralEvalSettings.mode).where(
            CathedralEvalSettings.id == SETTINGS_ID
        )
    )
    return mode or "off"


def parse_policy(raw: dict[str, Any] | None) -> RunnerPolicy | None:
    if raw is None:
        return None
    return RunnerPolicy.from_json(raw)


def settings_view(
    values: CathedralEvalSettingsValues, row: CathedralEvalSettings | None
) -> CathedralEvalSettingsView:
    policy = None
    try:
        policy = parse_policy(values.runner_policy)
    except VerificationError:
        logger.error("stored Cathedral runner policy no longer parses")
    return CathedralEvalSettingsView(
        settings=values,
        defaults=CathedralEvalSettingsValues(),
        version=row.version if row is not None else 0,
        updated_by=row.updated_by if row is not None else None,
        updated_at=row.updated_at if row is not None else None,
        runner_policy_digest=policy.digest() if policy is not None else None,
        room_command_sha256=(
            policy.room_command_sha256() if policy is not None else None
        ),
        confirmation_hint=settings_confirmation(values.mode),
    )


async def apply_settings(
    session: AsyncSession, change: CathedralEvalSettingsUpdate, *, now: datetime
) -> CathedralEvalSettingsView:
    """Write the knob and its audit row in the caller's transaction."""
    new = change.settings
    if change.confirmation != settings_confirmation(new.mode):
        raise HTTPException(
            422, f"confirmation must be exactly {settings_confirmation(new.mode)!r}"
        )
    if new.runner_policy is not None:
        try:
            policy = RunnerPolicy.from_json(new.runner_policy)
        except VerificationError as exc:
            raise HTTPException(422, f"runner_policy: {exc.detail}") from None
        # Store the canonical form so the digest on every lease recomputes.
        new = new.model_copy(update={"runner_policy": policy.to_json()})
    if new.mode != "off" and new.runner_policy is None:
        raise HTTPException(422, f"mode={new.mode} requires a runner_policy")
    if new.mode == "canary" and not new.canary_agent_ids:
        raise HTTPException(422, "mode=canary requires canary_agent_ids")
    if len(set(new.canary_agent_ids)) != len(new.canary_agent_ids):
        raise HTTPException(422, "canary_agent_ids must be unique")
    before, row = await load_settings(session, for_update=True)
    if (
        new.replicates_per_agent < REPLICATES
        and new.replicates_per_agent != before.replicates_per_agent
    ):
        from ditto.api_server import popi as popi_lane

        popi_settings, _ = await popi_lane.load_settings(session)
        if popi_settings.mode != "enforce":
            raise HTTPException(
                422,
                f"replicates_per_agent={new.replicates_per_agent} (< {REPLICATES}) "
                "is only allowed when popi_settings.mode == 'enforce'",
            )
    version = row.version if row is not None else 0
    if new.mode == "cutover" and before.mode != "cutover":
        live, ready, fleet_ready = await verifier_fleet_readiness(session, now)
        if not fleet_ready:
            raise HTTPException(
                409,
                "cutover needs every recently-live validator on protocol "
                f">= {CATHEDRAL_VERIFIER_PROTOCOL} with its Cathedral verifier "
                f"in enforce ({ready} of {live} ready); there is no force",
            )
    if change.expected_version != version:
        raise HTTPException(
            409,
            f"settings changed: expected_version={version}, "
            f"not {change.expected_version}",
        )
    if row is None:
        row = CathedralEvalSettings(id=SETTINGS_ID, version=0)
        session.add(row)
    row.mode = new.mode
    row.canary_agent_ids = list(new.canary_agent_ids)
    row.max_concurrent_rooms = new.max_concurrent_rooms
    row.dedicated_hotel_id = new.dedicated_hotel_id
    row.validator_fallback = new.validator_fallback
    row.fallback_after_minutes = new.fallback_after_minutes
    row.score_diff_z = new.score_diff_z
    row.runner_policy = new.runner_policy
    row.shadow_sample_per_hour = new.shadow_sample_per_hour
    row.replicates_per_agent = new.replicates_per_agent
    row.version = version + 1
    row.updated_by = change.actor
    row.updated_at = now
    session.add(
        CathedralEvalSettingsAudit(
            version=version + 1,
            actor=change.actor,
            reason=change.reason,
            before=before.model_dump(mode="json"),
            after=new.model_dump(mode="json"),
            created_at=now,
        )
    )
    await session.flush()
    logger.warning(
        "cathedral eval settings v%d by %s: mode %s -> %s",
        version + 1,
        change.actor,
        before.mode,
        new.mode,
    )
    return settings_view(new, row)


# ─── Leases ──────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class LeaseCandidate:
    agent_id: UUID
    miner_hotkey: str
    screened_image_sha256: str
    screened_image_upload_id: UUID
    bench_version: int
    seed: int
    seed_scope: str
    dataset_sha256: str | None
    season_id: UUID | None
    slice_sha256: str | None
    purpose: str
    replicate: int
    weight_eligible: bool


def lease_public(lease: CathedralEvalLease) -> LeasePublic:
    return LeasePublic(
        lease_id=lease.lease_id,
        nonce_hex=lease.nonce_hex,
        agent_id=str(lease.agent_id),
        miner_hotkey=lease.miner_hotkey,
        screened_image_sha256=lease.screened_image_sha256,
        bench_version=lease.bench_version,
        seed=lease.seed,
        seed_scope=lease.seed_scope,
        dataset_sha256=lease.dataset_sha256,
        dueling_season_id=lease.dueling_season_id,
        dueling_slice_sha256=lease.dueling_slice_sha256,
        generator_round_id=lease.generator_round_id,
        replicate=lease.replicate,
        issued_at=lease.issued_at,
        deadline=lease.deadline,
        runner_policy_digest=lease.runner_policy_digest,
        weight_eligible=lease.weight_eligible,
    )


def replicate_seed(agent_id: UUID, bench_version: int, replicate: int) -> int:
    """A fresh, stable seed per canary replicate.

    Stable so a poll refused while the dueling slice is prepared asks for the
    same slice next time instead of reserving a new one.
    """
    digest = hashlib.sha256(
        f"ditto.sn118.cathedral_replicate_seed.v1:{agent_id}:{bench_version}:"
        f"{replicate}".encode()
    ).digest()
    return int.from_bytes(digest[:8], "big") >> 2


async def _open_season_id(session: AsyncSession, bench_version: int) -> UUID | None:
    from ditto.api_server.dueling_seasons import open_season

    season = await open_season(session, bench_version)
    return season.id if season is not None else None


async def _shadow_candidate(
    session: AsyncSession,
    values: CathedralEvalSettingsValues,
    now: datetime,
    *,
    disable_dueling_seasons: bool = False,
) -> LeaseCandidate | None:
    issued_last_hour = await session.scalar(
        select(func.count())
        .select_from(CathedralEvalLease)
        .where(
            CathedralEvalLease.purpose == "shadow",
            CathedralEvalLease.created_at >= now - timedelta(hours=1),
        )
    )
    if int(issued_last_hour or 0) >= values.shadow_sample_per_hour:
        return None
    already = (
        select(CathedralEvalLease.lease_id)
        .where(
            CathedralEvalLease.agent_id == ValidatorTicket.agent_id,
            CathedralEvalLease.bench_version == ValidatorTicket.bench_version,
            CathedralEvalLease.purpose == "shadow",
            CathedralEvalLease.status != "requeued",
        )
        .exists()
    )
    # Columns only: validator_tickets is a hot table (barrier-read rule).
    rows = (
        await session.execute(
            select(
                ValidatorTicket.agent_id,
                ValidatorTicket.bench_version,
                ValidatorTicket.seed,
                ValidatorTicket.dataset_sha256,
                ValidatorTicket.dueling_season_id,
                ValidatorTicket.slice_sha256,
                Agent.miner_hotkey,
                Agent.screened_image_sha256,
                Agent.screened_image_upload_id,
            )
            .join(Agent, Agent.agent_id == ValidatorTicket.agent_id)
            .where(
                ValidatorTicket.issued_at >= now - SHADOW_LOOKBACK,
                ValidatorTicket.seed.is_not(None),
                ValidatorTicket.purpose.not_in(DIAGNOSTIC_LEASE_PURPOSES),
                Agent.screened_image_sha256.is_not(None),
                Agent.screened_image_upload_id.is_not(None),
                ~already,
            )
            .order_by(ValidatorTicket.issued_at.desc())
            .limit(SHADOW_CANDIDATE_SCAN)
        )
    ).all()
    open_seasons: dict[int, UUID | None] = {}
    for row in rows:
        season_id = row.dueling_season_id
        slice_sha256 = row.slice_sha256
        if is_dueling_bench_version(row.bench_version):
            if row.bench_version not in open_seasons:
                open_seasons[row.bench_version] = await _open_season_id(
                    session, row.bench_version
                )
            season = open_seasons[row.bench_version]
            if season is None:
                # Under PoPI enforce with disable_dueling_seasons=True, seasons
                # are intentionally disabled; lease cleanly without a season.
                if not disable_dueling_seasons:
                    continue
                season_id = None
                slice_sha256 = None
            elif row.dueling_season_id != season or row.slice_sha256 is None:
                # A ticket from a closed season is never paired against an open
                # season (the fold's rule too).
                continue
        return LeaseCandidate(
            agent_id=row.agent_id,
            miner_hotkey=row.miner_hotkey,
            screened_image_sha256=row.screened_image_sha256,
            screened_image_upload_id=row.screened_image_upload_id,
            bench_version=row.bench_version,
            seed=int(row.seed),
            seed_scope="agent",
            dataset_sha256=row.dataset_sha256,
            season_id=season_id,
            slice_sha256=slice_sha256,
            purpose="shadow",
            replicate=0,
            weight_eligible=False,
        )
    return None


async def _replicates_used(
    session: AsyncSession, agent_id: UUID, bench_version: int
) -> int:
    return int(
        await session.scalar(
            select(func.count())
            .select_from(CathedralEvalLease)
            .where(
                CathedralEvalLease.agent_id == agent_id,
                CathedralEvalLease.bench_version == bench_version,
                CathedralEvalLease.purpose.in_(("canary", "cutover")),
                CathedralEvalLease.status != "requeued",
            )
        )
        or 0
    )


async def _next_replicate(
    session: AsyncSession, agent_id: UUID, bench_version: int
) -> int:
    """Next unused replicate index (including requeued leases so seeds stay fresh)."""
    highest = await session.scalar(
        select(func.max(CathedralEvalLease.replicate)).where(
            CathedralEvalLease.agent_id == agent_id,
            CathedralEvalLease.bench_version == bench_version,
            CathedralEvalLease.purpose.in_(("canary", "cutover")),
        )
    )
    return 0 if highest is None else int(highest) + 1


async def _replicate_candidate(
    session: AsyncSession,
    values: CathedralEvalSettingsValues,
    purpose: str,
    *,
    disable_dueling_seasons: bool = False,
    replicates_needed: int = REPLICATES,
) -> LeaseCandidate | None:
    open_seasons: dict[int, UUID | None] = {}

    async def _season_for(bench_version: int) -> tuple[bool, UUID | None]:
        if not is_dueling_bench_version(bench_version):
            return True, None
        if bench_version not in open_seasons:
            open_seasons[bench_version] = await _open_season_id(session, bench_version)
        season = open_seasons[bench_version]
        if season is None and not disable_dueling_seasons:
            return False, None
        return True, season

    # Explicit canary list (mandatory for canary, prioritized first for cutover).
    for agent_id in values.canary_agent_ids:
        agent = (
            await session.execute(
                select(
                    Agent.miner_hotkey,
                    Agent.screened_image_sha256,
                    Agent.screened_image_upload_id,
                    Agent.status,
                ).where(Agent.agent_id == agent_id)
            )
        ).first()
        if (
            agent is None
            or agent.screened_image_sha256 is None
            or agent.screened_image_upload_id is None
        ):
            continue
        bench_version = await session.scalar(
            select(func.max(Score.bench_version)).where(Score.agent_id == agent_id)
        )
        if (
            bench_version is None
            and purpose in ("canary", "cutover")
            and agent.status == AgentStatus.EVALUATING
        ):
            # Newly uploaded EVALUATING agents explicitly named in canary_agent_ids
            # have no prior validator Score row yet; lease them on active_bench_version.
            bench_version = await active_bench_version(session)
        if bench_version is None:
            continue
        bv = int(bench_version)
        used = await _replicates_used(session, agent_id, bv)
        if used >= replicates_needed:
            continue
        next_rep = await _next_replicate(session, agent_id, bv)
        if next_rep > MAX_REPLICATE_INDEX:
            continue
        ok_season, season = await _season_for(bv)
        if not ok_season:
            continue
        dataset_sha256 = await session.scalar(
            select(BenchmarkDataset.sha256).where(
                BenchmarkDataset.agent_id == agent_id,
                BenchmarkDataset.bench_version == bv,
            )
        )
        return LeaseCandidate(
            agent_id=agent_id,
            miner_hotkey=agent.miner_hotkey,
            screened_image_sha256=agent.screened_image_sha256,
            screened_image_upload_id=agent.screened_image_upload_id,
            bench_version=bv,
            seed=replicate_seed(agent_id, bv, next_rep),
            seed_scope="agent",
            dataset_sha256=dataset_sha256,
            season_id=season,
            slice_sha256=None,
            purpose=purpose,
            replicate=next_rep,
            weight_eligible=True,
        )

    if purpose != "cutover":
        return None

    # General cutover: drain all eligible active-bench evaluating submissions
    # in FIFO order without requiring canary_agent_ids.
    active_bv = await active_bench_version(session)
    ok_season, season = await _season_for(active_bv)
    if not ok_season:
        return None

    used_leases = (
        select(func.count())
        .select_from(CathedralEvalLease)
        .where(
            CathedralEvalLease.agent_id == Agent.agent_id,
            CathedralEvalLease.bench_version == active_bv,
            CathedralEvalLease.purpose.in_(("canary", "cutover")),
            CathedralEvalLease.status != "requeued",
        )
        .correlate(Agent)
        .scalar_subquery()
    )
    rows = (
        await session.execute(
            select(
                Agent.agent_id,
                Agent.miner_hotkey,
                Agent.screened_image_sha256,
                Agent.screened_image_upload_id,
                used_leases.label("used"),
            )
            .where(
                Agent.status == AgentStatus.EVALUATING,
                Agent.shadow.is_(False),
                Agent.screened_image_sha256.is_not(None),
                Agent.screened_image_upload_id.is_not(None),
                used_leases < replicates_needed,
            )
            .order_by(Agent.created_at.asc(), Agent.agent_id.asc())
            .limit(CUTOVER_CANDIDATE_SCAN)
        )
    ).all()
    for row in rows:
        used = int(row.used or 0)
        if used >= replicates_needed:
            continue
        next_rep = await _next_replicate(session, row.agent_id, active_bv)
        if next_rep > MAX_REPLICATE_INDEX:
            continue
        dataset_sha256 = await session.scalar(
            select(BenchmarkDataset.sha256).where(
                BenchmarkDataset.agent_id == row.agent_id,
                BenchmarkDataset.bench_version == active_bv,
            )
        )
        return LeaseCandidate(
            agent_id=row.agent_id,
            miner_hotkey=row.miner_hotkey,
            screened_image_sha256=row.screened_image_sha256,
            screened_image_upload_id=row.screened_image_upload_id,
            bench_version=active_bv,
            seed=replicate_seed(row.agent_id, active_bv, next_rep),
            seed_scope="agent",
            dataset_sha256=dataset_sha256,
            season_id=season,
            slice_sha256=None,
            purpose="cutover",
            replicate=next_rep,
            weight_eligible=True,
        )
    return None


async def select_candidate(
    session: AsyncSession,
    values: CathedralEvalSettingsValues,
    now: datetime,
    *,
    disable_dueling_seasons: bool = False,
    replicates_needed: int = REPLICATES,
) -> LeaseCandidate | None:
    if values.mode == "shadow":
        return await _shadow_candidate(
            session,
            values,
            now,
            disable_dueling_seasons=disable_dueling_seasons,
        )
    if values.mode in ("canary", "cutover"):
        return await _replicate_candidate(
            session,
            values,
            values.mode,
            disable_dueling_seasons=disable_dueling_seasons,
            replicates_needed=replicates_needed,
        )
    return None


@dataclass(frozen=True)
class ResolvedSlice:
    season_id: UUID | None
    slice_sha256: str | None
    slice_bytes: bytes | None


async def resolve_slice(
    sessions: async_sessionmaker[AsyncSession] | None,
    candidate: LeaseCandidate,
    now: datetime,
    *,
    disable_dueling_seasons: bool = False,
    storage: S3StorageClient | None = None,
) -> ResolvedSlice | None:
    """The dueling slice the room needs, or ``None`` to refuse this poll."""
    if not is_dueling_bench_version(candidate.bench_version):
        return ResolvedSlice(None, None, None)
    if candidate.season_id is None and disable_dueling_seasons:
        return ResolvedSlice(None, None, None)
    if sessions is None:
        return None
    from ditto.api_server.dueling_seasons import (
        DuelingSliceUnavailable,
        resolve_dueling_slice,
    )

    try:
        lease = await resolve_dueling_slice(
            sessions,
            bench_version=candidate.bench_version,
            run_seed=candidate.seed,
            pinned_season_id=candidate.season_id if candidate.slice_sha256 else None,
            pinned_slice_sha256=candidate.slice_sha256,
            now=now,
            storage=storage,
        )
    except DuelingSliceUnavailable as exc:
        logger.info(
            "cathedral lease waits on dueling slice agent=%s: %s",
            candidate.agent_id,
            exc.detail,
        )
        return None
    if candidate.season_id is not None and lease.season_id != candidate.season_id:
        return None
    return ResolvedSlice(lease.season_id, lease.slice_sha256, lease.slice_bytes)


def runner_hotkey(lease_id: str) -> str:
    """The Platform-owned runner identity of one Cathedral lease.

    Relay admission locks the live ticket that owns a grant, keyed by
    ``(agent_id, bench_version, validator_hotkey)``. A room has no validator
    hotkey, so each lease gets its own identity, which no validator holds and
    which therefore can never sign a score.
    """
    return f"{RUNNER_PREFIX}{lease_id}"


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def mint_runner_grant(
    session: AsyncSession,
    *,
    lease: CathedralEvalLease,
    inference_config: InferenceProxyConfig,
    now: datetime,
) -> InferenceGrant | None:
    """The lease's ``cathedral_eval`` ticket and its ticket-scoped grant.

    The grant is minted exactly as a validator lease mints one
    (``ensure_inference_grant``), on a ticket whose deadline is the lease
    deadline, so the room's exchange, every relay admission and settlement
    run the validator code unchanged.
    """
    ticket = ValidatorTicket(
        agent_id=lease.agent_id,
        validator_hotkey=lease.runner_hotkey,
        slot_id="slot-0",
        status=TicketStatus.ISSUED,
        purpose=TicketPurpose.CATHEDRAL_EVAL,
        purpose_revision=1,
        issued_at=now,
        deadline=datetime.fromtimestamp(lease.deadline, UTC),
        bench_version=lease.bench_version,
        seed=lease.seed,
        dataset_sha256=lease.dataset_sha256,
        dueling_season_id=(
            UUID(lease.dueling_season_id) if lease.dueling_season_id else None
        ),
        slice_sha256=lease.dueling_slice_sha256,
        attempt_count=1,
    )
    session.add(ticket)
    await session.flush()
    return await ensure_inference_grant(session, ticket=ticket, config=inference_config)


async def close_runner_ticket(
    session: AsyncSession, lease: CathedralEvalLease, now: datetime
) -> None:
    """Revoke the room's exchange bearer, its grant and its ticket."""
    lease.exchange_token_digest = None
    ticket = await session.get(
        ValidatorTicket,
        (lease.agent_id, lease.bench_version, lease.runner_hotkey),
        with_for_update=True,
    )
    if ticket is None:
        return
    await revoke_ticket_inference(session, ticket=ticket, now=now)
    if ticket.status == TicketStatus.ISSUED:
        ticket.status = TicketStatus.EXPIRED


async def expire_overdue(session: AsyncSession, now: datetime) -> None:
    """Close leases past their deadline. Terminal; never re-leased."""
    overdue = (
        await session.scalars(
            select(CathedralEvalLease)
            .where(
                CathedralEvalLease.status.in_(ACTIVE_STATUSES),
                CathedralEvalLease.deadline < int(now.timestamp()),
            )
            .with_for_update(skip_locked=True)
        )
    ).all()
    for lease in overdue:
        lease.status = "expired"
        lease.updated_at = now
        lease.finished_at = now
        await close_runner_ticket(session, lease, now)


async def issue_lease(
    session: AsyncSession,
    *,
    candidate: LeaseCandidate,
    resolved: ResolvedSlice,
    policy: RunnerPolicy,
    worker_id: str,
    now: datetime,
) -> CathedralEvalLease | None:
    """Insert one lease under the issuance lock, re-checking every cap.

    The caller owns the transaction. ``None`` means a cap or a concurrent
    issuer got there first; the worker polls again later.
    """
    await session.execute(
        select(func.pg_advisory_xact_lock(func.hashtext(LEASE_LOCK_KEY)))
    )
    values, _ = await load_settings(session)
    if values.mode == "off" or values.runner_policy is None:
        return None
    current = parse_policy(values.runner_policy)
    if current is None or current.digest() != policy.digest():
        return None
    await expire_overdue(session, now)
    active = int(
        await session.scalar(
            select(func.count())
            .select_from(CathedralEvalLease)
            .where(CathedralEvalLease.status.in_(ACTIVE_STATUSES))
        )
        or 0
    )
    if active >= values.max_concurrent_rooms:
        return None
    # Re-check the candidate's own budget under the lock.
    if candidate.purpose == "shadow":
        taken = await session.scalar(
            select(
                exists().where(
                    CathedralEvalLease.agent_id == candidate.agent_id,
                    CathedralEvalLease.bench_version == candidate.bench_version,
                    CathedralEvalLease.purpose == "shadow",
                    CathedralEvalLease.status != "requeued",
                )
            )
        )
        if taken:
            return None
    else:
        from ditto.api_server import popi as popi_lane

        popi_settings, _ = await popi_lane.load_settings(session)
        replicates_needed = effective_replicates(values, popi_settings.mode)
        used = await _replicates_used(
            session, candidate.agent_id, candidate.bench_version
        )
        next_rep = await _next_replicate(
            session, candidate.agent_id, candidate.bench_version
        )
        if (
            used >= replicates_needed
            or next_rep != candidate.replicate
            or next_rep > MAX_REPLICATE_INDEX
        ):
            return None
    issued_at = int(now.timestamp())
    lease = CathedralEvalLease(
        lease_id=f"cel_{secrets.token_hex(16)}",
        nonce_hex=secrets.token_bytes(32).hex(),
        agent_id=candidate.agent_id,
        miner_hotkey=candidate.miner_hotkey,
        screened_image_sha256=candidate.screened_image_sha256,
        bench_version=candidate.bench_version,
        seed=candidate.seed,
        seed_scope=candidate.seed_scope,
        dataset_sha256=candidate.dataset_sha256,
        dueling_season_id=(
            str(resolved.season_id) if resolved.season_id is not None else None
        ),
        dueling_slice_sha256=resolved.slice_sha256,
        generator_round_id=None,
        replicate=candidate.replicate,
        issued_at=issued_at,
        deadline=issued_at + int(LEASE_TTL.total_seconds()),
        runner_policy_digest=policy.digest(),
        runner_policy=policy.to_json(),
        weight_eligible=candidate.weight_eligible,
        status="issued",
        purpose=candidate.purpose,
        worker_id=worker_id,
        runner_hotkey="",
        created_at=now,
        updated_at=now,
    )
    lease.runner_hotkey = runner_hotkey(lease.lease_id)
    session.add(lease)
    await session.flush()
    return lease


def slice_b64(resolved: ResolvedSlice) -> str | None:
    if resolved.slice_bytes is None:
        return None
    return base64.b64encode(resolved.slice_bytes).decode("ascii")


# ─── Ingest ──────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class IngestOutcome:
    attestation: CathedralEvalAttestation
    lease_status: str


def _bounded(text: str | None) -> str | None:
    return text[:DETAIL_MAX] if text is not None else None


async def ingest_result(
    session: AsyncSession,
    *,
    lease_id: str,
    bundle: dict[str, Any],
    now: datetime,
) -> IngestOutcome:
    """Verify one bundle and store it, verified or rejected. Caller's txn."""
    lease = await session.scalar(
        select(CathedralEvalLease)
        .where(CathedralEvalLease.lease_id == lease_id)
        .with_for_update()
    )
    if lease is None:
        raise HTTPException(404, "unknown Cathedral eval lease")
    prior = await session.scalar(
        select(CathedralEvalAttestation.bundle_sha256).where(
            CathedralEvalAttestation.lease_id == lease_id
        )
    )
    if prior is not None:
        raise HTTPException(409, f"lease already has a result: {prior}")
    if lease.status not in ACTIVE_STATUSES:
        raise HTTPException(409, f"lease is {lease.status}; it takes no result")
    if lease.deadline <= int(now.timestamp()):
        raise HTTPException(409, "lease deadline passed; it takes no result")
    digest = bundle_sha256(bundle)
    # Platform half of step 8: has any *other* stored attestation already
    # spent this nonce? (Leases hold unique nonces, so this is a backstop.)
    replayed = bool(
        await session.scalar(
            select(
                exists().where(
                    CathedralEvalAttestation.lease_id == CathedralEvalLease.lease_id,
                    CathedralEvalLease.nonce_hex == lease.nonce_hex,
                    CathedralEvalAttestation.lease_id != lease_id,
                )
            )
        )
    )
    verdict = None
    code: str | None = None
    detail: str | None = None
    try:
        policy = RunnerPolicy.from_json(lease.runner_policy)
        verdict = verify_bundle(
            bundle,
            lease_public(lease),
            policy,
            now=now,
            nonce_seen=lambda _nonce: replayed,
        )
    except VerificationError as exc:
        code, detail = exc.code, exc.detail
    statement = verdict.statement if verdict is not None else {}
    row = CathedralEvalAttestation(
        lease_id=lease.lease_id,
        agent_id=lease.agent_id,
        bench_version=lease.bench_version,
        purpose=lease.purpose,
        bundle_sha256=digest,
        bundle=bundle,
        platform_verdict="verified" if verdict is not None else "rejected",
        rejection_code=code,
        detail=_bounded(detail),
        verifier_package_version=VERIFIER_VERSION,
        composite_micros=statement.get("composite_micros"),
        composite_stderr_micros=statement.get("composite_stderr_micros"),
        cost_nano_usd=statement.get("cost_nano_usd"),
        wall_ms=statement.get("wall_ms"),
        hotel=verdict.hotel[:128] if verdict is not None else None,
        measurement=verdict.measurement if verdict is not None else None,
        tenancy=verdict.tenancy[:32] if verdict is not None else None,
        created_at=now,
    )
    try:
        async with session.begin_nested():
            session.add(row)
            await session.flush()
    except IntegrityError:
        raise HTTPException(
            409, "this bundle was already submitted for another lease"
        ) from None
    lease.status = "verified" if verdict is not None else "rejected"
    await close_runner_ticket(session, lease, now)
    lease.updated_at = now
    lease.finished_at = now
    if (
        verdict is not None
        and lease.weight_eligible
        and lease.purpose
        in (
            "canary",
            "cutover",
        )
    ):
        await _record_verified_cathedral_score(
            session,
            lease=lease,
            attestation=row,
            statement=statement,
            verdict=verdict,
            now=now,
        )
    if verdict is None:
        logger.warning(
            "cathedral bundle rejected lease=%s agent=%s code=%s",
            lease.lease_id,
            lease.agent_id,
            code,
        )
    return IngestOutcome(attestation=row, lease_status=lease.status)


async def _record_verified_cathedral_score(
    session: AsyncSession,
    *,
    lease: CathedralEvalLease,
    attestation: CathedralEvalAttestation,
    statement: Mapping[str, Any],
    verdict: Any,
    now: datetime,
) -> None:
    """Fold a verified weight-eligible Cathedral bundle into ``scores`` and status.

    Records one ``Score`` row keyed by ``(agent_id, bench_version, runner_hotkey)``
    with ``signature=None`` (validators verify the Cathedral attestation bundles
    offline via ``cathedral_bundle_sha256s``). Once the agent has met its
    effective replicate threshold, transitions ``evaluating -> scored`` so both
    the PoPI Stage-1 council loop and the scoring ledger pick it up immediately.
    """
    from ditto.api_server import popi as popi_lane

    def _unit_interval(micros: Any) -> float:
        return max(0.0, min(1.0, int(micros) / 1_000_000))

    composite = _unit_interval(statement["composite_micros"])
    tool_mean = _unit_interval(statement["tool_mean_micros"])
    memory_mean = _unit_interval(statement["memory_mean_micros"])
    composite_stderr = int(statement["composite_stderr_micros"]) / 1_000_000
    median_ms = max(0, int(statement["p50_case_ms"]))
    n_cases = max(0, int(statement["n_cases"]))
    run_id = str(statement.get("run_id") or f"cathedral:{lease.lease_id}")
    dueling_season_id = (
        UUID(lease.dueling_season_id) if lease.dueling_season_id is not None else None
    )
    score_details = {
        "source": "cathedral_eval",
        "lease_id": lease.lease_id,
        "bundle_sha256": attestation.bundle_sha256,
        "composite_stderr": composite_stderr,
        "cost_nano_usd": int(statement["cost_nano_usd"]),
        "wall_ms": int(statement["wall_ms"]),
        "hotel": verdict.hotel,
        "measurement": verdict.measurement,
        "tenancy": verdict.tenancy,
    }
    existing = await session.get(
        Score, (lease.agent_id, lease.bench_version, lease.runner_hotkey)
    )
    if existing is None:
        session.add(
            Score(
                agent_id=lease.agent_id,
                bench_version=lease.bench_version,
                validator_hotkey=lease.runner_hotkey,
                run_id=run_id,
                signature=None,
                seed=int(statement["seed"]),
                composite=composite,
                tool_mean=tool_mean,
                memory_mean=memory_mean,
                median_ms=median_ms,
                n=n_cases,
                model_calls=int(statement["requests"]),
                model_prompt_tokens=int(statement["prompt_tokens"]),
                model_completion_tokens=int(statement["completion_tokens"]),
                dueling_season_id=dueling_season_id,
                details=score_details,
                generated_at=now,
                created_at=now,
                updated_at=now,
            )
        )
    else:
        existing.run_id = run_id
        existing.seed = int(statement["seed"])
        existing.composite = composite
        existing.tool_mean = tool_mean
        existing.memory_mean = memory_mean
        existing.median_ms = median_ms
        existing.n = n_cases
        existing.model_calls = int(statement["requests"])
        existing.model_prompt_tokens = int(statement["prompt_tokens"])
        existing.model_completion_tokens = int(statement["completion_tokens"])
        existing.dueling_season_id = dueling_season_id
        existing.details = score_details
        existing.generated_at = now
        existing.updated_at = now
    await session.flush()

    agent = await session.get(Agent, lease.agent_id, with_for_update=True)
    if agent is None or agent.status != AgentStatus.EVALUATING:
        return
    values, _ = await load_settings(session)
    popi_settings, _ = await popi_lane.load_settings(session)
    needed = effective_replicates(values, popi_settings.mode)
    verified_replicates = int(
        await session.scalar(
            select(func.count())
            .select_from(CathedralEvalAttestation)
            .join(
                CathedralEvalLease,
                CathedralEvalLease.lease_id == CathedralEvalAttestation.lease_id,
            )
            .where(
                CathedralEvalLease.agent_id == lease.agent_id,
                CathedralEvalLease.bench_version == lease.bench_version,
                CathedralEvalLease.weight_eligible.is_(True),
                CathedralEvalLease.purpose.in_(("canary", "cutover")),
                CathedralEvalAttestation.platform_verdict == "verified",
            )
        )
        or 0
    )
    if verified_replicates >= needed:
        agent.status = AgentStatus.SCORED
        logger.info(
            "cathedral eval finalized agent=%s v%d -> scored (%d/%d replicates)",
            lease.agent_id,
            lease.bench_version,
            verified_replicates,
            needed,
        )


async def record_failure(
    session: AsyncSession,
    *,
    lease_id: str,
    code: str,
    detail: str | None,
    now: datetime,
) -> CathedralEvalLease:
    """Park the lease as infrastructure. Never a miner fault, never retried."""
    lease = await session.scalar(
        select(CathedralEvalLease)
        .where(CathedralEvalLease.lease_id == lease_id)
        .with_for_update()
    )
    if lease is None:
        raise HTTPException(404, "unknown Cathedral eval lease")
    if lease.status not in ACTIVE_STATUSES:
        raise HTTPException(409, f"lease is {lease.status}; it takes no failure")
    lease.status = "infra_failed"
    await close_runner_ticket(session, lease, now)
    lease.failure_code = code
    lease.failure_detail = _bounded(detail)
    lease.updated_at = now
    lease.finished_at = now
    return lease


async def requeue_lease(
    session: AsyncSession,
    *,
    lease_id: str,
    payload: CathedralLeaseRequeueRequest,
    now: datetime,
) -> CathedralLeaseRequeueResponse:
    """Explicitly release an ``infra_failed`` or ``expired`` lease slot.

    Manual operator action only (never automatic): preserves the original lease
    row as ``requeued`` and writes an immutable audit row so a fresh lease with
    a new replicate index and seed can be issued on the next worker poll.
    """
    expected = lease_requeue_confirmation(lease_id)
    if payload.confirmation != expected:
        raise HTTPException(422, f"confirmation must be exactly {expected!r}")
    lease = await session.scalar(
        select(CathedralEvalLease)
        .where(CathedralEvalLease.lease_id == lease_id)
        .with_for_update()
    )
    if lease is None:
        raise HTTPException(404, "unknown Cathedral eval lease")
    if lease.status not in REQUEUEABLE_STATUSES:
        raise HTTPException(
            409,
            (
                f"lease is {lease.status}; only infra_failed or expired leases "
                "can be requeued"
            ),
        )
    has_attestation = await session.scalar(
        select(exists().where(CathedralEvalAttestation.lease_id == lease_id))
    )
    if has_attestation:
        raise HTTPException(
            409, "lease already has a recorded attestation and cannot be requeued"
        )
    previous_status = lease.status
    lease.status = "requeued"
    lease.updated_at = now
    session.add(
        CathedralEvalLeaseRequeue(
            lease_id=lease.lease_id,
            agent_id=lease.agent_id,
            bench_version=lease.bench_version,
            previous_status=previous_status,
            actor=payload.actor,
            reason=payload.reason,
            created_at=now,
        )
    )
    await session.flush()
    logger.warning(
        "cathedral eval lease %s requeued by %s (agent=%s v%d prev=%s): %s",
        lease.lease_id,
        payload.actor,
        lease.agent_id,
        lease.bench_version,
        previous_status,
        payload.reason,
    )
    return CathedralLeaseRequeueResponse(
        lease_id=lease.lease_id,
        agent_id=lease.agent_id,
        bench_version=lease.bench_version,
        previous_status=previous_status,  # type: ignore[arg-type]
        lease_status="requeued",
        actor=payload.actor,
        reason=payload.reason,
        requeued_at=now,
    )


# ─── Reads ───────────────────────────────────────────────────────────────────


def _micros(value: int | None) -> float | None:
    return value / 1_000_000 if value is not None else None


ATTESTATION_SUMMARY_COLUMNS: Final = (
    CathedralEvalAttestation.id,
    CathedralEvalAttestation.lease_id,
    CathedralEvalAttestation.agent_id,
    CathedralEvalAttestation.bench_version,
    CathedralEvalAttestation.purpose,
    CathedralEvalAttestation.bundle_sha256,
    CathedralEvalAttestation.platform_verdict,
    CathedralEvalAttestation.rejection_code,
    CathedralEvalAttestation.detail,
    CathedralEvalAttestation.verifier_package_version,
    CathedralEvalAttestation.composite_micros,
    CathedralEvalAttestation.composite_stderr_micros,
    CathedralEvalAttestation.cost_nano_usd,
    CathedralEvalAttestation.wall_ms,
    CathedralEvalAttestation.hotel,
    CathedralEvalAttestation.measurement,
    CathedralEvalAttestation.tenancy,
    CathedralEvalAttestation.created_at,
)
"""Every summary column except the bundle itself (hot-path rule)."""


def attestation_row(
    row: Any, *, verified_by: int = 0, rejected_by: int = 0
) -> CathedralAttestationRow:
    return CathedralAttestationRow(
        id=row.id,
        lease_id=row.lease_id,
        agent_id=row.agent_id,
        bench_version=row.bench_version,
        purpose=row.purpose,
        bundle_sha256=row.bundle_sha256,
        platform_verdict=row.platform_verdict,
        rejection_code=row.rejection_code,
        detail=row.detail,
        verifier_package_version=row.verifier_package_version,
        composite=_micros(row.composite_micros),
        composite_stderr=_micros(row.composite_stderr_micros),
        cost_usd=(row.cost_nano_usd / 1e9 if row.cost_nano_usd is not None else None),
        wall_ms=row.wall_ms,
        hotel=row.hotel,
        measurement=row.measurement,
        tenancy=row.tenancy,
        validator_verified=verified_by,
        validator_rejected=rejected_by,
        created_at=row.created_at,
    )


async def verdict_counts(
    session: AsyncSession, bundle_shas: Sequence[str]
) -> dict[str, tuple[int, int]]:
    if not bundle_shas:
        return {}
    rows = await session.execute(
        select(
            CathedralEvalValidatorVerdict.bundle_sha256,
            func.count().filter(CathedralEvalValidatorVerdict.verdict == "verified"),
            func.count().filter(CathedralEvalValidatorVerdict.verdict == "rejected"),
        )
        .where(CathedralEvalValidatorVerdict.bundle_sha256.in_(list(bundle_shas)))
        .group_by(CathedralEvalValidatorVerdict.bundle_sha256)
    )
    return {sha: (int(v), int(r)) for sha, v, r in rows.tuples()}


async def count_disagreements(session: AsyncSession) -> int:
    """Validator verdicts that differ from Platform's on the same bundle."""
    return int(
        await session.scalar(
            select(func.count())
            .select_from(CathedralEvalValidatorVerdict)
            .join(
                CathedralEvalAttestation,
                CathedralEvalAttestation.bundle_sha256
                == CathedralEvalValidatorVerdict.bundle_sha256,
            )
            .where(
                CathedralEvalValidatorVerdict.verdict
                != CathedralEvalAttestation.platform_verdict
            )
        )
        or 0
    )


# ─── Shadow diffs ────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class ShadowPair:
    agent_id: UUID
    bench_version: int
    cathedral_composite: float
    cathedral_stderr: float
    validator_composites: tuple[float, ...]
    validator_stderrs: tuple[float, ...]


def shadow_diff_row(pair: ShadowPair, *, z_limit: float) -> CathedralShadowDiffRow:
    """c vs median(v); z = diff / sqrt(se_c² + se_v²); within = |z| ≤ z_limit.

    ``se_v`` is the median of the validator scores' own stderrs (the same
    per-run quantity Cathedral reports). With a zero combined stderr only an
    exact match is within the band.
    """
    v_median = statistics.median(pair.validator_composites)
    se_v = statistics.median(pair.validator_stderrs) if pair.validator_stderrs else 0.0
    diff = pair.cathedral_composite - v_median
    se = math.sqrt(pair.cathedral_stderr**2 + se_v**2)
    z = diff / se if se > 0 else None
    within = abs(z) <= z_limit if z is not None else diff == 0
    return CathedralShadowDiffRow(
        agent_id=pair.agent_id,
        bench_version=pair.bench_version,
        cathedral_composite=pair.cathedral_composite,
        cathedral_stderr=pair.cathedral_stderr,
        validator_median_composite=v_median,
        validator_stderr=se_v,
        validator_scores=len(pair.validator_composites),
        diff=diff,
        z=z,
        within=within,
    )


def shadow_summary(
    rows: Sequence[CathedralShadowDiffRow], *, disagreements: int, z_limit: float
) -> CathedralShadowSummary:
    """Exit-criteria inputs for shadow (design §9 phase 2)."""
    n = len(rows)
    within = sum(1 for row in rows if row.within)
    diffs = [row.diff for row in rows]
    mean = statistics.fmean(diffs) if diffs else None
    ci: tuple[float, float] | None = None
    if mean is not None and n >= 2:
        half = 1.96 * statistics.stdev(diffs) / math.sqrt(n)
        ci = (mean - half, mean + half)
    return CathedralShadowSummary(
        n_agents=n,
        n_within=within,
        pct_within=(within / n if n else None),
        mean_diff=mean,
        mean_diff_ci95=ci,
        verifier_disagreements=disagreements,
        score_diff_z=z_limit,
    )


async def shadow_pairs(
    session: AsyncSession, *, now: datetime | None = None
) -> list[ShadowPair]:
    """Latest verified shadow attestation per agent paired with validator scores.

    Bounded to ``SHADOW_LOOKBACK`` so public and admin status endpoints do not
    scan unbounded historical shadow attestations on every request.
    """
    cutoff = (now or datetime.now(UTC)) - SHADOW_LOOKBACK
    attested = (
        await session.execute(
            select(
                CathedralEvalAttestation.agent_id,
                CathedralEvalAttestation.bench_version,
                CathedralEvalAttestation.composite_micros,
                CathedralEvalAttestation.composite_stderr_micros,
            )
            .where(
                CathedralEvalAttestation.platform_verdict == "verified",
                CathedralEvalAttestation.purpose == "shadow",
                CathedralEvalAttestation.composite_micros.is_not(None),
                CathedralEvalAttestation.created_at >= cutoff,
            )
            .order_by(CathedralEvalAttestation.id.desc())
        )
    ).all()
    latest: dict[tuple[UUID, int], tuple[int, int]] = {}
    for row in attested:
        latest.setdefault(
            (row.agent_id, row.bench_version),
            (int(row.composite_micros), int(row.composite_stderr_micros or 0)),
        )
    if not latest:
        return []
    agent_ids = list({agent for agent, _ in latest})
    # Columns only; ``details`` holds per-case payloads (hot-path rule).
    scores = (
        await session.execute(
            select(
                Score.agent_id,
                Score.bench_version,
                Score.composite,
                Score.details["composite_stderr"].as_float(),
            ).where(
                Score.agent_id.in_(agent_ids),
                ~Score.validator_hotkey.startswith(RUNNER_PREFIX),
            )
        )
    ).all()
    by_key: dict[tuple[UUID, int], list[tuple[float, float | None]]] = {}
    for agent_id, bench_version, composite, stderr in scores:
        by_key.setdefault((agent_id, bench_version), []).append((composite, stderr))
    pairs: list[ShadowPair] = []
    for key, (c_micros, se_micros) in latest.items():
        validator = by_key.get(key)
        if not validator:
            continue
        pairs.append(
            ShadowPair(
                agent_id=key[0],
                bench_version=key[1],
                cathedral_composite=c_micros / 1_000_000,
                cathedral_stderr=se_micros / 1_000_000,
                validator_composites=tuple(c for c, _ in validator),
                validator_stderrs=tuple(s for _, s in validator if s is not None),
            )
        )
    pairs.sort(key=lambda pair: str(pair.agent_id))
    return pairs


# ─── Ledger binding (canary / cutover) ───────────────────────────────────────


async def ledger_bundle_refs(
    session: AsyncSession, entries: Mapping[UUID, tuple[str, int]]
) -> dict[UUID, list[str]]:
    """Verified weight-eligible bundles per ledger entry (canary / cutover).

    ``entries`` maps each entry's agent to its ``(miner_hotkey,
    bench_version)``: a bundle is referenced only when its Platform lease
    names that same agent, miner and bench version and is weight-eligible
    (#3820 folds nothing else). Empty while the mode is off or shadow, so the
    field stays absent and the ledger bytes and digest are unchanged: one
    primary-key scalar read. An entry appears only once it holds
    ``REPLICATES`` verified bundles, so a partial set never reaches the fold.
    """
    if not entries:
        return {}
    values, _ = await load_settings(session)
    if values.mode not in ("canary", "cutover"):
        return {}
    from ditto.api_server import popi as popi_lane

    popi_settings, _ = await popi_lane.load_settings(session)
    needed = effective_replicates(values, popi_settings.mode)
    rows = (
        await session.execute(
            select(
                CathedralEvalLease.agent_id,
                CathedralEvalLease.miner_hotkey,
                CathedralEvalLease.bench_version,
                CathedralEvalAttestation.bundle_sha256,
            )
            .join(
                CathedralEvalAttestation,
                CathedralEvalAttestation.lease_id == CathedralEvalLease.lease_id,
            )
            .where(
                CathedralEvalLease.agent_id.in_(list(entries)),
                CathedralEvalLease.weight_eligible.is_(True),
                CathedralEvalLease.purpose.in_(("canary", "cutover")),
                CathedralEvalAttestation.platform_verdict == "verified",
            )
            .order_by(CathedralEvalLease.agent_id, CathedralEvalLease.replicate)
        )
    ).all()
    out: dict[UUID, list[str]] = {}
    for agent_id, miner, bench_version, sha in rows:
        if entries.get(agent_id) == (miner, bench_version):
            out.setdefault(agent_id, []).append(sha)
    return {
        agent: shas[:LEDGER_REFS_MAX]
        for agent, shas in out.items()
        if len(shas) >= needed
    }


async def verifier_fleet_readiness(
    session: AsyncSession, now: datetime
) -> tuple[int, int, bool]:
    """``(live, ready, fleet_ready)`` for the Cathedral cutover gate.

    Ready means heartbeat protocol >= 38 and ``cathedral_verifier.mode ==
    "enforce"``, over every weight setter heartbeating within
    ``HEARTBEAT_FRESHNESS``. An empty live fleet is not ready. No force.
    """
    rows = (
        await session.execute(
            select(
                ValidatorHeartbeat.protocol_version,
                ValidatorHeartbeat.cathedral_verifier["mode"].as_string(),
            ).where(ValidatorHeartbeat.seen_at >= now - HEARTBEAT_FRESHNESS)
        )
    ).all()
    ready = sum(
        1
        for protocol, mode in rows
        if protocol >= CATHEDRAL_VERIFIER_PROTOCOL and mode == "enforce"
    )
    return len(rows), ready, bool(rows) and ready == len(rows)


def replicate_median_micros(composites: Sequence[int]) -> int:
    """Median of the replicate composites: the cutover score (design §7)."""
    return int(statistics.median_low(composites))
