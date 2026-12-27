"""Signed, append-only first-seen commitment log and offline verifier (SN-521).

Pure cryptographic core with zero database or HTTP dependencies so any third
party can verify inclusion proofs and upload ordering offline from published
signed Merkle checkpoints without trusting Platform or Backroom output.

Design invariants:
- No source code, raw hotkeys, or raw coldkeys ever enter a leaf or checkpoint.
  Owners appear only as a keyed HMAC-SHA256 commitment (``owner_commitment``).
- Entries are strictly 1-based (``seq = 1, 2, ...``) and hash-chained via
  ``prev_entry_hash`` (genesis = 64 hex zeros).
- Checkpoints commit to the full prefix ``1..tree_size`` using an RFC-6962
  binary Merkle tree (domain-separated leaf ``0x00`` and internal ``0x01``
  prefixes; no duplicate-last-leaf malleability) and are hash-chained via
  ``prev_checkpoint_hash`` and signed with an Ed25519 Platform role key.
- Because an RFC-6962 inclusion proof binds the exact 0-based leaf index
  (``leaf_index == seq - 1``) via the split geometry of ``tree_size``, two
  artifacts with valid inclusion proofs under one signed checkpoint (or linked
  checkpoints) have a cryptographically verifiable strict upload order.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import sys
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

SCHEMA_VERSION = 1
GENESIS_HASH = "0" * 64
VALID_LANES = frozenset({"agent", "generator"})

Lane = Literal["agent", "generator"]
ProofSide = Literal["left", "right"]

_ENTRY_HASH_DOMAIN = b"ditto-first-seen-v1:entry:"
_ENTRY_SIG_DOMAIN = b"ditto-first-seen-v1:entry-sig:"
_LEAF_HASH_DOMAIN = b"\x00ditto-first-seen-v1:leaf:"
_NODE_HASH_DOMAIN = b"\x01"
_CHECKPOINT_HASH_DOMAIN = b"ditto-first-seen-v1:checkpoint:"
_CHECKPOINT_SIG_DOMAIN = b"ditto-first-seen-v1:checkpoint-sig:"
_OWNER_COMMITMENT_DOMAIN = "ditto-first-seen-v1:owner:"
_OWNER_HMAC_HKDF_SALT = b"ditto-first-seen-v1"
_OWNER_HMAC_HKDF_INFO = b"ditto-first-seen-v1:owner-commitment-hmac-key"

_HEX_DIGITS = frozenset("0123456789abcdef")


def _is_hex(value: object, *, length: int) -> bool:
    return (
        isinstance(value, str)
        and len(value) == length
        and all(ch in _HEX_DIGITS for ch in value)
    )


def canonical_utc_iso(value: datetime | str) -> str:
    """Serialize a timestamp into canonical UTC ISO-8601 for hashing/signing."""
    parsed = datetime.fromisoformat(value) if isinstance(value, str) else value
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC).isoformat()


def _canonical_json(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


def public_key_bytes(key: Ed25519PublicKey) -> bytes:
    return key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def signer_key_id(public_key: bytes) -> str:
    return hashlib.sha256(public_key).hexdigest()


def parse_ed25519_public_key(hex_key: str) -> bytes:
    raw = bytes.fromhex(hex_key.strip())
    if len(raw) != 32:
        raise ValueError("Ed25519 public key must be exactly 32 bytes")
    Ed25519PublicKey.from_public_bytes(raw)
    return raw


def parse_ed25519_seed(hex_seed: str) -> bytes:
    raw = bytes.fromhex(hex_seed.strip())
    if len(raw) != 32:
        raise ValueError("Ed25519 signing seed must be exactly 32 bytes")
    return raw


def derive_owner_hmac_key(signing_seed: bytes) -> bytes:
    """Derive a domain-separated 32-byte HMAC key from an Ed25519 seed."""
    if len(signing_seed) != 32:
        raise ValueError("signing seed must be exactly 32 bytes")
    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=_OWNER_HMAC_HKDF_SALT,
        info=_OWNER_HMAC_HKDF_INFO,
    ).derive(signing_seed)


def compute_owner_commitment(owner_key: str, *, hmac_key: bytes) -> str:
    """Return an opaque, keyed HMAC-SHA256 commitment for an owner key.

    Raw coldkeys and hotkeys are never written to the first-seen log or
    published in proofs.
    """
    normalized = owner_key.strip()
    if not normalized:
        raise ValueError("owner_key must be non-empty")
    if len(hmac_key) < 16:
        raise ValueError("owner HMAC key must be at least 16 bytes")
    return hmac.new(
        hmac_key,
        f"{_OWNER_COMMITMENT_DOMAIN}{normalized}".encode(),
        hashlib.sha256,
    ).hexdigest()


@dataclass(frozen=True)
class FirstSeenSigner:
    """Ed25519 signing key + keyed owner-commitment secret for the first-seen log."""

    private: Ed25519PrivateKey
    public_key: bytes
    key_id: str
    owner_hmac_key: bytes
    previous_public_keys: tuple[bytes, ...] = ()

    @classmethod
    def from_seeds(
        cls,
        signing_seed_hex: str,
        *,
        owner_hmac_key_hex: str | None = None,
        previous_public_keys_hex: Sequence[str] = (),
    ) -> FirstSeenSigner:
        seed = parse_ed25519_seed(signing_seed_hex)
        private = Ed25519PrivateKey.from_private_bytes(seed)
        pub = public_key_bytes(private.public_key())
        if owner_hmac_key_hex is not None:
            hmac_key = bytes.fromhex(owner_hmac_key_hex.strip())
            if len(hmac_key) != 32:
                raise ValueError("owner HMAC key must be exactly 32 bytes")
        else:
            hmac_key = derive_owner_hmac_key(seed)
        previous = tuple(
            parse_ed25519_public_key(item)
            for item in previous_public_keys_hex
            if item.strip()
        )
        return cls(
            private=private,
            public_key=pub,
            key_id=signer_key_id(pub),
            owner_hmac_key=hmac_key,
            previous_public_keys=previous,
        )

    @property
    def public_key_hex(self) -> str:
        return self.public_key.hex()

    def published_public_keys_hex(self) -> list[str]:
        """Current public key first, followed by unique rotated previous keys."""
        out: list[str] = [self.public_key_hex]
        for key in self.previous_public_keys:
            text = key.hex()
            if text not in out:
                out.append(text)
        return out

    def commit_owner(self, owner_key: str) -> str:
        return compute_owner_commitment(owner_key, hmac_key=self.owner_hmac_key)

    def sign_entry_hash(self, entry_hash: str) -> str:
        if not _is_hex(entry_hash, length=64):
            raise ValueError("entry_hash must be 64 lowercase hex characters")
        return self.private.sign(_ENTRY_SIG_DOMAIN + bytes.fromhex(entry_hash)).hex()

    def sign_checkpoint_hash(self, checkpoint_hash: str) -> str:
        if not _is_hex(checkpoint_hash, length=64):
            raise ValueError("checkpoint_hash must be 64 lowercase hex characters")
        return self.private.sign(
            _CHECKPOINT_SIG_DOMAIN + bytes.fromhex(checkpoint_hash)
        ).hex()


@dataclass(frozen=True)
class FirstSeenLeaf:
    """One signed, hash-chained first-seen log entry (hashes only, no secrets)."""

    schema_version: int
    seq: int
    artifact_id: str
    lane: Lane
    source_sha256: str
    tree_sha256: str | None
    owner_commitment: str
    uploaded_at: str
    prev_entry_hash: str
    entry_hash: str
    leaf_hash: str
    signer_key_id: str
    entry_signature: str
    backfilled: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> FirstSeenLeaf:
        return cls(
            schema_version=int(data["schema_version"]),
            seq=int(data["seq"]),
            artifact_id=str(data["artifact_id"]),
            lane=data["lane"],
            source_sha256=str(data["source_sha256"]),
            tree_sha256=(
                str(data["tree_sha256"])
                if data.get("tree_sha256") is not None
                else None
            ),
            owner_commitment=str(data["owner_commitment"]),
            uploaded_at=str(data["uploaded_at"]),
            prev_entry_hash=str(data["prev_entry_hash"]),
            entry_hash=str(data["entry_hash"]),
            leaf_hash=str(data["leaf_hash"]),
            signer_key_id=str(data["signer_key_id"]),
            entry_signature=str(data["entry_signature"]),
            backfilled=bool(data.get("backfilled", False)),
        )


@dataclass(frozen=True)
class MerkleProofStep:
    hash: str
    side: ProofSide

    def to_dict(self) -> dict[str, str]:
        return {"hash": self.hash, "side": self.side}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> MerkleProofStep:
        side = data["side"]
        if side not in ("left", "right"):
            raise ValueError(f"invalid merkle proof side: {side!r}")
        return cls(hash=str(data["hash"]), side=side)


@dataclass(frozen=True)
class FirstSeenCheckpointData:
    """One signed periodic Merkle root checkpoint covering leaves ``1..tree_size``."""

    schema_version: int
    checkpoint_id: int
    tree_size: int
    first_seq: int
    last_seq: int
    head_entry_hash: str
    merkle_root: str
    prev_checkpoint_hash: str
    checkpoint_hash: str
    published_at: str
    signer_key_id: str
    signature: str
    chain_anchor_tx: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> FirstSeenCheckpointData:
        return cls(
            schema_version=int(data["schema_version"]),
            checkpoint_id=int(data["checkpoint_id"]),
            tree_size=int(data["tree_size"]),
            first_seq=int(data["first_seq"]),
            last_seq=int(data["last_seq"]),
            head_entry_hash=str(data["head_entry_hash"]),
            merkle_root=str(data["merkle_root"]),
            prev_checkpoint_hash=str(data["prev_checkpoint_hash"]),
            checkpoint_hash=str(data["checkpoint_hash"]),
            published_at=str(data["published_at"]),
            signer_key_id=str(data["signer_key_id"]),
            signature=str(data["signature"]),
            chain_anchor_tx=(
                str(data["chain_anchor_tx"])
                if data.get("chain_anchor_tx") is not None
                else None
            ),
        )


@dataclass(frozen=True)
class FirstSeenInclusionProof:
    """Self-contained inclusion proof verifiable offline against trusted public keys."""

    leaf: FirstSeenLeaf
    checkpoint: FirstSeenCheckpointData
    leaf_index: int
    audit_path: tuple[MerkleProofStep, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "leaf": self.leaf.to_dict(),
            "checkpoint": self.checkpoint.to_dict(),
            "leaf_index": self.leaf_index,
            "audit_path": [step.to_dict() for step in self.audit_path],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> FirstSeenInclusionProof:
        return cls(
            leaf=FirstSeenLeaf.from_dict(data["leaf"]),
            checkpoint=FirstSeenCheckpointData.from_dict(data["checkpoint"]),
            leaf_index=int(data["leaf_index"]),
            audit_path=tuple(
                MerkleProofStep.from_dict(step) for step in data["audit_path"]
            ),
        )


@dataclass(frozen=True)
class VerificationResult:
    ok: bool
    reason: str | None = None


@dataclass(frozen=True)
class OrderingVerificationResult:
    ok: bool
    strictly_before: bool
    earlier_seq: int | None
    later_seq: int | None
    basis: str | None = None
    reason: str | None = None


def leaf_hash_preimage(
    *,
    schema_version: int,
    seq: int,
    artifact_id: str,
    lane: str,
    source_sha256: str,
    tree_sha256: str | None,
    owner_commitment: str,
    uploaded_at: str,
    prev_entry_hash: str,
    backfilled: bool = False,
) -> dict[str, Any]:
    return {
        "schema_version": schema_version,
        "seq": seq,
        "artifact_id": artifact_id,
        "lane": lane,
        "source_sha256": source_sha256,
        "tree_sha256": tree_sha256,
        "owner_commitment": owner_commitment,
        "uploaded_at": uploaded_at,
        "prev_entry_hash": prev_entry_hash,
        "backfilled": backfilled,
    }


def compute_entry_hash(
    *,
    schema_version: int,
    seq: int,
    artifact_id: str,
    lane: str,
    source_sha256: str,
    tree_sha256: str | None,
    owner_commitment: str,
    uploaded_at: str,
    prev_entry_hash: str,
    backfilled: bool = False,
) -> str:
    body = leaf_hash_preimage(
        schema_version=schema_version,
        seq=seq,
        artifact_id=artifact_id,
        lane=lane,
        source_sha256=source_sha256,
        tree_sha256=tree_sha256,
        owner_commitment=owner_commitment,
        uploaded_at=uploaded_at,
        prev_entry_hash=prev_entry_hash,
        backfilled=backfilled,
    )
    return hashlib.sha256(_ENTRY_HASH_DOMAIN + _canonical_json(body)).hexdigest()


def compute_leaf_hash(entry_hash: str) -> str:
    if not _is_hex(entry_hash, length=64):
        raise ValueError("entry_hash must be 64 lowercase hex characters")
    return hashlib.sha256(_LEAF_HASH_DOMAIN + bytes.fromhex(entry_hash)).hexdigest()


def compute_node_hash(left_hex: str, right_hex: str) -> str:
    if not _is_hex(left_hex, length=64) or not _is_hex(right_hex, length=64):
        raise ValueError("merkle node children must be 64 lowercase hex characters")
    return hashlib.sha256(
        _NODE_HASH_DOMAIN + bytes.fromhex(left_hex) + bytes.fromhex(right_hex)
    ).hexdigest()


def checkpoint_hash_preimage(
    *,
    schema_version: int,
    checkpoint_id: int,
    tree_size: int,
    first_seq: int,
    last_seq: int,
    head_entry_hash: str,
    merkle_root: str,
    prev_checkpoint_hash: str,
    published_at: str,
    signer_key_id: str,
    chain_anchor_tx: str | None = None,
) -> dict[str, Any]:
    return {
        "schema_version": schema_version,
        "checkpoint_id": checkpoint_id,
        "tree_size": tree_size,
        "first_seq": first_seq,
        "last_seq": last_seq,
        "head_entry_hash": head_entry_hash,
        "merkle_root": merkle_root,
        "prev_checkpoint_hash": prev_checkpoint_hash,
        "published_at": published_at,
        "signer_key_id": signer_key_id,
        "chain_anchor_tx": chain_anchor_tx,
    }


def compute_checkpoint_hash(
    *,
    schema_version: int,
    checkpoint_id: int,
    tree_size: int,
    first_seq: int,
    last_seq: int,
    head_entry_hash: str,
    merkle_root: str,
    prev_checkpoint_hash: str,
    published_at: str,
    signer_key_id: str,
    chain_anchor_tx: str | None = None,
) -> str:
    body = checkpoint_hash_preimage(
        schema_version=schema_version,
        checkpoint_id=checkpoint_id,
        tree_size=tree_size,
        first_seq=first_seq,
        last_seq=last_seq,
        head_entry_hash=head_entry_hash,
        merkle_root=merkle_root,
        prev_checkpoint_hash=prev_checkpoint_hash,
        published_at=published_at,
        signer_key_id=signer_key_id,
        chain_anchor_tx=chain_anchor_tx,
    )
    return hashlib.sha256(_CHECKPOINT_HASH_DOMAIN + _canonical_json(body)).hexdigest()


def sign_entry(
    signer: FirstSeenSigner,
    *,
    seq: int,
    artifact_id: str,
    lane: Lane,
    source_sha256: str,
    tree_sha256: str | None,
    owner_key: str,
    uploaded_at: datetime | str,
    prev_entry_hash: str,
    backfilled: bool = False,
) -> FirstSeenLeaf:
    """Create and sign one append-only first-seen leaf."""
    if seq < 1:
        raise ValueError("seq must be >= 1")
    if lane not in VALID_LANES:
        raise ValueError(f"unsupported lane: {lane!r}")
    if not _is_hex(source_sha256, length=64):
        raise ValueError("source_sha256 must be 64 lowercase hex characters")
    if tree_sha256 is not None and not _is_hex(tree_sha256, length=64):
        raise ValueError("tree_sha256 must be None or 64 lowercase hex characters")
    if not _is_hex(prev_entry_hash, length=64):
        raise ValueError("prev_entry_hash must be 64 lowercase hex characters")
    if seq == 1 and prev_entry_hash != GENESIS_HASH:
        raise ValueError("genesis entry must link to GENESIS_HASH")
    if seq > 1 and prev_entry_hash == GENESIS_HASH:
        raise ValueError("non-genesis entry must not link to GENESIS_HASH")
    uploaded_iso = canonical_utc_iso(uploaded_at)
    owner_commitment = signer.commit_owner(owner_key)
    entry_hash = compute_entry_hash(
        schema_version=SCHEMA_VERSION,
        seq=seq,
        artifact_id=artifact_id,
        lane=lane,
        source_sha256=source_sha256,
        tree_sha256=tree_sha256,
        owner_commitment=owner_commitment,
        uploaded_at=uploaded_iso,
        prev_entry_hash=prev_entry_hash,
        backfilled=backfilled,
    )
    leaf_hash = compute_leaf_hash(entry_hash)
    signature = signer.sign_entry_hash(entry_hash)
    return FirstSeenLeaf(
        schema_version=SCHEMA_VERSION,
        seq=seq,
        artifact_id=artifact_id,
        lane=lane,
        source_sha256=source_sha256,
        tree_sha256=tree_sha256,
        owner_commitment=owner_commitment,
        uploaded_at=uploaded_iso,
        prev_entry_hash=prev_entry_hash,
        entry_hash=entry_hash,
        leaf_hash=leaf_hash,
        signer_key_id=signer.key_id,
        entry_signature=signature,
        backfilled=backfilled,
    )


def sign_checkpoint(
    signer: FirstSeenSigner,
    *,
    checkpoint_id: int,
    tree_size: int,
    head_entry_hash: str,
    root_hash: str,
    prev_checkpoint_hash: str,
    published_at: datetime | str,
    chain_anchor_tx: str | None = None,
) -> FirstSeenCheckpointData:
    """Create and sign one periodic Merkle checkpoint."""
    if checkpoint_id < 1:
        raise ValueError("checkpoint_id must be >= 1")
    if tree_size < 1:
        raise ValueError("tree_size must be >= 1")
    if not _is_hex(head_entry_hash, length=64):
        raise ValueError("head_entry_hash must be 64 lowercase hex characters")
    if not _is_hex(root_hash, length=64):
        raise ValueError("merkle_root must be 64 lowercase hex characters")
    if not _is_hex(prev_checkpoint_hash, length=64):
        raise ValueError("prev_checkpoint_hash must be 64 lowercase hex characters")
    if checkpoint_id == 1 and prev_checkpoint_hash != GENESIS_HASH:
        raise ValueError("first checkpoint must link to GENESIS_HASH")
    if checkpoint_id > 1 and prev_checkpoint_hash == GENESIS_HASH:
        raise ValueError("non-genesis checkpoint must not link to GENESIS_HASH")
    published_iso = canonical_utc_iso(published_at)
    cp_hash = compute_checkpoint_hash(
        schema_version=SCHEMA_VERSION,
        checkpoint_id=checkpoint_id,
        tree_size=tree_size,
        first_seq=1,
        last_seq=tree_size,
        head_entry_hash=head_entry_hash,
        merkle_root=root_hash,
        prev_checkpoint_hash=prev_checkpoint_hash,
        published_at=published_iso,
        signer_key_id=signer.key_id,
        chain_anchor_tx=chain_anchor_tx,
    )
    sig = signer.sign_checkpoint_hash(cp_hash)
    return FirstSeenCheckpointData(
        schema_version=SCHEMA_VERSION,
        checkpoint_id=checkpoint_id,
        tree_size=tree_size,
        first_seq=1,
        last_seq=tree_size,
        head_entry_hash=head_entry_hash,
        merkle_root=root_hash,
        prev_checkpoint_hash=prev_checkpoint_hash,
        checkpoint_hash=cp_hash,
        published_at=published_iso,
        signer_key_id=signer.key_id,
        signature=sig,
        chain_anchor_tx=chain_anchor_tx,
    )


def largest_power_of_two_less_than(n: int) -> int:
    """Largest power of two strictly smaller than ``n`` (RFC 6962 §2.1)."""
    if n < 2:
        raise ValueError("n must be >= 2")
    return 1 << ((n - 1).bit_length() - 1)


def merkle_root(leaf_hashes: Sequence[str]) -> str:
    """Compute the RFC-6962 binary Merkle root over ``leaf_hashes`` (non-empty)."""
    n = len(leaf_hashes)
    if n == 0:
        raise ValueError("cannot compute Merkle root of an empty tree")
    for leaf in leaf_hashes:
        if not _is_hex(leaf, length=64):
            raise ValueError("every leaf hash must be 64 lowercase hex characters")
    return _mth_slice(leaf_hashes, 0, n)


def _mth_slice(leaf_hashes: Sequence[str], start: int, length: int) -> str:
    if length == 1:
        return leaf_hashes[start]
    k = largest_power_of_two_less_than(length)
    left = _mth_slice(leaf_hashes, start, k)
    right = _mth_slice(leaf_hashes, start + k, length - k)
    return compute_node_hash(left, right)


def merkle_inclusion_path(
    leaf_hashes: Sequence[str], leaf_index: int
) -> tuple[MerkleProofStep, ...]:
    """Build the bottom-up RFC-6962 Merkle audit path for 0-based ``leaf_index``."""
    n = len(leaf_hashes)
    if n == 0:
        raise ValueError("cannot prove inclusion in an empty tree")
    if not 0 <= leaf_index < n:
        raise ValueError(f"leaf_index {leaf_index} out of bounds for tree_size {n}")
    for leaf in leaf_hashes:
        if not _is_hex(leaf, length=64):
            raise ValueError("every leaf hash must be 64 lowercase hex characters")
    return _path_slice(leaf_hashes, 0, n, leaf_index)


def _path_slice(
    leaf_hashes: Sequence[str], start: int, length: int, index: int
) -> tuple[MerkleProofStep, ...]:
    if length == 1:
        return ()
    k = largest_power_of_two_less_than(length)
    if index < k:
        sub = _path_slice(leaf_hashes, start, k, index)
        sibling = MerkleProofStep(
            hash=_mth_slice(leaf_hashes, start + k, length - k),
            side="right",
        )
        return (*sub, sibling)
    sub = _path_slice(leaf_hashes, start + k, length - k, index - k)
    sibling = MerkleProofStep(
        hash=_mth_slice(leaf_hashes, start, k),
        side="left",
    )
    return (*sub, sibling)


def _expected_proof_sides(leaf_index: int, tree_size: int) -> list[ProofSide]:
    """Bottom-up sibling sides dictated solely by ``(leaf_index, tree_size)``."""
    top_down: list[ProofSide] = []
    span = tree_size
    idx = leaf_index
    while span > 1:
        k = largest_power_of_two_less_than(span)
        if idx < k:
            top_down.append("right")
            span = k
        else:
            top_down.append("left")
            idx -= k
            span -= k
    top_down.reverse()
    return top_down


def verify_merkle_inclusion(
    *,
    leaf_hash: str,
    leaf_index: int,
    tree_size: int,
    audit_path: Sequence[MerkleProofStep],
    expected_root: str,
) -> VerificationResult:
    """Verify an RFC-6962 inclusion proof against ``expected_root``."""
    if tree_size < 1:
        return VerificationResult(False, "tree_size must be >= 1")
    if not 0 <= leaf_index < tree_size:
        return VerificationResult(False, "leaf_index out of bounds for tree_size")
    if not _is_hex(leaf_hash, length=64):
        return VerificationResult(False, "leaf_hash is not a 64-hex SHA-256 digest")
    if not _is_hex(expected_root, length=64):
        return VerificationResult(False, "expected_root is not a 64-hex SHA-256 digest")
    expected_sides = _expected_proof_sides(leaf_index, tree_size)
    if len(audit_path) != len(expected_sides):
        return VerificationResult(
            False,
            f"audit_path length {len(audit_path)} does not match expected "
            f"{len(expected_sides)} for leaf_index={leaf_index}, tree_size={tree_size}",
        )
    current = leaf_hash
    for step_idx, (step, expected_side) in enumerate(
        zip(audit_path, expected_sides, strict=True)
    ):
        if step.side != expected_side:
            return VerificationResult(
                False,
                f"audit_path step {step_idx} side {step.side!r} does not match "
                f"expected {expected_side!r}",
            )
        if not _is_hex(step.hash, length=64):
            return VerificationResult(
                False, f"audit_path step {step_idx} hash is malformed"
            )
        if step.side == "right":
            current = compute_node_hash(current, step.hash)
        else:
            current = compute_node_hash(step.hash, current)
    if not hmac.compare_digest(current, expected_root):
        return VerificationResult(False, "reconstructed Merkle root mismatch")
    return VerificationResult(True)


def _trusted_key_map(trusted_public_keys: Iterable[str]) -> dict[str, bytes] | None:
    keys: dict[str, bytes] = {}
    for item in trusted_public_keys:
        try:
            raw = parse_ed25519_public_key(item)
        except ValueError:
            return None
        keys[signer_key_id(raw)] = raw
    return keys


def verify_leaf(
    leaf: FirstSeenLeaf, *, trusted_public_keys: Sequence[str] | None = None
) -> VerificationResult:
    """Verify a leaf's field integrity, entry_hash, leaf_hash, and Ed25519 signature."""
    if leaf.schema_version != SCHEMA_VERSION:
        return VerificationResult(
            False, f"unsupported schema_version {leaf.schema_version}"
        )
    if leaf.seq < 1:
        return VerificationResult(False, "leaf seq must be >= 1")
    if leaf.lane not in VALID_LANES:
        return VerificationResult(False, f"unsupported lane {leaf.lane!r}")
    if not _is_hex(leaf.source_sha256, length=64):
        return VerificationResult(False, "invalid source_sha256")
    if leaf.tree_sha256 is not None and not _is_hex(leaf.tree_sha256, length=64):
        return VerificationResult(False, "invalid tree_sha256")
    if not _is_hex(leaf.owner_commitment, length=64):
        return VerificationResult(False, "invalid owner_commitment")
    if not _is_hex(leaf.prev_entry_hash, length=64):
        return VerificationResult(False, "invalid prev_entry_hash")
    if leaf.seq == 1 and leaf.prev_entry_hash != GENESIS_HASH:
        return VerificationResult(False, "genesis leaf must reference GENESIS_HASH")
    if leaf.seq > 1 and leaf.prev_entry_hash == GENESIS_HASH:
        return VerificationResult(
            False, "non-genesis leaf must not reference GENESIS_HASH"
        )
    if not _is_hex(leaf.entry_hash, length=64):
        return VerificationResult(False, "invalid entry_hash")
    if not _is_hex(leaf.leaf_hash, length=64):
        return VerificationResult(False, "invalid leaf_hash")
    if not _is_hex(leaf.signer_key_id, length=64):
        return VerificationResult(False, "invalid signer_key_id")
    if not _is_hex(leaf.entry_signature, length=128):
        return VerificationResult(False, "invalid entry_signature")
    try:
        uploaded_iso = canonical_utc_iso(leaf.uploaded_at)
    except ValueError:
        return VerificationResult(False, "invalid uploaded_at timestamp")
    recomputed_entry = compute_entry_hash(
        schema_version=leaf.schema_version,
        seq=leaf.seq,
        artifact_id=leaf.artifact_id,
        lane=leaf.lane,
        source_sha256=leaf.source_sha256,
        tree_sha256=leaf.tree_sha256,
        owner_commitment=leaf.owner_commitment,
        uploaded_at=uploaded_iso,
        prev_entry_hash=leaf.prev_entry_hash,
        backfilled=leaf.backfilled,
    )
    if not hmac.compare_digest(recomputed_entry, leaf.entry_hash):
        return VerificationResult(False, "entry_hash mismatch")
    recomputed_leaf = compute_leaf_hash(leaf.entry_hash)
    if not hmac.compare_digest(recomputed_leaf, leaf.leaf_hash):
        return VerificationResult(False, "leaf_hash mismatch")
    if not trusted_public_keys:
        return VerificationResult(False, "trusted_public_keys is required")
    key_map = _trusted_key_map(trusted_public_keys)
    if key_map is None:
        return VerificationResult(False, "trusted_public_keys contains invalid key")
    pub = key_map.get(leaf.signer_key_id)
    if pub is None:
        return VerificationResult(False, "leaf signer_key_id is not trusted")
    try:
        Ed25519PublicKey.from_public_bytes(pub).verify(
            bytes.fromhex(leaf.entry_signature),
            _ENTRY_SIG_DOMAIN + bytes.fromhex(leaf.entry_hash),
        )
    except (InvalidSignature, ValueError):
        return VerificationResult(False, "leaf Ed25519 signature invalid")
    return VerificationResult(True)


