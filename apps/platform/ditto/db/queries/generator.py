"""Generator competition reads and writes.

Backs ``ditto.api_server.generator_competition`` and its endpoints. Settings
revisions and probe epochs are append-only. A submission is leased by
creating a ``generator_runs`` row and stamping the lease on the submission;
the lease query uses ``FOR UPDATE SKIP LOCKED`` so concurrent scorers never
receive the same submission.
"""

from __future__ import annotations

import secrets
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from sqlalchemy import and_, func, or_, select, text, update
from sqlalchemy.orm import defer

from ditto.db.models import (
    GeneratorCaseVerdict,
    GeneratorCompetitionSettingsRevision,
    GeneratorOperatorAction,
    GeneratorProbeEpoch,
    GeneratorProbeResult,
    GeneratorRoundCaseVerdict,
    GeneratorRun,
    GeneratorSubmission,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

GLOBAL_SCOPE = "*"


async def latest_generator_settings_revision(
    session: AsyncSession,
) -> GeneratorCompetitionSettingsRevision | None:
    return await session.scalar(
        select(GeneratorCompetitionSettingsRevision)
        .where(GeneratorCompetitionSettingsRevision.scope == GLOBAL_SCOPE)
        .order_by(GeneratorCompetitionSettingsRevision.revision.desc())
        .limit(1)
    )


async def list_generator_settings_revisions(
    session: AsyncSession, *, limit: int = 200
) -> Sequence[GeneratorCompetitionSettingsRevision]:
    return list(
        await session.scalars(
            select(GeneratorCompetitionSettingsRevision)
            .order_by(GeneratorCompetitionSettingsRevision.revision.desc())
            .limit(limit)
        )
    )


async def insert_generator_settings_revision(
    session: AsyncSession,
    *,
    parent_revision: int,
    settings: dict,
    checksum: str,
    reason: str,
    actor: str,
) -> GeneratorCompetitionSettingsRevision:
    """Append one revision; a racing write surfaces as ``IntegrityError``."""
    row = GeneratorCompetitionSettingsRevision(
        parent_revision=parent_revision,
        scope=GLOBAL_SCOPE,
        settings=settings,
        checksum=checksum,
        reason=reason,
        actor=actor,
    )
    session.add(row)
    await session.flush()
    return row


# --- submissions ---------------------------------------------------------


async def get_submission_without_source(
    session: AsyncSession, submission_id: UUID
) -> GeneratorSubmission | None:
    """One submission for a public view: the archive bytes are never loaded."""
    return await session.scalar(
        select(GeneratorSubmission)
        .options(defer(GeneratorSubmission.source_bytes, raiseload=True))
        .where(GeneratorSubmission.submission_id == submission_id)
    )


async def get_submission(
    session: AsyncSession, submission_id: UUID, *, for_update: bool = False
) -> GeneratorSubmission | None:
    stmt = select(GeneratorSubmission).where(
        GeneratorSubmission.submission_id == submission_id
    )
    if for_update:
        stmt = stmt.with_for_update()
    return await session.scalar(stmt)


async def get_submission_by_sha(
    session: AsyncSession, source_sha256: str
) -> GeneratorSubmission | None:
    return await session.scalar(
        select(GeneratorSubmission).where(
            GeneratorSubmission.source_sha256 == source_sha256
        )
    )


async def get_submission_by_tree(
    session: AsyncSession, tree_sha256: str
) -> GeneratorSubmission | None:
    """The earliest submission of this exact source tree, if any."""
    return await session.scalar(
        select(GeneratorSubmission)
        .where(GeneratorSubmission.tree_sha256 == tree_sha256)
        .order_by(GeneratorSubmission.submitted_at)
        .limit(1)
    )


def record_operator_action(
    session: AsyncSession,
    *,
    action: str,
    subject: str,
    actor: str,
    reason: str,
    detail: dict | None = None,
    created_at: datetime | None = None,
) -> GeneratorOperatorAction:
    """Append one operator action to the audit; committed with the action.

    ``created_at`` dates it exactly like the row it changes; the default is the
    database's transaction time."""
    row = GeneratorOperatorAction(
        action=action, subject=subject, actor=actor, reason=reason, detail=detail
    )
    if created_at is not None:
        row.created_at = created_at
    session.add(row)
    return row


async def lock_hotkey_uploads(session: AsyncSession, miner_hotkey: str) -> None:
    """Serialize one hotkey's uploads for the rest of the transaction.

    The cooldown check and the single-active-submission supersession are read
    then write; two concurrent uploads would otherwise both pass the check and
    both stay active.
    """
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"generator-upload:{miner_hotkey}"},
    )


