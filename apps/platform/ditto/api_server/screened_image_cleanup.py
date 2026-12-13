"""Eligibility-aware cleanup for large screener-built image archives.

Retains screened images without an age limit for:
- ``EVALUATING`` agents;
- each miner's current best eligible scored agent (``list_eligible_ledger``);
- active source-review quarantine holds;
- agents pinned by ``generator_competition_settings``
  (``frontier_oracle_agent_id``, ``frontier_escalation_agent_id``, and
  ``reference_agent_ids``);
- agents referenced by any non-settled ``GeneratorRound.frontier``
  (``oracle_agent_id``, ``escalation.agent_id``, and
  ``escalation_policy.agent_id``);
- agents with a live unexpired ``ISSUED`` ``ValidatorTicket``; and
- agents with an ``issued`` ``BenchmarkCanary``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_models.agent_status import AgentStatus
from ditto.api_models.ticket_status import TicketStatus
from ditto.api_server.generator_competition import load_settings
from ditto.api_server.generator_frontier import STATE_SETTLED
from ditto.api_server.storage import S3StorageClient
from ditto.db.models import (
    Agent,
    BenchmarkCanary,
    GeneratorRound,
    ScreenedImageUpload,
    ScreeningQuarantine,
    ValidatorTicket,
)
from ditto.db.queries.generator import latest_generator_settings_revision
from ditto.db.queries.scores import list_eligible_ledger

_ABANDONED_AFTER = timedelta(days=1)
_SUPERSEDED_AFTER = timedelta(days=30)
_IMAGE_MARKER = "/screened-images/"


@dataclass(frozen=True)
class CleanupResult:
    """Counts emitted by one idempotent cleanup pass."""

    aborted_multipart: int
    deleted_orphans: int
    deleted_superseded: int


def screened_image_key(agent_id: object, upload_id: object) -> str:
    """Build the canonical immutable archive key without accepting raw paths."""
    return f"{agent_id}/screened-images/{upload_id}.tar"


def _parse_uuid(value: object) -> UUID | None:
    if isinstance(value, UUID):
        return value
    if not isinstance(value, str) or not value:
        return None
    try:
        return UUID(value)
    except ValueError:
        return None


async def _protected_agent_ids(session: AsyncSession, *, now: datetime) -> set[UUID]:
    """Agents whose screened images must never expire by age.

    Protects:
    - generator competition settings pins (``frontier_oracle_agent_id``,
      ``frontier_escalation_agent_id``, and ``reference_agent_ids``);
    - oracle/escalation agents referenced by any non-settled scored
      ``GeneratorRound.frontier``;
    - any agent holding an unexpired ``ISSUED`` ``ValidatorTicket``; and
    - any agent holding an ``issued`` ``BenchmarkCanary``.
    """
    protected: set[UUID] = set()

    resolved = await load_settings(session)
    settings = resolved.settings
    if settings.frontier_oracle_agent_id is not None:
        protected.add(settings.frontier_oracle_agent_id)
    if settings.frontier_escalation_agent_id is not None:
        protected.add(settings.frontier_escalation_agent_id)
    protected.update(settings.reference_agent_ids)
    # Fail safe if the latest stored settings revision failed Pydantic
    # validation (load_settings falls back to DEFAULT_SETTINGS, which has no
    # pinned agent ids): still protect any raw UUIDs recorded in it.
    if not resolved.valid:
        latest_rev = await latest_generator_settings_revision(session)
        raw_settings = latest_rev.settings if latest_rev is not None else None
        if isinstance(raw_settings, dict):
            for key in ("frontier_oracle_agent_id", "frontier_escalation_agent_id"):
                parsed = _parse_uuid(raw_settings.get(key))
                if parsed is not None:
                    protected.add(parsed)
            raw_refs = raw_settings.get("reference_agent_ids")
            if isinstance(raw_refs, list):
                for raw_ref in raw_refs:
                    parsed = _parse_uuid(raw_ref)
                    if parsed is not None:
                        protected.add(parsed)

    open_frontiers = await session.scalars(
        select(GeneratorRound.frontier).where(
            GeneratorRound.status == "scored",
            GeneratorRound.frontier.is_not(None),
            GeneratorRound.frontier["state"]
            .as_string()
            .is_distinct_from(STATE_SETTLED),
        )
    )
    for frontier in open_frontiers:
        if not isinstance(frontier, dict):
            continue
        escalation = frontier.get("escalation")
        escalation_policy = frontier.get("escalation_policy")
        for raw_id in (
            frontier.get("oracle_agent_id"),
            escalation.get("agent_id") if isinstance(escalation, dict) else None,
            (
                escalation_policy.get("agent_id")
                if isinstance(escalation_policy, dict)
                else None
            ),
        ):
            parsed = _parse_uuid(raw_id)
            if parsed is not None:
                protected.add(parsed)

    live_tickets = await session.scalars(
        select(ValidatorTicket.agent_id)
        .where(
            ValidatorTicket.status == TicketStatus.ISSUED,
            ValidatorTicket.deadline > now,
        )
        .distinct()
    )
    protected.update(live_tickets)

    issued_canaries = await session.scalars(
        select(BenchmarkCanary.agent_id)
        .where(BenchmarkCanary.status == "issued")
        .distinct()
    )
    protected.update(issued_canaries)

    return protected


async def cleanup_screened_images(
    session_maker: async_sessionmaker[AsyncSession],
    storage: S3StorageClient,
    *,
    now: datetime | None = None,
) -> CleanupResult:
    """Abort abandoned uploads and delete only DB-ineligible image objects.

    Retained without an age limit:
    - ``EVALUATING`` agents;
    - each miner's current best eligible scored agent (``list_eligible_ledger``);
    - agents pinned in ``generator_competition_settings``
      (``frontier_oracle_agent_id``, ``frontier_escalation_agent_id``,
      ``reference_agent_ids``);
    - agents referenced by any non-settled ``GeneratorRound.frontier``
      (``oracle_agent_id``, ``escalation.agent_id``,
      ``escalation_policy.agent_id``);
    - agents with a live unexpired ``ISSUED`` ``ValidatorTicket``; and
    - agents with an ``issued`` ``BenchmarkCanary``.

    Older non-champion, non-protected images are explicitly detached from the DB
    first and only then deleted, so a validator can never fetch a screened image
    whose archive has already been removed. There is deliberately no
    source-build fallback for the current benchmark era (v3+): a detached agent
    is simply not re-scorable until it is re-screened, which is correct — a
    validator must never rebuild untrusted miner source. A verified image for an
    active source-review hold remains available to exact-attempt private
    verification. Other completed objects never accepted by a verdict are
    removed after one day.
    """
    now = now or datetime.now(UTC)
    abandoned_before = now - _ABANDONED_AFTER
    superseded_before = now - _SUPERSEDED_AFTER

    aborted = 0
    for upload in await storage.list_multipart_uploads(prefix=""):
        initiated = upload.initiated_at
        if initiated.tzinfo is None:
            initiated = initiated.replace(tzinfo=UTC)
        if _IMAGE_MARKER in upload.key and initiated < abandoned_before:
            await storage.abort_multipart_upload(
                key=upload.key, upload_id=upload.upload_id
            )
            aborted += 1

    async with session_maker() as session, session.begin():
        champions = {
            row.agent_id
            for row in await list_eligible_ledger(
                session, include_fingerprints=False, include_details=False
            )
        }
        protected_agent_ids = await _protected_agent_ids(session, now=now)
        rows = (
            await session.scalars(
                select(Agent).where(Agent.screened_image_upload_id.is_not(None))
            )
        ).all()
        accepted_keys = {
            screened_image_key(agent.agent_id, agent.screened_image_upload_id)
            for agent in rows
        }
        held_uploads = (
            await session.execute(
                select(
                    ScreenedImageUpload.agent_id,
                    ScreenedImageUpload.image_upload_id,
                )
                .join(
                    ScreeningQuarantine,
                    ScreeningQuarantine.attempt_id == ScreenedImageUpload.attempt_id,
                )
                .join(Agent, Agent.agent_id == ScreenedImageUpload.agent_id)
                .where(
                    ScreeningQuarantine.agent_id == ScreenedImageUpload.agent_id,
                    ScreeningQuarantine.screener_hotkey
                    == ScreenedImageUpload.screener_hotkey,
                    ScreeningQuarantine.status == "active",
                    Agent.status == AgentStatus.QUARANTINED,
                    ScreenedImageUpload.status == "verified",
                )
            )
        ).all()
        accepted_keys.update(
            screened_image_key(agent_id, upload_id)
            for agent_id, upload_id in held_uploads
        )
        superseded: list[tuple[Agent, str]] = []
        for agent in rows:
            created_at = agent.created_at
            if created_at.tzinfo is None:
                created_at = created_at.replace(tzinfo=UTC)
            if (
                agent.status == AgentStatus.EVALUATING
                or agent.agent_id in champions
                or agent.agent_id in protected_agent_ids
                or created_at >= superseded_before
            ):
                continue
            key = screened_image_key(agent.agent_id, agent.screened_image_upload_id)
            superseded.append((agent, key))

        for agent, _key in superseded:
            agent.screened_image_sha256 = None
            agent.screened_image_size_bytes = None
            agent.screened_image_id = None
            agent.screened_image_ref = None
            agent.screened_image_upload_id = None
            agent.screened_image_verified_at = None

    for _agent, key in superseded:
        await storage.delete_object(key=key)

    deleted_orphans = 0
    for item in await storage.list_objects(prefix=""):
        modified = item.last_modified
        if modified.tzinfo is None:
            modified = modified.replace(tzinfo=UTC)
        if (
            _IMAGE_MARKER in item.key
            and item.key not in accepted_keys
            and modified < abandoned_before
        ):
            await storage.delete_object(key=item.key)
            deleted_orphans += 1

    return CleanupResult(
        aborted_multipart=aborted,
        deleted_orphans=deleted_orphans,
        deleted_superseded=len(superseded),
    )