def verify_hash_chain(
    leaves: Sequence[FirstSeenLeaf],
    *,
    expected_prev: str = GENESIS_HASH,
    expected_first_seq: int = 1,
    trusted_public_keys: Sequence[str] | None = None,
) -> VerificationResult:
    """Verify a contiguous sequence of entries links cleanly without gaps or edits."""
    if not trusted_public_keys:
        return VerificationResult(False, "trusted_public_keys is required")
    running_prev = expected_prev
    expected_seq = expected_first_seq
    for leaf in leaves:
        if leaf.seq != expected_seq:
            return VerificationResult(
                False, f"expected seq {expected_seq}, got {leaf.seq}"
            )
        if not hmac.compare_digest(leaf.prev_entry_hash, running_prev):
            return VerificationResult(False, f"hash chain break at seq {leaf.seq}")
        check = verify_leaf(leaf, trusted_public_keys=trusted_public_keys)
        if not check.ok:
            return VerificationResult(False, f"seq {leaf.seq}: {check.reason}")
        running_prev = leaf.entry_hash
        expected_seq += 1
    return VerificationResult(True)


def verify_checkpoint(
    checkpoint: FirstSeenCheckpointData,
    *,
    trusted_public_keys: Sequence[str],
) -> VerificationResult:
    """Verify a signed checkpoint's digest and Ed25519 signature."""
    if checkpoint.schema_version != SCHEMA_VERSION:
        return VerificationResult(
            False, f"unsupported schema_version {checkpoint.schema_version}"
        )
    if checkpoint.checkpoint_id < 1:
        return VerificationResult(False, "checkpoint_id must be >= 1")
    if checkpoint.tree_size < 1:
        return VerificationResult(False, "tree_size must be >= 1")
    if checkpoint.first_seq != 1 or checkpoint.last_seq != checkpoint.tree_size:
        return VerificationResult(False, "checkpoint seq range must cover 1..tree_size")
    if (
        checkpoint.checkpoint_id == 1
        and checkpoint.prev_checkpoint_hash != GENESIS_HASH
    ):
        return VerificationResult(False, "first checkpoint must link to GENESIS_HASH")
    if checkpoint.checkpoint_id > 1 and checkpoint.prev_checkpoint_hash == GENESIS_HASH:
        return VerificationResult(
            False, "non-genesis checkpoint must not link to GENESIS_HASH"
        )
    for field_name, val in (
        ("head_entry_hash", checkpoint.head_entry_hash),
        ("merkle_root", checkpoint.merkle_root),
        ("prev_checkpoint_hash", checkpoint.prev_checkpoint_hash),
        ("checkpoint_hash", checkpoint.checkpoint_hash),
        ("signer_key_id", checkpoint.signer_key_id),
    ):
        if not _is_hex(val, length=64):
            return VerificationResult(False, f"invalid {field_name}")
    if not _is_hex(checkpoint.signature, length=128):
        return VerificationResult(False, "invalid checkpoint signature hex")
    try:
        published_iso = canonical_utc_iso(checkpoint.published_at)
    except ValueError:
        return VerificationResult(False, "invalid published_at timestamp")
    recomputed = compute_checkpoint_hash(
        schema_version=checkpoint.schema_version,
        checkpoint_id=checkpoint.checkpoint_id,
        tree_size=checkpoint.tree_size,
        first_seq=checkpoint.first_seq,
        last_seq=checkpoint.last_seq,
        head_entry_hash=checkpoint.head_entry_hash,
        merkle_root=checkpoint.merkle_root,
        prev_checkpoint_hash=checkpoint.prev_checkpoint_hash,
        published_at=published_iso,
        signer_key_id=checkpoint.signer_key_id,
        chain_anchor_tx=checkpoint.chain_anchor_tx,
    )
    if not hmac.compare_digest(recomputed, checkpoint.checkpoint_hash):
        return VerificationResult(False, "checkpoint_hash mismatch")
    key_map = _trusted_key_map(trusted_public_keys)
    if key_map is None:
        return VerificationResult(False, "trusted_public_keys contains invalid key")
    pub = key_map.get(checkpoint.signer_key_id)
    if pub is None:
        return VerificationResult(False, "checkpoint signer_key_id is not trusted")
    try:
        Ed25519PublicKey.from_public_bytes(pub).verify(
            bytes.fromhex(checkpoint.signature),
            _CHECKPOINT_SIG_DOMAIN + bytes.fromhex(checkpoint.checkpoint_hash),
        )
    except (InvalidSignature, ValueError):
        return VerificationResult(False, "checkpoint Ed25519 signature invalid")
    return VerificationResult(True)


