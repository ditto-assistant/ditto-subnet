import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select, update
from sqlalchemy.exc import OperationalError

from ditto.api_server.endpoints import admin_validator_weights as endpoint
from ditto.api_server.ledger_pin import (
    LedgerPin,
    canonical_entries,
    ledger_digest,
    pin_expected_shares,
)
from ditto.chain.errors import ChainConnectionError
from ditto.chain.models import ChainWeight, ChainWeightsSnapshot, ChainWeightVector
from ditto.chain.weight_diagnostics import PendingWeightCommit, WeightDiagnostics
from ditto.db.models import LedgerEpochSnapshot, ValidatorHeartbeat
from ditto.tests.api_server.endpoints.test_public import _seed_pin

URL = "/api/v1/admin/validator-weight-diagnostics"
TOKEN = "test-admin-token-at-least-32-characters"
HEADERS = {"Authorization": f"Bearer {TOKEN}"}
HOTKEY = "5" + "A" * 47


@pytest.fixture(autouse=True)
def installed_chain(app):
    # ASGI unit clients do not run the application's lifespan.
    app.state.chain = object()


def fixture():
    trust = [0] * 140
    trust[139] = 60947
    updates = [0] * 140
    updates[139] = 9_029_448
    return WeightDiagnostics(
        ChainWeightsSnapshot(
            118,
            9_029_509,
            "0x" + "ab" * 32,
            None,
            (ChainWeightVector(139, HOTKEY, (ChainWeight(43, HOTKEY, 65535),)),),
        ),
        tuple(trust),
        tuple(updates),
        (65535,),
        9_029_509,
        0,
        25017,
        (
            # UID 139's legacy commit: round 32049696 is 9029577, inside its
            # own epoch 25016, whose boundary was 9029509.
            PendingWeightCommit(HOTKEY, 25016, 9_029_448, 32049696, 1_788_950_770),
            PendingWeightCommit(HOTKEY, 25017, 9_029_509, 32050000),
        ),
        360,
        0,
        9_029_869,
    )


async def test_failed_or_missing_evidence_never_looks_healthy(app, client, monkeypatch):
    app.state.config = replace(app.state.config, admin_api_token=TOKEN)
    reader = AsyncMock(side_effect=ChainConnectionError("down"))
    monkeypatch.setattr(endpoint, "read_weight_diagnostics", reader)
    assert (await client.get(URL, headers=HEADERS)).status_code == 503
    reader.side_effect = None
    reader.return_value = fixture()
    assert (
        await client.get(URL + "?validator_uid=138", headers=HEADERS)
    ).status_code == 404
    reader.return_value = replace(fixture(), validator_trust=())
    assert (await client.get(URL, headers=HEADERS)).status_code == 503


@pytest.mark.parametrize(
    "verdict,snapshot_epoch,vector_variant,future_pin,invalid_epoch",
    [
        ("current", 25017, "current", False, None),
        ("previous", 25017, "previous", False, None),
        ("diverged", 25017, "diverged", False, None),
        ("current", 25016, "previous", False, None),
        ("unknown", 25018, "current", False, None),
        ("current", 25017, "current", False, 25016),
        ("unknown", 25017, "previous", False, 25016),
    ],
)
async def test_pin_and_fold_provenance_preserves_fresh_chain_evidence(
    app,
    client,
    session_maker,
    monkeypatch,
    verdict,
    snapshot_epoch,
    vector_variant,
    future_pin,
    invalid_epoch,
    caplog,
):
    app.state.config = replace(app.state.config, admin_api_token=TOKEN)
    app.state.session_maker = session_maker
    a, b = uuid4(), uuid4()
    miner_a, miner_b, burn = "5" + "B" * 47, "5" + "C" * 47, "5" + "D" * 47
    await _seed_pin(
        session_maker, epoch_index=25016, champion=(b, miner_b), tail=(a, miner_a)
    )
    await _seed_pin(
        session_maker, epoch_index=25017, champion=(a, miner_a), tail=(b, miner_b)
    )
    if future_pin:
        await _seed_pin(
            session_maker, epoch_index=25018, champion=(a, miner_a), tail=(b, miner_b)
        )
    now = datetime.now(UTC)
    fold = {
        "epoch_index": 25017,
        "ledger_digest": "ab" * 32,
        "vector_digest": "cd" * 32,
        "folded_at": int(now.timestamp()),
    }
    async with session_maker() as session, session.begin():
        if invalid_epoch is not None:
            await session.execute(
                update(LedgerEpochSnapshot)
                .where(LedgerEpochSnapshot.epoch_index == invalid_epoch)
                .values(entries=[{"agent_id": "private-invalid-id"}])
            )
        session.add(
            ValidatorHeartbeat(
                validator_hotkey=HOTKEY,
                software_version="0.356.9",
                protocol_version=30,
                code_digest="ab" * 32,
                state="idle",
                reported_at=now,
                seen_at=now,
                signature="ef" * 64,
                weights_fold=fold,
            )
        )
    values = {
        "current": (42598, 9175),
        "previous": (9175, 42598),
        "diverged": (40000, 10000),
    }[vector_variant]
    evidence = fixture()
    snapshot = replace(
        evidence.snapshot,
        owner_hotkey=burn,
        vectors=(
            ChainWeightVector(
                139,
                HOTKEY,
                (
                    ChainWeight(1, miner_a, values[0]),
                    ChainWeight(2, miner_b, values[1]),
                    ChainWeight(3, burn, 13762),
                ),
            ),
        ),
    )
    reader = AsyncMock(
        return_value=replace(
            evidence, snapshot=snapshot, subnet_epoch_index=snapshot_epoch
        )
    )
    monkeypatch.setattr(endpoint, "read_weight_diagnostics", reader)
    body = (await client.get(URL + "?validator_uid=139", headers=HEADERS)).json()
    observation = body["validators"][0]
    assert observation["matches_pin"] == verdict
    assert observation["fold"] == {**fold, "champion_agent_id": None}
    assert observation["validator_trust_u16"] == 60947
    assert observation["last_update_block"] == 9_029_448
    assert observation["weights"][-1]["hotkey"] == burn
    assert body["block"] == snapshot.block
    assert body["subnet_epoch_index"] == snapshot_epoch
    assert body["weights_submitted"] is body["historical_clipping_verified"] is False
    reader.assert_awaited_once()
    if invalid_epoch is not None:
        assert f"kind=invalid_stored_pin epoch={invalid_epoch}" in caplog.text
        assert "private-invalid-id" not in caplog.text