async def lock_source_tree(session: AsyncSession, tree_sha256: str) -> None:
    """Serialize uploads of one source tree across hotkeys.

    The per-hotkey lock does not stop two hotkeys uploading the same tree at
    once; both would pass the duplicate-tree check. Taken after the hotkey
    lock, in that fixed order, so two uploads never wait on each other.
    """
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"generator-tree:{tree_sha256}"},
    )


async def latest_submitted_at(
    session: AsyncSession, *, miner_hotkey: str
) -> datetime | None:
    return await session.scalar(
        select(func.max(GeneratorSubmission.submitted_at)).where(
            GeneratorSubmission.miner_hotkey == miner_hotkey
        )
    )


async def insert_submission(
    session: AsyncSession,
    *,
    miner_hotkey: str,
    owner_key: str,
    source_sha256: str,
    tree_sha256: str,
    source_bytes: bytes,
    module: str,
    go_version: str,
    file_count: int,
    now: datetime,
    name: str | None = None,
) -> GeneratorSubmission:
    row = GeneratorSubmission(
        submission_id=uuid4(),
        name=name,
        miner_hotkey=miner_hotkey,
        owner_key=owner_key,
        source_sha256=source_sha256,
        tree_sha256=tree_sha256,
        source_bytes=source_bytes,
        size_bytes=len(source_bytes),
        module=module,
        go_version=go_version,
        file_count=file_count,
        status="active",
        attempts=0,
        next_run_at=now,
        submitted_at=now,
        updated_at=now,
    )
    session.add(row)
    await session.flush()
    return row


async def supersede_active(
    session: AsyncSession, *, miner_hotkey: str, keep: UUID, now: datetime
) -> list[UUID]:
    """Supersede the hotkey's other active submissions. An in-flight run may
    still report; a superseded submission is simply never leased again."""
    rows = await session.scalars(
        update(GeneratorSubmission)
        .where(
            GeneratorSubmission.miner_hotkey == miner_hotkey,
            GeneratorSubmission.status == "active",
            GeneratorSubmission.submission_id != keep,
        )
        .values(
            status="superseded", status_reason=f"superseded by {keep}", updated_at=now
        )
        .returning(GeneratorSubmission.submission_id)
    )
    return list(rows)


async def superseded_by(
    session: AsyncSession, *, miner_hotkey: str, keep: UUID
) -> list[UUID]:
    """The hotkey's submissions that uploading ``keep`` superseded.

    Reconstructs :func:`supersede_active`'s result for an exact upload retry
    from the reason it stamps; a submission an operator later re-ruled no
    longer carries that reason and is not listed.
    """
    rows = await session.scalars(
        select(GeneratorSubmission.submission_id)
        .where(
            GeneratorSubmission.miner_hotkey == miner_hotkey,
            GeneratorSubmission.status == "superseded",
            GeneratorSubmission.status_reason == f"superseded by {keep}",
        )
        .order_by(GeneratorSubmission.submitted_at, GeneratorSubmission.submission_id)
    )
    return list(rows)


def restored_reason(rejected: UUID) -> str:
    """The ``status_reason`` :func:`restore_superseded` stamps on a row it
    returns to active, naming the rejected replacement."""
    return f"restored: replacement {rejected} was rejected"