def verify_checkpoint_chain(
    checkpoints: Sequence[FirstSeenCheckpointData],
    *,
    trusted_public_keys: Sequence[str],
    expected_prev: str = GENESIS_HASH,
    expected_first_id: int = 1,
) -> VerificationResult:
    """Verify a contiguous sequence of signed checkpoints is append-only."""
    running_prev = expected_prev
    expected_id = expected_first_id
    prev_tree_size = 0
    for cp in checkpoints:
        if cp.checkpoint_id != expected_id:
            return VerificationResult(
                False, f"expected checkpoint_id {expected_id}, got {cp.checkpoint_id}"
            )
        if not hmac.compare_digest(cp.prev_checkpoint_hash, running_prev):
            return VerificationResult(
                False, f"checkpoint hash chain break at id {cp.checkpoint_id}"
            )
        if cp.tree_size <= prev_tree_size:
            return VerificationResult(
                False,
                f"checkpoint {cp.checkpoint_id} tree_size {cp.tree_size} did not "
                f"strictly increase past {prev_tree_size}",
            )
        check = verify_checkpoint(cp, trusted_public_keys=trusted_public_keys)
        if not check.ok:
            return VerificationResult(
                False, f"checkpoint {cp.checkpoint_id}: {check.reason}"
            )
        running_prev = cp.checkpoint_hash
        prev_tree_size = cp.tree_size
        expected_id += 1
    return VerificationResult(True)


