#!/usr/bin/env python3
"""Optional, idempotent, additive backfill for the first-seen commitment log (SN-521).

Dry-run by default. Writing requires BOTH:
1. ``DITTO_FIRST_SEEN_LOG_ENABLED=true`` with a valid configured signing key, and
2. ``--apply`` passed explicitly on the command line.

Backfill is strictly additive: it never updates, deletes, or rewrites existing
``first_seen_log_entries`` rows. Any historical agent or generator submission
not already present in the log is appended chronologically by its database
upload timestamp, and an optional ``--publish-checkpoint`` flag signs a new
Merkle checkpoint covering the newly appended tail.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from ditto.api_server.config import (
    check_first_seen_log_config,
    parse_first_seen_log_config_from_env,
)
from ditto.db import (
    create_db_engine,
    create_session_maker,
    parse_postgres_config_from_env,
)
from ditto.db.models import (
    Agent,
    FirstSeenCheckpoint,
    FirstSeenLogEntry,
    GeneratorSubmission,
)
from ditto.db.queries.first_seen_log import (
    append_first_seen_entry_with_status,
    publish_first_seen_checkpoint,
)
from ditto.db.queries.payments import get_miner_coldkeys_for_agents
from ditto.db.queries.scores import emission_owner
from ditto.first_seen_log import FirstSeenSigner, Lane

BackfillItem = tuple[datetime, Lane, UUID, str, str | None, str]


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


async def apply_backfill_batch(
    session: AsyncSession,
    *,
    signer: FirstSeenSigner,
    batch: Sequence[BackfillItem],
    publish_checkpoint: bool,
) -> tuple[int, FirstSeenCheckpoint | None]:
    """Append missing rows from ``batch``; return ``(inserted_count, checkpoint)``."""
    appended = 0
    for (
        uploaded_at,
        lane,
        artifact_id,
        source_sha256,
        tree_sha256,
        owner_key,
    ) in batch:
        _, inserted = await append_first_seen_entry_with_status(
            session,
            signer=signer,
            artifact_id=artifact_id,
            lane=lane,
            source_sha256=source_sha256.lower(),
            tree_sha256=(tree_sha256.lower() if tree_sha256 is not None else None),
            owner_key=owner_key,
            uploaded_at=uploaded_at,
            backfilled=True,
        )
        if inserted:
            appended += 1
    cp = (
        await publish_first_seen_checkpoint(session, signer=signer)
        if publish_checkpoint
        else None
    )
    return appended, cp


async def _run(
    *,
    apply: bool,
    limit: int,
    publish_checkpoint: bool,
) -> int:
    fs_config = parse_first_seen_log_config_from_env()
    if not fs_config.enabled:
        print(
            "refusing to run: DITTO_FIRST_SEEN_LOG_ENABLED must be true",
            file=sys.stderr,
        )
        return 2
    check_first_seen_log_config(fs_config)
    signer = fs_config.build_signer()
    if signer is None:
        print("refusing to run: signing key is not configured", file=sys.stderr)
        return 2

    engine = create_db_engine(parse_postgres_config_from_env())
    session_maker = create_session_maker(engine)
    try:
        async with session_maker() as session:
            existing_rows = (
                await session.execute(
                    select(FirstSeenLogEntry.lane, FirstSeenLogEntry.artifact_id)
                )
            ).all()
            existing = {(str(lane), aid) for lane, aid in existing_rows}

            agents = list(
                (
                    await session.scalars(
                        select(Agent).order_by(
                            Agent.created_at.asc(), Agent.agent_id.asc()
                        )
                    )
                ).all()
            )
            coldkeys = await get_miner_coldkeys_for_agents(
                session, agent_ids={a.agent_id for a in agents}
            )
            generators = list(
                (
                    await session.scalars(
                        select(GeneratorSubmission)
                        .options(defer(GeneratorSubmission.source_bytes))
                        .where(GeneratorSubmission.public_default.is_(False))
                        .order_by(
                            GeneratorSubmission.submitted_at.asc(),
                            GeneratorSubmission.submission_id.asc(),
                        )
                    )
                ).all()
            )

        pending: list[tuple[datetime, Lane, UUID, str, str | None, str]] = []
        for agent in agents:
            if ("agent", agent.agent_id) in existing:
                continue
            pending.append(
                (
                    _utc(agent.created_at),
                    "agent",
                    agent.agent_id,
                    agent.sha256.lower(),
                    None,
                    emission_owner(
                        miner_hotkey=agent.miner_hotkey,
                        miner_coldkey=coldkeys.get(agent.agent_id),
                    ),
                )
            )
        for gen in generators:
            if ("generator", gen.submission_id) in existing:
                continue
            pending.append(
                (
                    _utc(gen.submitted_at),
                    "generator",
                    gen.submission_id,
                    gen.source_sha256.lower(),
                    (gen.tree_sha256.lower() if gen.tree_sha256 is not None else None),
                    gen.owner_key,
                )
            )
        pending.sort(key=lambda item: (item[0], item[1], str(item[2])))
        batch = pending[:limit] if limit > 0 else pending

        print(
            f"mode={'apply' if apply else 'dry-run'} "
            f"existing={len(existing)} pending={len(pending)} selected={len(batch)}"
        )
        if not apply or not batch:
            return 0

        async with session_maker() as session, session.begin():
            appended, cp = await apply_backfill_batch(
                session,
                signer=signer,
                batch=batch,
                publish_checkpoint=publish_checkpoint,
            )
        print(f"appended={appended} checkpoint_id={cp.checkpoint_id if cp else None}")
        return 0
    finally:
        await engine.dispose()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Additive, idempotent backfill for first_seen_log_entries."
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Persist appended entries (default is dry-run).",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=0,
        help="Maximum missing rows to backfill (0 = all).",
    )
    parser.add_argument(
        "--publish-checkpoint",
        action="store_true",
        help="Also sign a new Merkle checkpoint after appending.",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)
    return asyncio.run(
        _run(
            apply=args.apply,
            limit=args.limit,
            publish_checkpoint=args.publish_checkpoint,
        )
    )


if __name__ == "__main__":
    sys.exit(main())