async def restore_superseded(
    session: AsyncSession, rejected: GeneratorSubmission, *, now: datetime
) -> UUID | None:
    """Return the submission ``rejected`` superseded to ``active`` (SN-487).

    For a hotkey's active submission that has just been rejected by its own
    evaluation (a failed build or generation, a behavioral copy, an invalid
    round pack). Without this, an upload made to fail freezes the row it
    superseded: that row is never re-scored, yet the ledger kept paying its
    last score. Restored, it qualifies again from scratch on fresh seeds and
    the current probe (a probe rotation while it was superseded never
    re-qualified it), so it earns nothing until it passes, and round selection
    then re-measures it. An operator reject does not call this.

    Restores the hotkey's newest superseded submission uploaded before
    ``rejected``, and only while the hotkey has no other active submission.
    That is normally the row ``rejected``'s own upload superseded. It is
    chosen by upload order, not by the ``superseded by`` reason, so a restore
    skipped below is recovered by the next rejection on the hotkey: an upload
    that committed while it was skipped superseded nothing (the rejected row
    was no longer active), and rejecting that upload restores the same row.

    The upload lock is only tried: the caller already holds ``rejected``'s
    row lock, which an upload takes after the hotkey lock, so waiting could
    deadlock. A busy lock means an upload on the hotkey is committing a new
    active submission, which makes the restore moot for now.
    """
    if rejected.public_default:
        return None
    locked = await session.scalar(
        text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"generator-upload:{rejected.miner_hotkey}"},
    )
    if not locked:
        return None
    other_active = await session.scalar(
        select(GeneratorSubmission.submission_id)
        .where(
            GeneratorSubmission.miner_hotkey == rejected.miner_hotkey,
            GeneratorSubmission.status == "active",
            GeneratorSubmission.submission_id != rejected.submission_id,
        )
        .limit(1)
    )
    if other_active is not None:
        return None
    prior = await session.scalar(
        select(GeneratorSubmission)
        .options(defer(GeneratorSubmission.source_bytes, raiseload=True))
        .where(
            GeneratorSubmission.miner_hotkey == rejected.miner_hotkey,
            GeneratorSubmission.status == "superseded",
            GeneratorSubmission.submitted_at < rejected.submitted_at,
            # The public default is registered by operators, never restored.
            GeneratorSubmission.public_default.is_(False),
        )
        .order_by(
            GeneratorSubmission.submitted_at.desc(),
            GeneratorSubmission.submission_id.desc(),
        )
        .limit(1)
        .with_for_update()
    )
    if prior is None:
        return None
    prior.status = "active"
    # A hold outlives the replacement, so its notice does too.
    prior.status_reason = (
        prior.copy_hold_reason
        if prior.copy_held_at is not None
        else restored_reason(rejected.submission_id)
    )
    prior.qualified_at = None
    prior.attempts = 0
    prior.next_run_at = now
    prior.updated_at = now
    return prior.submission_id


async def lock_next_runnable_submission(
    session: AsyncSession, *, now: datetime
) -> GeneratorSubmission | None:
    """The unqualified active submission whose qualification is most overdue:
    unleased past ``next_run_at``, or leased with an expired lease. Row-locked
    and skipped by concurrent callers.

    The public default generator is prioritized ahead of miner submissions so
    an operator default upgrade qualifies immediately and does not wait behind
    slow miner runs while a dueling season is waiting on it.
    """
    return await session.scalar(
        select(GeneratorSubmission)
        .where(
            GeneratorSubmission.status == "active",
            GeneratorSubmission.qualified_at.is_(None),
            GeneratorSubmission.copy_held_at.is_(None),
            or_(
                and_(
                    GeneratorSubmission.lease_id.is_(None),
                    GeneratorSubmission.next_run_at <= now,
                ),
                GeneratorSubmission.lease_expires_at <= now,
            ),
        )
        .order_by(
            GeneratorSubmission.public_default.desc(),
            GeneratorSubmission.next_run_at,
            GeneratorSubmission.submitted_at,
        )
        .limit(1)
        .with_for_update(skip_locked=True)
    )


def clear_lease(row: GeneratorSubmission, *, now: datetime) -> None:
    row.lease_id = None
    row.lease_run_id = None
    row.lease_expires_at = None
    row.updated_at = now


def new_seeds(count: int) -> list[str]:
    """Fresh 32-byte secret seeds, as lowercase hex."""
    return [secrets.token_hex(32) for _ in range(count)]