@pytest.mark.parametrize(
    "invalid_pin",
    [
        {"entries": [{"agent_id": "private-invalid-id"}]},
        {"context": {"served": {"treasury_pin": {"version": 2, "mode": "enforce"}}}},
    ],
)
async def test_invalid_stored_pin_keeps_fresh_chain_evidence(
    app, client, session_maker, monkeypatch, caplog, invalid_pin
):
    app.state.config = replace(app.state.config, admin_api_token=TOKEN)
    app.state.session_maker = session_maker
    await _seed_pin(
        session_maker,
        epoch_index=25017,
        champion=(uuid4(), "5" + "B" * 47),
        tail=(uuid4(), "5" + "C" * 47),
    )
    async with session_maker() as session, session.begin():
        await session.execute(
            update(LedgerEpochSnapshot)
            .where(LedgerEpochSnapshot.epoch_index == 25017)
            .values(**invalid_pin)
        )
    monkeypatch.setattr(
        endpoint, "read_weight_diagnostics", AsyncMock(return_value=fixture())
    )
    response = await client.get(URL, headers=HEADERS)
    assert response.status_code == 200, response.text
    observation = response.json()["validators"][0]
    assert observation["matches_pin"] == "unknown"
    assert observation["last_update_block"] == 9_029_448
    assert observation["validator_trust_u16"] == 60947
    assert "private-invalid-id" not in response.text
    assert "kind=invalid_stored_pin" in caplog.text
    assert "private-invalid-id" not in caplog.text


@pytest.mark.parametrize(
    "burn_share",
    [
        "missing",
    ],
)
async def test_invalid_stored_burn_share_keeps_fresh_chain_evidence(
    app, client, session_maker, monkeypatch, caplog, burn_share
):
    app.state.config = replace(app.state.config, admin_api_token=TOKEN)
    app.state.session_maker = session_maker
    await _seed_pin(
        session_maker,
        epoch_index=25017,
        champion=(uuid4(), "5" + "B" * 47),
        tail=(uuid4(), "5" + "C" * 47),
    )
    fixture_path = (
        Path(__file__).resolve().parents[6]
        / "packages/ditto-screening-protocol/tests/fixtures"
        / "treasury_enforcing_pin_v2.json"
    )
    treasury = json.loads(fixture_path.read_text())
    async with session_maker() as session, session.begin():
        pin = (
            await session.scalars(
                select(LedgerEpochSnapshot).where(
                    LedgerEpochSnapshot.epoch_index == 25017
                )
            )
        ).one()
        treasury.update(
            epoch_index=pin.epoch_index,
            first_block=pin.last_epoch_block,
            pinned_block=pin.pinned_block,
        )
        treasury["identity"]["finalized_block"] = pin.pinned_block
        served = {"crown_mode": None, "treasury_pin": treasury}
        if burn_share == "null":
            served["burn_share"] = None
        pin.context = {"served": served}
        pin.ledger_digest = ledger_digest(
            canonical_entries(LedgerPin.from_row(pin).entries), served
        )
        # Exercise real stored JSON failures, not mock exceptions.
        with pytest.raises(KeyError if burn_share == "missing" else TypeError):
            pin_expected_shares(pin)
    monkeypatch.setattr(
        endpoint, "read_weight_diagnostics", AsyncMock(return_value=fixture())
    )
    response = await client.get(URL, headers=HEADERS)
    assert response.status_code == 200, response.text
    observation = response.json()["validators"][0]
    assert observation["matches_pin"] == "unknown"
    assert observation["last_update_block"] == 9_029_448
    assert observation["validator_trust_u16"] == 60947
    assert "kind=invalid_stored_pin epoch=25017" in caplog.text
    assert treasury["approval"]["signature"] not in caplog.text


