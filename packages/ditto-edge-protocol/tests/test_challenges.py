from __future__ import annotations

import base64
from random import Random

import pytest

from ditto_edge_protocol.challenges import (
    DrawnChallenge,
    judge_answer,
    schedule_window,
)
from ditto_edge_protocol.limits import MAX_POSSESSION_RANGE, MAX_RETRIEVAL_RANGE
from ditto_edge_protocol.proofs import (
    ProofError,
    check_range,
    digest_of,
    possession_proof,
    retrieval_slice,
)
from ditto_edge_protocol.wire import ChallengeAnswer

DATA = bytes(range(256)) * 1200  # 307,200 bytes
NONCE = "11" * 32


def _nonce(size: int) -> bytes:
    return b"\x11" * size


def _possession(offset: int = 100, length: int = 4096) -> DrawnChallenge:
    return DrawnChallenge(
        purpose="possession",
        kind="possession",
        digest=digest_of(DATA),
        offset=offset,
        length=length,
        nonce_hex=NONCE,
    )


def _retrieval(offset: int = 10, length: int = 1000) -> DrawnChallenge:
    return DrawnChallenge(
        purpose="retrieval",
        kind="retrieval",
        digest=digest_of(DATA),
        offset=offset,
        length=length,
        nonce_hex=None,
    )


def _judge(
    challenge: DrawnChallenge, answer: ChallengeAnswer, **overrides: float | None
) -> str:
    args: dict[str, float | None] = {
        "issued_at": 100.0,
        "answered_at": 110.0,
        "deadline_at": 160.0,
        "last_filled_at": 50.0,
    }
    args.update(overrides)
    return judge_answer(challenge=challenge, data=DATA, answer=answer, **args)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("offset", "length", "kind"),
    [
        (-1, 10, "possession"),
        (0, 0, "possession"),
        (len(DATA) - 5, 10, "possession"),
        (0, MAX_POSSESSION_RANGE + 1, "possession"),
        (0, MAX_RETRIEVAL_RANGE + 1, "retrieval"),
    ],
)
def test_ranges_must_lie_inside_the_object(offset: int, length: int, kind: str) -> None:
    with pytest.raises(ProofError):
        check_range(size=len(DATA), offset=offset, length=length, kind=kind)


def test_proof_rejects_a_malformed_nonce() -> None:
    with pytest.raises(ProofError):
        possession_proof(nonce_hex="zz" * 32, data=DATA, offset=0, length=1)


def test_schedule_is_empty_for_zero_slots() -> None:
    assert (
        schedule_window(
            window_start=0,
            window_seconds=3600,
            slots=0,
            retrieval_share=0.2,
            revoked_share=0.1,
            rng=Random(1),
        )
        == []
    )


def test_wrong_answer_kind_fails() -> None:
    answer = ChallengeAnswer(
        outcome="bytes", data_b64=base64.b64encode(DATA[100:4196]).decode()
    )
    assert _judge(_possession(), answer) == "failed"


def test_correct_bytes_pass_and_tampered_bytes_fail() -> None:
    good = base64.b64encode(retrieval_slice(data=DATA, offset=10, length=1000)).decode()
    assert (
        _judge(_retrieval(), ChallengeAnswer(outcome="bytes", data_b64=good))
        == "passed"
    )
    bad = bytearray(DATA[10:1010])
    bad[0] ^= 1
    tampered = base64.b64encode(bytes(bad)).decode()
    assert (
        _judge(_retrieval(), ChallengeAnswer(outcome="bytes", data_b64=tampered))
        == "failed"
    )
    assert (
        _judge(_retrieval(), ChallengeAnswer(outcome="bytes", data_b64="!!notbase64"))
        == "failed"
    )


def test_late_answer_is_missed() -> None:
    proof = possession_proof(nonce_hex=NONCE, data=DATA, offset=100, length=4096)
    answer = ChallengeAnswer(outcome="proof", proof_hex=proof)
    assert _judge(_possession(), answer, answered_at=161.0) == "missed"


def test_refusing_a_held_object_is_refused() -> None:
    answer = ChallengeAnswer(outcome="refused", refusal="not_held")
    assert _judge(_possession(), answer) == "refused"


def test_judging_a_nonceless_possession_challenge_is_a_verifier_bug() -> None:
    broken = DrawnChallenge(
        purpose="possession",
        kind="possession",
        digest=digest_of(DATA),
        offset=0,
        length=64,
        nonce_hex=None,
    )
    with pytest.raises(ValueError, match="nonce"):
        _judge(broken, ChallengeAnswer(outcome="proof", proof_hex="00" * 32))