async def start_run(
    session: AsyncSession,
    row: GeneratorSubmission,
    *,
    now: datetime,
    ttl: timedelta,
    seeds: list[str],
    probe_epoch: int,
    cases_per_seed: int,
    panel: list[dict],
    settings_revision: int,
) -> GeneratorRun:
    """Create a run on fresh seeds and lease the submission to it."""
    row.attempts = row.attempts + 1
    run = GeneratorRun(
        run_id=uuid4(),
        submission_id=row.submission_id,
        attempt=row.attempts,
        seeds=seeds,
        probe_epoch=probe_epoch,
        cases_per_seed=cases_per_seed,
        panel=panel,
        settings_revision=settings_revision,
        status="leased",
        leased_at=now,
    )
    session.add(run)
    row.lease_id = uuid4()
    row.lease_run_id = run.run_id
    row.lease_expires_at = now + ttl
    row.updated_at = now
    await session.flush()
    return run


async def get_run(
    session: AsyncSession, run_id: UUID, *, for_update: bool = False
) -> GeneratorRun | None:
    stmt = select(GeneratorRun).where(GeneratorRun.run_id == run_id)
    if for_update:
        stmt = stmt.with_for_update()
    return await session.scalar(stmt)


def finish_run(
    run: GeneratorRun,
    *,
    status: str,
    outcome: str,
    now: datetime,
    score: float | None = None,
) -> None:
    run.status = status
    run.outcome = outcome
    run.score = score
    run.finished_at = now


async def abandon_run(session: AsyncSession, run_id: UUID, *, now: datetime) -> None:
    run = await get_run(session, run_id, for_update=True)
    if run is not None and run.status == "leased":
        finish_run(run, status="abandoned", outcome="lease_expired", now=now)


# --- probe epochs ----------------------------------------------------------


async def _lock_probe_epochs(session: AsyncSession) -> None:
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": "generator-probe-epoch"},
    )


async def current_probe_epoch(
    session: AsyncSession, *, create: bool = True
) -> GeneratorProbeEpoch | None:
    """The current probe epoch; the first call creates epoch 1.

    Creation (here and in ``rotate_probe_epoch``) holds a transaction lock, so
    concurrent first calls agree on one epoch instead of one failing on the
    single-current index.
    """
    if create:
        await _lock_probe_epochs(session)
    row = await session.scalar(
        select(GeneratorProbeEpoch).where(GeneratorProbeEpoch.retired_at.is_(None))
    )
    if row is None and create:
        row = GeneratorProbeEpoch(
            seed=secrets.token_hex(32),
            reason="initial probe epoch",
            actor="platform",
        )
        session.add(row)
        await session.flush()
    return row


async def lock_probe_epoch_if_current(session: AsyncSession, epoch: int) -> bool:
    """Whether ``epoch`` is still current, holding it against rotation.

    The row is locked ``FOR SHARE`` so a concurrent rotation (which retires the
    row before clearing every qualification) waits for this transaction; once
    it commits, the rotation clears whatever this transaction qualified.
    """
    row = await session.scalar(
        select(GeneratorProbeEpoch)
        .where(GeneratorProbeEpoch.epoch == epoch)
        .with_for_update(read=True)
    )
    return row is not None and row.retired_at is None


async def rotate_probe_epoch(
    session: AsyncSession, *, reason: str, actor: str, now: datetime
) -> GeneratorProbeEpoch:
    """Retire the current epoch and start a new one with a fresh seed.

    Copy detection only compares submissions probed in the same epoch, so every
    active submission loses its qualification and is re-qualified (and
    re-probed) before its next round column.
    """
    await _lock_probe_epochs(session)
    current = await current_probe_epoch(session, create=False)
    if current is not None:
        current.retired_at = now
        await session.flush()
    await session.execute(
        update(GeneratorSubmission)
        .where(GeneratorSubmission.status == "active")
        .values(qualified_at=None, next_run_at=now, updated_at=now)
    )
    row = GeneratorProbeEpoch(seed=secrets.token_hex(32), reason=reason, actor=actor)
    session.add(row)
    await session.flush()
    return row