def verify_inclusion_proof(
    proof: FirstSeenInclusionProof,
    *,
    trusted_public_keys: Sequence[str],
) -> VerificationResult:
    """Verify a leaf, its signed checkpoint, and its RFC-6962 Merkle path offline."""
    leaf_check = verify_leaf(proof.leaf, trusted_public_keys=trusted_public_keys)
    if not leaf_check.ok:
        return VerificationResult(False, f"leaf invalid: {leaf_check.reason}")
    cp_check = verify_checkpoint(
        proof.checkpoint, trusted_public_keys=trusted_public_keys
    )
    if not cp_check.ok:
        return VerificationResult(False, f"checkpoint invalid: {cp_check.reason}")
    expected_index = proof.leaf.seq - 1
    if proof.leaf_index != expected_index:
        return VerificationResult(
            False,
            f"leaf_index {proof.leaf_index} does not match "
            f"leaf.seq - 1 ({expected_index})",
        )
    if proof.leaf.seq > proof.checkpoint.tree_size:
        return VerificationResult(
            False,
            f"leaf seq {proof.leaf.seq} exceeds checkpoint tree_size "
            f"{proof.checkpoint.tree_size}",
        )
    if proof.leaf.seq == proof.checkpoint.tree_size and not hmac.compare_digest(
        proof.leaf.entry_hash, proof.checkpoint.head_entry_hash
    ):
        return VerificationResult(
            False, "last leaf entry_hash does not match checkpoint head_entry_hash"
        )
    merkle_check = verify_merkle_inclusion(
        leaf_hash=proof.leaf.leaf_hash,
        leaf_index=proof.leaf_index,
        tree_size=proof.checkpoint.tree_size,
        audit_path=proof.audit_path,
        expected_root=proof.checkpoint.merkle_root,
    )
    if not merkle_check.ok:
        return VerificationResult(False, f"merkle proof invalid: {merkle_check.reason}")
    return VerificationResult(True)


