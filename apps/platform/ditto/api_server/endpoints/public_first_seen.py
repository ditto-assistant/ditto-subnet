"""Public read endpoints for signed first-seen Merkle checkpoints (SN-521).

Publishes ONLY signed periodic Merkle roots and public Ed25519 verification
keys. Never exposes source code, raw hotkeys/coldkeys, or private upload
metadata.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.first_seen_log import (
    PublicFirstSeenCheckpoint,
    PublicFirstSeenCheckpointsResponse,
)
from ditto.api_server.dependencies import get_session
from ditto.db.models import FirstSeenCheckpoint
from ditto.db.queries.first_seen_log import (
    get_first_seen_checkpoint,
    get_latest_first_seen_checkpoint,
    list_first_seen_checkpoints,
)
from ditto.first_seen_log import GENESIS_HASH

router = APIRouter(prefix="/public/first-seen", tags=["public"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]

_PUBLIC_CACHE_CONTROL = "public, max-age=30, stale-while-revalidate=120"


def checkpoint_model(row: FirstSeenCheckpoint) -> PublicFirstSeenCheckpoint:
    return PublicFirstSeenCheckpoint(
        schema_version=row.schema_version,
        checkpoint_id=row.checkpoint_id,
        tree_size=row.tree_size,
        first_seq=row.first_seq,
        last_seq=row.last_seq,
        head_entry_hash=row.head_entry_hash,
        merkle_root=row.merkle_root,
        prev_checkpoint_hash=row.prev_checkpoint_hash,
        checkpoint_hash=row.checkpoint_hash,
        published_at=row.published_at,
        signer_key_id=row.signer_key_id,
        signature=row.signature,
        chain_anchor_tx=row.chain_anchor_tx,
    )


@router.get("/checkpoints", response_model=PublicFirstSeenCheckpointsResponse)
async def get_public_first_seen_checkpoints(
    request: Request,
    response: Response,
    session: SessionDep,
    since_checkpoint_id: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> PublicFirstSeenCheckpointsResponse:
    """List signed periodic Merkle root checkpoints, oldest first.

    Any verifier can replay from ``since_checkpoint_id=0`` and validate each
    checkpoint's hash chain and Ed25519 signature against
    ``signer_public_keys``. No source, hotkeys, or coldkeys are published.
    """
    response.headers["Cache-Control"] = _PUBLIC_CACHE_CONTROL
    fs_config = request.app.state.config.first_seen_log
    rows = await list_first_seen_checkpoints(
        session, since_checkpoint_id=since_checkpoint_id, limit=limit
    )
    latest = await get_latest_first_seen_checkpoint(session)
    return PublicFirstSeenCheckpointsResponse(
        generated_at=datetime.now(UTC),
        enabled=fs_config.enabled,
        count=len(rows),
        genesis_hash=GENESIS_HASH,
        signer_public_keys=fs_config.published_public_keys_hex(),
        latest_checkpoint=checkpoint_model(latest) if latest is not None else None,
        checkpoints=[checkpoint_model(row) for row in rows],
    )


@router.get("/checkpoints/{checkpoint_id}", response_model=PublicFirstSeenCheckpoint)
async def get_public_first_seen_checkpoint(
    checkpoint_id: int,
    response: Response,
    session: SessionDep,
) -> PublicFirstSeenCheckpoint:
    """Fetch one signed Merkle checkpoint by its monotonic ``checkpoint_id``."""
    if checkpoint_id < 1:
        raise HTTPException(status_code=422, detail="checkpoint_id must be >= 1")
    response.headers["Cache-Control"] = _PUBLIC_CACHE_CONTROL
    row = await get_first_seen_checkpoint(session, checkpoint_id)
    if row is None:
        raise HTTPException(status_code=404, detail="checkpoint not found")
    return checkpoint_model(row)
