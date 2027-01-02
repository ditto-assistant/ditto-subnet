"""Automated >SLA upload-credit policy and sweep loop tests (real Postgres)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_models.agent_status import AgentStatus
from ditto.api_models.popi import PopiSettingsUpdate, PopiSettingsValues
from ditto.api_server import popi as popi_lane
from ditto.api_server.sla_auto_credit_loop import (
    SLA_AUTO_CREDIT_ACTOR,
    SLA_AUTO_CREDIT_LOCK_KEY,
    SLA_AUTO_CREDIT_OPERATOR_PROOF,
    SlaAutoCreditLoop,
)
from ditto.db.models import (
    Agent,
    BannedHotkey,
    EvaluationPayment,
    PopiEvaluation,
    PopiReceipt,
    PopiRewardDecision,
    UploadCreditGrant,
)
from ditto.db.queries.payments import CREDIT_ORIGIN_OPERATOR_GRANT
from ditto.db.queries.upload_credit_grants import grant_upload_credit
from ditto.tests.api_server.endpoints.test_admin_upload_payments import (
    _HEADERS,
    _install,
    _proof,
)
from ditto.tests.api_server.endpoints.test_bounty_migrations import alembic

_BASE_NOW = datetime(2027, 1, 2, 12, 0, 0, tzinfo=UTC)


def _ss58(tag: str) -> str:
    return f"5{tag:<47}".replace(" ", "a")[:48]


async def _configure_sla(
    maker: async_sessionmaker[AsyncSession],
    *,
    enabled: bool = True,
    wait_hours: int = 48,
    daily_cap: int = 25,
    mode: str = "enforce",
) -> None:
    async with maker() as session, session.begin():
        _, row = await popi_lane.load_settings(session)
        version = row.version if row is not None else 0
        await popi_lane.apply_settings(
            session,
            PopiSettingsUpdate(
                expected_version=version,
                settings=PopiSettingsValues(
                    mode=mode,  # type: ignore[arg-type]
                    sla_auto_credit_enabled=enabled,
                    sla_auto_credit_wait_hours=wait_hours,
                    sla_auto_credit_daily_cap=daily_cap,
                ),
                actor="operator@example.com",
                reason="Configure automated SLA upload-credit policy for test",
                confirmation=f"APPLY POPI {mode.upper()}",
            ),
            now=_BASE_NOW,
        )


async def _seed_submission(
    maker: async_sessionmaker[AsyncSession],
    *,
    hotkey: str,
    coldkey: str,
    evaluated_at: datetime,
    paid: bool = True,
    funded_by_operator_credit: bool = False,
    stage1_gate_passed: bool = True,
    council_status: str = "accepted",
    superseded_at: datetime | None = None,
    shadow: bool = False,
    status: AgentStatus = AgentStatus.SCORED,
    track: str = "agent",
) -> tuple[UUID, UUID]:
    agent_id = uuid4()
    evaluation_id = uuid4()
    sha = agent_id.hex * 2
    created_at = evaluated_at - timedelta(hours=2)
    async with maker() as session, session.begin():
        session.add(
            Agent(
                agent_id=agent_id,
                miner_hotkey=hotkey,
                name=f"agent-{agent_id.hex[:8]}",
                sha256=sha,
                shadow=shadow,
                status=status,
                created_at=created_at,
            )
        )
        await session.flush()
        if funded_by_operator_credit:
            session.add(
                EvaluationPayment(
                    block_hash=_proof(f"free-{agent_id}"),
                    extrinsic_index=0,
                    agent_id=agent_id,
                    credit_for_agent_id=None,
                    credit_origin=CREDIT_ORIGIN_OPERATOR_GRANT,
                    miner_hotkey=hotkey,
                    miner_coldkey=coldkey,
                    amount_rao=0,
                    dest_address="operator-credit",
                    timestamp=created_at,
                )
            )
        elif paid:
            session.add(
                EvaluationPayment(
                    block_hash=_proof(f"paid-{agent_id}"),
                    extrinsic_index=1,
                    agent_id=agent_id,
                    credit_for_agent_id=None,
                    credit_origin=None,
                    miner_hotkey=hotkey,
                    miner_coldkey=coldkey,
                    amount_rao=100_000_000,
                    dest_address=_ss58("DestTreasury"),
                    timestamp=created_at,
                )
            )
        session.add(
            PopiEvaluation(
                evaluation_id=evaluation_id,
                track=track,
                submission_id=str(agent_id),
                miner_coldkey=coldkey,
                miner_hotkey=hotkey,
                source_sha256=sha,
                stage1_gate_passed=stage1_gate_passed,
                stage1_score=0.82 if stage1_gate_passed else 0.40,
                council_status=council_status,
                recommended_tier="T1" if council_status == "accepted" else None,
                council_votes_json=[],
                recorded_by="popi_council_loop",
                evaluated_at=evaluated_at,
                superseded_at=superseded_at,
                superseded_by="operator" if superseded_at is not None else None,
                superseded_reason=(
                    "superseded for retry" if superseded_at is not None else None
                ),
            )
        )
    return agent_id, evaluation_id


async def _all_grants(
    maker: async_sessionmaker[AsyncSession],
) -> list[UploadCreditGrant]:
    async with maker() as session:
        return list(
            (
                await session.scalars(
                    select(UploadCreditGrant).order_by(
                        UploadCreditGrant.granted_at.asc(),
                        UploadCreditGrant.original_agent_id.asc(),
                    )
                )
            ).all()
        )


async def _spend_credit(
    maker: async_sessionmaker[AsyncSession],
    *,
    original_agent_id: UUID,
    hotkey: str,
    spent_at: datetime,
) -> UUID:
    spent_agent_id = uuid4()
    async with maker() as session, session.begin():
        session.add(
            Agent(
                agent_id=spent_agent_id,
                miner_hotkey=hotkey,
                name=f"spent-{spent_agent_id.hex[:8]}",
                sha256=spent_agent_id.hex * 2,
                status=AgentStatus.SCORED,
                created_at=spent_at,
            )
        )
        await session.flush()
        credit = (
            await session.scalars(
                select(EvaluationPayment).where(
                    EvaluationPayment.credit_for_agent_id == original_agent_id
                )
            )
        ).one()
        credit.agent_id = spent_agent_id
        credit.credit_for_agent_id = None
        credit.miner_hotkey = hotkey
    return spent_agent_id


@pytest.mark.asyncio
async def test_toggle_off_grants_nothing(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    await _seed_submission(
        session_maker,
        hotkey=_ss58("HkOff1"),
        coldkey=_ss58("CkOff1"),
        evaluated_at=_BASE_NOW - timedelta(hours=72),
    )

    loop = SlaAutoCreditLoop(session_maker=session_maker)
    counters = await loop.tick(now=_BASE_NOW)
    assert counters["granted"] == 0
    assert await _all_grants(session_maker) == []
    runtime = loop.runtime()
    assert runtime.enabled is False
    assert runtime.last_skip_reason == "disabled_by_settings"


@pytest.mark.asyncio
async def test_wait_threshold_boundary_and_admin_serialization(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _install(app, session_maker)
    await _configure_sla(session_maker, enabled=True, wait_hours=48)

    # 47h59m: below SLA -> must NOT grant.
    under_id, _ = await _seed_submission(
        session_maker,
        hotkey=_ss58("HkUnder"),
        coldkey=_ss58("CkUnder"),
        evaluated_at=_BASE_NOW - timedelta(hours=47, minutes=59),
    )
    # 48h01m: past SLA -> MUST grant 1 credit.
    over_id, over_eval_id = await _seed_submission(
        session_maker,
        hotkey=_ss58("HkOver"),
        coldkey=_ss58("CkOver"),
        evaluated_at=_BASE_NOW - timedelta(hours=48, minutes=1),
    )

    loop = SlaAutoCreditLoop(session_maker=session_maker)
    counters = await loop.tick(now=_BASE_NOW)
    assert counters == {
        "candidates": 1,
        "granted": 1,
        "skipped_declined": 0,
        "skipped_owner_unspent_credit": 0,
        "skipped_owner_rate_limit": 0,
        "skipped_daily_cap": 0,
        "skipped_refused": 0,
    }

    grants = await _all_grants(session_maker)
    assert len(grants) == 1
    grant = grants[0]
    assert grant.original_agent_id == over_id
    assert grant.original_agent_id != under_id
    assert grant.granted_by == SLA_AUTO_CREDIT_ACTOR
    assert grant.operator_proof == SLA_AUTO_CREDIT_OPERATOR_PROOF
    assert grant.original_amount_rao == 100_000_000
    assert str(over_eval_id) in grant.reason
    assert "48.0h" in grant.reason
    assert ">=48h SLA" in grant.reason

    # Verify backing EvaluationPayment credit row.
    async with session_maker() as session:
        credit = await session.get(
            EvaluationPayment, (grant.block_hash, grant.extrinsic_index)
        )
        assert credit is not None
        assert credit.credit_origin == CREDIT_ORIGIN_OPERATOR_GRANT
        assert credit.amount_rao == 0
        assert credit.credit_for_agent_id == over_id
        assert credit.agent_id is None

    # Verify admin upload-credits endpoint serializes automated_sla_policy cleanly.
    listed = await client.get("/api/v1/admin/upload-credits", headers=_HEADERS)
    assert listed.status_code == 200, listed.text
    items = listed.json()["grants"]
    assert len(items) == 1
    assert items[0]["original_agent_id"] == str(over_id)
    assert items[0]["granted_by"] == SLA_AUTO_CREDIT_ACTOR
    assert items[0]["operator_proof"] == SLA_AUTO_CREDIT_OPERATOR_PROOF
    assert items[0]["state"] == "unspent"


@pytest.mark.asyncio
async def test_minted_revoked_declined_and_superseded_excluded(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    await _configure_sla(session_maker, enabled=True, wait_hours=48)
    old_ts = _BASE_NOW - timedelta(hours=60)

    # 1. Active receipt -> excluded.
    minted_id, _ = await _seed_submission(
        session_maker,
        hotkey=_ss58("HkMinted"),
        coldkey=_ss58("CkMinted"),
        evaluated_at=old_ts,
    )
    # 2. Revoked receipt -> still excluded (was reviewed & decided).
    revoked_id, _ = await _seed_submission(
        session_maker,
        hotkey=_ss58("HkRevoked"),
        coldkey=_ss58("CkRevoked"),
        evaluated_at=old_ts,
    )
    # 3. Whole-submission declined -> excluded.
    declined_id, declined_eval = await _seed_submission(
        session_maker,
        hotkey=_ss58("HkDeclined"),
        coldkey=_ss58("CkDeclined"),
        evaluated_at=old_ts,
    )
    # 4. Feature-level declined -> excluded.
    feat_declined_id, feat_declined_eval = await _seed_submission(
        session_maker,
        hotkey=_ss58("HkFeatDec"),
        coldkey=_ss58("CkFeatDec"),
        evaluated_at=old_ts,
    )
    # 5. Declined then undone -> ELIGIBLE!
    undone_id, undone_eval = await _seed_submission(
        session_maker,
        hotkey=_ss58("HkUndone"),
        coldkey=_ss58("CkUndone"),
        evaluated_at=old_ts,
    )
    # 6. Superseded evaluation -> excluded.
    await _seed_submission(
        session_maker,
        hotkey=_ss58("HkSuper"),
        coldkey=_ss58("CkSuper"),
        evaluated_at=old_ts,
        superseded_at=old_ts + timedelta(hours=1),
    )
    # 7. Not accepted (rejected / needs_human_review) -> excluded.
    await _seed_submission(
        session_maker,
        hotkey=_ss58("HkRejEval"),
        coldkey=_ss58("CkRejEval"),
        evaluated_at=old_ts,
        council_status="rejected",
    )
    await _seed_submission(
        session_maker,
        hotkey=_ss58("HkHuman"),
        coldkey=_ss58("CkHuman"),
        evaluated_at=old_ts,
        council_status="needs_human_review",
    )
    await _seed_submission(
        session_maker,
        hotkey=_ss58("HkGateFail"),
        coldkey=_ss58("CkGateFail"),
        evaluated_at=old_ts,
        stage1_gate_passed=False,
    )

    async with session_maker() as session, session.begin():
        session.add(
            PopiReceipt(
                receipt_id=uuid4(),
                track="agent",
                miner_coldkey=_ss58("CkMinted"),
                miner_hotkey=_ss58("HkMinted"),
                submission_id=str(minted_id),
                source_sha256=minted_id.hex * 2,
                feature_slug="active-feature",
                feature_title="Active feature",
                feature_summary="Already rewarded",
                impact_tier="T1",
                council_verdict_json={"consensus": "unanimous_accept", "votes": []},
                minted_by="operator@example.com",
            )
        )
        session.add(
            PopiReceipt(
                receipt_id=uuid4(),
                track="agent",
                miner_coldkey=_ss58("CkRevoked"),
                miner_hotkey=_ss58("HkRevoked"),
                submission_id=str(revoked_id),
                source_sha256=revoked_id.hex * 2,
                feature_slug="revoked-feature",
                feature_title="Revoked feature",
                feature_summary="Rewarded then revoked",
                impact_tier="T1",
                council_verdict_json={"consensus": "unanimous_accept", "votes": []},
                revoked_at=old_ts + timedelta(hours=5),
                revocation_reason="Revoked after review audit",
                minted_by="operator@example.com",
            )
        )
        session.add(
            PopiRewardDecision(
                evaluation_id=declined_eval,
                track="agent",
                submission_id=str(declined_id),
                feature_slug=None,
                action="decline",
                public_reason="Did not pass impact threshold",
                reason="Declined after impact review",
                operator="operator@example.com",
                operator_proof="verified",
            )
        )
        session.add(
            PopiRewardDecision(
                evaluation_id=feat_declined_eval,
                track="agent",
                submission_id=str(feat_declined_id),
                feature_slug="feature-a",
                action="decline",
                public_reason="Feature did not improve benchmark",
                reason="Feature declined after review",
                operator="operator@example.com",
                operator_proof="verified",
            )
        )
        session.add(
            PopiRewardDecision(
                evaluation_id=undone_eval,
                track="agent",
                submission_id=str(undone_id),
                feature_slug=None,
                action="decline",
                public_reason="Initial decline",
                reason="Initial decline before undo",
                operator="operator@example.com",
                operator_proof="verified",
            )
        )
        await session.flush()
        session.add(
            PopiRewardDecision(
                evaluation_id=undone_eval,
                track="agent",
                submission_id=str(undone_id),
                feature_slug=None,
                action="undo",
                public_reason=None,
                reason="Undoing decline for re-review",
                operator="operator@example.com",
                operator_proof="verified",
            )
        )

    loop = SlaAutoCreditLoop(session_maker=session_maker)
    counters = await loop.tick(now=_BASE_NOW)
    assert counters["granted"] == 1
    assert counters["skipped_declined"] == 2
    grants = await _all_grants(session_maker)
    assert [g.original_agent_id for g in grants] == [undone_id]


@pytest.mark.asyncio
async def test_ineligible_uploads_excluded(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    await _configure_sla(session_maker, enabled=True, wait_hours=48)
    old_ts = _BASE_NOW - timedelta(hours=72)

    # Banned hotkey.
    banned_hk = _ss58("HkBanned")
    await _seed_submission(
        session_maker,
        hotkey=banned_hk,
        coldkey=_ss58("CkBanned"),
        evaluated_at=old_ts,
    )
    async with session_maker() as session, session.begin():
        session.add(BannedHotkey(hotkey=banned_hk, reason="banned in test"))

    # Unpaid submission.
    await _seed_submission(
        session_maker,
        hotkey=_ss58("HkUnpaid"),
        coldkey=_ss58("CkUnpaid"),
        evaluated_at=old_ts,
        paid=False,
    )

    # Free credit-spent upload (amount_rao == 0, credit_origin == 'operator_grant').
    await _seed_submission(
        session_maker,
        hotkey=_ss58("HkFree"),
        coldkey=_ss58("CkFree"),
        evaluated_at=old_ts,
        funded_by_operator_credit=True,
    )

    # Shadow agent.
    await _seed_submission(
        session_maker,
        hotkey=_ss58("HkShadow"),
        coldkey=_ss58("CkShadow"),
        evaluated_at=old_ts,
        shadow=True,
    )

    # Rejected / quarantined agent.
    await _seed_submission(
        session_maker,
        hotkey=_ss58("HkRejected"),
        coldkey=_ss58("CkRejected"),
        evaluated_at=old_ts,
        status=AgentStatus.REJECTED,
    )

    loop = SlaAutoCreditLoop(session_maker=session_maker)
    counters = await loop.tick(now=_BASE_NOW)
    assert counters["candidates"] == 0
    assert counters["granted"] == 0
    assert await _all_grants(session_maker) == []


@pytest.mark.asyncio
async def test_same_coldkey_rate_limit_unspent_guard_and_idempotency(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    await _configure_sla(session_maker, enabled=True, wait_hours=48)
    coldkey = _ss58("CkMulti")
    hk1 = _ss58("HkMulti1")
    hk2 = _ss58("HkMulti2")

    oldest_id, _ = await _seed_submission(
        session_maker,
        hotkey=hk1,
        coldkey=coldkey,
        evaluated_at=_BASE_NOW - timedelta(hours=70),
    )
    second_id, _ = await _seed_submission(
        session_maker,
        hotkey=hk2,
        coldkey=coldkey,
        evaluated_at=_BASE_NOW - timedelta(hours=60),
    )
    third_id, _ = await _seed_submission(
        session_maker,
        hotkey=hk1,
        coldkey=coldkey,
        evaluated_at=_BASE_NOW - timedelta(hours=50),
    )

    loop = SlaAutoCreditLoop(session_maker=session_maker)

    # Tick 1: grants ONLY 1 credit (the oldest submission).
    c1 = await loop.tick(now=_BASE_NOW)
    assert c1["granted"] == 1
    assert c1["skipped_owner_unspent_credit"] == 2
    assert [g.original_agent_id for g in await _all_grants(session_maker)] == [
        oldest_id
    ]

    # Tick 2 immediately after: idempotent (0 new grants).
    c2 = await loop.tick(now=_BASE_NOW + timedelta(minutes=5))
    assert c2["granted"] == 0
    assert c2["skipped_owner_unspent_credit"] == 2

    # Even 10 days later, while the credit is STILL unspent, no second credit!
    c3 = await loop.tick(now=_BASE_NOW + timedelta(days=10))
    assert c3["granted"] == 0
    assert c3["skipped_owner_unspent_credit"] == 2

    # Spend the first credit right away (1h after grant): still blocked by 48h window!
    await _spend_credit(
        session_maker,
        original_agent_id=oldest_id,
        hotkey=hk2,
        spent_at=_BASE_NOW + timedelta(hours=1),
    )
    c4 = await loop.tick(now=_BASE_NOW + timedelta(hours=2))
    assert c4["granted"] == 0
    assert c4["skipped_owner_unspent_credit"] == 0
    assert c4["skipped_owner_rate_limit"] == 2

    # After 48h + 1m cooldown AND with 0 unspent credits, the next-oldest paid
    # submission still waiting >48h gets 1 credit (third still blocked).
    c5 = await loop.tick(now=_BASE_NOW + timedelta(hours=48, minutes=1))
    assert c5["granted"] == 1
    assert c5["skipped_owner_unspent_credit"] == 1
    assert [g.original_agent_id for g in await _all_grants(session_maker)] == [
        oldest_id,
        second_id,
    ]
    assert third_id not in {
        g.original_agent_id for g in await _all_grants(session_maker)
    }


@pytest.mark.asyncio
async def test_manual_operator_credit_prevents_double_grant(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    await _configure_sla(session_maker, enabled=True, wait_hours=48)
    coldkey = _ss58("CkManual")
    hotkey = _ss58("HkManual")

    a1, _ = await _seed_submission(
        session_maker,
        hotkey=hotkey,
        coldkey=coldkey,
        evaluated_at=_BASE_NOW - timedelta(hours=72),
    )
    a2, _ = await _seed_submission(
        session_maker,
        hotkey=hotkey,
        coldkey=coldkey,
        evaluated_at=_BASE_NOW - timedelta(hours=60),
    )

    # Operator manually grants a credit for a1 (e.g. 2027-01-01 manual batch).
    manual_at = _BASE_NOW - timedelta(hours=2)
    async with session_maker() as session, session.begin():
        await grant_upload_credit(
            session,
            agent_id=a1,
            reason="Manual >48h SLA credit approved by subnet owner",
            granted_by="peyton@heyditto.ai",
            operator_proof="verified",
            now=manual_at,
        )

    loop = SlaAutoCreditLoop(session_maker=session_maker)
    # While manual credit is unspent, a2 must NOT receive an automated credit.
    c1 = await loop.tick(now=_BASE_NOW)
    assert c1["granted"] == 0
    assert c1["skipped_owner_unspent_credit"] == 1

    # Even if miner spends the manual credit immediately, a2 is STILL blocked
    # within the 48h window from the manual grant.
    await _spend_credit(
        session_maker,
        original_agent_id=a1,
        hotkey=hotkey,
        spent_at=_BASE_NOW,
    )
    c2 = await loop.tick(now=_BASE_NOW + timedelta(hours=1))
    assert c2["granted"] == 0
    assert c2["skipped_owner_rate_limit"] == 1

    # Meanwhile, a different owner whose only manual grant was 100 days ago
    # (already expired) IS eligible for an automated SLA credit on a new wait.
    old_ck = _ss58("CkOldManual")
    old_hk = _ss58("HkOldManual")
    ancient_id, _ = await _seed_submission(
        session_maker,
        hotkey=old_hk,
        coldkey=old_ck,
        evaluated_at=_BASE_NOW - timedelta(days=110),
    )
    async with session_maker() as session, session.begin():
        await grant_upload_credit(
            session,
            agent_id=ancient_id,
            reason="Historical operator grant from long ago",
            granted_by="peyton@heyditto.ai",
            operator_proof="verified",
            now=_BASE_NOW - timedelta(days=100),
        )
    fresh_wait_id, _ = await _seed_submission(
        session_maker,
        hotkey=old_hk,
        coldkey=old_ck,
        evaluated_at=_BASE_NOW - timedelta(hours=55),
    )

    c3 = await loop.tick(now=_BASE_NOW + timedelta(hours=2))
    assert c3["granted"] == 1
    sla_grants = [
        g
        for g in await _all_grants(session_maker)
        if g.granted_by == SLA_AUTO_CREDIT_ACTOR
    ]
    assert [g.original_agent_id for g in sla_grants] == [fresh_wait_id]
    assert a2 not in {g.original_agent_id for g in sla_grants}


@pytest.mark.asyncio
async def test_daily_cap_enforced_and_rolling_window_recovers(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    await _configure_sla(session_maker, enabled=True, wait_hours=48, daily_cap=2)

    # One unrelated manual operator grant in the last 24h must NOT reduce the
    # automated daily cap budget.
    manual_id, _ = await _seed_submission(
        session_maker,
        hotkey=_ss58("HkManCap"),
        coldkey=_ss58("CkManCap"),
        evaluated_at=_BASE_NOW - timedelta(hours=90),
    )
    async with session_maker() as session, session.begin():
        await grant_upload_credit(
            session,
            agent_id=manual_id,
            reason="Manual operator credit unrelated to daily cap",
            granted_by="operator@example.com",
            operator_proof="verified",
            now=_BASE_NOW - timedelta(hours=1),
        )

    ids: list[UUID] = []
    for idx in range(4):
        aid, _ = await _seed_submission(
            session_maker,
            hotkey=_ss58(f"HkCap{idx}"),
            coldkey=_ss58(f"CkCap{idx}"),
            evaluated_at=_BASE_NOW - timedelta(hours=80 - idx * 5),
        )
        ids.append(aid)

    loop = SlaAutoCreditLoop(session_maker=session_maker)

    # Tick 1: grants the 2 oldest, caps the remaining 2.
    c1 = await loop.tick(now=_BASE_NOW)
    assert c1["granted"] == 2
    assert c1["skipped_daily_cap"] == 2
    assert loop.runtime().last_skip_reason == "daily_cap_reached"

    sla_grants = [
        g
        for g in await _all_grants(session_maker)
        if g.granted_by == SLA_AUTO_CREDIT_ACTOR
    ]
    assert {g.original_agent_id for g in sla_grants} == set(ids[:2])

    # Tick 2 within 24h: immediately hits daily cap without granting any.
    c2 = await loop.tick(now=_BASE_NOW + timedelta(hours=12))
    assert c2["granted"] == 0
    assert loop.runtime().last_skip_reason == "daily_cap_reached"

    # Tick 3 past 24h rolling window: remaining 2 are granted.
    c3 = await loop.tick(now=_BASE_NOW + timedelta(hours=24, minutes=1))
    assert c3["granted"] == 2
    assert c3["skipped_daily_cap"] == 0
    assert loop.runtime().last_skip_reason is None

    sla_grants_after = [
        g
        for g in await _all_grants(session_maker)
        if g.granted_by == SLA_AUTO_CREDIT_ACTOR
    ]
    assert {g.original_agent_id for g in sla_grants_after} == set(ids)


@pytest.mark.asyncio
async def test_advisory_lock_skips_when_busy(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    await _configure_sla(session_maker, enabled=True, wait_hours=48)
    await _seed_submission(
        session_maker,
        hotkey=_ss58("HkLock"),
        coldkey=_ss58("CkLock"),
        evaluated_at=_BASE_NOW - timedelta(hours=72),
    )

    loop = SlaAutoCreditLoop(session_maker=session_maker)
    async with session_maker() as holder, holder.begin():
        await holder.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": SLA_AUTO_CREDIT_LOCK_KEY},
        )
        counters = await loop.tick(now=_BASE_NOW)
        assert counters["granted"] == 0
        assert loop.runtime().last_skip_reason == "lock_busy"

    # After lock releases, sweep succeeds cleanly.
    counters_after = await loop.tick(now=_BASE_NOW)
    assert counters_after["granted"] == 1


@pytest.mark.asyncio
async def test_settings_preservation_and_status_observability(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _install(app, session_maker)
    loop = SlaAutoCreditLoop(session_maker=session_maker)
    app.state.sla_auto_credit_loop = loop

    # Enable policy via PUT /api/v1/admin/popi/settings.
    base_settings = PopiSettingsValues(
        mode="enforce",
        sla_auto_credit_enabled=True,
        sla_auto_credit_wait_hours=36,
        sla_auto_credit_daily_cap=10,
    ).model_dump(mode="json")
    put_resp = await client.put(
        "/api/v1/admin/popi/settings",
        headers=_HEADERS,
        json={
            "expected_version": 0,
            "settings": base_settings,
            "actor": "peyton@heyditto.ai",
            "reason": "Enable automated SLA upload-credit policy",
            "confirmation": "APPLY POPI ENFORCE",
        },
    )
    assert put_resp.status_code == 200, put_resp.text
    put_body = put_resp.json()
    assert put_body["settings"]["sla_auto_credit_enabled"] is True
    assert put_body["settings"]["sla_auto_credit_wait_hours"] == 36
    assert put_body["settings"]["sla_auto_credit_daily_cap"] == 10

    # Legacy client omitting sla_auto_credit_* fields must NOT reset them!
    legacy_settings = dict(base_settings)
    legacy_settings.pop("sla_auto_credit_enabled")
    legacy_settings.pop("sla_auto_credit_wait_hours")
    legacy_settings.pop("sla_auto_credit_daily_cap")
    legacy_resp = await client.put(
        "/api/v1/admin/popi/settings",
        headers=_HEADERS,
        json={
            "expected_version": 1,
            "settings": legacy_settings,
            "actor": "legacy-client@heyditto.ai",
            "reason": "Update unrelated setting from older client",
            "confirmation": "APPLY POPI ENFORCE",
        },
    )
    assert legacy_resp.status_code == 200, legacy_resp.text
    preserved = legacy_resp.json()["settings"]
    assert preserved["sla_auto_credit_enabled"] is True
    assert preserved["sla_auto_credit_wait_hours"] == 36
    assert preserved["sla_auto_credit_daily_cap"] == 10

    # Trigger one grant at current wall-clock time so status reflects granted_last_24h.
    now = datetime.now(UTC)
    await _seed_submission(
        session_maker,
        hotkey=_ss58("HkStatus"),
        coldkey=_ss58("CkStatus"),
        evaluated_at=now - timedelta(hours=40),
    )
    counters = await loop.tick(now=now)
    assert counters["granted"] == 1

    status_resp = await client.get("/api/v1/admin/popi/status", headers=_HEADERS)
    assert status_resp.status_code == 200, status_resp.text
    status_body = status_resp.json()
    sla_rt = status_body["sla_auto_credit_loop"]
    assert sla_rt is not None
    assert sla_rt["enabled"] is True
    assert sla_rt["wait_hours"] == 36
    assert sla_rt["daily_cap"] == 10
    assert sla_rt["granted_last_24h"] == 1
    assert sla_rt["last_tick_counters"]["granted"] == 1


@pytest.mark.asyncio
async def test_migration_downgrade_refuses_when_sla_grants_exist(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    try:
        # With no automated SLA grants, downgrade & re-upgrade run cleanly.
        down = alembic("downgrade", "4b8d2f1a9c03")
        assert down.returncode == 0, down.stderr
        up = alembic("upgrade", "e8f3c1a4b902")
        assert up.returncode == 0, up.stderr

        # Once an automated SLA grant exists, downgrade refuses safely.
        await _configure_sla(session_maker, enabled=True, wait_hours=48)
        await _seed_submission(
            session_maker,
            hotkey=_ss58("HkMig"),
            coldkey=_ss58("CkMig"),
            evaluated_at=_BASE_NOW - timedelta(hours=60),
        )
        loop = SlaAutoCreditLoop(session_maker=session_maker)
        assert (await loop.tick(now=_BASE_NOW))["granted"] == 1

        refused = alembic("downgrade", "4b8d2f1a9c03")
        assert refused.returncode != 0
        assert "nothing was changed" in refused.stderr, refused.stderr

        async with session_maker() as session:
            count = await session.scalar(
                select(func.count()).select_from(UploadCreditGrant)
            )
            assert count == 1
    finally:
        restored = alembic("upgrade", "head")
        assert restored.returncode == 0, restored.stderr