def verify_ordering(
    earlier_proof: FirstSeenInclusionProof,
    later_proof: FirstSeenInclusionProof,
    *,
    trusted_public_keys: Sequence[str],
    checkpoint_chain: Sequence[FirstSeenCheckpointData] | None = None,
) -> OrderingVerificationResult:
    """Prove ``earlier_proof`` was committed strictly before ``later_proof``.

    Requires zero trust in Backroom or Platform's live database: verifies both
    inclusion proofs against ``trusted_public_keys`` and checks that either:
    1. Both proofs anchor to the exact same signed checkpoint (single Merkle
       root uniquely fixes both 0-based leaf indices), OR
    2. ``checkpoint_chain`` links both checkpoints into one verified append-only
       chain AND ``earlier_proof.checkpoint.tree_size < later_proof.leaf.seq``
       (the earlier leaf was already finalized before the later leaf's index
       existed).
    """
    check_a = verify_inclusion_proof(
        earlier_proof, trusted_public_keys=trusted_public_keys
    )
    if not check_a.ok:
        return OrderingVerificationResult(
            ok=False,
            strictly_before=False,
            earlier_seq=None,
            later_seq=None,
            reason=f"earlier proof invalid: {check_a.reason}",
        )
    check_b = verify_inclusion_proof(
        later_proof, trusted_public_keys=trusted_public_keys
    )
    if not check_b.ok:
        return OrderingVerificationResult(
            ok=False,
            strictly_before=False,
            earlier_seq=earlier_proof.leaf.seq,
            later_seq=None,
            reason=f"later proof invalid: {check_b.reason}",
        )
    seq_a = earlier_proof.leaf.seq
    seq_b = later_proof.leaf.seq
    if earlier_proof.leaf.backfilled or later_proof.leaf.backfilled:
        return OrderingVerificationResult(
            ok=False,
            strictly_before=False,
            earlier_seq=seq_a,
            later_seq=seq_b,
            reason=(
                "cannot prove live upload ordering from a backfilled entry "
                "(append seq reflects backfill time, not live upload order)"
            ),
        )
    if (earlier_proof.leaf.lane, earlier_proof.leaf.artifact_id) == (
        later_proof.leaf.lane,
        later_proof.leaf.artifact_id,
    ):
        return OrderingVerificationResult(
            ok=False,
            strictly_before=False,
            earlier_seq=seq_a,
            later_seq=seq_b,
            reason="both proofs refer to the same artifact",
        )
    if seq_a >= seq_b:
        return OrderingVerificationResult(
            ok=True,
            strictly_before=False,
            earlier_seq=seq_a,
            later_seq=seq_b,
            reason=(
                f"earlier seq ({seq_a}) is not strictly less than later seq ({seq_b})"
            ),
        )
    same_checkpoint = (
        earlier_proof.checkpoint.checkpoint_id == later_proof.checkpoint.checkpoint_id
        and hmac.compare_digest(
            earlier_proof.checkpoint.checkpoint_hash,
            later_proof.checkpoint.checkpoint_hash,
        )
        and hmac.compare_digest(
            earlier_proof.checkpoint.merkle_root,
            later_proof.checkpoint.merkle_root,
        )
    )
    if same_checkpoint:
        return OrderingVerificationResult(
            ok=True,
            strictly_before=True,
            earlier_seq=seq_a,
            later_seq=seq_b,
            basis="same_checkpoint",
        )
    if checkpoint_chain is None:
        return OrderingVerificationResult(
            ok=False,
            strictly_before=False,
            earlier_seq=seq_a,
            later_seq=seq_b,
            reason=(
                "proofs anchor to different checkpoints; provide proofs against one "
                "common checkpoint or supply a verified checkpoint_chain"
            ),
        )
    if not checkpoint_chain:
        return OrderingVerificationResult(
            ok=False,
            strictly_before=False,
            earlier_seq=seq_a,
            later_seq=seq_b,
            reason="checkpoint_chain is empty",
        )
    chain_check = verify_checkpoint_chain(
        checkpoint_chain,
        trusted_public_keys=trusted_public_keys,
        expected_prev=checkpoint_chain[0].prev_checkpoint_hash,
        expected_first_id=checkpoint_chain[0].checkpoint_id,
    )
    if not chain_check.ok:
        return OrderingVerificationResult(
            ok=False,
            strictly_before=False,
            earlier_seq=seq_a,
            later_seq=seq_b,
            reason=f"checkpoint_chain invalid: {chain_check.reason}",
        )
    by_id = {cp.checkpoint_id: cp for cp in checkpoint_chain}
    cp_a = by_id.get(earlier_proof.checkpoint.checkpoint_id)
    cp_b = by_id.get(later_proof.checkpoint.checkpoint_id)
    if (
        cp_a is None
        or cp_b is None
        or not hmac.compare_digest(
            cp_a.checkpoint_hash, earlier_proof.checkpoint.checkpoint_hash
        )
        or not hmac.compare_digest(
            cp_b.checkpoint_hash, later_proof.checkpoint.checkpoint_hash
        )
    ):
        return OrderingVerificationResult(
            ok=False,
            strictly_before=False,
            earlier_seq=seq_a,
            later_seq=seq_b,
            reason="proof checkpoints do not match checkpoint_chain",
        )
    if earlier_proof.checkpoint.tree_size < seq_b:
        return OrderingVerificationResult(
            ok=True,
            strictly_before=True,
            earlier_seq=seq_a,
            later_seq=seq_b,
            basis="linked_checkpoint_prefix",
        )
    return OrderingVerificationResult(
        ok=False,
        strictly_before=False,
        earlier_seq=seq_a,
        later_seq=seq_b,
        reason=(
            "proofs span overlapping checkpoints without a common checkpoint; "
            "request both proofs anchored to the same checkpoint_id"
        ),
    )