async def list_probe_epochs(
    session: AsyncSession, *, limit: int = 50
) -> list[tuple[GeneratorProbeEpoch, int]]:
    counts = (
        select(GeneratorProbeResult.epoch, func.count().label("probed"))
        .group_by(GeneratorProbeResult.epoch)
        .subquery()
    )
    rows = await session.execute(
        select(GeneratorProbeEpoch, func.coalesce(counts.c.probed, 0))
        .outerjoin(counts, counts.c.epoch == GeneratorProbeEpoch.epoch)
        .order_by(GeneratorProbeEpoch.epoch.desc())
        .limit(limit)
    )
    return [(epoch, int(probed)) for epoch, probed in rows.tuples()]


async def upsert_probe_result(
    session: AsyncSession,
    *,
    submission_id: UUID,
    epoch: int,
    run_id: UUID,
    fingerprints: list[str],
    now: datetime,
) -> None:
    row = await session.get(GeneratorProbeResult, (submission_id, epoch))
    if row is None:
        session.add(
            GeneratorProbeResult(
                submission_id=submission_id,
                epoch=epoch,
                run_id=run_id,
                fingerprints=fingerprints,
                recorded_at=now,
            )
        )
    else:
        row.run_id, row.fingerprints, row.recorded_at = run_id, fingerprints, now
    await session.flush()


async def earlier_probe_results(
    session: AsyncSession,
    *,
    epoch: int,
    exclude_owner_key: str,
    submitted_before: datetime,
) -> list[tuple[GeneratorSubmission, list[str]]]:
    """Probe fingerprints of earlier submissions by other owners in an epoch.

    Rejected submissions count too: copying a generator that was later
    rejected is still copying.
    """
    rows = await session.execute(
        select(GeneratorSubmission, GeneratorProbeResult.fingerprints)
        .join(
            GeneratorProbeResult,
            GeneratorProbeResult.submission_id == GeneratorSubmission.submission_id,
        )
        .where(
            GeneratorProbeResult.epoch == epoch,
            GeneratorSubmission.owner_key != exclude_owner_key,
            GeneratorSubmission.submitted_at < submitted_before,
        )
        .order_by(GeneratorSubmission.submitted_at)
    )
    return [(sub, list(fps)) for sub, fps in rows.tuples()]


# --- scoring ---------------------------------------------------------------


async def claimed_fingerprints(
    session: AsyncSession,
    *,
    fingerprints: Sequence[str],
    exclude_round_index: int | None = None,
) -> list[str]:
    """Fingerprints an earlier scored round, single pass or legacy scored run
    holds."""
    if not fingerprints:
        return []
    wanted = list(fingerprints)
    legacy = (
        select(GeneratorCaseVerdict.fingerprint)
        .join(GeneratorRun, GeneratorRun.run_id == GeneratorCaseVerdict.run_id)
        .join(
            GeneratorSubmission,
            GeneratorSubmission.submission_id == GeneratorRun.submission_id,
        )
        .where(
            GeneratorCaseVerdict.fingerprint.in_(wanted),
            GeneratorCaseVerdict.status != "duplicate",
            GeneratorRun.status == "scored",
            # An operator-rejected generator's cases no longer hold claims.
            GeneratorSubmission.status != "rejected",
        )
    )
    rounds = (
        select(GeneratorRoundCaseVerdict.fingerprint)
        .join(
            GeneratorSubmission,
            GeneratorSubmission.submission_id
            == GeneratorRoundCaseVerdict.submission_id,
        )
        .where(
            GeneratorRoundCaseVerdict.fingerprint.in_(wanted),
            GeneratorRoundCaseVerdict.status.notin_(
                ("duplicate", "insufficient_panel")
            ),
            GeneratorSubmission.status != "rejected",
        )
    )
    if exclude_round_index is not None:
        rounds = rounds.where(
            GeneratorRoundCaseVerdict.round_index != exclude_round_index
        )
    rows = set(await session.scalars(legacy.union(rounds)))
    rows.update(await session.scalars(_SINGLE_PASS_CLAIMS, {"wanted": wanted}))
    return sorted(rows)