async def test_provenance_database_failure_keeps_fresh_chain_read(
    app, client, monkeypatch
):
    app.state.config = replace(app.state.config, admin_api_token=TOKEN)

    # The shared decoration reader fails softly even when a DB is configured.
    def unavailable_session():
        raise OperationalError("read", {}, None)

    app.state.session_maker = unavailable_session
    monkeypatch.setattr(
        endpoint, "read_weight_diagnostics", AsyncMock(return_value=fixture())
    )
    response = await client.get(URL, headers=HEADERS)
    assert response.status_code == 200
    body = response.json()
    assert body["validators"][0]["matches_pin"] == "unknown"
    assert body["validators"][0]["fold"] is None
    assert body["validators"][0]["last_update_block"] == 9_029_448


async def test_popi_enforce_diagnostics_distinguishes_healthy_and_stale_validators(
    app, client, session_maker, monkeypatch
):
    app.state.config = replace(app.state.config, admin_api_token=TOKEN)
    app.state.session_maker = session_maker
    a, b = uuid4(), uuid4()
    legacy_a, legacy_b = "5" + "B" * 47, "5" + "C" * 47
    popi_1, popi_2, popi_3 = "5" + "P" * 47, "5" + "Q" * 47, "5" + "R" * 47
    burn = "5" + "D" * 47
    stale_hotkey = "5" + "S" * 47

    # Both pins retain legacy leaderboard entries plus a PoPI enforce envelope.
    await _seed_pin(
        session_maker,
        epoch_index=27140,
        champion=(a, legacy_a),
        tail=(b, legacy_b),
        popi_weight_envelope={
            "mode": "enforce",
            "weights": {popi_1: 0.3400, popi_2: 0.3280, popi_3: 0.3254},
            "burn_fraction": 0.082,
            "effective_burn_bps": 820,
        },
    )
    await _seed_pin(
        session_maker,
        epoch_index=27141,
        champion=(a, legacy_a),
        tail=(b, legacy_b),
        popi_weight_envelope={
            "mode": "enforce",
            "weights": {popi_1: 0.3398, popi_2: 0.3279, popi_3: 0.3254},
            "burn_fraction": 0.0822,
            "effective_burn_bps": 822,
        },
    )
    trust = [0] * 140
    trust[139] = 65534
    trust[70] = 11652
    updates = [0] * 140
    updates[139] = 9_794_153
    updates[70] = 9_772_462
    evidence = replace(
        fixture(),
        snapshot=ChainWeightsSnapshot(
            118,
            9_794_200,
            "0x" + "ab" * 32,
            burn,
            (
                # Healthy validator revealing the PoPI + burn vector from epoch 27140.
                ChainWeightVector(
                    139,
                    HOTKEY,
                    (
                        ChainWeight(85, popi_1, 65535),
                        ChainWeight(60, popi_2, 63222),
                        ChainWeight(90, popi_3, 62721),
                        ChainWeight(0, burn, 17118),
                    ),
                ),
                # Genuinely stale UID 70 still emitting old legacy weights.
                ChainWeightVector(
                    70,
                    stale_hotkey,
                    (
                        ChainWeight(1, legacy_a, 65535),
                        ChainWeight(2, legacy_b, 14115),
                    ),
                ),
            ),
            registered_hotkeys=frozenset(
                {popi_1, popi_2, popi_3, legacy_a, legacy_b, burn}
            ),
        ),
        validator_trust=tuple(trust),
        last_updates=tuple(updates),
        subnet_epoch_index=27141,
    )
    monkeypatch.setattr(
        endpoint, "read_weight_diagnostics", AsyncMock(return_value=evidence)
    )
    response = await client.get(URL, headers=HEADERS)
    assert response.status_code == 200, response.text
    by_uid = {row["validator_uid"]: row for row in response.json()["validators"]}
    assert by_uid[139]["matches_pin"] == "current"
    assert by_uid[70]["matches_pin"] == "diverged"