def _load_json(path: str) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _cli(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m ditto.first_seen_log",
        description="Offline verifier for SN118 first-seen commitment proofs.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_proof = sub.add_parser("verify-proof", help="Verify one inclusion proof JSON.")
    p_proof.add_argument("proof_json", help="Path to inclusion proof JSON.")
    p_proof.add_argument(
        "--pubkey",
        action="append",
        required=True,
        help="Trusted 64-hex Ed25519 public key (repeatable).",
    )

    p_order = sub.add_parser(
        "verify-order",
        help="Verify that earlier_json was committed strictly before later_json.",
    )
    p_order.add_argument("earlier_json", help="Path to earlier inclusion proof JSON.")
    p_order.add_argument("later_json", help="Path to later inclusion proof JSON.")
    p_order.add_argument(
        "--pubkey",
        action="append",
        required=True,
        help="Trusted 64-hex Ed25519 public key (repeatable).",
    )
    p_order.add_argument(
        "--checkpoints",
        default=None,
        help="Optional JSON list of signed checkpoints for cross-root proofs.",
    )

    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.command == "verify-proof":
        proof = FirstSeenInclusionProof.from_dict(_load_json(args.proof_json))
        res = verify_inclusion_proof(proof, trusted_public_keys=args.pubkey)
        print(json.dumps(asdict(res), sort_keys=True))
        return 0 if res.ok else 1

    earlier = FirstSeenInclusionProof.from_dict(_load_json(args.earlier_json))
    later = FirstSeenInclusionProof.from_dict(_load_json(args.later_json))
    chain = (
        [
            FirstSeenCheckpointData.from_dict(item)
            for item in _load_json(args.checkpoints)
        ]
        if args.checkpoints
        else None
    )
    order_res = verify_ordering(
        earlier, later, trusted_public_keys=args.pubkey, checkpoint_chain=chain
    )
    print(json.dumps(asdict(order_res), sort_keys=True))
    return 0 if (order_res.ok and order_res.strictly_before) else 1


if __name__ == "__main__":
    sys.exit(_cli())
