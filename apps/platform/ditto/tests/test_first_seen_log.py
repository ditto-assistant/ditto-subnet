"""Unit tests for the signed first-seen commitment log and offline verifier (SN-521)."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from ditto.api_server.config import (
    ApiServerConfigError,
    FirstSeenLogConfig,
    check_first_seen_log_config,
    parse_first_seen_log_config_from_env,
)
from ditto.api_server.first_seen_authority import decide_strictly_before
from ditto.api_server.first_seen_publisher import anchor_checkpoint_on_chain
from ditto.api_server.unreleased_copy import IndexedAgent, evaluate
from ditto.first_seen_log import (
    GENESIS_HASH,
    FirstSeenInclusionProof,
    FirstSeenLeaf,
    FirstSeenSigner,
    Lane,
    MerkleProofStep,
    ProofSide,
    _cli,
    merkle_inclusion_path,
    merkle_root,
    sign_checkpoint,
    sign_entry,
    verify_checkpoint,
    verify_checkpoint_chain,
    verify_hash_chain,
    verify_inclusion_proof,
    verify_leaf,
    verify_merkle_inclusion,
    verify_ordering,
)

_SEED_A = "22" * 32
_SEED_B = "33" * 32
_HMAC_KEY = "44" * 32


def _build_entries(
    signer: FirstSeenSigner, count: int, *, base_time: datetime | None = None
) -> list[FirstSeenLeaf]:
    t0 = base_time or datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
    entries: list[FirstSeenLeaf] = []
    prev = GENESIS_HASH
    for idx in range(1, count + 1):
        lane: Lane = "agent" if idx % 2 == 1 else "generator"
        leaf = sign_entry(
            signer,
            seq=idx,
            artifact_id=str(uuid4()),
            lane=lane,
            source_sha256=f"{idx:064x}",
            tree_sha256=f"{(idx + 1000):064x}",
            owner_key=f"5SyntheticOwnerKey{idx:030d}",
            uploaded_at=t0 + timedelta(seconds=idx * 5),
            prev_entry_hash=prev,
        )
        entries.append(leaf)
        prev = leaf.entry_hash
    return entries


def test_owner_commitment_is_keyed_and_hides_raw_keys() -> None:
    signer_1 = FirstSeenSigner.from_seeds(_SEED_A)
    signer_2 = FirstSeenSigner.from_seeds(_SEED_A, owner_hmac_key_hex=_HMAC_KEY)
    raw_owner = "5SyntheticColdkeyForTestingOnly0000000000000001"
    leaf = sign_entry(
        signer_1,
        seq=1,
        artifact_id=str(uuid4()),
        lane="agent",
        source_sha256="a" * 64,
        tree_sha256="b" * 64,
        owner_key=raw_owner,
        uploaded_at=datetime(2026, 12, 1, tzinfo=UTC),
        prev_entry_hash=GENESIS_HASH,
    )
    serialized = json.dumps(leaf.to_dict())
    assert raw_owner not in serialized
    assert len(leaf.owner_commitment) == 64
    assert signer_1.commit_owner(raw_owner) == leaf.owner_commitment
    assert signer_2.commit_owner(raw_owner) != leaf.owner_commitment
    assert signer_1.commit_owner(raw_owner) != signer_1.commit_owner(
        "5SyntheticColdkeyForTestingOnly0000000000000002"
    )


def test_hash_chain_integrity_and_tamper_detection() -> None:
    signer = FirstSeenSigner.from_seeds(_SEED_A)
    pub = [signer.public_key_hex]
    entries = _build_entries(signer, 5)

    assert verify_hash_chain(entries, trusted_public_keys=pub).ok is True

    # Tampering with any field breaks entry_hash or signature.
    tampered_sha = replace(entries[2], source_sha256="f" * 64)
    assert not verify_leaf(tampered_sha, trusted_public_keys=pub).ok
    assert not verify_hash_chain(
        [entries[0], entries[1], tampered_sha, entries[3], entries[4]],
        trusted_public_keys=pub,
    ).ok

    # Skipping an entry breaks sequence and prev_entry_hash linkage.
    assert not verify_hash_chain(
        [entries[0], entries[2], entries[3]], trusted_public_keys=pub
    ).ok

    # Re-signing with an untrusted key fails signature verification.
    other = FirstSeenSigner.from_seeds(_SEED_B)
    assert not verify_leaf(entries[0], trusted_public_keys=[other.public_key_hex]).ok

    # Omitted or empty trusted_public_keys must fail closed on both verifiers.
    assert not verify_leaf(entries[0]).ok
    assert not verify_leaf(entries[0], trusted_public_keys=[]).ok
    assert not verify_hash_chain(entries).ok
    assert not verify_hash_chain(entries, trusted_public_keys=[]).ok
    assert not verify_hash_chain([], trusted_public_keys=None).ok

    # Non-genesis leaf referencing GENESIS_HASH must be rejected by sign_entry,
    # verify_leaf, and verify_inclusion_proof.
    with pytest.raises(ValueError, match="non-genesis"):
        sign_entry(
            signer,
            seq=2,
            artifact_id=str(uuid4()),
            lane="agent",
            source_sha256="a" * 64,
            tree_sha256="b" * 64,
            owner_key="5SyntheticOwnerGenesisCheck0000000000000000000001",
            uploaded_at=datetime(2026, 12, 1, 12, 5, 0, tzinfo=UTC),
            prev_entry_hash=GENESIS_HASH,
        )
    # Construct a signed leaf at seq=2 with prev_entry_hash=GENESIS_HASH directly
    # to prove offline verification rejects it even when signed by a trusted key.
    from ditto.first_seen_log import compute_entry_hash, compute_leaf_hash

    bad_entry_hash = compute_entry_hash(
        schema_version=1,
        seq=2,
        artifact_id=entries[1].artifact_id,
        lane="generator",
        source_sha256=entries[1].source_sha256,
        tree_sha256=entries[1].tree_sha256,
        owner_commitment=entries[1].owner_commitment,
        uploaded_at=entries[1].uploaded_at,
        prev_entry_hash=GENESIS_HASH,
    )
    bad_leaf = FirstSeenLeaf(
        schema_version=1,
        seq=2,
        artifact_id=entries[1].artifact_id,
        lane="generator",
        source_sha256=entries[1].source_sha256,
        tree_sha256=entries[1].tree_sha256,
        owner_commitment=entries[1].owner_commitment,
        uploaded_at=entries[1].uploaded_at,
        prev_entry_hash=GENESIS_HASH,
        entry_hash=bad_entry_hash,
        leaf_hash=compute_leaf_hash(bad_entry_hash),
        signer_key_id=signer.key_id,
        entry_signature=signer.sign_entry_hash(bad_entry_hash),
    )
    assert not verify_leaf(bad_leaf, trusted_public_keys=pub).ok
    bad_leaves = [entries[0].leaf_hash, bad_leaf.leaf_hash]
    bad_cp = sign_checkpoint(
        signer,
        checkpoint_id=1,
        tree_size=2,
        head_entry_hash=bad_leaf.entry_hash,
        root_hash=merkle_root(bad_leaves),
        prev_checkpoint_hash=GENESIS_HASH,
        published_at=datetime(2026, 12, 1, 13, 0, 0, tzinfo=UTC),
    )
    bad_proof = FirstSeenInclusionProof(
        leaf=bad_leaf,
        checkpoint=bad_cp,
        leaf_index=1,
        audit_path=merkle_inclusion_path(bad_leaves, 1),
    )
    assert not verify_inclusion_proof(bad_proof, trusted_public_keys=pub).ok


@pytest.mark.parametrize("tree_size", [1, 2, 3, 4, 5, 7, 8, 9, 13])
def test_rfc6962_merkle_inclusion_all_positions_and_tamper_negatives(
    tree_size: int,
) -> None:
    signer = FirstSeenSigner.from_seeds(_SEED_A)
    pub = [signer.public_key_hex]
    entries = _build_entries(signer, tree_size)
    leaves = [e.leaf_hash for e in entries]
    root = merkle_root(leaves)
    checkpoint = sign_checkpoint(
        signer,
        checkpoint_id=1,
        tree_size=tree_size,
        head_entry_hash=entries[-1].entry_hash,
        root_hash=root,
        prev_checkpoint_hash=GENESIS_HASH,
        published_at=datetime(2026, 12, 1, 13, 0, 0, tzinfo=UTC),
    )
    assert verify_checkpoint(checkpoint, trusted_public_keys=pub).ok is True

    for idx, entry in enumerate(entries):
        path = merkle_inclusion_path(leaves, idx)
        proof = FirstSeenInclusionProof(
            leaf=entry,
            checkpoint=checkpoint,
            leaf_index=idx,
            audit_path=path,
        )
        assert verify_inclusion_proof(proof, trusted_public_keys=pub).ok is True

        # Wrong leaf_index fails closed.
        if tree_size > 1:
            wrong_idx = (idx + 1) % tree_size
            assert not verify_merkle_inclusion(
                leaf_hash=entry.leaf_hash,
                leaf_index=wrong_idx,
                tree_size=tree_size,
                audit_path=path,
                expected_root=root,
            ).ok

        # Tampered sibling hash or flipped side fails closed.
        if path:
            bad_hash_path = (
                MerkleProofStep(hash="0" * 64, side=path[0].side),
                *path[1:],
            )
            assert not verify_inclusion_proof(
                replace(proof, audit_path=bad_hash_path),
                trusted_public_keys=pub,
            ).ok
            flipped_side: ProofSide = "left" if path[0].side == "right" else "right"
            bad_side_path = (
                MerkleProofStep(hash=path[0].hash, side=flipped_side),
                *path[1:],
            )
            assert not verify_inclusion_proof(
                replace(proof, audit_path=bad_side_path),
                trusted_public_keys=pub,
            ).ok
            # Truncated path fails closed.
            assert not verify_inclusion_proof(
                replace(proof, audit_path=path[:-1]),
                trusted_public_keys=pub,
            ).ok

    # Tampered checkpoint root fails checkpoint verification.
    tampered_cp = replace(checkpoint, merkle_root="f" * 64)
    assert not verify_checkpoint(tampered_cp, trusted_public_keys=pub).ok


def test_offline_ordering_proof_same_and_linked_checkpoints() -> None:
    signer = FirstSeenSigner.from_seeds(_SEED_A)
    pub = [signer.public_key_hex]
    entries = _build_entries(signer, 6)
    leaves = [e.leaf_hash for e in entries]

    cp1 = sign_checkpoint(
        signer,
        checkpoint_id=1,
        tree_size=3,
        head_entry_hash=entries[2].entry_hash,
        root_hash=merkle_root(leaves[:3]),
        prev_checkpoint_hash=GENESIS_HASH,
        published_at=datetime(2026, 12, 1, 13, 0, 0, tzinfo=UTC),
    )
    cp2 = sign_checkpoint(
        signer,
        checkpoint_id=2,
        tree_size=6,
        head_entry_hash=entries[5].entry_hash,
        root_hash=merkle_root(leaves),
        prev_checkpoint_hash=cp1.checkpoint_hash,
        published_at=datetime(2026, 12, 1, 13, 5, 0, tzinfo=UTC),
    )
    assert verify_checkpoint_chain([cp1, cp2], trusted_public_keys=pub).ok is True

    # Both anchored to cp2 -> proves strict order from one root.
    proof_2_cp2 = FirstSeenInclusionProof(
        leaf=entries[1],
        checkpoint=cp2,
        leaf_index=1,
        audit_path=merkle_inclusion_path(leaves, 1),
    )
    proof_5_cp2 = FirstSeenInclusionProof(
        leaf=entries[4],
        checkpoint=cp2,
        leaf_index=4,
        audit_path=merkle_inclusion_path(leaves, 4),
    )
    res = verify_ordering(proof_2_cp2, proof_5_cp2, trusted_public_keys=pub)
    assert res.ok is True
    assert res.strictly_before is True
    assert res.basis == "same_checkpoint"
    assert res.earlier_seq == 2
    assert res.later_seq == 5

    # Reversed order reports strictly_before=False.
    rev = verify_ordering(proof_5_cp2, proof_2_cp2, trusted_public_keys=pub)
    assert rev.ok is True
    assert rev.strictly_before is False

    # Same artifact is refused.
    same = verify_ordering(proof_2_cp2, proof_2_cp2, trusted_public_keys=pub)
    assert same.ok is False

    # Cross-checkpoint order: proof_2 under cp1 (tree_size=3), proof_5 under cp2.
    proof_2_cp1 = FirstSeenInclusionProof(
        leaf=entries[1],
        checkpoint=cp1,
        leaf_index=1,
        audit_path=merkle_inclusion_path(leaves[:3], 1),
    )
    # Without checkpoint_chain, fails closed.
    no_chain = verify_ordering(proof_2_cp1, proof_5_cp2, trusted_public_keys=pub)
    assert no_chain.ok is False
    assert no_chain.strictly_before is False

    # With verified checkpoint_chain, proves disjoint prefix order.
    linked = verify_ordering(
        proof_2_cp1,
        proof_5_cp2,
        trusted_public_keys=pub,
        checkpoint_chain=[cp1, cp2],
    )
    assert linked.ok is True
    assert linked.strictly_before is True
    assert linked.basis == "linked_checkpoint_prefix"

    # Overlapping checkpoints (seq 2 in cp1, seq 3 in cp2) fail closed.
    proof_3_cp2 = FirstSeenInclusionProof(
        leaf=entries[2],
        checkpoint=cp2,
        leaf_index=2,
        audit_path=merkle_inclusion_path(leaves, 2),
    )
    overlap = verify_ordering(
        proof_2_cp1,
        proof_3_cp2,
        trusted_public_keys=pub,
        checkpoint_chain=[cp1, cp2],
    )
    assert overlap.ok is False


def test_key_rotation_verifies_old_and_new_records() -> None:
    old_signer = FirstSeenSigner.from_seeds(_SEED_A)
    new_signer = FirstSeenSigner.from_seeds(
        _SEED_B, previous_public_keys_hex=(old_signer.public_key_hex,)
    )
    t0 = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
    leaf1 = sign_entry(
        old_signer,
        seq=1,
        artifact_id=str(uuid4()),
        lane="agent",
        source_sha256="a" * 64,
        tree_sha256="b" * 64,
        owner_key="5SyntheticOwnerRotationA000000000000000000000001",
        uploaded_at=t0,
        prev_entry_hash=GENESIS_HASH,
    )
    leaf2 = sign_entry(
        new_signer,
        seq=2,
        artifact_id=str(uuid4()),
        lane="generator",
        source_sha256="c" * 64,
        tree_sha256="d" * 64,
        owner_key="5SyntheticOwnerRotationB000000000000000000000002",
        uploaded_at=t0 + timedelta(seconds=10),
        prev_entry_hash=leaf1.entry_hash,
    )
    keys = new_signer.published_public_keys_hex()
    assert keys == [new_signer.public_key_hex, old_signer.public_key_hex]
    assert verify_hash_chain([leaf1, leaf2], trusted_public_keys=keys).ok is True


def test_offline_cli_verify_proof_and_order(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    signer = FirstSeenSigner.from_seeds(_SEED_A)
    entries = _build_entries(signer, 3)
    leaves = [e.leaf_hash for e in entries]
    cp = sign_checkpoint(
        signer,
        checkpoint_id=1,
        tree_size=3,
        head_entry_hash=entries[-1].entry_hash,
        root_hash=merkle_root(leaves),
        prev_checkpoint_hash=GENESIS_HASH,
        published_at=datetime(2026, 12, 1, 13, 0, 0, tzinfo=UTC),
    )
    p1 = tmp_path / "proof1.json"
    p2 = tmp_path / "proof2.json"
    p1.write_text(
        json.dumps(
            FirstSeenInclusionProof(
                leaf=entries[0],
                checkpoint=cp,
                leaf_index=0,
                audit_path=merkle_inclusion_path(leaves, 0),
            ).to_dict()
        ),
        encoding="utf-8",
    )
    p2.write_text(
        json.dumps(
            FirstSeenInclusionProof(
                leaf=entries[2],
                checkpoint=cp,
                leaf_index=2,
                audit_path=merkle_inclusion_path(leaves, 2),
            ).to_dict()
        ),
        encoding="utf-8",
    )

    assert _cli(["verify-proof", str(p1), "--pubkey", signer.public_key_hex]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True

    assert (
        _cli(["verify-order", str(p1), str(p2), "--pubkey", signer.public_key_hex]) == 0
    )
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True
    assert out["strictly_before"] is True

    # Reversed order exits 1.
    assert (
        _cli(["verify-order", str(p2), str(p1), "--pubkey", signer.public_key_hex]) == 1
    )
    _ = capsys.readouterr()


def test_config_defaults_off_and_key_resolution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for var in (
        "DITTO_FIRST_SEEN_LOG_ENABLED",
        "DITTO_FIRST_SEEN_AUTHORITY_ENABLED",
        "DITTO_FIRST_SEEN_CHAIN_ANCHOR",
        "DITTO_FIRST_SEEN_LOG_SIGNING_KEY",
        "DITTO_FIRST_SEEN_LOG_PREVIOUS_PUBLIC_KEYS",
        "DITTO_FIRST_SEEN_LOG_OWNER_HMAC_KEY",
        "DITTO_MODERATION_AUDIT_SIGNING_KEY",
        "DITTO_MODERATION_AUDIT_PREVIOUS_PUBLIC_KEYS",
    ):
        monkeypatch.delenv(var, raising=False)

    default_cfg = parse_first_seen_log_config_from_env()
    assert default_cfg.enabled is False
    assert default_cfg.authority_enabled is False
    assert default_cfg.first_seen_chain_anchor is False
    assert default_cfg.signing_key_source == "none"
    # Disabled without keys boots cleanly.
    check_first_seen_log_config(default_cfg)

    # Enabled without any key fails fast.
    monkeypatch.setenv("DITTO_FIRST_SEEN_LOG_ENABLED", "true")
    with pytest.raises(ApiServerConfigError):
        check_first_seen_log_config(parse_first_seen_log_config_from_env())

    # Falls back to existing DITTO_MODERATION_AUDIT_SIGNING_KEY (no new secret infra).
    monkeypatch.setenv("DITTO_MODERATION_AUDIT_SIGNING_KEY", _SEED_A)
    mod_cfg = parse_first_seen_log_config_from_env()
    assert mod_cfg.signing_key_source == "moderation_audit_env"
    check_first_seen_log_config(mod_cfg)
    assert mod_cfg.build_signer() is not None

    # Dedicated config key overrides moderation key.
    monkeypatch.setenv("DITTO_FIRST_SEEN_LOG_SIGNING_KEY", _SEED_B)
    dedicated_cfg = parse_first_seen_log_config_from_env()
    assert dedicated_cfg.signing_key_source == "first_seen_env"
    assert (
        dedicated_cfg.published_public_keys_hex()[0]
        == FirstSeenSigner.from_seeds(_SEED_B).public_key_hex
    )

    # Bad key fails fast when enabled AND even when disabled (prevents serving
    # an incomplete signer_public_keys list for historical entries).
    with pytest.raises(ApiServerConfigError):
        check_first_seen_log_config(
            FirstSeenLogConfig(enabled=True, signing_key_hex="not-hex")
        )
    with pytest.raises(ApiServerConfigError):
        check_first_seen_log_config(
            FirstSeenLogConfig(enabled=False, signing_key_hex="not-hex")
        )


def test_chain_anchor_stub_default_off_and_not_implemented_when_on() -> None:
    signer = FirstSeenSigner.from_seeds(_SEED_A)
    entries = _build_entries(signer, 1)
    cp = sign_checkpoint(
        signer,
        checkpoint_id=1,
        tree_size=1,
        head_entry_hash=entries[0].entry_hash,
        root_hash=merkle_root([entries[0].leaf_hash]),
        prev_checkpoint_hash=GENESIS_HASH,
        published_at=datetime(2026, 12, 1, 13, 0, 0, tzinfo=UTC),
    )
    assert anchor_checkpoint_on_chain(cp, enabled=False) is None
    with pytest.raises(NotImplementedError):
        anchor_checkpoint_on_chain(cp, enabled=True)


def test_unreleased_copy_and_shared_authority_use_first_seen_seq() -> None:
    # Simulate clock skew: source has a LATER timestamp than candidate,
    # yet source was committed FIRST in the signed log (seq=1 < seq=2).
    t_early = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
    t_late = datetime(2026, 12, 1, 12, 0, 5, tzinfo=UTC)
    source_id = uuid4()
    cand_id = uuid4()
    # Kind 0 (KIND_TEXT) keys weigh 1.0 each; 45 shared items exceed threshold 40.
    shared_keys = frozenset((i << 3) for i in range(1, 46))

    # Flag OFF (first_seen_seq=None): DB timestamp decides -> no flag.
    cand_off = IndexedAgent(
        agent_id=cand_id,
        owner="owner_b",
        uploaded_at=t_early,
        released_at=None,
        keys=shared_keys,
    )
    source_off = IndexedAgent(
        agent_id=source_id,
        owner="owner_a",
        uploaded_at=t_late,
        released_at=None,
        keys=shared_keys,
    )
    sig_off = evaluate(cand_off, [source_off], threshold=40.0)
    assert sig_off.flagged is False

    # Flag ON (first_seen_seq populated): log seq=1 < seq=2 decides -> flags copy!
    cand_on = replace(cand_off, first_seen_seq=2)
    source_on = replace(source_off, first_seen_seq=1)
    sig_on = evaluate(cand_on, [source_on], threshold=40.0)
    assert sig_on.flagged is True
    assert sig_on.matches[0].matched_agent_id == source_id

    # Shared interface for SN-520 generator check mirrors exact same semantics.
    dec_off = decide_strictly_before(
        earlier_id=source_id,
        earlier_uploaded_at=t_late,
        later_id=cand_id,
        later_uploaded_at=t_early,
        seq_by_id=None,
    )
    assert dec_off.basis == "db_timestamp"
    assert dec_off.strictly_before is False

    dec_on = decide_strictly_before(
        earlier_id=source_id,
        earlier_uploaded_at=t_late,
        later_id=cand_id,
        later_uploaded_at=t_early,
        seq_by_id={source_id: 1, cand_id: 2},
    )
    assert dec_on.basis == "first_seen_log"
    assert dec_on.strictly_before is True

    # Mixed coverage: unlogged artifact strictly precedes live-logged artifact
    # regardless of timestamps, matching unreleased_copy._before.
    unlogged_id = uuid4()
    dec_mixed_a = decide_strictly_before(
        earlier_id=unlogged_id,
        earlier_uploaded_at=t_late,
        later_id=cand_id,
        later_uploaded_at=t_early,
        seq_by_id={cand_id: 1},
    )
    assert dec_mixed_a.basis == "first_seen_log"
    assert dec_mixed_a.strictly_before is True
    assert dec_mixed_a.earlier_seq is None and dec_mixed_a.later_seq == 1

    dec_mixed_b = decide_strictly_before(
        earlier_id=cand_id,
        earlier_uploaded_at=t_early,
        later_id=unlogged_id,
        later_uploaded_at=t_late,
        seq_by_id={cand_id: 1},
    )
    assert dec_mixed_b.basis == "first_seen_log"
    assert dec_mixed_b.strictly_before is False


def test_checkpoint_authenticates_chain_anchor_tx_and_ordering_rejects_backfilled() -> (
    None
):
    signer = FirstSeenSigner.from_seeds(_SEED_A)
    pub = [signer.public_key_hex]
    t0 = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
    live = sign_entry(
        signer,
        seq=1,
        artifact_id=str(uuid4()),
        lane="agent",
        source_sha256="1" * 64,
        tree_sha256=None,
        owner_key="owner_live",
        uploaded_at=t0,
        prev_entry_hash=GENESIS_HASH,
        backfilled=False,
    )
    backfilled = sign_entry(
        signer,
        seq=2,
        artifact_id=str(uuid4()),
        lane="agent",
        source_sha256="2" * 64,
        tree_sha256=None,
        owner_key="owner_hist",
        uploaded_at=datetime(2026, 11, 1, 12, 0, 0, tzinfo=UTC),
        prev_entry_hash=live.entry_hash,
        backfilled=True,
    )
    assert verify_leaf(live, trusted_public_keys=pub).ok is True
    assert verify_leaf(backfilled, trusted_public_keys=pub).ok is True
    # Flipping backfilled invalidates the signed leaf digest.
    assert (
        verify_leaf(replace(backfilled, backfilled=False), trusted_public_keys=pub).ok
        is False
    )

    leaves = [live.leaf_hash, backfilled.leaf_hash]
    cp = sign_checkpoint(
        signer,
        checkpoint_id=1,
        tree_size=2,
        head_entry_hash=backfilled.entry_hash,
        root_hash=merkle_root(leaves),
        prev_checkpoint_hash=GENESIS_HASH,
        published_at=t0,
        chain_anchor_tx="0xanchor1234",
    )
    assert verify_checkpoint(cp, trusted_public_keys=pub).ok is True
    # Tampering with chain_anchor_tx (mutating or clearing) fails verification.
    assert (
        verify_checkpoint(
            replace(cp, chain_anchor_tx="0xfabricated"), trusted_public_keys=pub
        ).ok
        is False
    )
    assert (
        verify_checkpoint(replace(cp, chain_anchor_tx=None), trusted_public_keys=pub).ok
        is False
    )

    # Offline ordering refuses to treat a backfilled entry as live chronology.
    proof_live = FirstSeenInclusionProof(
        leaf=live,
        checkpoint=cp,
        leaf_index=0,
        audit_path=merkle_inclusion_path(leaves, 0),
    )
    proof_backfilled = FirstSeenInclusionProof(
        leaf=backfilled,
        checkpoint=cp,
        leaf_index=1,
        audit_path=merkle_inclusion_path(leaves, 1),
    )
    assert verify_inclusion_proof(proof_backfilled, trusted_public_keys=pub).ok is True
    ord_res = verify_ordering(proof_live, proof_backfilled, trusted_public_keys=pub)
    assert ord_res.ok is False
    assert ord_res.strictly_before is False
    assert ord_res.reason is not None and "backfilled" in ord_res.reason
