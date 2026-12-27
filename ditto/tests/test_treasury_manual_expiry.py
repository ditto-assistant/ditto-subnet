"""An unsigned expiry releases only an exact, never-dispatched intent."""

import json
from dataclasses import replace
from uuid import uuid4

import pytest

from ditto.tests.test_treasury_manual_worker import setup
from ditto.treasury.collector import (
    ManualTransfer,
    arm_manual_transfer,
    manual_transfer_readiness,
    tick,
)
from ditto.treasury.manual_expiry import expire_unsigned_manual
from ditto.treasury.manual_worker import process_manual


def expired(tmp_path):
    p, c, j, env, mailbox = setup(tmp_path)
    request = ManualTransfer(**env.request.model_dump())
    arm_manual_transfer(j, p, c, request)
    c.observation = replace(c.observation, block=request.expires_block)
    return p, c, j, env, mailbox


@pytest.mark.parametrize(
    "mode", ["not_expired", "unknown", "finalized", "wrong_uuid", "changed_policy"]
)
def test_recovery_refuses_live_or_signed_claim_without_mutation(tmp_path, mode):
    p, c, j, env, mailbox = expired(tmp_path)
    if mode in {"unknown", "finalized"}:
        c.observation = replace(c.observation, block=100)
        tick(j, p, c, "transfer", manual_request_id=env.request.request_id)
        if mode == "finalized":
            tick(j, p, c, "transfer")
        c.observation = replace(c.observation, block=600)
    elif mode == "not_expired":
        c.observation = replace(c.observation, block=env.request.expires_block - 1)
    elif mode == "changed_policy":
        p = replace(p, revision=p.revision + 1)
    before = list(j.db.iterdump())
    with pytest.raises(ValueError):
        expire_unsigned_manual(
            j,
            p,
            c,
            str(uuid4()) if mode == "wrong_uuid" else env.request.request_id,
            reason="explicit unsigned recovery",
        )
    assert list(j.db.iterdump()) == before


def test_expired_uuid_cannot_be_rearmed_or_changed(tmp_path):
    p, c, j, env, mailbox = expired(tmp_path)
    expire_unsigned_manual(
        j, p, c, env.request.request_id, reason="explicit unsigned recovery"
    )
    with pytest.raises(ValueError, match="cannot be rearmed"):
        arm_manual_transfer(j, p, c, ManualTransfer(**env.request.model_dump()))
    body = env.model_dump()
    body["request"]["amount_rao"] += 1
    with pytest.raises(ValueError, match="UUID changed"):
        process_manual(mailbox, j, p, c, "changed", body)
    # Fabricated closure over a signed claim fails history verification too.
    row = j.db.execute(
        "SELECT id,payload FROM events WHERE event='manual_unsigned_expired'"
    ).fetchone()
    data = json.loads(row["payload"])
    data["finalized_block"] = env.request.expires_block - 1
    j.db.execute(
        "UPDATE events SET payload=? WHERE id=?", (json.dumps(data), row["id"])
    )
    with pytest.raises(ValueError, match="unsigned expiry"):
        manual_transfer_readiness(j, p, c)


def test_aggregate_recovery_does_not_reuse_failed_intent_for_next_operation(tmp_path):
    from ditto.tests.test_treasury_manual_batch import fixture, intent
    from ditto.tests.test_treasury_manual_worker import Mailbox
    from ditto.treasury.manual_batch import source_operations

    p, c, j, env = fixture(tmp_path)
    arm_manual_transfer(j, p, c, intent(env))
    c.observation = replace(c.observation, block=env.request.expires_block)
    expire_unsigned_manual(
        j, p, c, env.request.request_id, reason="recover expired aggregate request"
    )
    fresh = intent(env)
    fresh = replace(fresh, request_id=str(uuid4()), expires_block=2200)
    arm_manual_transfer(j, p, c, fresh)
    tick(j, p, c, "transfer", manual_request_id=fresh.request_id)
    assert len(source_operations(j, 11)) == 1
    mailbox = Mailbox()
    assert (
        process_manual(mailbox, j, p, c, "old", env.model_dump()).failure_code
        == "expired_unsigned"
    )
    assert len(c.sent) == 2


def test_request_arriving_during_catchup_runs_before_next_chunk(tmp_path, monkeypatch):
    from scripts import treasury_manual_worker as worker

    p, c, j, env, mailbox = setup(tmp_path)
    queued = iter([None, ("ack", env.model_dump())])
    mailbox.pull = lambda: next(queued)
    calls = []

    def scan(*_args, **kwargs):
        calls.append(kwargs["max_blocks"])
        j.db.execute("UPDATE cursor SET block=block+8 WHERE id=1")

    monkeypatch.setattr(worker, "observe_earnings", scan)
    worker.consume_iteration(mailbox, j, p, c)
    assert calls == [8] and len(c.sent) == 2


@pytest.mark.parametrize(
    "fault",
    ["pin_missing", "armed_policy_missing", "expiry_missing_id", "expiry_wrong_type"],
)
def test_malformed_recovery_history_refuses_consistently(tmp_path, fault):
    p, c, j, env, _ = expired(tmp_path)
    if fault.startswith("expiry"):
        expire_unsigned_manual(
            j, p, c, env.request.request_id, reason="explicit recovery audit"
        )
        row = j.db.execute(
            "SELECT id,payload FROM events WHERE event='manual_unsigned_expired'"
        ).fetchone()
        body = json.loads(row["payload"])
        if fault == "expiry_missing_id":
            del body["request_id"]
        else:
            body["finalized_block"] = "not a block"
        j.db.execute(
            "UPDATE events SET payload=? WHERE id=?", (json.dumps(body), row["id"])
        )
    elif fault == "pin_missing":
        j.db.execute("DELETE FROM pin")
    else:
        row = j.db.execute(
            "SELECT id,payload FROM events WHERE event='manual_transfer_armed'"
        ).fetchone()
        body = json.loads(row["payload"])
        del body["policy"]
        j.db.execute(
            "UPDATE events SET payload=? WHERE id=?", (json.dumps(body), row["id"])
        )
    before = list(j.db.iterdump())
    with pytest.raises(ValueError):
        expire_unsigned_manual(
            j, p, c, env.request.request_id, reason="explicit recovery audit"
        )
    assert list(j.db.iterdump()) == before