# A single-pass batch keeps its verdicts on its own row, not in a verdict table.
# A pass that was set aside to be measured again claims nothing from its rerun.
_SINGLE_PASS_CLAIMS = text(
    """
    SELECT DISTINCT kase->>'fingerprint'
    FROM generator_prescreens batch
    CROSS JOIN LATERAL jsonb_array_elements(batch.score->'columns') scored
    JOIN LATERAL jsonb_array_elements(batch.columns) held
      ON held->>'column_id' = scored->>'column_id'
    JOIN generator_submissions sub
      ON sub.submission_id = (held->>'submission_id')::uuid
      AND sub.status <> 'rejected'
      AND batch.prescreen_index
        IN (sub.single_pass_index, sub.single_pass_first_index)
    CROSS JOIN LATERAL jsonb_array_elements(scored->'pack'->'cases') kase
    WHERE batch.kind = 'single_pass' AND batch.status = 'scored'
      AND jsonb_typeof(batch.score) = 'object'
      AND scored->'pack'->>'status' = 'scored'
      AND kase->>'status' NOT IN ('duplicate', 'insufficient_panel')
      AND kase->>'fingerprint' = ANY(:wanted)
    """
)


# --- listings --------------------------------------------------------------


async def list_submissions(
    session: AsyncSession,
    *,
    miner_hotkey: str | None = None,
    status: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> Sequence[GeneratorSubmission]:
    # Listings never serve source; skip the archive bytes (up to 4 MiB a row).
    stmt = (
        select(GeneratorSubmission)
        .options(defer(GeneratorSubmission.source_bytes, raiseload=True))
        .order_by(
            GeneratorSubmission.submitted_at.desc(),
            GeneratorSubmission.submission_id,
        )
        .limit(limit)
        .offset(offset)
    )
    if miner_hotkey is not None:
        stmt = stmt.where(GeneratorSubmission.miner_hotkey == miner_hotkey)
    if status is not None:
        stmt = stmt.where(GeneratorSubmission.status == status)
    return list(await session.scalars(stmt))


async def submission_counts_by_status(session: AsyncSession) -> dict[str, int]:
    rows = await session.execute(
        select(GeneratorSubmission.status, func.count()).group_by(
            GeneratorSubmission.status
        )
    )
    return {status: int(count) for status, count in rows}


async def latest_runs(
    session: AsyncSession, submission_ids: Sequence[UUID]
) -> dict[UUID, GeneratorRun]:
    """Each submission's most recent run that is not abandoned."""
    if not submission_ids:
        return {}
    rows = await session.scalars(
        select(GeneratorRun)
        .where(
            GeneratorRun.submission_id.in_(list(submission_ids)),
            GeneratorRun.status != "abandoned",
        )
        .order_by(GeneratorRun.submission_id, GeneratorRun.leased_at.desc())
        .distinct(GeneratorRun.submission_id)
    )
    return {run.submission_id: run for run in rows}


async def list_runs(
    session: AsyncSession, submission_id: UUID, *, limit: int = 50
) -> Sequence[GeneratorRun]:
    return list(
        await session.scalars(
            select(GeneratorRun)
            .where(GeneratorRun.submission_id == submission_id)
            .order_by(GeneratorRun.leased_at.desc())
            .limit(limit)
        )
    )


async def case_status_counts(
    session: AsyncSession, run_ids: Sequence[UUID]
) -> dict[UUID, dict[str, int]]:
    if not run_ids:
        return {}
    rows = await session.execute(
        select(GeneratorCaseVerdict.run_id, GeneratorCaseVerdict.status, func.count())
        .where(GeneratorCaseVerdict.run_id.in_(list(run_ids)))
        .group_by(GeneratorCaseVerdict.run_id, GeneratorCaseVerdict.status)
    )
    out: dict[UUID, dict[str, int]] = {}
    for run_id, status, count in rows:
        out.setdefault(run_id, {})[status] = int(count)
    return out


async def list_verdicts(
    session: AsyncSession, run_id: UUID
) -> Sequence[GeneratorCaseVerdict]:
    return list(
        await session.scalars(
            select(GeneratorCaseVerdict)
            .where(GeneratorCaseVerdict.run_id == run_id)
            .order_by(GeneratorCaseVerdict.seed_index, GeneratorCaseVerdict.position)
        )
    )
