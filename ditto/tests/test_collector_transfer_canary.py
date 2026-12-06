"""One monetary claim stays bounded across retries, restarts and ordinary ticks."""

import sqlite3
from dataclasses import replace

import pytest

from ditto.tests.test_collector_automation import Chain, open_journal, policy
from ditto.treasury.collector import (
    Settlement,
    TransferCanary,
    remaining_distribution,
    replace_failed_canary,
    tick,
)
from ditto.treasury.service_allocation import plan_service_distribution


def setup_transfer(tmp_path, *, cap=40, amount=101):
    p, c = policy(), Chain()
    c.observation = replace(c.observation, uid=14)
    c.income = {10: amount}
    journal = open_journal(tmp_path, p, "transfer")
    assert tick(journal, p, c, "transfer") == "observing"
    assert not c.prepared and not c.sent
    return p, c, journal, TransferCanary(cap, 0)


@pytest.mark.parametrize(
    "maximum,baseline", [(0, 0), (-1, 0), (True, 0), (1.1, 0), (1, -1), (1, True)]
)
def test_canary_rejects_noninteger_or_invalid_bounds(maximum, baseline):
    with pytest.raises(ValueError):
        TransferCanary(maximum, baseline)


def failed_replacement_fixture(tmp_path):
    p, c, j, bound = setup_transfer(tmp_path, cap=39)
    assert tick(j, p, c, "transfer", canary=bound) == "dispatching"
    c.settlement = Settlement("failed", 101, "0x" + "c" * 64)
    assert tick(j, p, c, "transfer") == "failed"
    c.retryable_transfer_failure = lambda *_: replace(
        c.settlement, extrinsic_index=0, extrinsic_hash="0x" + "b" * 64
    )
    return p, c, j


@pytest.mark.parametrize(
    "mutation",
    [
        "pending",
        "paid",
        "expired",
        "wrong_baseline",
        "over_cap",
        "wrong_proof",
        "changed_income",
        "bad_reason",
    ],
)
def test_replacement_refuses_unsafe_transition_without_history_change(
    tmp_path, mutation
):
    p, c, j = failed_replacement_fixture(tmp_path)
    requested, reason = TransferCanary(40, 1), "operator approved replacement"
    if mutation in {"pending", "paid", "expired"}:
        j.db.execute(
            "UPDATE operations SET state=?",
            (
                {"pending": "dispatching", "paid": "finalized", "expired": "expired"}[
                    mutation
                ],
            ),
        )
    elif mutation == "wrong_baseline":
        requested = TransferCanary(40, 0)
    elif mutation == "over_cap":
        requested = TransferCanary(1001, 1)
    elif mutation == "wrong_proof":
        c.retryable_transfer_failure = lambda *_: replace(
            c.settlement, extrinsic_index=0, extrinsic_hash="wrong"
        )
    elif mutation == "changed_income":
        c.income[10] = 102
    elif mutation == "bad_reason":
        reason = "short"
    before = j.db.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    with pytest.raises(ValueError):
        replace_failed_canary(j, p, c, requested, reason=reason)
    assert j.db.execute("SELECT COUNT(*) FROM events").fetchone()[0] == before
    assert len(c.sent) == len(c.prepared) == 1


def test_replacement_cannot_be_repeated_or_reset_by_tick_flags(tmp_path):
    p, c, j = failed_replacement_fixture(tmp_path)
    bound = TransferCanary(40, 1)
    replace_failed_canary(j, p, c, bound, reason="operator approved replacement")
    with pytest.raises(ValueError, match="already replaced"):
        replace_failed_canary(j, p, c, bound, reason="operator approved replacement")
    with pytest.raises(ValueError, match="reset or widened"):
        tick(j, p, object(), "transfer", canary=TransferCanary(41, 1))


def test_replacement_uncertain_broadcast_only_reconciles_after_restart(tmp_path):
    p, c, j = failed_replacement_fixture(tmp_path)
    replace_failed_canary(
        j, p, c, TransferCanary(40, 1), reason="operator approved replacement"
    )
    c.error = True
    with pytest.raises(TimeoutError):
        tick(j, p, c, "transfer")
    j.close()
    j = open_journal(tmp_path, p, "transfer")
    c.settlement = Settlement("pending")
    assert tick(j, p, c, "transfer") == "pending"
    assert len(c.sent) == len(c.prepared) == 2


def distribution_history(rows):
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute(
        "CREATE TABLE history (bucket TEXT, amount INTEGER, destination TEXT, "
        "role TEXT, state TEXT)"
    )
    db.executemany("INSERT INTO history VALUES (?,?,?,?,?)", rows)
    result = db.execute("SELECT * FROM history").fetchall()
    db.close()
    return result


def receipt_parts():
    p = policy()
    return plan_service_distribution(
        attributed_alpha_rao=101,
        available_alpha_rao=101,
        collector_coldkey=p.collector_coldkey,
        destinations=p.destinations,
    )


@pytest.mark.parametrize(
    "row",
    [
        ("unknown", 1, "gm", "transfer", "finalized"),
        ("gm", 1, "wrong-wallet", "transfer", "finalized"),
        ("gm", 1, "gm", "registration", "finalized"),
        ("gm", 1, "gm", "transfer", "dispatching"),
        ("gm", 1, "gm", "transfer", "failed"),
        ("gm", 0, "gm", "transfer", "finalized"),
        ("gm", -1, "gm", "transfer", "finalized"),
        ("gm", 0.5, "gm", "transfer", "finalized"),
        ("gm", 62, "gm", "transfer", "finalized"),
    ],
)
def test_distribution_remainder_refuses_invalid_or_excess_history(row):
    with pytest.raises(ValueError):
        remaining_distribution(receipt_parts(), distribution_history([row]))


@pytest.mark.parametrize("bound", [TransferCanary(1001, 0), TransferCanary(40, 1)])
def test_unarmed_invalid_canary_never_changes_history_or_calls_chain(tmp_path, bound):
    p, _c, j, _bound = setup_transfer(tmp_path)
    before = j.db.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    with pytest.raises(ValueError):
        tick(j, p, object(), "transfer", canary=bound)
    assert j.db.execute("SELECT COUNT(*) FROM events").fetchone()[0] == before


def test_canary_cannot_arm_over_an_existing_unknown_dispatch(tmp_path):
    p, c, j, _bound = setup_transfer(tmp_path)
    assert tick(j, p, c, "transfer") == "dispatching"
    with pytest.raises(ValueError, match="quiesced"):
        tick(j, p, object(), "transfer", canary=TransferCanary(40, 1))
    assert len(c.sent) == 1
