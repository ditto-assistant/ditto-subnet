"""Read-only admin endpoint for first-seen Merkle inclusion proofs (SN-521).

Returns the signed leaf commitment, RFC-6962 Merkle audit path, covering signed
checkpoint, and public verification keys for one ``artifact_id``,
``source_sha256``, or ``tree_sha256``. Never returns source bytes, raw hotkeys,
or raw coldkeys.
"""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.first_seen_log import (
    AdminFirstSeenProofResponse,
    FirstSeenInclusionProofModel,
    FirstSeenLeafModel,
    FirstSeenMerkleStepModel,
    PublicFirstSeenCheckpoint,
)
from ditto.api_server.dependencies import get_session
from ditto.api_server.endpoints.admin_quarantine import require_admin
from ditto.db.models import FirstSeenLogEntry
from ditto.db.queries.first_seen_log import (
    build_inclusion_proofs,
    lookup_first_seen_entries,
)
from ditto.first_seen_log import verify_inclusion_proof

router = APIRouter(prefix="/admin/first-seen", tags=["admin"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
AdminDep = Annotated[None, Depends(require_admin)]

_SHA256 = r"^[0-9a-f]{64}$"


def _leaf_model(row: FirstSeenLogEntry) -> FirstSeenLeafModel:
    return FirstSeenLeafModel(
        schema_version=row.schema_version,
        seq=row.seq,
        artifact_id=row.artifact_id,
        lane=row.lane,  # type: ignore[arg-type]
        source_sha256=row.source_sha256,
        tree_sha256=row.tree_sha256,
        owner_commitment=row.owner_commitment,
        uploaded_at=row.uploaded_at,
        prev_entry_hash=row.prev_entry_hash,
        entry_hash=row.entry_hash,
        leaf_hash=row.leaf_hash,
        signer_key_id=row.signer_key_id,
        entry_signature=row.entry_signature,
        backfilled=row.backfilled,
    )


@router.get("/proof", response_model=AdminFirstSeenProofResponse)
async def get_admin_first_seen_proof(
    request: Request,
    _admin: AdminDep,
    session: SessionDep,
    artifact_id: Annotated[UUID | None, Query()] = None,
    source_sha256: Annotated[str | None, Query(pattern=_SHA256)] = None,
    tree_sha256: Annotated[str | None, Query(pattern=_SHA256)] = None,
    lane: Annotated[Literal["agent", "generator"] | None, Query()] = None,
    checkpoint_id: Annotated[int | None, Query(ge=1)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> AdminFirstSeenProofResponse:
    """Return first-seen commitment(s) and Merkle inclusion proofs.

    Supply exactly one of ``artifact_id``, ``source_sha256``, or
    ``tree_sha256``. Pass ``checkpoint_id`` to anchor proofs for two artifacts
    to one common signed checkpoint for offline ordering verification.
    """
    selectors: list[
        tuple[Literal["artifact_id", "source_sha256", "tree_sha256"], str]
    ] = []
    if artifact_id is not None:
        selectors.append(("artifact_id", str(artifact_id)))
    if source_sha256 is not None:
        selectors.append(("source_sha256", source_sha256))
    if tree_sha256 is not None:
        selectors.append(("tree_sha256", tree_sha256))
    if len(selectors) != 1:
        raise HTTPException(
            status_code=422,
            detail="supply exactly one of artifact_id, source_sha256, or tree_sha256",
        )
    query_kind, query_value = selectors[0]
    fs_config = request.app.state.config.first_seen_log
    public_keys = fs_config.published_public_keys_hex()

    total, entries = await lookup_first_seen_entries(
        session,
        artifact_id=artifact_id,
        source_sha256=source_sha256,
        tree_sha256=tree_sha256,
        lane=lane,
        limit=limit,
    )
    proofs = await build_inclusion_proofs(
        session, entries=entries, checkpoint_id=checkpoint_id
    )
    matches: list[FirstSeenInclusionProofModel] = []
    for entry, proof in zip(entries, proofs, strict=True):
        if proof is None:
            matches.append(
                FirstSeenInclusionProofModel(
                    leaf=_leaf_model(entry),
                    checkpoint=None,
                    leaf_index=entry.seq - 1,
                    audit_path=[],
                    checkpoint_pending=True,
                    verified=False,
                )
            )
            continue
        verified = (
            verify_inclusion_proof(proof, trusted_public_keys=public_keys).ok
            if public_keys
            else False
        )
        cp = proof.checkpoint
        matches.append(
            FirstSeenInclusionProofModel(
                leaf=_leaf_model(entry),
                checkpoint=PublicFirstSeenCheckpoint(
                    schema_version=cp.schema_version,
                    checkpoint_id=cp.checkpoint_id,
                    tree_size=cp.tree_size,
                    first_seq=cp.first_seq,
                    last_seq=cp.last_seq,
                    head_entry_hash=cp.head_entry_hash,
                    merkle_root=cp.merkle_root,
                    prev_checkpoint_hash=cp.prev_checkpoint_hash,
                    checkpoint_hash=cp.checkpoint_hash,
                    published_at=cp.published_at,  # type: ignore[arg-type]
                    signer_key_id=cp.signer_key_id,
                    signature=cp.signature,
                    chain_anchor_tx=cp.chain_anchor_tx,
                ),
                leaf_index=proof.leaf_index,
                audit_path=[
                    FirstSeenMerkleStepModel(hash=step.hash, side=step.side)
                    for step in proof.audit_path
                ],
                checkpoint_pending=False,
                verified=verified,
            )
        )
    return AdminFirstSeenProofResponse(
        enabled=fs_config.enabled,
        authority_enabled=fs_config.authority_enabled,
        chain_anchor_enabled=fs_config.first_seen_chain_anchor,
        query_kind=query_kind,
        query_value=query_value,
        lane=lane,
        signer_public_keys=public_keys,
        first_seen=matches[0] if matches else None,
        matches=matches,
        total_matches=total,
    )
