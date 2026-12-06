"""Manual intents preserve prior history and authorize exactly one claim."""

from dataclasses import replace
from uuid import uuid4

import pytest

from ditto.tests.test_collector_transfer_canary import setup_transfer
from ditto.treasury.collector import (
    ManualTransfer,
    Settlement,
    arm_manual_transfer,
    observe_earnings,
    tick,
)


def fixture(tmp_path):
    p, c, j, bound = setup_transfer(tmp_path, amount=501)
    assert tick(j, p, c, "transfer", canary=bound) == "dispatching"
    c.settlement = Settlement(
        "finalized",
        101,
        "0x" + "c" * 64,
        14,
        extrinsic_index=2,
        extrinsic_hash="0x" + "b" * 64,
    )
    assert tick(j, p, c, "transfer") == "finalized"
    request = ManualTransfer(
        str(uuid4()), 1, 10, "gm", 30, 900, 300, "operator manual topup request"
    )
    return p, c, j, request


def test_manual_is_one_exact_explicit_claim_with_retained_stake(tmp_path):
    p, c, j, request = fixture(tmp_path)
    original = tuple(j.db.execute("SELECT * FROM operations").fetchone())
    assert arm_manual_transfer(j, p, c, request) == "armed"
    assert tuple(j.db.execute("SELECT * FROM operations").fetchone()) == original
    assert len(c.prepared) == len(c.sent) == 1
    assert tick(j, p, c, "transfer") == "manual_ready"
    assert len(c.sent) == 1
    assert (
        tick(j, p, c, "transfer", manual_request_id=request.request_id) == "dispatching"
    )
    assert c.prepared[-1][1]["params"]["alpha_amount"] == 30
    assert c.prepared[-1][1]["params"]["destination_coldkey"] == "gm"
    assert tick(j, p, c, "transfer") == "finalized"
    assert tick(j, p, object(), "transfer") == "canary_spent"
    assert len(c.prepared) == len(c.sent) == 2
    assert j.db.execute("SELECT SUM(amount) FROM operations").fetchone()[0] == 70


def test_manual_preview_checks_proof_without_arming_or_mutating_journal(tmp_path):
    p, c, j, request = fixture(tmp_path)
    before = list(j.db.iterdump())
    assert arm_manual_transfer(j, p, c, request, record=False) == "ready_not_armed"
    assert list(j.db.iterdump()) == before
    assert tick(j, p, object(), "transfer") == "canary_spent"
    assert len(c.prepared) == len(c.sent) == 1
    c.settlement = replace(c.settlement, extrinsic_hash="wrong")
    with pytest.raises(ValueError):
        arm_manual_transfer(j, p, c, request, record=False)
    assert list(j.db.iterdump()) == before


@pytest.mark.parametrize(
    "fault",
    [
        "reserve",
        "bucket",
        "amount",
        "source",
        "expiry",
        "baseline",
        "prior_failed",
        "proof",
    ],
)
def test_manual_refusals_do_not_append_intent_or_sign(tmp_path, fault):
    p, c, j, request = fixture(tmp_path)
    if fault == "reserve":
        request = replace(request, retained_alpha_rao=999)
    elif fault == "bucket":
        request = replace(request, bucket_id="unapproved")
    elif fault == "amount":
        request = replace(request, amount_rao=302, retained_alpha_rao=1)
    elif fault == "source":
        request = replace(request, source_block=11)
    elif fault == "expiry":
        request = replace(request, expires_block=100)
    elif fault == "baseline":
        request = replace(request, after_operation=2)
    elif fault == "prior_failed":
        j.db.execute("UPDATE operations SET state='failed'")
    else:
        c.settlement = replace(c.settlement, extrinsic_hash="wrong")
    before = j.db.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    with pytest.raises(ValueError):
        arm_manual_transfer(j, p, c, request)
    assert j.db.execute("SELECT COUNT(*) FROM events").fetchone()[0] == before
    assert len(c.prepared) == len(c.sent) == 1


def test_reserve_and_expiry_rechecked_at_dispatch(tmp_path):
    p, c, j, request = fixture(tmp_path)
    arm_manual_transfer(j, p, c, request)
    c.observation = replace(c.observation, alpha_rao=910)
    with pytest.raises(ValueError, match="retained"):
        tick(j, p, c, "transfer", manual_request_id=request.request_id)
    c.observation = replace(c.observation, block=301)
    assert (
        tick(j, p, c, "transfer", manual_request_id=request.request_id)
        == "manual_expired"
    )
    assert len(c.sent) == 1


@pytest.mark.parametrize(
    "field,value",
    [
        ("amount_rao", 0),
        ("amount_rao", True),
        ("retained_alpha_rao", 0),
        ("after_operation", -1),
        ("expires_block", 1.5),
        ("request_id", "not-a-uuid"),
    ],
)
def test_manual_rejects_ambiguous_or_nonpositive_input(tmp_path, field, value):
    _p, _c, _j, request = fixture(tmp_path)
    with pytest.raises((ValueError, TypeError, AttributeError)):
        replace(request, **{field: value})


def test_receipt_only_scan_rolls_back_on_unavailable_history(tmp_path):
    p, c, j, _request = fixture(tmp_path)
    cursor = j.db.execute("SELECT block FROM cursor").fetchone()[0]

    def unavailable(_policy, _block):
        raise TimeoutError("chain unavailable")

    c.earnings = unavailable
    with pytest.raises(TimeoutError):
        observe_earnings(j, p, c)
    assert j.db.execute("SELECT block FROM cursor").fetchone()[0] == cursor
    assert len(c.sent) == 1
