"""Core service for the ``model_training`` (Data + Methodology + Weights) competition.

Build contract: ``docs/research/cpm/model-training-competition-v1.md``.

Key responsibilities:
* Whole-object CAS settings revisions (empty or corrupt row resolves to ``mode=off``).
* Two-transaction non-blocking bundle screening (no DB transaction held across
  Hugging Face / Hippius downloads).
* Order-invariant canonical recipe/dataset/bundle hashing and retroactive
  ``commitment_block`` priority deduplication.
* Paired King ``M`` season lifecycle: reference run first, pinned ``gpu_sku``,
  KL drift + recitation + paired-z crown gate, automatic leader crowning on
  season rotation, and monotonic embargoed-to-released public publication of
  crowned winners (while losing bundles stay private).
* Commit-before-send Ditto Credits admission charge executor protocol
  (``SimulatedCreditChargeExecutor`` default; live HTTP debit fails closed until
  configured; scorer ``infra`` faults queue automatic refunds).
* Background loop (``ModelTrainingLoop``) that rotates seasons, releases
  expired winner embargoes, and drains screening without touching hot tables.
* DITTO-3938 verification lanes (contract section 9): optimistic eval-first
  runs for ``recipe_data_weights`` with a secret-seeded audit lottery, PoL
  checkpoint spot-checks and full-retrain reproducibility gates, fraud
  cooldowns, and attested-sandbox receipts that skip retraining entirely.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import secrets
import shutil
import tempfile
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Protocol
from uuid import UUID, uuid4

import httpx
from pydantic import ValidationError
from sqlalchemy import and_, exists, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from ditto.api_models.model_training import (
    MAX_FAULT_DETAIL_CHARS,
    MAX_REJECT_REASON_CHARS,
    TRAINING_SCORE_VERSION,
    CrownedReleaseEntry,
    CrownedReleaseListResponse,
    ModelTrainingBoardEntry,
    ModelTrainingBoardResponse,
    ModelTrainingCreditChargeView,
    ModelTrainingFaultRequest,
    ModelTrainingLedgerEntry,
    ModelTrainingLedgerResponse,
    ModelTrainingManifest,
    ModelTrainingResultRequest,
    ModelTrainingRunSummary,
    ModelTrainingSeasonView,
    ModelTrainingSettings,
    ModelTrainingSpotCheckResultRequest,
    ModelTrainingSpotCheckSegment,
    ModelTrainingSubmissionSummary,
    TrainingRecipe,
    audit_draw,
    is_crown_eligible,
    season_commitment,
    season_seeds,
    training_composite_score,
    verification_allows_crown,
)
from ditto.db.models import (
    ModelTrainingCreditCharge,
    ModelTrainingPenalty,
    ModelTrainingRun,
    ModelTrainingScorerHeartbeat,
    ModelTrainingSeason,
    ModelTrainingSettingsRevision,
    ModelTrainingSubmission,
)
from ditto.model_training_artifacts import (
    ArtifactRejected,
    ArtifactUnavailable,
    BundleFetcher,
    BundleScreenResult,
    HuggingFaceBundleFetcher,
    fetch_and_screen_bundle,
)
from ditto.model_training_verification import (
    AttestationRejected,
    evaluate_spot_check,
    sample_spot_check_segments,
    verify_training_attestation,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from ditto.chain.models import BlockInfo

logger = logging.getLogger(__name__)

GLOBAL_SCOPE = "*"
DEFAULT_SETTINGS = ModelTrainingSettings()
ACTIVE_STATUSES = ("queued", "scored")
OPEN_RUN_STATUSES = ("queued", "leased")
SCREENING_LEASE = timedelta(hours=1)
SCREENING_RETRY_BACKOFF = timedelta(minutes=10)
MAX_SCREENING_ATTEMPTS = 5
SCORE_TOLERANCE = 1e-6
SCREENING_DISK_HEADROOM_BYTES = 2 << 30
SCREEN_DIR_ENV = "DITTO_MODEL_TRAINING_SCREEN_DIR"
SCORER_LIVE_WINDOW = timedelta(minutes=10)
_MAX_LEASE_SCAN = 64

# Fault kinds caused by the miner's recipe/dataset rather than scorer host infra.
MINER_REJECT_FAULTS = frozenset(
    {
        "training_failed",
        "invalid_recipe",
        "invalid_dataset",
        "kl_out_of_bounds",
        "recitation_exceeded",
        "invalid_checkpoint",
        "invalid_weights",
    }
)
VERIFY_WORK_KINDS = frozenset({"verify_spot_check", "verify_full_retrain"})


def _lock_key(name: str) -> int:
    return int.from_bytes(
        hashlib.sha256(name.encode()).digest()[:8], "big", signed=True
    )


_SEASON_LOCK_KEY = _lock_key("model-training-season")


def _aware(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def _truncate(text_val: str, limit: int) -> str:
    return text_val if len(text_val) <= limit else text_val[:limit]


# --- Ditto Credits admission fee adapter ------------------------------------


@dataclass(frozen=True)
class DittoTrainingCreditsConfig:
    """Configuration for live Ditto Credits admission fees (off by default)."""

    enabled: bool = False
    charge_url: str | None = None
    api_token: str | None = None
    timeout_seconds: float = 10.0

    @property
    def configured(self) -> bool:
        return bool(self.enabled and self.charge_url and self.api_token)


@dataclass(frozen=True)
class CreditChargeOutcome:
    status: str  # "charged" | "failed" | "uncertain"
    external_receipt: str | None = None
    error_detail: str | None = None


class CreditChargeExecutor(Protocol):
    """Idempotent Ditto Credits charge adapter."""

    live: bool

    async def charge(
        self,
        *,
        ditto_user_id: str,
        amount_microusd: int,
        idempotency_key: str,
        submission_id: UUID,
    ) -> CreditChargeOutcome: ...


class SimulatedCreditChargeExecutor:
    """Rehearsal-only credit executor (never moves real balances)."""

    live: bool = False

    async def charge(
        self,
        *,
        ditto_user_id: str,
        amount_microusd: int,
        idempotency_key: str,
        submission_id: UUID,
    ) -> CreditChargeOutcome:
        _ = (ditto_user_id, amount_microusd, submission_id)
        return CreditChargeOutcome(
            status="charged",
            external_receipt=f"sim:{idempotency_key}",
        )


class LiveCreditChargeExecutor:
    """Idempotent HTTP Ditto Credits debit adapter (fail-closed until configured)."""

    live: bool = True

    def __init__(
        self,
        config: DittoTrainingCreditsConfig,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._config = config
        self._client = httpx.AsyncClient(
            timeout=config.timeout_seconds,
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def charge(
        self,
        *,
        ditto_user_id: str,
        amount_microusd: int,
        idempotency_key: str,
        submission_id: UUID,
    ) -> CreditChargeOutcome:
        if not self._config.configured or not self._config.charge_url:
            return CreditChargeOutcome(
                status="failed",
                error_detail="model_training credits billing is not configured",
            )
        try:
            resp = await self._client.post(
                self._config.charge_url,
                headers={
                    "Authorization": f"Bearer {self._config.api_token}",
                    "Idempotency-Key": idempotency_key,
                },
                json={
                    "ditto_user_id": ditto_user_id,
                    "amount_microusd": amount_microusd,
                    "idempotency_key": idempotency_key,
                    "submission_id": str(submission_id),
                    "reason": "model_training_admission_fee",
                },
            )
        except httpx.HTTPError as exc:
            return CreditChargeOutcome(
                status="uncertain",
                error_detail=_truncate(f"credit debit transport error: {exc}", 500),
            )

        data: object = None
        with contextlib.suppress(ValueError):
            data = resp.json()

        if 200 <= resp.status_code < 300 and isinstance(data, dict):
            raw_status = str(data.get("status", "charged")).strip().lower()
            receipt = (
                data.get("receipt_id")
                or data.get("transaction_id")
                or data.get("charge_id")
                or data.get("id")
            )
            if raw_status in {"charged", "confirmed", "settled", "completed"}:
                if isinstance(receipt, str) and receipt.strip():
                    return CreditChargeOutcome(
                        status="charged", external_receipt=receipt.strip()[:256]
                    )
                return CreditChargeOutcome(
                    status="uncertain",
                    error_detail="credit debit response missing receipt identifier",
                )
            if raw_status in {"failed", "rejected", "insufficient_funds"}:
                detail = str(data.get("error") or data.get("detail") or raw_status)
                return CreditChargeOutcome(
                    status="failed", error_detail=_truncate(detail, 500)
                )
            return CreditChargeOutcome(
                status="uncertain",
                error_detail=_truncate(
                    f"unrecognized credit debit status: {raw_status!r}", 500
                ),
            )

        if resp.status_code in {400, 402, 403, 404, 422}:
            detail = (
                str(data.get("detail") or data.get("error") or resp.text)
                if isinstance(data, dict)
                else resp.text
            )
            return CreditChargeOutcome(
                status="failed",
                error_detail=_truncate(detail or f"HTTP {resp.status_code}", 500),
            )

        return CreditChargeOutcome(
            status="uncertain",
            error_detail=_truncate(
                f"credit debit HTTP {resp.status_code}: {resp.text}", 500
            ),
        )


async def record_credit_charge(
    session: AsyncSession,
    *,
    submission_id: UUID,
    hotkey: str,
    ditto_user_id: str,
    link_source: str,
    amount_microusd: int,
    status: str,
    now: datetime,
    idempotency_key: str | None = None,
    external_receipt: str | None = None,
    error_detail: str | None = None,
) -> ModelTrainingCreditCharge:
    row = ModelTrainingCreditCharge(
        charge_id=uuid4(),
        submission_id=submission_id,
        hotkey=hotkey,
        ditto_user_id=ditto_user_id,
        link_source=link_source,
        amount_microusd=amount_microusd,
        status=status,
        idempotency_key=idempotency_key or f"mtrain-fee:{submission_id}",
        external_receipt=external_receipt,
        error_detail=_truncate(error_detail, 500) if error_detail else None,
        created_at=now,
        updated_at=now,
    )
    session.add(row)
    await session.flush()
    return row


async def record_credit_charge_pending(
    session: AsyncSession,
    *,
    submission_id: UUID,
    hotkey: str,
    ditto_user_id: str,
    link_source: str,
    amount_microusd: int,
    now: datetime,
) -> ModelTrainingCreditCharge:
    return await record_credit_charge(
        session,
        submission_id=submission_id,
        hotkey=hotkey,
        ditto_user_id=ditto_user_id,
        link_source=link_source,
        amount_microusd=amount_microusd,
        status="pending",
        now=now,
    )


def credit_charge_view(row: ModelTrainingCreditCharge) -> ModelTrainingCreditChargeView:
    return ModelTrainingCreditChargeView(
        charge_id=row.charge_id,
        submission_id=row.submission_id,
        hotkey=row.hotkey,
        ditto_user_id=row.ditto_user_id,
        link_source=row.link_source,
        amount_microusd=row.amount_microusd,
        status=row.status,  # type: ignore[arg-type]
        idempotency_key=row.idempotency_key,
        external_receipt=row.external_receipt,
        error_detail=row.error_detail,
        created_at=_aware(row.created_at),
        updated_at=_aware(row.updated_at),
    )


# --- settings ---------------------------------------------------------------


@dataclass(frozen=True)
class ResolvedSettings:
    settings: ModelTrainingSettings
    revision: int
    checksum: str
    valid: bool


def settings_checksum(settings: ModelTrainingSettings) -> str:
    encoded = json.dumps(
        settings.model_dump(mode="json"), sort_keys=True, separators=(",", ":")
    ).encode()
    return hashlib.sha256(encoded).hexdigest()


def settings_from_row(
    row: ModelTrainingSettingsRevision | None,
) -> tuple[ModelTrainingSettings, bool]:
    if row is None:
        return DEFAULT_SETTINGS, True
    try:
        return ModelTrainingSettings.model_validate(row.settings), True
    except ValidationError:
        logger.warning(
            "model_training settings revision %s is invalid; lane closed",
            row.revision,
            exc_info=True,
        )
        return DEFAULT_SETTINGS, False


async def latest_settings_revision(
    session: AsyncSession,
) -> ModelTrainingSettingsRevision | None:
    return await session.scalar(
        select(ModelTrainingSettingsRevision)
        .where(ModelTrainingSettingsRevision.scope == GLOBAL_SCOPE)
        .order_by(ModelTrainingSettingsRevision.revision.desc())
        .limit(1)
    )


async def list_settings_revisions(
    session: AsyncSession, *, limit: int = 20
) -> list[ModelTrainingSettingsRevision]:
    rows = (
        await session.scalars(
            select(ModelTrainingSettingsRevision)
            .where(ModelTrainingSettingsRevision.scope == GLOBAL_SCOPE)
            .order_by(ModelTrainingSettingsRevision.revision.desc())
            .limit(limit)
        )
    ).all()
    return list(rows)


async def load_settings(session: AsyncSession) -> ResolvedSettings:
    row = await latest_settings_revision(session)
    settings, valid = settings_from_row(row)
    return ResolvedSettings(
        settings=settings,
        revision=row.revision if row is not None else 0,
        checksum=row.checksum
        if row is not None
        else settings_checksum(DEFAULT_SETTINGS),
        valid=valid,
    )


# --- narrow advisory locks & admission queries ------------------------------


async def lock_hotkey(session: AsyncSession, hotkey: str) -> None:
    await session.execute(
        select(func.pg_advisory_xact_lock(_lock_key(f"model-training-upload:{hotkey}")))
    )


async def lock_bundle(session: AsyncSession, bundle_sha256: str) -> None:
    await session.execute(
        select(
            func.pg_advisory_xact_lock(
                _lock_key(f"model-training-bundle:{bundle_sha256}")
            )
        )
    )


async def lock_season(session: AsyncSession) -> None:
    await session.execute(select(func.pg_advisory_xact_lock(_SEASON_LOCK_KEY)))


async def latest_submitted_at(session: AsyncSession, hotkey: str) -> datetime | None:
    val = await session.scalar(
        select(func.max(ModelTrainingSubmission.created_at)).where(
            ModelTrainingSubmission.hotkey == hotkey
        )
    )
    return _aware(val) if val is not None else None


def cooldown_until(
    last_submitted: datetime | None, *, cooldown_seconds: int, now: datetime
) -> datetime | None:
    if last_submitted is None:
        return None
    until = _aware(last_submitted) + timedelta(seconds=cooldown_seconds)
    return until if until > now else None


async def same_manifest(
    session: AsyncSession, hotkey: str, manifest_sha256: str
) -> ModelTrainingSubmission | None:
    return await session.scalar(
        select(ModelTrainingSubmission)
        .where(
            ModelTrainingSubmission.hotkey == hotkey,
            ModelTrainingSubmission.manifest_sha256 == manifest_sha256,
            ModelTrainingSubmission.status.in_(("screening", "queued", "scored")),
        )
        .limit(1)
    )


async def insert_submission(
    session: AsyncSession,
    *,
    hotkey: str,
    ditto_user_id: str | None,
    ditto_link_source: str | None,
    hf_repo: str,
    revision: str,
    manifest: ModelTrainingManifest,
    manifest_sha256: str,
    commitment_block: int,
    now: datetime,
    submission_id: UUID | None = None,
    screening_lease_until: datetime | None = None,
    coldkey: str | None = None,
) -> ModelTrainingSubmission:
    row = ModelTrainingSubmission(
        submission_id=submission_id or uuid4(),
        hotkey=hotkey,
        coldkey=coldkey,
        ditto_user_id=ditto_user_id,
        ditto_link_source=ditto_link_source,
        hf_repo=hf_repo,
        revision=revision,
        manifest=manifest.model_dump(mode="json", by_alias=True),
        manifest_sha256=manifest_sha256,
        target_role=manifest.target_role,
        base_id=manifest.base_id,
        kind=manifest.kind,
        commitment_block=commitment_block,
        total_bytes=manifest.total_bytes(),
        dataset_bytes=manifest.dataset_bytes(),
        status="screening",
        release_status="private",
        screening_attempts=0,
        screening_lease_until=screening_lease_until,
        created_at=now,
        updated_at=now,
    )
    session.add(row)
    await session.flush()
    return row


# --- seasons & crowning -----------------------------------------------------


async def current_season(session: AsyncSession) -> ModelTrainingSeason | None:
    return await session.scalar(
        select(ModelTrainingSeason)
        .where(ModelTrainingSeason.closed_at.is_(None))
        .limit(1)
    )


async def list_seasons(
    session: AsyncSession, *, limit: int = 20
) -> list[ModelTrainingSeason]:
    rows = (
        await session.scalars(
            select(ModelTrainingSeason)
            .order_by(ModelTrainingSeason.season.desc())
            .limit(limit)
        )
    ).all()
    return list(rows)


def season_view(row: ModelTrainingSeason) -> ModelTrainingSeasonView:
    seeds = [int(s) for s in row.seeds]
    return ModelTrainingSeasonView(
        season=row.season,
        open_block=row.open_block,
        open_block_hash=row.open_block_hash,
        secret_commitment=row.secret_commitment,
        seeds=seeds,
        seed_strings=[str(s) for s in seeds],
        bench_version=row.bench_version,
        training_score_version=row.training_score_version,
        king_submission_id=row.king_submission_id,
        king_scores={k: float(v) for k, v in (row.king_scores or {}).items()},
        gpu_sku=row.gpu_sku,
        settings_revision=row.settings_revision,
        opened_at=_aware(row.opened_at),
        closes_at=_aware(row.closes_at),
        closed_at=_aware(row.closed_at) if row.closed_at is not None else None,
        revealed_secret=row.secret if row.closed_at is not None else None,
    )


def season_due(
    season: ModelTrainingSeason | None,
    *,
    settings: ModelTrainingSettings,
    now: datetime,
) -> bool:
    if settings.mode == "off":
        return False
    if season is None:
        return True
    return now >= _aware(season.closes_at)


async def enqueue_reference_run(
    session: AsyncSession,
    *,
    season: ModelTrainingSeason,
    base_id: str,
    now: datetime,
) -> None:
    stmt = (
        pg_insert(ModelTrainingRun)
        .values(
            run_id=uuid4(),
            kind="reference",
            work_kind="eval_only",
            submission_id=None,
            base_id=base_id,
            season=season.season,
            training_score_version=season.training_score_version,
            status="queued",
            attempts=0,
            created_at=now,
        )
        .on_conflict_do_nothing(
            index_elements=["season", "base_id"],
            index_where=text("kind = 'reference' AND status IN ('queued', 'leased')"),
        )
    )
    await session.execute(stmt)


async def enqueue_submission_run(
    session: AsyncSession,
    *,
    submission: ModelTrainingSubmission,
    season: ModelTrainingSeason,
    now: datetime,
    work_kind: str = "train_and_eval",
    verification: dict[str, object] | None = None,
) -> None:
    stmt = (
        pg_insert(ModelTrainingRun)
        .values(
            run_id=uuid4(),
            kind="submission",
            work_kind=work_kind,
            verification=verification,
            submission_id=submission.submission_id,
            base_id=submission.base_id,
            season=season.season,
            training_score_version=season.training_score_version,
            status="queued",
            attempts=0,
            created_at=now,
        )
        .on_conflict_do_nothing(
            index_elements=["submission_id", "season"],
            index_where=text(
                "submission_id IS NOT NULL AND status IN ('queued', 'leased')"
            ),
        )
    )
    await session.execute(stmt)


def expected_parent_king_id(season: ModelTrainingSeason) -> str:
    """``recipe.parent_king_id`` an adapter must name to evaluate this season."""
    return (
        str(season.king_submission_id)
        if season.king_submission_id is not None
        else "base"
    )


def initial_work(
    submission: ModelTrainingSubmission,
    *,
    season: ModelTrainingSeason,
    settings: ModelTrainingSettings,
) -> tuple[str, str]:
    """First run a submission needs this season, and its verification status.

    Eval-first lanes need an adapter trained on this season's King; a stale
    parent, or a lane switched off in settings, falls back to the trusted
    retrain so no submission is stranded.
    """
    lane = submission.verification_lane
    if lane == "retrain":
        return "train_and_eval", "not_required"
    parent = str((submission.recipe or {}).get("parent_king_id") or "base")
    if parent != expected_parent_king_id(season):
        return "train_and_eval", "not_required"
    if lane == "attested" and settings.attested_sandbox_enabled:
        return "eval_only", "verified"
    if lane == "optimistic" and settings.optimistic_eval_enabled:
        return "eval_only", "pending"
    return "train_and_eval", "not_required"


async def enqueue_initial_run(
    session: AsyncSession,
    *,
    submission: ModelTrainingSubmission,
    season: ModelTrainingSeason,
    settings: ModelTrainingSettings,
    now: datetime,
) -> str:
    work_kind, verification_status = initial_work(
        submission, season=season, settings=settings
    )
    submission.verification_status = verification_status
    submission.audit_selected = None
    submission.updated_at = now
    await enqueue_submission_run(
        session,
        submission=submission,
        season=season,
        now=now,
        work_kind=work_kind,
    )
    return work_kind


async def _find_season_leader(
    session: AsyncSession,
    *,
    season: ModelTrainingSeason,
    settings: ModelTrainingSettings,
) -> ModelTrainingSubmission | None:
    """Return the highest-scoring eligible active submission for ``season``."""
    rows = (
        await session.execute(
            select(ModelTrainingSubmission, ModelTrainingRun)
            .join(
                ModelTrainingRun,
                and_(
                    ModelTrainingRun.submission_id
                    == ModelTrainingSubmission.submission_id,
                    ModelTrainingRun.season == season.season,
                    ModelTrainingRun.status == "scored",
                ),
            )
            .where(ModelTrainingSubmission.status.in_(ACTIVE_STATUSES))
            .order_by(ModelTrainingRun.finished_at.desc())
        )
    ).all()

    latest_by_sub: dict[UUID, tuple[ModelTrainingSubmission, ModelTrainingRun]] = {}
    for sub, run in rows:
        if sub.submission_id not in latest_by_sub:
            latest_by_sub[sub.submission_id] = (sub, run)

    king_scores = season.king_scores or {}
    eligible_candidates: list[tuple[ModelTrainingSubmission, ModelTrainingRun]] = []
    for sub, run in latest_by_sub.values():
        king_score = king_scores.get(sub.base_id)
        if not verification_allows_crown(sub.verification_status):
            continue
        if run.score is not None and is_crown_eligible(
            score=float(run.score),
            king_score=float(king_score) if king_score is not None else None,
            paired_z=run.paired_z,
            kl_tok=run.kl_tok,
            recitation_share=run.recitation_share,
            crown_margin=settings.crown_margin,
            min_crown_z=settings.min_crown_z,
            min_kl_tok=settings.min_kl_tok,
            max_kl_tok=settings.max_kl_tok,
            max_recitation_share=settings.max_recitation_share,
        ):
            eligible_candidates.append((sub, run))

    if not eligible_candidates:
        return None

    eligible_candidates.sort(
        key=lambda pair: (
            -float(pair[1].score or 0.0),
            pair[0].commitment_block,
            str(pair[0].submission_id),
        )
    )
    return eligible_candidates[0][0]


async def crown_submission(
    _session: AsyncSession,
    *,
    submission: ModelTrainingSubmission,
    season_number: int,
    embargo_hours: int,
    now: datetime,
) -> None:
    """Mark a submission crowned and schedule its crowned-only public release."""
    submission.crowned_season = season_number
    submission.crowned_at = now
    release_at = now + timedelta(hours=embargo_hours)
    submission.release_at = release_at
    if embargo_hours <= 0:
        submission.release_status = "released"
        submission.released_at = now
    else:
        submission.release_status = "embargoed"
    submission.updated_at = now


async def sync_crowned_releases(session: AsyncSession, *, now: datetime) -> int:
    """Monotonically stamp ``released_at`` on embargoed crowned winners past embargo."""
    due = (
        await session.scalars(
            select(ModelTrainingSubmission)
            .where(
                ModelTrainingSubmission.release_status == "embargoed",
                ModelTrainingSubmission.status.in_(ACTIVE_STATUSES),
                ModelTrainingSubmission.release_at.is_not(None),
                ModelTrainingSubmission.release_at <= now,
            )
            .with_for_update(skip_locked=True)
        )
    ).all()
    for sub in due:
        sub.release_status = "released"
        sub.released_at = now
        sub.updated_at = now
    return len(due)


async def rotate_in_session(
    session: AsyncSession,
    *,
    resolved: ResolvedSettings,
    head: BlockInfo,
    now: datetime,
    promote_leader_to_king: bool = True,
) -> ModelTrainingSeason:
    """Close any open season, crown its eligible leader, and open the next season."""
    await lock_season(session)
    settings = resolved.settings
    existing = await current_season(session)
    next_king_id: UUID | None = (
        existing.king_submission_id if existing is not None else None
    )

    if existing is not None:
        if promote_leader_to_king:
            leader = await _find_season_leader(
                session, season=existing, settings=settings
            )
            if leader is not None:
                await crown_submission(
                    session,
                    submission=leader,
                    season_number=existing.season,
                    embargo_hours=settings.embargo_hours,
                    now=now,
                )
                next_king_id = leader.submission_id
        existing.closed_at = now
        await session.execute(
            update(ModelTrainingRun)
            .where(
                ModelTrainingRun.season == existing.season,
                ModelTrainingRun.status.in_(OPEN_RUN_STATUSES),
            )
            .values(
                status="abandoned",
                lease_id=None,
                lease_expires_at=None,
                finished_at=now,
                fault="infra: season closed",
            )
        )
        await session.flush()

    max_season = await session.scalar(
        select(func.coalesce(func.max(ModelTrainingSeason.season), 0))
    )
    next_num = int(max_season or 0) + 1
    secret_hex = secrets.token_hex(32)
    commitment = season_commitment(next_num, secret_hex)
    seeds = season_seeds(next_num, head.hash)
    new_season = ModelTrainingSeason(
        season=next_num,
        open_block=head.number,
        open_block_hash=head.hash,
        secret_commitment=commitment,
        seeds=seeds,
        bench_version=settings.bench_version,
        training_score_version=TRAINING_SCORE_VERSION,
        king_submission_id=next_king_id,
        king_scores={},
        gpu_sku=None,
        secret=secret_hex,
        settings_revision=resolved.revision,
        opened_at=now,
        closes_at=now + timedelta(days=settings.season_days),
        closed_at=None,
    )
    session.add(new_season)
    await session.flush()

    for base in settings.base_allowlist:
        await enqueue_reference_run(
            session, season=new_season, base_id=base.base_id, now=now
        )

    active_subs = (
        await session.scalars(
            select(ModelTrainingSubmission).where(
                ModelTrainingSubmission.status.in_(ACTIVE_STATUSES)
            )
        )
    ).all()
    allowlisted_ids = {b.base_id for b in settings.base_allowlist}
    for sub in active_subs:
        if sub.base_id in allowlisted_ids:
            await enqueue_initial_run(
                session,
                submission=sub,
                season=new_season,
                settings=settings,
                now=now,
            )
    return new_season


# --- screening & priority deduplication -------------------------------------


def _priority(sub: ModelTrainingSubmission) -> tuple[int, datetime, str]:
    return (sub.commitment_block, _aware(sub.created_at), str(sub.submission_id))


async def accept_screened(
    session: AsyncSession,
    *,
    submission: ModelTrainingSubmission,
    result: BundleScreenResult,
    settings: ModelTrainingSettings,
    now: datetime,
) -> None:
    """Apply a clean screening result with retroactive commitment-block priority."""
    await lock_hotkey(session, submission.hotkey)
    await lock_bundle(session, result.canonical_bundle_sha256)

    # Lane/receipt checks first: a refused receipt must not supersede the
    # miner's standing submission or reject anyone else's.
    lane, attestation_run_id, lane_reject = await _screen_verification_lane(
        session,
        submission=submission,
        recipe=result.recipe,
        settings=settings,
    )
    if lane_reject is not None:
        submission.status = "rejected"
        submission.reject_reason = _truncate(lane_reject, MAX_REJECT_REASON_CHARS)
        submission.screening_lease_until = None
        submission.updated_at = now
        return
    submission.verification_lane = lane
    submission.attestation_run_id = attestation_run_id

    # Check if an identical canonical bundle was already publicly crowned.
    released_exact = await session.scalar(
        select(ModelTrainingSubmission)
        .where(
            ModelTrainingSubmission.canonical_bundle_sha256
            == result.canonical_bundle_sha256,
            ModelTrainingSubmission.release_status == "released",
            ModelTrainingSubmission.submission_id != submission.submission_id,
        )
        .limit(1)
    )
    if released_exact is not None:
        submission.status = "rejected"
        submission.reject_reason = _truncate(
            "unmodified_fork: identical canonical recipe+dataset to released "
            f"winner {released_exact.submission_id}",
            MAX_REJECT_REASON_CHARS,
        )
        submission.screening_lease_until = None
        submission.updated_at = now
        return

    # Check duplicate canonical bundle across active/scored submissions.
    others = (
        await session.scalars(
            select(ModelTrainingSubmission).where(
                ModelTrainingSubmission.canonical_bundle_sha256
                == result.canonical_bundle_sha256,
                ModelTrainingSubmission.status.in_(ACTIVE_STATUSES),
                ModelTrainingSubmission.submission_id != submission.submission_id,
            )
        )
    ).all()
    my_prio = _priority(submission)
    for other in others:
        if _priority(other) < my_prio:
            submission.status = "rejected"
            submission.reject_reason = _truncate(
                "duplicate_bundle: owned by earlier commitment_block "
                f"{other.commitment_block} ({other.submission_id})",
                MAX_REJECT_REASON_CHARS,
            )
            submission.screening_lease_until = None
            submission.updated_at = now
            return
        # Earlier commitment priority retroactively rejects the later holder.
        other.status = "rejected"
        other.reject_reason = _truncate(
            "duplicate_bundle: superseded by earlier commitment_block "
            f"{submission.commitment_block} ({submission.submission_id})",
            MAX_REJECT_REASON_CHARS,
        )
        if other.release_status == "embargoed":
            other.release_status = "private"
            other.release_at = None
        other.updated_at = now
        await session.execute(
            update(ModelTrainingRun)
            .where(
                ModelTrainingRun.submission_id == other.submission_id,
                ModelTrainingRun.status.in_(OPEN_RUN_STATUSES),
            )
            .values(
                status="abandoned",
                lease_id=None,
                lease_expires_at=None,
                finished_at=now,
                fault="infra: submission rejected as duplicate_bundle",
            )
        )

    # Supersede this hotkey's prior active submissions for the same target_role.
    prior_active = (
        await session.scalars(
            select(ModelTrainingSubmission).where(
                ModelTrainingSubmission.hotkey == submission.hotkey,
                ModelTrainingSubmission.target_role == submission.target_role,
                ModelTrainingSubmission.status.in_(ACTIVE_STATUSES),
                ModelTrainingSubmission.submission_id != submission.submission_id,
            )
        )
    ).all()
    for prior in prior_active:
        prior.status = "superseded"
        prior.updated_at = now
        await session.execute(
            update(ModelTrainingRun)
            .where(
                ModelTrainingRun.submission_id == prior.submission_id,
                ModelTrainingRun.status.in_(OPEN_RUN_STATUSES),
            )
            .values(
                status="abandoned",
                lease_id=None,
                lease_expires_at=None,
                finished_at=now,
                fault="infra: superseded by newer submission",
            )
        )

    submission.recipe = result.recipe.model_dump(mode="json", by_alias=True)
    submission.canonical_recipe_sha256 = result.canonical_recipe_sha256
    submission.canonical_dataset_sha256 = result.canonical_dataset_sha256
    submission.canonical_bundle_sha256 = result.canonical_bundle_sha256
    submission.example_count = result.example_count
    submission.stage_count = result.stage_count
    submission.total_steps = result.total_steps
    submission.screening_detail = result.detail
    submission.screening_lease_until = None
    submission.status = "queued"
    submission.updated_at = now

    season = await current_season(session)
    if season is not None and settings.base(submission.base_id) is not None:
        await enqueue_initial_run(
            session,
            submission=submission,
            season=season,
            settings=settings,
            now=now,
        )


async def _screen_verification_lane(
    session: AsyncSession,
    *,
    submission: ModelTrainingSubmission,
    recipe: TrainingRecipe,
    settings: ModelTrainingSettings,
) -> tuple[str, str | None, str | None]:
    """Return ``(lane, attestation_run_id, reject_reason)`` for a screened bundle.

    A receipt is only trusted while Lane 2 is enabled; otherwise the adapter is
    handled like any other ``recipe_data_weights`` submission (Lane 1 or the
    retrain fallback), so turning Lane 2 off never strands a miner.
    """
    if submission.kind != "recipe_data_weights":
        return "retrain", None, None
    manifest = ModelTrainingManifest.model_validate(submission.manifest)
    if manifest.attestation is None or not settings.attested_sandbox_enabled:
        return "optimistic", None, None
    base = settings.base(manifest.base_id)
    if base is None:
        return "optimistic", None, "base_not_allowlisted: base left allowlist"
    try:
        verified = verify_training_attestation(
            manifest.attestation,
            manifest=manifest,
            recipe=recipe,
            base=base,
            settings=settings,
            hotkey=submission.hotkey,
            at_ts=int(_aware(submission.created_at).timestamp()),
        )
    except AttestationRejected as exc:
        return "optimistic", None, str(exc)
    replay = await session.scalar(
        select(ModelTrainingSubmission.submission_id)
        .where(
            ModelTrainingSubmission.attestation_run_id == verified.run_id,
            ModelTrainingSubmission.submission_id != submission.submission_id,
        )
        .limit(1)
    )
    if replay is not None:
        return (
            "optimistic",
            None,
            f"attestation_replay: run_id {verified.run_id} already backs "
            f"submission {replay}",
        )
    return "attested", verified.run_id, None


async def screen_next(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    fetcher: BundleFetcher,
    now_fn: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> bool:
    """Claim one unleased submission, download outside DB, and apply outcome."""
    now = now_fn()
    async with session_factory() as session:
        resolved = await load_settings(session)
        if resolved.settings.mode == "off":
            return False
        unsettled_charge = exists(
            select(1).where(
                ModelTrainingCreditCharge.submission_id
                == ModelTrainingSubmission.submission_id,
                ModelTrainingCreditCharge.status != "charged",
            )
        )
        sub = await session.scalar(
            select(ModelTrainingSubmission)
            .where(
                ModelTrainingSubmission.status == "screening",
                ~unsettled_charge,
                or_(
                    ModelTrainingSubmission.screening_lease_until.is_(None),
                    ModelTrainingSubmission.screening_lease_until <= now,
                ),
            )
            .order_by(ModelTrainingSubmission.created_at.asc())
            .with_for_update(skip_locked=True)
            .limit(1)
        )
        if sub is None:
            return False
        if sub.screening_attempts >= MAX_SCREENING_ATTEMPTS:
            sub.status = "rejected"
            sub.reject_reason = (
                "screening_unavailable: exceeded max screening download attempts"
            )
            sub.screening_lease_until = None
            sub.updated_at = now
            await session.commit()
            return True
        sub.screening_attempts += 1
        sub.screening_lease_until = now + SCREENING_LEASE
        sub.updated_at = now
        sub_id = sub.submission_id
        hf_repo = sub.hf_repo
        revision = sub.revision
        manifest_raw = dict(sub.manifest)
        manifest_sha = sub.manifest_sha256
        settings = resolved.settings
        await session.commit()

    # Download & screen outside any Postgres transaction.
    screen_root = os.environ.get(SCREEN_DIR_ENV) or None
    tmp_base = Path(screen_root) if screen_root else Path(tempfile.gettempdir())
    outcome_result: BundleScreenResult | None = None
    rejected_reason: str | None = None
    unavailable_reason: str | None = None

    try:
        free_bytes = shutil.disk_usage(tmp_base).free
        if free_bytes < SCREENING_DISK_HEADROOM_BYTES:
            raise ArtifactUnavailable(
                f"insufficient disk headroom ({free_bytes} bytes free)"
            )
        manifest = ModelTrainingManifest.model_validate(manifest_raw)
        base = settings.base(manifest.base_id)
        if base is None:
            raise ArtifactRejected(
                "base_not_allowlisted", f"base {manifest.base_id!r} left allowlist"
            )
        with tempfile.TemporaryDirectory(dir=tmp_base, prefix="mtrain-screen-") as td:
            outcome_result = await asyncio.to_thread(
                fetch_and_screen_bundle,
                fetcher,
                hf_repo=hf_repo,
                revision=revision,
                manifest=manifest,
                manifest_sha256=manifest_sha,
                base=base,
                settings=settings,
                work_dir=Path(td),
            )
    except ArtifactRejected as exc:
        rejected_reason = _truncate(str(exc), MAX_REJECT_REASON_CHARS)
    except ArtifactUnavailable as exc:
        unavailable_reason = _truncate(str(exc), MAX_REJECT_REASON_CHARS)
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "unexpected model_training screening error for %s", sub_id, exc_info=True
        )
        unavailable_reason = _truncate(
            f"internal_screening_error: {exc}", MAX_REJECT_REASON_CHARS
        )

    now2 = now_fn()
    async with session_factory() as session:
        sub = await session.scalar(
            select(ModelTrainingSubmission)
            .where(ModelTrainingSubmission.submission_id == sub_id)
            .with_for_update()
        )
        if sub is None or sub.status != "screening":
            return True
        if outcome_result is not None:
            resolved2 = await load_settings(session)
            await accept_screened(
                session,
                submission=sub,
                result=outcome_result,
                settings=resolved2.settings,
                now=now2,
            )
        elif rejected_reason is not None:
            sub.status = "rejected"
            sub.reject_reason = rejected_reason
            sub.screening_lease_until = None
            sub.updated_at = now2
        else:
            sub.screening_detail = {"last_unavailable": unavailable_reason}
            sub.screening_lease_until = now2 + SCREENING_RETRY_BACKOFF
            sub.updated_at = now2
        await session.commit()
    return True


# --- scorer leasing, results, faults & heartbeats ---------------------------


class ResultRejected(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


@dataclass(frozen=True)
class LeasedRun:
    run: ModelTrainingRun
    season: ModelTrainingSeason
    submission: ModelTrainingSubmission | None


async def record_heartbeat(
    session: AsyncSession,
    *,
    scorer_id: str,
    scorer_version: str | None,
    gpu_sku: str | None,
    poll: str,
    now: datetime,
) -> None:
    stmt = (
        pg_insert(ModelTrainingScorerHeartbeat)
        .values(
            scorer_id=scorer_id,
            scorer_version=scorer_version,
            gpu_sku=gpu_sku,
            last_poll=poll,
            first_seen_at=now,
            last_seen_at=now,
        )
        .on_conflict_do_update(
            index_elements=[ModelTrainingScorerHeartbeat.scorer_id],
            set_={
                "scorer_version": func.coalesce(
                    scorer_version, ModelTrainingScorerHeartbeat.scorer_version
                ),
                "gpu_sku": func.coalesce(gpu_sku, ModelTrainingScorerHeartbeat.gpu_sku),
                "last_poll": poll,
                "last_seen_at": now,
            },
        )
    )
    await session.execute(stmt)


async def expire_leases(
    session: AsyncSession, *, settings: ModelTrainingSettings, now: datetime
) -> int:
    expired = (
        await session.scalars(
            select(ModelTrainingRun)
            .where(
                ModelTrainingRun.status == "leased",
                ModelTrainingRun.lease_expires_at <= now,
            )
            .with_for_update(skip_locked=True)
        )
    ).all()
    for run in expired:
        run.lease_id = None
        run.lease_expires_at = None
        if run.attempts >= settings.max_attempts:
            run.status = "abandoned"
            run.finished_at = now
            run.fault = "infra: lease expired past max_attempts"
        else:
            run.status = "queued"
    return len(expired)


async def lease_next_run(
    session: AsyncSession,
    *,
    resolved: ResolvedSettings,
    scorer_id: str,
    now: datetime,
) -> LeasedRun | None:
    settings = resolved.settings
    if settings.mode == "off":
        return None
    season = await current_season(session)
    if season is None:
        return None
    await expire_leases(session, settings=settings, now=now)

    allowlisted_ids = {b.base_id for b in settings.base_allowlist}
    candidates = (
        await session.scalars(
            select(ModelTrainingRun)
            .where(
                ModelTrainingRun.season == season.season,
                ModelTrainingRun.status == "queued",
            )
            .order_by(
                (ModelTrainingRun.kind == "reference").desc(),
                ModelTrainingRun.created_at.asc(),
            )
            .with_for_update(skip_locked=True)
            .limit(_MAX_LEASE_SCAN)
        )
    ).all()

    for run in candidates:
        if run.base_id not in allowlisted_ids:
            run.status = "abandoned"
            run.finished_at = now
            run.fault = "infra: base left allowlist"
            continue
        sub: ModelTrainingSubmission | None = None
        if run.kind == "submission":
            sub = await session.get(ModelTrainingSubmission, run.submission_id)
            if sub is None or sub.status not in ACTIVE_STATUSES:
                run.status = "abandoned"
                run.finished_at = now
                run.fault = "infra: submission no longer active"
                continue
            # An eval-first decision (crown candidate or not) needs the King
            # baseline; wait while a reference run can still produce it, but
            # never strand the submission behind an abandoned reference run.
            if run.work_kind == "eval_only" and run.base_id not in (
                season.king_scores or {}
            ):
                reference_pending = await session.scalar(
                    select(ModelTrainingRun.run_id)
                    .where(
                        ModelTrainingRun.season == run.season,
                        ModelTrainingRun.base_id == run.base_id,
                        ModelTrainingRun.kind == "reference",
                        ModelTrainingRun.status.in_(OPEN_RUN_STATUSES),
                    )
                    .limit(1)
                )
                if reference_pending is not None:
                    continue
        run.status = "leased"
        run.lease_id = uuid4()
        run.lease_expires_at = now + timedelta(seconds=settings.lease_ttl_seconds)
        run.scorer_id = scorer_id
        run.attempts += 1
        if run.started_at is None:
            run.started_at = now
        return LeasedRun(run=run, season=season, submission=sub)
    return None


@dataclass(frozen=True)
class ResultOutcome:
    run: ModelTrainingRun
    eligible: bool
    submission_status: str | None = None
    verification_status: str | None = None
    next_work_kind: str | None = None


async def record_result(
    session: AsyncSession,
    *,
    payload: ModelTrainingResultRequest,
    resolved: ResolvedSettings,
    now: datetime,
) -> ResultOutcome:
    settings = resolved.settings
    run = await session.scalar(
        select(ModelTrainingRun)
        .where(ModelTrainingRun.run_id == payload.run_id)
        .with_for_update()
    )
    if run is None:
        raise ResultRejected(404, "run not found")
    if run.status != "leased" or run.lease_id != payload.lease_id:
        raise ResultRejected(409, "stale or mismatched lease")
    if run.lease_expires_at is not None and _aware(run.lease_expires_at) < now:
        raise ResultRejected(409, "lease expired")
    if run.work_kind == "verify_spot_check":
        raise ResultRejected(409, "spot-check runs report through /spot-check-results")

    season = await session.scalar(
        select(ModelTrainingSeason)
        .where(ModelTrainingSeason.season == run.season)
        .with_for_update()
    )
    if season is None or season.closed_at is not None:
        raise ResultRejected(409, "season is closed")
    sub = (
        await session.get(ModelTrainingSubmission, run.submission_id)
        if run.submission_id is not None
        else None
    )
    if run.kind == "submission" and run.work_kind == "eval_only":
        expected_weights = (
            ModelTrainingManifest.model_validate(sub.manifest).weights_sha256()
            if sub is not None
            else None
        )
        if payload.evaluated_weights_sha256 is None:
            raise ResultRejected(
                422, "eval_only results must report evaluated_weights_sha256"
            )
        if payload.evaluated_weights_sha256 != expected_weights:
            raise ResultRejected(
                409, "evaluated_weights_sha256 does not match the submitted adapter"
            )
    if run.work_kind == "verify_full_retrain" and payload.probe_kl_tok is None:
        raise ResultRejected(
            422, "verify_full_retrain results must report probe_kl_tok"
        )
    if payload.training_score_version != season.training_score_version:
        raise ResultRejected(422, "training_score_version mismatch")
    if season.gpu_sku is not None and season.gpu_sku != payload.gpu_sku:
        raise ResultRejected(
            409,
            f"gpu_sku mismatch: season pinned to {season.gpu_sku!r}, "
            f"got {payload.gpu_sku!r}",
        )

    expected_seeds = {int(s) for s in season.seeds}
    got_seeds = {int(ps.seed) for ps in payload.per_seed}
    if got_seeds != expected_seeds:
        raise ResultRejected(422, "per_seed set does not match season seeds")

    expected_composite = training_composite_score(
        payload.public_score, payload.holdout_score
    )
    if abs(payload.score - expected_composite) > SCORE_TOLERANCE:
        raise ResultRejected(
            422,
            f"composite score drift: expected {expected_composite:.6f}, "
            f"got {payload.score:.6f}",
        )
    mean_seed_score = sum(ps.score for ps in payload.per_seed) / len(payload.per_seed)
    if abs(payload.score - mean_seed_score) > 0.05:
        raise ResultRejected(
            422,
            f"per_seed mean {mean_seed_score:.4f} inconsistent with "
            f"reported score {payload.score:.4f}",
        )

    if season.gpu_sku is None:
        season.gpu_sku = payload.gpu_sku

    if (
        run.work_kind == "verify_full_retrain"
        and sub is not None
        and sub.status in ACTIVE_STATUSES
    ):
        mismatch = _full_retrain_mismatch(run, payload=payload, settings=settings)
        if mismatch is not None:
            run.status = "failed"
            run.finished_at = now
            run.lease_id = None
            run.lease_expires_at = None
            run.scorer_id = payload.scorer_id
            run.scorer_version = payload.scorer_version
            run.gpu_sku = payload.gpu_sku
            run.fault = _truncate(
                f"reproducibility_mismatch: {mismatch}", MAX_FAULT_DETAIL_CHARS
            )
            run.verification = {
                **dict(run.verification or {}),
                "passed": False,
                "retrained_score": payload.score,
                "probe_kl_tok": payload.probe_kl_tok,
                "merged_weights_sha256": payload.merged_weights_sha256,
            }
            await apply_reproducibility_penalty(
                session, submission=sub, settings=settings, reason=mismatch, now=now
            )
            return ResultOutcome(
                run=run,
                eligible=False,
                submission_status=sub.status,
                verification_status=sub.verification_status,
            )

    run.status = "scored"
    run.score = payload.score
    run.public_score = payload.public_score
    run.holdout_score = payload.holdout_score
    run.paired_z = payload.paired_z
    run.kl_tok = payload.kl_tok
    run.recitation_share = payload.recitation_share
    run.merged_weights_sha256 = payload.merged_weights_sha256
    run.components = dict(payload.components)
    run.per_seed = [ps.model_dump(mode="json") for ps in payload.per_seed]
    run.scorer_id = payload.scorer_id
    run.scorer_version = payload.scorer_version
    run.gpu_sku = payload.gpu_sku
    run.lease_id = None
    run.lease_expires_at = None
    run.finished_at = now

    eligible = False
    next_work_kind: str | None = None
    if run.kind == "reference":
        scores_map = dict(season.king_scores or {})
        scores_map[run.base_id] = float(payload.score)
        season.king_scores = scores_map
    elif sub is not None:
        if sub.status in ACTIVE_STATUSES:
            sub.status = "scored"
            sub.updated_at = now
            king_score = (season.king_scores or {}).get(sub.base_id)
            eligible = is_crown_eligible(
                score=float(payload.score),
                king_score=float(king_score) if king_score is not None else None,
                paired_z=payload.paired_z,
                kl_tok=payload.kl_tok,
                recitation_share=payload.recitation_share,
                crown_margin=settings.crown_margin,
                min_crown_z=settings.min_crown_z,
                min_kl_tok=settings.min_kl_tok,
                max_kl_tok=settings.max_kl_tok,
                max_recitation_share=settings.max_recitation_share,
            )
            if run.work_kind == "verify_full_retrain":
                run.verification = {
                    **dict(run.verification or {}),
                    "passed": True,
                    "probe_kl_tok": payload.probe_kl_tok,
                }
                sub.verification_status = "verified"
            elif run.work_kind == "eval_only" and sub.verification_lane == "optimistic":
                next_work_kind = await _after_optimistic_eval(
                    session,
                    submission=sub,
                    run=run,
                    season=season,
                    settings=settings,
                    eligible=eligible,
                    now=now,
                )
    return ResultOutcome(
        run=run,
        eligible=eligible
        and verification_allows_crown(
            sub.verification_status if sub is not None else None
        ),
        submission_status=sub.status if sub is not None else None,
        verification_status=sub.verification_status if sub is not None else None,
        next_work_kind=next_work_kind,
    )


def _full_retrain_mismatch(
    run: ModelTrainingRun,
    *,
    payload: ModelTrainingResultRequest,
    settings: ModelTrainingSettings,
) -> str | None:
    """Why retrained weights do not reproduce the submitted ones, if they do not."""
    source_score = (run.verification or {}).get("source_score")
    reasons: list[str] = []
    if isinstance(source_score, (int, float)):
        delta = abs(float(payload.score) - float(source_score))
        if delta > settings.repro_score_tolerance:
            reasons.append(
                f"score delta {delta:.4f} > tolerance {settings.repro_score_tolerance}"
            )
    if (
        payload.probe_kl_tok is not None
        and payload.probe_kl_tok > settings.repro_max_kl_tok
    ):
        reasons.append(
            f"probe KL {payload.probe_kl_tok:.4f} > {settings.repro_max_kl_tok}"
        )
    return "; ".join(reasons) if reasons else None


def first_verification_kind(
    submission: ModelTrainingSubmission, *, settings: ModelTrainingSettings
) -> str:
    """Spot-check when a usable checkpoint chain exists, else retrain."""
    if settings.verification_mode == "full_retrain":
        return "verify_full_retrain"
    manifest = ModelTrainingManifest.model_validate(submission.manifest)
    if manifest.checkpoints is None:
        return "verify_full_retrain"
    return "verify_spot_check"


async def enqueue_verification_run(
    session: AsyncSession,
    *,
    submission: ModelTrainingSubmission,
    season: ModelTrainingSeason,
    settings: ModelTrainingSettings,
    work_kind: str,
    source: dict[str, object],
    now: datetime,
) -> str:
    """Queue the next verification run; returns the work kind actually queued."""
    manifest = ModelTrainingManifest.model_validate(submission.manifest)
    verification: dict[str, object] = {
        **source,
        "submitted_weights_sha256": manifest.weights_sha256(),
    }
    if work_kind == "verify_spot_check":
        segments: list[ModelTrainingSpotCheckSegment] = []
        if manifest.checkpoints is not None:
            segments = sample_spot_check_segments(
                manifest.checkpoints,
                season=season.season,
                submission_id=submission.submission_id,
                season_secret=season.secret,
                count=settings.pol_segments,
                max_segment_steps=settings.pol_max_segment_steps,
            )
        if segments:
            verification["segments"] = [s.model_dump(mode="json") for s in segments]
        else:
            # No checkpoint gap is short enough to replay: retrain instead.
            work_kind = "verify_full_retrain"
    await enqueue_submission_run(
        session,
        submission=submission,
        season=season,
        now=now,
        work_kind=work_kind,
        verification=verification,
    )
    return work_kind


async def _after_optimistic_eval(
    session: AsyncSession,
    *,
    submission: ModelTrainingSubmission,
    run: ModelTrainingRun,
    season: ModelTrainingSeason,
    settings: ModelTrainingSettings,
    eligible: bool,
    now: datetime,
) -> str | None:
    """Lane 1: verify crown candidates and audited samples; skip everything else."""
    if settings.audit_sample_rate <= 0.0:
        audited = False
    elif season.secret is not None:
        audited = (
            audit_draw(
                season=season.season,
                submission_id=submission.submission_id,
                season_secret=season.secret,
            )
            < settings.audit_sample_rate
        )
    else:
        # Season opened before DITTO-3938 stored its secret: still unpredictable.
        audited = secrets.SystemRandom().random() < settings.audit_sample_rate
    submission.audit_selected = audited
    if not eligible and not audited:
        # Cannot beat the King on its own submitted weights: zero training GPU.
        submission.verification_status = "skipped"
        return None
    submission.verification_status = "pending"
    return await enqueue_verification_run(
        session,
        submission=submission,
        season=season,
        settings=settings,
        work_kind=first_verification_kind(submission, settings=settings),
        source={
            "source_run_id": str(run.run_id),
            "source_score": float(run.score) if run.score is not None else None,
            "eligible_at_eval": eligible,
            "audit_selected": audited,
        },
        now=now,
    )


@dataclass(frozen=True)
class SpotCheckOutcome:
    run: ModelTrainingRun
    passed: bool
    submission_status: str
    verification_status: str
    next_work_kind: str | None


async def record_spot_check(
    session: AsyncSession,
    *,
    payload: ModelTrainingSpotCheckResultRequest,
    resolved: ResolvedSettings,
    now: datetime,
) -> SpotCheckOutcome:
    """Apply a PoL spot-check result: verify, escalate to retrain, or penalize."""
    settings = resolved.settings
    run = await session.scalar(
        select(ModelTrainingRun)
        .where(ModelTrainingRun.run_id == payload.run_id)
        .with_for_update()
    )
    if run is None:
        raise ResultRejected(404, "run not found")
    if run.status != "leased" or run.lease_id != payload.lease_id:
        raise ResultRejected(409, "stale or mismatched lease")
    if run.lease_expires_at is not None and _aware(run.lease_expires_at) < now:
        raise ResultRejected(409, "lease expired")
    if run.work_kind != "verify_spot_check" or run.submission_id is None:
        raise ResultRejected(409, "run is not a spot-check run")
    season = await session.scalar(
        select(ModelTrainingSeason)
        .where(ModelTrainingSeason.season == run.season)
        .with_for_update()
    )
    if season is None or season.closed_at is not None:
        raise ResultRejected(409, "season is closed")
    sub = await session.get(ModelTrainingSubmission, run.submission_id)
    if sub is None:
        raise ResultRejected(404, "submission not found")

    verification = dict(run.verification or {})
    raw_segments = verification.get("segments")
    leased = [
        ModelTrainingSpotCheckSegment.model_validate(seg)
        for seg in (raw_segments if isinstance(raw_segments, list) else [])
    ]
    try:
        passed, failures = evaluate_spot_check(
            leased, list(payload.segments), settings=settings
        )
    except ValueError as exc:
        raise ResultRejected(422, str(exc)) from exc

    run.status = "verified"
    run.finished_at = now
    run.lease_id = None
    run.lease_expires_at = None
    run.scorer_id = payload.scorer_id
    run.scorer_version = payload.scorer_version
    run.gpu_sku = payload.gpu_sku
    run.verification = {
        **verification,
        "passed": passed,
        "failures": failures,
        "results": [r.model_dump(mode="json") for r in payload.segments],
    }

    next_work_kind: str | None = None
    if sub.status not in ACTIVE_STATUSES:
        return SpotCheckOutcome(
            run=run,
            passed=passed,
            submission_status=sub.status,
            verification_status=sub.verification_status,
            next_work_kind=None,
        )
    if not passed:
        await apply_reproducibility_penalty(
            session,
            submission=sub,
            settings=settings,
            reason="PoL spot-check diverged: " + "; ".join(failures),
            now=now,
        )
    elif (
        settings.verification_mode == "spot_check_then_full_crown"
        and verification.get("eligible_at_eval") is True
    ):
        next_work_kind = await enqueue_verification_run(
            session,
            submission=sub,
            season=season,
            settings=settings,
            work_kind="verify_full_retrain",
            source={
                key: verification[key]
                for key in (
                    "source_run_id",
                    "source_score",
                    "eligible_at_eval",
                    "audit_selected",
                )
                if key in verification
            },
            now=now,
        )
        sub.updated_at = now
    else:
        sub.verification_status = "verified"
        sub.updated_at = now
    return SpotCheckOutcome(
        run=run,
        passed=passed,
        submission_status=sub.status,
        verification_status=sub.verification_status,
        next_work_kind=next_work_kind,
    )


async def active_penalty(
    session: AsyncSession,
    *,
    hotkey: str,
    coldkey: str | None,
    now: datetime,
) -> ModelTrainingPenalty | None:
    """Unexpired fraud cooldown on ``hotkey`` or its owner ``coldkey``."""
    owner = ModelTrainingPenalty.hotkey == hotkey
    if coldkey:
        owner = or_(owner, ModelTrainingPenalty.coldkey == coldkey)
    return await session.scalar(
        select(ModelTrainingPenalty)
        .where(owner, ModelTrainingPenalty.until > now)
        .order_by(ModelTrainingPenalty.until.desc())
        .limit(1)
    )


async def apply_reproducibility_penalty(
    session: AsyncSession,
    *,
    submission: ModelTrainingSubmission,
    settings: ModelTrainingSettings,
    reason: str,
    now: datetime,
) -> None:
    """Reject a non-reproducible submission, keep its fee, and cool down its keys.

    Charged admission fees stay charged (forfeited): unlike an infra fault, a
    reproducibility mismatch is the miner's doing.
    """
    await reject_submission(
        session,
        submission=submission,
        reason=f"reproducibility_mismatch: {reason}",
        now=now,
        run_fault="infra: submission failed reproducibility verification",
    )
    submission.verification_status = "failed"
    if settings.fraud_cooldown_seconds > 0:
        await session.execute(
            pg_insert(ModelTrainingPenalty)
            .values(
                hotkey=submission.hotkey,
                coldkey=submission.coldkey,
                submission_id=submission.submission_id,
                reason=_truncate(f"reproducibility_mismatch: {reason}", 500),
                until=now + timedelta(seconds=settings.fraud_cooldown_seconds),
                created_at=now,
            )
            .on_conflict_do_nothing(constraint="model_training_penalties_submission")
        )


async def record_fault(
    session: AsyncSession,
    *,
    payload: ModelTrainingFaultRequest,
    resolved: ResolvedSettings,
    now: datetime,
) -> tuple[ModelTrainingRun, str | None, bool, bool]:
    """Record a scorer fault and return status, requeue, and refund flags."""
    settings = resolved.settings
    run = await session.scalar(
        select(ModelTrainingRun)
        .where(ModelTrainingRun.run_id == payload.run_id)
        .with_for_update()
    )
    if run is None:
        raise ResultRejected(404, "run not found")
    if run.status != "leased" or run.lease_id != payload.lease_id:
        raise ResultRejected(409, "stale or mismatched lease")

    fault_text = _truncate(
        f"{payload.error_kind}: {payload.detail}", MAX_FAULT_DETAIL_CHARS
    )
    run.lease_id = None
    run.lease_expires_at = None
    run.fault = fault_text
    requeued = False
    refund_queued = False
    sub_status: str | None = None

    if payload.error_kind == "infra":
        if run.attempts < settings.max_attempts:
            run.status = "queued"
            requeued = True
        else:
            run.status = "abandoned"
            run.finished_at = now
            if run.submission_id is not None:
                charges = (
                    await session.scalars(
                        select(ModelTrainingCreditCharge).where(
                            ModelTrainingCreditCharge.submission_id
                            == run.submission_id,
                            ModelTrainingCreditCharge.status == "charged",
                        )
                    )
                ).all()
                for ch in charges:
                    ch.status = "refund_pending"
                    ch.updated_at = now
                    refund_queued = True
    elif payload.error_kind == "nondeterministic":
        run.status = "failed"
        run.finished_at = now
    else:
        run.status = "failed"
        run.finished_at = now
        if run.submission_id is not None and payload.error_kind in MINER_REJECT_FAULTS:
            sub = await session.get(ModelTrainingSubmission, run.submission_id)
            if sub is not None and sub.status in ACTIVE_STATUSES:
                if run.work_kind in VERIFY_WORK_KINDS:
                    # The committed checkpoints/weights could not be replayed.
                    await apply_reproducibility_penalty(
                        session,
                        submission=sub,
                        settings=settings,
                        reason=fault_text,
                        now=now,
                    )
                else:
                    sub.status = "rejected"
                    sub.reject_reason = _truncate(fault_text, MAX_REJECT_REASON_CHARS)
                    sub.updated_at = now
                sub_status = sub.status

    if sub_status is None and run.submission_id is not None:
        sub = await session.get(ModelTrainingSubmission, run.submission_id)
        sub_status = sub.status if sub is not None else None
    return run, sub_status, requeued, refund_queued


# --- board, ledger, submission summaries & releases -------------------------


async def latest_runs(
    session: AsyncSession, submission_ids: Sequence[UUID]
) -> dict[UUID, ModelTrainingRun]:
    if not submission_ids:
        return {}
    rows = (
        await session.scalars(
            select(ModelTrainingRun)
            .where(ModelTrainingRun.submission_id.in_(submission_ids))
            .order_by(ModelTrainingRun.created_at.desc())
        )
    ).all()
    out: dict[UUID, ModelTrainingRun] = {}
    for row in rows:
        if row.submission_id is not None and row.submission_id not in out:
            out[row.submission_id] = row
    return out


def run_summary(
    run: ModelTrainingRun,
    *,
    king_score: float | None = None,
    settings: ModelTrainingSettings = DEFAULT_SETTINGS,
    crown_allowed: bool = True,
) -> ModelTrainingRunSummary:
    eligible = (
        crown_allowed
        and run.status == "scored"
        and run.score is not None
        and is_crown_eligible(
            score=float(run.score),
            king_score=king_score,
            paired_z=run.paired_z,
            kl_tok=run.kl_tok,
            recitation_share=run.recitation_share,
            crown_margin=settings.crown_margin,
            min_crown_z=settings.min_crown_z,
            min_kl_tok=settings.min_kl_tok,
            max_kl_tok=settings.max_kl_tok,
            max_recitation_share=settings.max_recitation_share,
        )
    )
    return ModelTrainingRunSummary(
        run_id=run.run_id,
        season=run.season,
        kind=run.kind,  # type: ignore[arg-type]
        work_kind=run.work_kind,  # type: ignore[arg-type]
        status=run.status,  # type: ignore[arg-type]
        score=run.score,
        public_score=run.public_score,
        holdout_score=run.holdout_score,
        paired_z=run.paired_z,
        kl_tok=run.kl_tok,
        recitation_share=run.recitation_share,
        eligible=eligible,
        gpu_sku=run.gpu_sku,
        attempts=run.attempts,
        created_at=_aware(run.created_at),
        started_at=_aware(run.started_at) if run.started_at is not None else None,
        finished_at=_aware(run.finished_at) if run.finished_at is not None else None,
        fault=run.fault,
    )


def submission_summary(
    sub: ModelTrainingSubmission,
    *,
    run: ModelTrainingRun | None = None,
    king_score: float | None = None,
    settings: ModelTrainingSettings = DEFAULT_SETTINGS,
) -> ModelTrainingSubmissionSummary:
    is_released = sub.release_status == "released"
    return ModelTrainingSubmissionSummary(
        submission_id=sub.submission_id,
        hotkey=sub.hotkey,
        target_role=sub.target_role,  # type: ignore[arg-type]
        base_id=sub.base_id,
        kind=sub.kind,  # type: ignore[arg-type]
        commitment_block=sub.commitment_block,
        total_bytes=sub.total_bytes,
        dataset_bytes=sub.dataset_bytes,
        example_count=sub.example_count,
        stage_count=sub.stage_count,
        total_steps=sub.total_steps,
        status=sub.status,  # type: ignore[arg-type]
        reject_reason=sub.reject_reason,
        verification_lane=sub.verification_lane,  # type: ignore[arg-type]
        verification_status=sub.verification_status,  # type: ignore[arg-type]
        audit_selected=sub.audit_selected,
        release_status=sub.release_status,  # type: ignore[arg-type]
        crowned_season=sub.crowned_season,
        crowned_at=_aware(sub.crowned_at) if sub.crowned_at is not None else None,
        release_at=_aware(sub.release_at) if sub.release_at is not None else None,
        released_at=_aware(sub.released_at) if sub.released_at is not None else None,
        public_hf_repo=sub.hf_repo if is_released else None,
        public_revision=sub.revision if is_released else None,
        canonical_recipe_sha256=sub.canonical_recipe_sha256,
        canonical_dataset_sha256=sub.canonical_dataset_sha256,
        canonical_bundle_sha256=sub.canonical_bundle_sha256,
        created_at=_aware(sub.created_at),
        updated_at=_aware(sub.updated_at),
        latest_run=(
            run_summary(
                run,
                king_score=king_score,
                settings=settings,
                crown_allowed=verification_allows_crown(sub.verification_status),
            )
            if run is not None
            else None
        ),
    )


async def build_board(
    session: AsyncSession, *, resolved: ResolvedSettings, now: datetime
) -> ModelTrainingBoardResponse:
    settings = resolved.settings
    if settings.mode == "off":
        return ModelTrainingBoardResponse(
            mode=settings.mode, season=None, entries=[], generated_at=now
        )
    season = await current_season(session)
    if season is None:
        return ModelTrainingBoardResponse(
            mode=settings.mode, season=None, entries=[], generated_at=now
        )

    rows = (
        await session.execute(
            select(ModelTrainingSubmission, ModelTrainingRun)
            .join(
                ModelTrainingRun,
                and_(
                    ModelTrainingRun.submission_id
                    == ModelTrainingSubmission.submission_id,
                    ModelTrainingRun.season == season.season,
                    ModelTrainingRun.status == "scored",
                ),
            )
            .where(ModelTrainingSubmission.status.in_(ACTIVE_STATUSES))
            .order_by(ModelTrainingRun.finished_at.desc())
        )
    ).all()

    latest: dict[UUID, tuple[ModelTrainingSubmission, ModelTrainingRun]] = {}
    for sub, run in rows:
        if sub.submission_id not in latest:
            latest[sub.submission_id] = (sub, run)

    king_scores = season.king_scores or {}
    entries: list[ModelTrainingBoardEntry] = []
    for sub, run in latest.values():
        if run.score is None:
            continue
        kscore = king_scores.get(sub.base_id)
        kscore_f = float(kscore) if kscore is not None else None
        elig = verification_allows_crown(sub.verification_status) and is_crown_eligible(
            score=float(run.score),
            king_score=kscore_f,
            paired_z=run.paired_z,
            kl_tok=run.kl_tok,
            recitation_share=run.recitation_share,
            crown_margin=settings.crown_margin,
            min_crown_z=settings.min_crown_z,
            min_kl_tok=settings.min_kl_tok,
            max_kl_tok=settings.max_kl_tok,
            max_recitation_share=settings.max_recitation_share,
        )
        is_rel = sub.release_status == "released"
        entries.append(
            ModelTrainingBoardEntry(
                submission_id=sub.submission_id,
                hotkey=sub.hotkey,
                target_role=sub.target_role,  # type: ignore[arg-type]
                base_id=sub.base_id,
                kind=sub.kind,  # type: ignore[arg-type]
                commitment_block=sub.commitment_block,
                score=float(run.score),
                public_score=run.public_score,
                holdout_score=run.holdout_score,
                king_score=kscore_f,
                delta_vs_king=(
                    round(float(run.score) - kscore_f, 6)
                    if kscore_f is not None
                    else None
                ),
                paired_z=run.paired_z,
                kl_tok=run.kl_tok,
                recitation_share=run.recitation_share,
                eligible=elig,
                verification_lane=sub.verification_lane,  # type: ignore[arg-type]
                verification_status=sub.verification_status,  # type: ignore[arg-type]
                crowned=sub.crowned_at is not None,
                release_status=sub.release_status,  # type: ignore[arg-type]
                public_hf_repo=sub.hf_repo if is_rel else None,
                public_revision=sub.revision if is_rel else None,
            )
        )

    entries.sort(
        key=lambda e: (
            not e.eligible,
            -e.score,
            e.commitment_block,
            str(e.submission_id),
        )
    )
    ranked: list[ModelTrainingBoardEntry] = []
    elig_rank = 0
    for entry in entries:
        if entry.eligible:
            elig_rank += 1
            ranked.append(entry.model_copy(update={"rank": elig_rank}))
        else:
            ranked.append(entry)

    return ModelTrainingBoardResponse(
        mode=settings.mode,
        season=season_view(season),
        entries=ranked,
        generated_at=now,
    )


async def build_ledger(
    session: AsyncSession, *, resolved: ResolvedSettings, now: datetime
) -> ModelTrainingLedgerResponse:
    settings = resolved.settings
    if settings.mode == "off":
        return ModelTrainingLedgerResponse(
            entries=[],
            count=0,
            season=None,
            training_score_version=TRAINING_SCORE_VERSION,
            mode=settings.mode,
            rank_shares=list(settings.rank_shares),
            generated_at=now,
        )
    board = await build_board(session, resolved=resolved, now=now)
    if board.season is None:
        return ModelTrainingLedgerResponse(
            entries=[],
            count=0,
            season=None,
            training_score_version=TRAINING_SCORE_VERSION,
            mode=settings.mode,
            rank_shares=list(settings.rank_shares),
            generated_at=now,
        )
    ledger_entries = [
        ModelTrainingLedgerEntry(
            hotkey=e.hotkey,
            submission_id=e.submission_id,
            score=e.score,
            eligible=e.eligible,
            commitment_block=e.commitment_block,
            season=board.season.season,
        )
        for e in board.entries
    ]
    return ModelTrainingLedgerResponse(
        entries=ledger_entries,
        count=len(ledger_entries),
        season=board.season.season,
        training_score_version=board.season.training_score_version,
        mode=settings.mode,
        rank_shares=list(settings.rank_shares),
        generated_at=now,
    )


async def list_crowned_releases(
    session: AsyncSession, *, limit: int = 50, offset: int = 0
) -> CrownedReleaseListResponse:
    where_clause = and_(
        ModelTrainingSubmission.release_status == "released",
        ModelTrainingSubmission.status.in_(ACTIVE_STATUSES),
    )
    total = int(
        await session.scalar(
            select(func.count(ModelTrainingSubmission.submission_id)).where(
                where_clause
            )
        )
        or 0
    )
    rows = (
        await session.scalars(
            select(ModelTrainingSubmission)
            .where(where_clause)
            .order_by(ModelTrainingSubmission.released_at.desc())
            .limit(limit)
            .offset(offset)
        )
    ).all()
    releases = [
        CrownedReleaseEntry(
            submission_id=sub.submission_id,
            hotkey=sub.hotkey,
            crowned_season=int(sub.crowned_season or 0),
            target_role=sub.target_role,  # type: ignore[arg-type]
            base_id=sub.base_id,
            hf_repo=sub.hf_repo,
            revision=sub.revision,
            canonical_recipe_sha256=sub.canonical_recipe_sha256 or "",
            canonical_dataset_sha256=sub.canonical_dataset_sha256 or "",
            canonical_bundle_sha256=sub.canonical_bundle_sha256 or "",
            example_count=sub.example_count,
            recipe=dict(sub.recipe or {}),
            methodology_notes=str((sub.recipe or {}).get("methodology_notes") or ""),
            crowned_at=_aware(sub.crowned_at or sub.created_at),
            released_at=_aware(sub.released_at or sub.updated_at),
        )
        for sub in rows
    ]
    return CrownedReleaseListResponse(releases=releases, total=total)


async def reject_submission(
    session: AsyncSession,
    *,
    submission: ModelTrainingSubmission,
    reason: str,
    now: datetime,
    run_fault: str = "infra: rejected by operator",
) -> None:
    submission.status = "rejected"
    submission.reject_reason = _truncate(reason, MAX_REJECT_REASON_CHARS)
    submission.screening_lease_until = None
    if submission.release_status == "embargoed":
        submission.release_status = "private"
        submission.release_at = None
    submission.updated_at = now
    await session.execute(
        update(ModelTrainingRun)
        .where(
            ModelTrainingRun.submission_id == submission.submission_id,
            ModelTrainingRun.status.in_(OPEN_RUN_STATUSES),
        )
        .values(
            status="abandoned",
            lease_id=None,
            lease_expires_at=None,
            finished_at=now,
            fault=run_fault,
        )
    )


# --- background loop --------------------------------------------------------


class ModelTrainingLoop:
    """Periodic season rotation, embargoed winner release, and bundle screening."""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        get_finalized_head: Callable[[], Awaitable[BlockInfo]],
        fetcher: BundleFetcher | None = None,
        interval_seconds: float = 30.0,
        max_screens_per_tick: int = 4,
    ) -> None:
        self._session_factory = session_factory
        self._get_finalized_head = get_finalized_head
        self._fetcher: BundleFetcher = fetcher or HuggingFaceBundleFetcher()
        self._interval_seconds = interval_seconds
        self._max_screens_per_tick = max_screens_per_tick
        self._task: asyncio.Task[None] | None = None
        self.last_error: str | None = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="model-training-loop")

    async def aclose(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def tick(self) -> None:
        now = datetime.now(UTC)
        async with self._session_factory() as session:
            resolved = await load_settings(session)
            if resolved.settings.mode == "off":
                return
            season = await current_season(session)
            need_rotate = season_due(season, settings=resolved.settings, now=now)
            released = await sync_crowned_releases(session, now=now)
            if released:
                await session.commit()

        if need_rotate:
            head = await self._get_finalized_head()
            async with self._session_factory() as session:
                resolved2 = await load_settings(session)
                season2 = await current_season(session)
                if season_due(
                    season2, settings=resolved2.settings, now=datetime.now(UTC)
                ):
                    await rotate_in_session(
                        session,
                        resolved=resolved2,
                        head=head,
                        now=datetime.now(UTC),
                    )
                    await session.commit()

        for _ in range(self._max_screens_per_tick):
            did_work = await screen_next(self._session_factory, fetcher=self._fetcher)
            if not did_work:
                break

    async def _run(self) -> None:
        while True:
            try:
                await self.tick()
                self.last_error = None
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self.last_error = _truncate(f"{type(exc).__name__}: {exc}", 500)
                logger.warning("model_training loop tick failed", exc_info=True)
            await asyncio.sleep(self._interval_seconds)
