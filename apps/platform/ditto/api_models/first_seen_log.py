"""Wire models for the signed first-seen commitment log (SN-521).

Public responses expose signed Merkle checkpoints and public verification keys
only. Neither public nor admin proof responses ever return source bytes,
raw coldkeys, or raw hotkeys.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

_SHA256 = r"^[0-9a-f]{64}$"
_ED25519_SIG = r"^[0-9a-f]{128}$"


class PublicFirstSeenCheckpoint(BaseModel):
    """One signed periodic Merkle root covering log entries ``1..tree_size``."""

    model_config = ConfigDict(extra="ignore")

    schema_version: int = Field(ge=1)
    checkpoint_id: int = Field(ge=1)
    tree_size: int = Field(ge=1)
    first_seq: int = Field(ge=1)
    last_seq: int = Field(ge=1)
    head_entry_hash: str = Field(pattern=_SHA256)
    merkle_root: str = Field(pattern=_SHA256)
    prev_checkpoint_hash: str = Field(pattern=_SHA256)
    checkpoint_hash: str = Field(pattern=_SHA256)
    published_at: datetime
    signer_key_id: str = Field(pattern=_SHA256)
    signature: str = Field(pattern=_ED25519_SIG)
    chain_anchor_tx: str | None = None


class PublicFirstSeenCheckpointsResponse(BaseModel):
    """Public read of signed periodic Merkle checkpoints and trusted keys."""

    model_config = ConfigDict(extra="ignore")

    generated_at: datetime
    enabled: bool
    count: int = Field(ge=0)
    genesis_hash: str = Field(pattern=_SHA256)
    signer_public_keys: list[str]
    latest_checkpoint: PublicFirstSeenCheckpoint | None = None
    checkpoints: list[PublicFirstSeenCheckpoint]


class FirstSeenLeafModel(BaseModel):
    """One signed first-seen commitment leaf (hashes and opaque owner commitment)."""

    model_config = ConfigDict(extra="ignore")

    schema_version: int = Field(ge=1)
    seq: int = Field(ge=1)
    artifact_id: UUID
    lane: Literal["agent", "generator"]
    source_sha256: str = Field(pattern=_SHA256)
    tree_sha256: str | None = Field(default=None, pattern=_SHA256)
    owner_commitment: str = Field(pattern=_SHA256)
    uploaded_at: datetime
    prev_entry_hash: str = Field(pattern=_SHA256)
    entry_hash: str = Field(pattern=_SHA256)
    leaf_hash: str = Field(pattern=_SHA256)
    signer_key_id: str = Field(pattern=_SHA256)
    entry_signature: str = Field(pattern=_ED25519_SIG)
    backfilled: bool = False


class FirstSeenMerkleStepModel(BaseModel):
    """One sibling step in a bottom-up RFC-6962 Merkle audit path."""

    model_config = ConfigDict(extra="ignore")

    hash: str = Field(pattern=_SHA256)
    side: Literal["left", "right"]


class FirstSeenInclusionProofModel(BaseModel):
    """One entry plus its Merkle inclusion path and covering signed checkpoint."""

    model_config = ConfigDict(extra="ignore")

    leaf: FirstSeenLeafModel
    checkpoint: PublicFirstSeenCheckpoint | None = None
    leaf_index: int = Field(ge=0)
    audit_path: list[FirstSeenMerkleStepModel]
    checkpoint_pending: bool
    verified: bool


class AdminFirstSeenProofResponse(BaseModel):
    """Read-only Backroom/admin lookup returning first-seen and inclusion proofs."""

    model_config = ConfigDict(extra="ignore")

    enabled: bool
    authority_enabled: bool
    chain_anchor_enabled: bool
    query_kind: Literal["artifact_id", "source_sha256", "tree_sha256"]
    query_value: str
    lane: Literal["agent", "generator"] | None = None
    signer_public_keys: list[str]
    first_seen: FirstSeenInclusionProofModel | None = None
    matches: list[FirstSeenInclusionProofModel]
    total_matches: int = Field(ge=0)
