"""Tests for SN118 Proof of Product Improvement (PoPI / PoBI) math, council, and API."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_models.agent_status import AgentStatus
from ditto.api_models.popi import (
    PopiCouncilVote,
    PopiEvaluationRecordRequest,
    PopiSettingsValues,
    popi_settings_confirmation,
)
from ditto.api_server import popi as popi_lane
from ditto.api_server import popi_economics
from ditto.api_server.dependencies import get_session
from ditto.db.models import Agent, GeneratorSubmission, PopiEvaluation, PopiReceipt

ADMIN_TOKEN = "test-popi-admin-token-at-least-32-chars"
ADMIN_HEADERS = {"Authorization": f"Bearer {ADMIN_TOKEN}"}
SHA_A = "a" * 64
SHA_B = "b" * 64
SHA_C = "c" * 64
ATT_A = sha256(b"merge-a").hexdigest()
ATT_B = sha256(b"merge-b").hexdigest()


def _make_vote(
    family: str,
    verdict: str,
    tier: str | None = "T2",
) -> PopiCouncilVote:
    return PopiCouncilVote(
        model_family=family,
        model_id=f"{family}-pro-v1",
        verdict=verdict,  # type: ignore[arg-type]
        novelty=4 if verdict == "accept" else 2,
        generalizability=4 if verdict == "accept" else 2,
        product_fit=5 if verdict == "accept" else 1,
        impact_tier=tier if verdict == "accept" else None,  # type: ignore[arg-type]
        rationale="Sanitized public rubric finding.",
    )


def _make_receipt(
    *,
    hotkey: str,
    coldkey: str,
    track: str = "agent",
    tier: str = "T2",
    shipped_at: datetime,
    revoked_at: datetime | None = None,
    slug: str = "feat-a",
) -> PopiReceipt:
    return PopiReceipt(
        receipt_id=uuid4(),
        track=track,
        miner_coldkey=coldkey,
        miner_hotkey=hotkey,
        submission_id=str(uuid4()),
        source_sha256=SHA_A,
        feature_slug=slug,
        feature_title="Feature Title",
        feature_summary="Public summary.",
        impact_tier=tier,
        blog_post_url="https://heyditto.ai/blog/feat-a",
        private_merge_attestation_sha=ATT_A,
        council_verdict_json={"consensus": "unanimous_accept", "votes": []},
        shipped_at=shipped_at,
        taper_started_at=shipped_at,
        version=1,
        revoked_at=revoked_at,
        minted_by="peyton@heyditto.ai",
        created_at=shipped_at,
    )


# ---------------------------------------------------------------------------
# Pure math & Sybil-resistance unit tests
# ---------------------------------------------------------------------------


def test_taper_curves_power_law_and_exponential() -> None:
    s_power = PopiSettingsValues(
        taper_curve="power_law", taper_tau_days=30.0, taper_power_p=1.5
    )
    assert popi_lane.compute_taper(0.0, s_power) == pytest.approx(1.0)
    assert popi_lane.compute_taper(-5.0, s_power) == pytest.approx(1.0)
    # Day 30: 1 / (1 + 1)^1.5 = 2^-1.5 ~= 0.353553
    assert popi_lane.compute_taper(30.0, s_power) == pytest.approx(2.0**-1.5)

    s_exp = PopiSettingsValues(taper_curve="exponential", taper_half_life_days=45.0)
    assert popi_lane.compute_taper(0.0, s_exp) == pytest.approx(1.0)
    assert popi_lane.compute_taper(45.0, s_exp) == pytest.approx(0.5)
    assert popi_lane.compute_taper(90.0, s_exp) == pytest.approx(0.25)


def test_sybil_resistance_linear_additive_sum() -> None:
    """Splitting receipts across multiple hotkeys gives ZERO Sybil advantage."""
    now = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
    settings = PopiSettingsValues()
    other = _make_receipt(
        hotkey="hk_other",
        coldkey="ck_other",
        tier="T2",
        shipped_at=now - timedelta(days=10),
        slug="other-feat",
    )

    # Scenario 1: Miner holds both receipts under one hotkey
    r1_single = _make_receipt(
        hotkey="hk_miner",
        coldkey="ck_miner",
        tier="T1",
        shipped_at=now - timedelta(days=5),
        slug="f1",
    )
    r2_single = _make_receipt(
        hotkey="hk_miner",
        coldkey="ck_miner",
        tier="T3",
        shipped_at=now - timedelta(days=20),
        slug="f2",
    )
    w_single = popi_lane.compute_popi_weights(
        receipts=[other, r1_single, r2_single],
        gate_evaluations=[],
        settings=settings,
        as_of=now,
    ).weights

    # Scenario 2: Miner splits receipts across two Sybil hotkeys
    r1_sybil = _make_receipt(
        hotkey="hk_sybil_1",
        coldkey="ck_sybil_1",
        tier="T1",
        shipped_at=now - timedelta(days=5),
        slug="f1",
    )
    r2_sybil = _make_receipt(
        hotkey="hk_sybil_2",
        coldkey="ck_sybil_2",
        tier="T3",
        shipped_at=now - timedelta(days=20),
        slug="f2",
    )
    w_sybil = popi_lane.compute_popi_weights(
        receipts=[other, r1_sybil, r2_sybil],
        gate_evaluations=[],
        settings=settings,
        as_of=now,
    ).weights

    assert w_single["hk_miner"] == pytest.approx(
        w_sybil["hk_sybil_1"] + w_sybil["hk_sybil_2"]
    )
    assert w_single["hk_other"] == pytest.approx(w_sybil["hk_other"])


def test_four_bucket_allocation_and_gate_window() -> None:
    now = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
    settings = PopiSettingsValues(
        agent_popi_share_bps=6400,
        generator_pobi_share_bps=1600,
        security_popi_share_bps=800,
        gate_slice_share_bps=1200,
        agent_target_active_credits=3.0,
        generator_target_active_credits=1.0,
        security_target_active_credits=3.0,
        gate_target_active_submissions=1,
        gate_window_days=14,
    )
    agent_r = _make_receipt(
        hotkey="hk_agent", coldkey="ck_a", track="agent", tier="T2", shipped_at=now
    )
    gen_r = _make_receipt(
        hotkey="hk_gen", coldkey="ck_g", track="generator", tier="T1", shipped_at=now
    )
    sec_r = _make_receipt(
        hotkey="hk_sec",
        coldkey="ck_sec",
        track="mac_runner_security",
        tier="T2",
        shipped_at=now,
        slug="sec-hardening",
    )
    revoked_r = _make_receipt(
        hotkey="hk_revoked",
        coldkey="ck_r",
        track="agent",
        tier="T3",
        shipped_at=now,
        revoked_at=now,
    )
    gate_ok = PopiEvaluation(
        evaluation_id=uuid4(),
        track="agent",
        submission_id="sub-1",
        miner_coldkey="ck_small",
        miner_hotkey="hk_small",
        source_sha256=SHA_B,
        stage1_gate_passed=True,
        stage1_score=0.81,
        council_status="gate_only",
        recommended_tier=None,
        council_votes_json=[],
        rejection_code=None,
        public_rationale=None,
        cited_blog_url=None,
        cited_submission_id=None,
        gate_slice_eligible=True,
        recorded_by="admin",
        evaluated_at=now - timedelta(days=3),
    )
    # Expired outside 14-day window -> excluded
    gate_old = PopiEvaluation(
        evaluation_id=uuid4(),
        track="agent",
        submission_id="sub-old",
        miner_coldkey="ck_old",
        miner_hotkey="hk_old",
        source_sha256=SHA_C,
        stage1_gate_passed=True,
        stage1_score=0.80,
        council_status="gate_only",
        recommended_tier=None,
        council_votes_json=[],
        rejection_code=None,
        public_rationale=None,
        cited_blog_url=None,
        cited_submission_id=None,
        gate_slice_eligible=True,
        recorded_by="admin",
        evaluated_at=now - timedelta(days=20),
    )
    # Overfit rejection -> excluded even if gate_slice_eligible was True
    gate_overfit = PopiEvaluation(
        evaluation_id=uuid4(),
        track="agent",
        submission_id="sub-overfit",
        miner_coldkey="ck_overfit",
        miner_hotkey="hk_overfit",
        source_sha256=SHA_C,
        stage1_gate_passed=True,
        stage1_score=0.80,
        council_status="rejected",
        recommended_tier=None,
        council_votes_json=[],
        rejection_code="OVERFIT_OR_BENCH_SPECIFIC",
        public_rationale="Regex table.",
        cited_blog_url=None,
        cited_submission_id=None,
        gate_slice_eligible=True,
        recorded_by="admin",
        evaluated_at=now - timedelta(days=1),
    )

    comp = popi_lane.compute_popi_weights(
        receipts=[agent_r, gen_r, sec_r, revoked_r],
        gate_evaluations=[gate_ok, gate_old, gate_overfit],
        settings=settings,
        as_of=now,
    )
    assert comp.weights["hk_agent"] == pytest.approx(0.64)
    assert comp.weights["hk_gen"] == pytest.approx(0.16)
    assert comp.weights["hk_sec"] == pytest.approx(0.08)
    assert comp.weights["hk_small"] == pytest.approx(0.12)
    rows_by_hk = {r.miner_hotkey: r for r in comp.rows}
    assert rows_by_hk["hk_sec"].security_popi_weight == pytest.approx(0.08)
    assert rows_by_hk["hk_sec"].agent_popi_weight == pytest.approx(0.0)
    assert rows_by_hk["hk_sec"].active_security_receipts == 1
    assert rows_by_hk["hk_agent"].security_popi_weight == pytest.approx(0.0)
    assert comp.effective_bucket_shares["security_popi"] == pytest.approx(0.08)
    assert comp.burn_fraction == pytest.approx(0.0)
    assert comp.effective_burn_bps == 0
    assert "hk_revoked" not in comp.weights
    assert "hk_old" not in comp.weights
    assert "hk_overfit" not in comp.weights


def _make_gate_eval(
    *,
    submission_id: str,
    coldkey: str,
    hotkey: str,
    evaluated_at: datetime,
    track: str = "agent",
    rejection_code: str | None = None,
) -> PopiEvaluation:
    return PopiEvaluation(
        evaluation_id=uuid4(),
        track=track,
        submission_id=submission_id,
        miner_coldkey=coldkey,
        miner_hotkey=hotkey,
        source_sha256=SHA_B,
        stage1_gate_passed=True,
        stage1_score=0.82,
        council_status="rejected" if rejection_code else "gate_only",
        recommended_tier=None,
        council_votes_json=[],
        rejection_code=rejection_code,
        public_rationale=None,
        cited_blog_url=None,
        cited_submission_id=None,
        gate_slice_eligible=True,
        recorded_by="admin",
        evaluated_at=evaluated_at,
    )


def test_gate_slice_pays_one_slot_per_owner() -> None:
    """More uploads, hotkeys, or tracks never buy an owner a second gate slot."""
    now = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)
    settings = PopiSettingsValues(gate_target_active_submissions=2)
    farmer = [
        _make_gate_eval(
            submission_id=f"farm-{i}",
            coldkey="ck_farmer",
            hotkey=f"hk_farmer_{i % 2}",
            track="generator" if i == 0 else "agent",
            evaluated_at=now - timedelta(hours=10 - i),
        )
        for i in range(4)
    ]
    honest = _make_gate_eval(
        submission_id="honest",
        coldkey="ck_honest",
        hotkey="hk_honest",
        evaluated_at=now - timedelta(days=2),
    )

    comp = popi_lane.compute_popi_weights(
        receipts=[], gate_evaluations=[*farmer, honest], settings=settings, as_of=now
    )

    # The slot follows the newest qualifying submission (farm-3 -> hk_farmer_1).
    assert comp.weights == pytest.approx({"hk_farmer_1": 0.06, "hk_honest": 0.06})
    assert comp.bucket_utilization["gate_slice"].active_load == pytest.approx(2.0)
    rows = {r.miner_hotkey: r for r in comp.rows}
    assert rows["hk_farmer_1"].gate_slice_submissions == 1

    # Row order (including a timestamp tie) must not change who is paid.
    tie = _make_gate_eval(
        submission_id="farm-0-tie",
        coldkey="ck_farmer",
        hotkey="hk_farmer_0",
        evaluated_at=farmer[-1].evaluated_at,
    )
    forward = popi_lane.compute_popi_weights(
        receipts=[],
        gate_evaluations=[*farmer, tie, honest],
        settings=settings,
        as_of=now,
    )
    backward = popi_lane.compute_popi_weights(
        receipts=[],
        gate_evaluations=[honest, tie, *reversed(farmer)],
        settings=settings,
        as_of=now,
    )
    assert forward.weights == backward.weights


@pytest.mark.parametrize("code", ["ALREADY_SHIPPED_IN_PRODUCT", "NO_MATERIAL_NOVELTY"])
def test_gate_slice_excludes_known_work(code: str) -> None:
    """Rows stored as eligible before the rule changed also stop earning."""
    now = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)
    settings = PopiSettingsValues(gate_target_active_submissions=1)
    novel = _make_gate_eval(
        submission_id="novel",
        coldkey="ck_owner",
        hotkey="hk_novel",
        evaluated_at=now - timedelta(days=1),
    )
    # A newer known-work rejection must not displace the owner's novel slot.
    known_same_owner = _make_gate_eval(
        submission_id="known-1",
        coldkey="ck_owner",
        hotkey="hk_known",
        evaluated_at=now,
        rejection_code=code,
    )
    known_other_owner = _make_gate_eval(
        submission_id="known-2",
        coldkey="ck_other",
        hotkey="hk_other",
        evaluated_at=now,
        rejection_code=code,
    )

    comp = popi_lane.compute_popi_weights(
        receipts=[],
        gate_evaluations=[novel, known_same_owner, known_other_owner],
        settings=settings,
        as_of=now,
    )

    assert comp.weights == pytest.approx({"hk_novel": 0.12})


def test_gate_slice_excludes_mac_runner_security_even_if_stored_eligible() -> None:
    """Legacy mac_runner_security rows stored eligible still earn no gate slot."""
    now = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
    settings = PopiSettingsValues(
        agent_popi_share_bps=6400,
        generator_pobi_share_bps=1600,
        security_popi_share_bps=800,
        gate_slice_share_bps=1200,
        security_target_active_credits=3.0,
        gate_target_active_submissions=2,
        gate_window_days=14,
    )
    agent_owner = _make_gate_eval(
        submission_id="agent-sub-1",
        coldkey="ck_agent_owner",
        hotkey="hk_agent_owner",
        track="agent",
        evaluated_at=now - timedelta(days=2),
    )
    gen_owner = _make_gate_eval(
        submission_id="gen-sub-1",
        coldkey="ck_gen_owner",
        hotkey="hk_gen_owner",
        track="generator",
        evaluated_at=now - timedelta(days=1),
    )
    # Newer security eval by the same owner must not displace their agent gate slot.
    sec_same_owner = _make_gate_eval(
        submission_id="sec-sub-same",
        coldkey="ck_agent_owner",
        hotkey="hk_sec_alt",
        track="mac_runner_security",
        evaluated_at=now,
    )
    # Standalone security reporter with gate_slice_eligible=True and a minted receipt.
    sec_other_owner = _make_gate_eval(
        submission_id="sec-sub-other",
        coldkey="ck_sec_reporter",
        hotkey="hk_sec_reporter",
        track="mac_runner_security",
        evaluated_at=now,
    )
    sec_receipt = _make_receipt(
        hotkey="hk_sec_reporter",
        coldkey="ck_sec_reporter",
        track="mac_runner_security",
        tier="T2",
        shipped_at=now,
        slug="sec-fix-existing",
    )

    comp = popi_lane.compute_popi_weights(
        receipts=[sec_receipt],
        gate_evaluations=[agent_owner, gen_owner, sec_same_owner, sec_other_owner],
        settings=settings,
        as_of=now,
    )

    assert comp.bucket_utilization["gate_slice"].active_load == pytest.approx(2.0)
    assert comp.bucket_utilization["gate_slice"].utilization == pytest.approx(1.0)
    assert comp.weights["hk_agent_owner"] == pytest.approx(0.06)
    assert comp.weights["hk_gen_owner"] == pytest.approx(0.06)
    assert comp.weights["hk_sec_reporter"] == pytest.approx(0.08)
    assert "hk_sec_alt" not in comp.weights

    rows = {r.miner_hotkey: r for r in comp.rows}
    assert rows["hk_agent_owner"].gate_slice_submissions == 1
    assert rows["hk_gen_owner"].gate_slice_submissions == 1
    assert rows["hk_sec_reporter"].gate_slice_submissions == 0
    assert rows["hk_sec_reporter"].gate_slice_weight == pytest.approx(0.0)
    assert rows["hk_sec_reporter"].security_popi_weight == pytest.approx(0.08)
    assert rows["hk_sec_reporter"].active_security_receipts == 1


def test_dynamic_innovation_scaled_burn_math() -> None:
    """Under-utilized innovation capacity burns automatically instead of overpaying."""
    now = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
    # defaults: agent=6400/10.0, gen=1600/4.0, sec=800/4.0, gate=1200/5, min_burn=0
    settings = PopiSettingsValues()

    # 1. Zero receipts & zero gate passes -> 100% burn
    empty = popi_lane.compute_popi_weights(
        receipts=[], gate_evaluations=[], settings=settings, as_of=now
    )
    assert empty.weights == {}
    assert empty.burn_fraction == pytest.approx(1.0)
    assert empty.effective_burn_bps == 10_000
    assert empty.bucket_utilization["agent_popi"].utilization == 0.0
    assert empty.bucket_utilization["agent_popi"].burned_bps == 6400
    assert empty.bucket_utilization["generator_pobi"].burned_bps == 1600
    assert empty.bucket_utilization["security_popi"].burned_bps == 800
    assert empty.bucket_utilization["gate_slice"].burned_bps == 1200

    # 2. Single fresh T1 agent receipt (1.0/10.0 = 10% util) -> 90% of Agent burns
    one_t1 = _make_receipt(
        hotkey="hk_t1", coldkey="ck_t1", track="agent", tier="T1", shipped_at=now
    )
    low = popi_lane.compute_popi_weights(
        receipts=[one_t1], gate_evaluations=[], settings=settings, as_of=now
    )
    assert low.bucket_utilization["agent_popi"].active_load == pytest.approx(1.0)
    assert low.bucket_utilization["agent_popi"].target == pytest.approx(10.0)
    assert low.bucket_utilization["agent_popi"].utilization == pytest.approx(0.1)
    assert low.bucket_utilization["agent_popi"].paid_bps == 640
    assert low.bucket_utilization["agent_popi"].burned_bps == 5760
    assert low.weights["hk_t1"] == pytest.approx(0.064)
    assert low.burn_fraction == pytest.approx(0.936)
    assert low.effective_burn_bps == 9360

    # 3. Full utilization across all 4 buckets -> 0% under-utilization burn
    full_receipts = [
        _make_receipt(
            hotkey="hk_a1",
            coldkey="ck_a1",
            track="agent",
            tier="T3",
            shipped_at=now,
            slug="a1",
        ),
        _make_receipt(
            hotkey="hk_a2",
            coldkey="ck_a2",
            track="agent",
            tier="T2",
            shipped_at=now,
            slug="a2",
        ),  # 8 + 3 = 11 >= 10
        _make_receipt(
            hotkey="hk_g1",
            coldkey="ck_g1",
            track="generator",
            tier="T3",
            shipped_at=now,
            slug="g1",
        ),  # 8 >= 4
        _make_receipt(
            hotkey="hk_sec1",
            coldkey="ck_sec1",
            track="mac_runner_security",
            tier="T3",
            shipped_at=now,
            slug="sec1",
        ),  # 8 >= 4
    ]
    full_gates = [
        PopiEvaluation(
            evaluation_id=uuid4(),
            track="agent",
            submission_id=f"sub-gate-{i}",
            miner_coldkey=f"ck_s{i}",
            miner_hotkey=f"hk_s{i}",
            source_sha256=SHA_B,
            stage1_gate_passed=True,
            stage1_score=0.82,
            council_status="gate_only",
            recommended_tier=None,
            council_votes_json=[],
            rejection_code=None,
            public_rationale=None,
            cited_blog_url=None,
            cited_submission_id=None,
            gate_slice_eligible=True,
            recorded_by="admin",
            evaluated_at=now - timedelta(days=1),
        )
        for i in range(5)
    ]
    full = popi_lane.compute_popi_weights(
        receipts=full_receipts,
        gate_evaluations=full_gates,
        settings=settings,
        as_of=now,
    )
    assert full.burn_fraction == pytest.approx(0.0)
    assert full.effective_burn_bps == 0
    assert sum(full.weights.values()) == pytest.approx(1.0)
    assert full.bucket_utilization["agent_popi"].utilization == pytest.approx(1.0)
    assert full.bucket_utilization["generator_pobi"].utilization == pytest.approx(1.0)
    assert full.bucket_utilization["security_popi"].utilization == pytest.approx(1.0)
    assert full.bucket_utilization["gate_slice"].utilization == pytest.approx(1.0)

    # 4. Full utilization with min_burn_bps = 2000 -> exactly 20% baseline burn
    floor_settings = PopiSettingsValues(min_burn_bps=2000)
    floored = popi_lane.compute_popi_weights(
        receipts=full_receipts,
        gate_evaluations=full_gates,
        settings=floor_settings,
        as_of=now,
    )
    assert floored.burn_fraction == pytest.approx(0.2)
    assert floored.effective_burn_bps == 2000
    assert sum(floored.weights.values()) == pytest.approx(0.8)
    assert floored.bucket_utilization["agent_popi"].paid_bps == 5120
    assert floored.bucket_utilization["agent_popi"].burned_bps == 1280
    assert floored.bucket_utilization["security_popi"].paid_bps == 640
    assert floored.bucket_utilization["security_popi"].burned_bps == 160


def test_council_consensus_rules() -> None:
    # Unanimous accept -> conservative lower-median tier (min of T2 and T3 = T2)
    status, tier = popi_lane.resolve_council_consensus(
        stage1_gate_passed=True,
        votes=[
            _make_vote("gemini", "accept", "T3"),
            _make_vote("openai", "accept", "T2"),
        ],
    )
    assert (status, tier) == ("accepted", "T2")

    # Unanimous reject -> rejected
    status, tier = popi_lane.resolve_council_consensus(
        stage1_gate_passed=True,
        votes=[_make_vote("gemini", "reject"), _make_vote("openai", "reject")],
    )
    assert (status, tier) == ("rejected", None)

    # 2-vote split -> needs_tiebreaker
    status, tier = popi_lane.resolve_council_consensus(
        stage1_gate_passed=True,
        votes=[_make_vote("gemini", "accept", "T2"), _make_vote("openai", "reject")],
    )
    assert (status, tier) == ("needs_tiebreaker", None)

    # 3-vote tiebreaker accept -> accepted
    status, tier = popi_lane.resolve_council_consensus(
        stage1_gate_passed=True,
        votes=[
            _make_vote("gemini", "accept", "T2"),
            _make_vote("openai", "reject"),
            _make_vote("anthropic", "accept", "T1"),
        ],
    )
    assert (status, tier) == ("accepted", "T1")

    # Stage-1 gate fail -> rejected
    status, tier = popi_lane.resolve_council_consensus(
        stage1_gate_passed=False, votes=[]
    )
    assert (status, tier) == ("rejected", None)


# ---------------------------------------------------------------------------
# End-to-end Postgres + FastAPI integration tests
# ---------------------------------------------------------------------------


@pytest.fixture
def popi_client(
    app: FastAPI,
    client: AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> AsyncClient:
    app.state.config = replace(app.state.config, admin_api_token=ADMIN_TOKEN)
    app.state.session_maker = session_maker

    async def _session() -> AsyncIterator[AsyncSession]:
        async with session_maker() as session:
            yield session

    app.dependency_overrides[get_session] = _session
    return client


@pytest.mark.asyncio
async def test_popi_end_to_end_lifecycle(
    popi_client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    client = popi_client
    if True:
        # 1. Default state is off, envelope is None (legacy wire unchanged)
        async with session_maker() as s:
            assert await popi_lane.build_weight_envelope(s) is None

        st = await client.get("/api/v1/admin/popi/status", headers=ADMIN_HEADERS)
        assert st.status_code == 200
        body = st.json()
        assert body["settings_view"]["version"] == 0
        assert body["settings_view"]["settings"]["mode"] == "off"

        # 2. Wrong confirmation rejected with 400
        bad_conf = await client.put(
            "/api/v1/admin/popi/settings",
            headers=ADMIN_HEADERS,
            json={
                "expected_version": 0,
                "settings": {"mode": "shadow", "disable_continual_retests": True},
                "reason": "Phase 1 cost cut + shadow mode",
                "actor": "peyton@heyditto.ai",
                "confirmation": "WRONG PHRASE",
            },
        )
        assert bad_conf.status_code == 400

        # 3. Valid CAS update to shadow + Phase 1 cost cuts
        ok_set = await client.put(
            "/api/v1/admin/popi/settings",
            headers=ADMIN_HEADERS,
            json={
                "expected_version": 0,
                "settings": {
                    "mode": "shadow",
                    "disable_continual_retests": True,
                    "disable_dueling_seasons": True,
                    "disable_top5_confirmations": True,
                    "single_pass_generator_gate": True,
                },
                "reason": "Phase 1 cost cut + shadow mode",
                "actor": "peyton@heyditto.ai",
                "confirmation": popi_settings_confirmation("shadow"),
            },
        )
        assert ok_set.status_code == 200
        assert ok_set.json()["version"] == 1
        assert ok_set.json()["settings"]["mode"] == "shadow"
        assert ok_set.json()["settings"]["disable_continual_retests"] is True

        # 4. Stale expected_version returns 409
        stale = await client.put(
            "/api/v1/admin/popi/settings",
            headers=ADMIN_HEADERS,
            json={
                "expected_version": 0,
                "settings": {"mode": "off"},
                "reason": "Stale version test",
                "actor": "peyton@heyditto.ai",
                "confirmation": "APPLY POPI OFF",
            },
        )
        assert stale.status_code == 409

        # 5. Record a structured rejection + a gate-slice-eligible council accept
        ev_rej = await client.post(
            "/api/v1/admin/popi/evaluations",
            headers=ADMIN_HEADERS,
            json={
                "track": "agent",
                "submission_id": "sub-already-shipped",
                "miner_coldkey": "ck_m1",
                "miner_hotkey": "hk_m1",
                "source_sha256": SHA_A,
                "stage1_gate_passed": True,
                "stage1_score": 0.78,
                "council_votes": [
                    _make_vote("gemini", "reject").model_dump(),
                    _make_vote("openai", "reject").model_dump(),
                ],
                "rejection_code": "ALREADY_SHIPPED_IN_PRODUCT",
                "public_rationale": "Already live in HeyDitto memory compaction.",
                "cited_blog_url": "https://heyditto.ai/blog/memory-compaction",
                "actor": "council-bot@heyditto.ai",
            },
        )
        assert ev_rej.status_code == 201
        assert ev_rej.json()["council_status"] == "rejected"
        assert ev_rej.json()["rejection_code"] == "ALREADY_SHIPPED_IN_PRODUCT"
        assert ev_rej.json()["gate_slice_eligible"] is False

        # 6. Mint a PoPI receipt for a live feature -> enters popi_capabilities
        mint = await client.post(
            "/api/v1/admin/popi/receipts",
            headers=ADMIN_HEADERS,
            json={
                "track": "agent",
                "miner_coldkey": "ck_winner",
                "miner_hotkey": "hk_winner",
                "submission_id": "sub-winner-1",
                "source_sha256": SHA_B,
                "feature_slug": "temporal-graph-recall",
                "feature_title": "Temporal Graph Recall",
                "feature_summary": (
                    "Time-aware episodic graph indexing for multi-hop recall."
                ),
                "impact_tier": "T2",
                "blog_post_url": "https://heyditto.ai/blog/temporal-graph-recall",
                "private_merge_attestation_sha": ATT_B,
                "council_verdict": {
                    "consensus": "unanimous_accept",
                    "votes": [
                        _make_vote("gemini", "accept", "T2").model_dump(),
                        _make_vote("openai", "accept", "T2").model_dump(),
                    ],
                },
                "actor": "peyton@heyditto.ai",
                "shipped_at": "2026-12-20T00:00:00Z",
                "confirmation": "MINT POPI RECEIPT temporal-graph-recall",
                "impact_override_reason": "Lifecycle test without a measurement",
                "impact_override_confirmation": (
                    "OVERRIDE POPI IMPACT temporal-graph-recall"
                ),
            },
        )
        assert mint.status_code == 201
        receipt_id = mint.json()["receipt_id"]
        assert mint.json()["tier_credit"] == 3.0

        # 7. Verify public endpoints expose catalog (16 baseline + 1 minted),
        #    leaderboard, and rejections
        pub_caps = await client.get("/api/v1/public/popi/capabilities")
        assert pub_caps.status_code == 200
        assert pub_caps.json()["count"] == 17
        slugs = {item["slug"] for item in pub_caps.json()["items"]}
        assert "temporal-graph-recall" in slugs
        assert "hybrid-memory-retrieval" in slugs
        assert "recurring-schedules-returns-and-exact-math" in slugs
        assert "dittobench-v20-self-rebuilding-generator" in slugs
        assert "mac-runner-tier2-vz-isolation" in slugs

        pub_lb = await client.get("/api/v1/public/popi/leaderboard")
        assert pub_lb.status_code == 200
        lb_data = pub_lb.json()
        assert lb_data["mode"] == "shadow"
        assert lb_data["total_active_receipts"] == 1
        assert lb_data["bucket_shares_bps"] == {
            "agent_popi": 6400,
            "generator_pobi": 1600,
            "security_popi": 800,
            "gate_slice": 1200,
        }
        hotkeys = {e["miner_hotkey"]: e["total_weight"] for e in lb_data["entries"]}
        # Default capacity targets: agent=10.0 (T2=3.0 -> 30% util -> 0.64*0.3=0.192),
        # generator=4.0 (0 -> 0%), security=4.0 (0 -> 0%),
        # gate=5 (0 -> 0%: the only gate pass was already shipped).
        # Unutilized capacity (80.8%) accrues to burn_fraction.
        assert hotkeys["hk_winner"] == pytest.approx(0.192, rel=1e-3)
        assert "hk_m1" not in hotkeys
        assert lb_data["burn_fraction"] == pytest.approx(0.808, rel=1e-3)
        assert lb_data["effective_burn_bps"] == 8080
        agent_util = lb_data["bucket_utilization"]["agent_popi"]["utilization"]
        sec_util = lb_data["bucket_utilization"]["security_popi"]["utilization"]
        gate_util = lb_data["bucket_utilization"]["gate_slice"]["utilization"]
        assert agent_util == pytest.approx(0.3, rel=1e-3)
        assert sec_util == pytest.approx(0.0, rel=1e-3)
        assert gate_util == pytest.approx(0.0, abs=1e-9)

        pub_ev = await client.get("/api/v1/public/popi/evaluations/sub-already-shipped")
        assert pub_ev.status_code == 200
        assert (
            pub_ev.json()["items"][0]["rejection_code"] == "ALREADY_SHIPPED_IN_PRODUCT"
        )

        # 8. Weight envelope is populated now with dynamic burn telemetry
        async with session_maker() as s:
            env = await popi_lane.build_weight_envelope(s)
            assert env is not None
            assert env.mode == "shadow"
            assert env.disable_continual_retests is True
            assert env.weights["hk_winner"] == pytest.approx(0.192, rel=1e-3)
            assert env.burn_fraction == pytest.approx(0.808, rel=1e-3)
            assert env.effective_burn_bps == 8080
            assert "agent_popi" in env.bucket_utilization
            assert "security_popi" in env.bucket_utilization

        # 8b. Update dynamic burn capacity targets & min_burn_bps via CAS PUT
        upd_burn = await client.put(
            "/api/v1/admin/popi/settings",
            headers=ADMIN_HEADERS,
            json={
                "expected_version": 1,
                "settings": {
                    "mode": "shadow",
                    "agent_target_active_credits": 3.0,
                    "generator_target_active_credits": 2.0,
                    "security_target_active_credits": 2.0,
                    "gate_target_active_submissions": 1,
                    "min_burn_bps": 1000,
                },
                "reason": "Calibrate dynamic burn targets and 10% floor",
                "actor": "peyton@heyditto.ai",
                "confirmation": popi_settings_confirmation("shadow"),
            },
        )
        assert upd_burn.status_code == 200
        assert upd_burn.json()["version"] == 2
        assert upd_burn.json()["settings"]["min_burn_bps"] == 1000

        st2 = await client.get("/api/v1/admin/popi/status", headers=ADMIN_HEADERS)
        assert st2.status_code == 200
        st2_body = st2.json()
        # agent (6400*1.0*0.9=5760) + gate (no eligible slot) = 5760 paid -> 4240 burn
        assert st2_body["effective_burn_bps"] == 4240
        assert st2_body["burn_fraction"] == pytest.approx(0.424, rel=1e-3)

        # 9. Revoke receipt zeroes its weight
        rev = await client.post(
            f"/api/v1/admin/popi/receipts/{receipt_id}/revoke",
            headers=ADMIN_HEADERS,
            json={
                "reason": "Reverted due to regression in prod",
                "actor": "peyton@heyditto.ai",
                "confirmation": f"REVOKE POPI RECEIPT {receipt_id}",
            },
        )
        assert rev.status_code == 200
        assert rev.json()["current_taper"] == 0.0
        assert rev.json()["revoked_at"] is not None


def test_ledger_pin_persists_and_replays_popi_weight_envelope() -> None:
    from ditto.api_models.popi import PopiWeightEnvelope
    from ditto.api_server.ledger_pin import LedgerPin, response_from_pin

    now = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
    envelope = PopiWeightEnvelope(
        mode="hybrid",
        hybrid_popi_share_bps=4000,
        weights={"hk_winner": 1.0},
        disable_continual_retests=True,
        settings_version=3,
        as_of=now,
    )
    pin = LedgerPin(
        snapshot_id=uuid4(),
        netuid=118,
        epoch_index=42,
        last_epoch_block=1000,
        pinned_block=1005,
        pinned_block_hash="0x" + "a" * 64,
        pinned_at=now,
        bench_version=16,
        entries=(),
        context={"served": {"popi_weight_envelope": envelope.model_dump(mode="json")}},
        ledger_digest="b" * 64,
    )
    for stale in (False, True):
        resp = response_from_pin(pin, stale=stale, now=now)
        assert resp.popi_weight_envelope == envelope
        assert resp.stale is stale


@pytest.mark.asyncio
async def test_popi_mac_runner_security_track_tiers_and_private_disclosure_guard(
    popi_client: AsyncClient,
) -> None:
    client = popi_client

    # 1. Public security policy endpoint exposes T1/T2/T3 rubric and disclosure rules
    pol = await client.get("/api/v1/public/popi/security-policy")
    assert pol.status_code == 200
    pol_body = pol.json()
    assert pol_body["track"] == "mac_runner_security"
    assert pol_body["target_repo"] == "ditto-assistant/mac-runner"
    assert pol_body["disclosure_channel"] == "private_advisory_or_encrypted_submission"
    assert pol_body["reproducible_poc_required"] is True
    assert {t["tier"]: t["credits"] for t in pol_body["tier_rubric"]} == {
        "T1": 1.0,
        "T2": 3.0,
        "T3": 8.0,
    }

    # 2. Private disclosure guard rejects public channel or missing PoC requirement
    bad_public = await client.post(
        "/api/v1/admin/popi/evaluations",
        headers=ADMIN_HEADERS,
        json={
            "track": "mac_runner_security",
            "submission_id": "sec-bad-public",
            "miner_coldkey": "ck_sec",
            "miner_hotkey": "hk_sec",
            "source_sha256": SHA_A,
            "stage1_gate_passed": True,
            "disclosure_channel": "public",
            "reproducible_poc_required": True,
            "target_repo": "ditto-assistant/mac-runner",
            "actor": "council-bot@heyditto.ai",
        },
    )
    assert bad_public.status_code == 422

    bad_no_poc = await client.post(
        "/api/v1/admin/popi/evaluations",
        headers=ADMIN_HEADERS,
        json={
            "track": "mac_runner_security",
            "submission_id": "sec-bad-nopoc",
            "miner_coldkey": "ck_sec",
            "miner_hotkey": "hk_sec",
            "source_sha256": SHA_A,
            "stage1_gate_passed": True,
            "disclosure_channel": "private_advisory_or_encrypted_submission",
            "reproducible_poc_required": False,
            "target_repo": "ditto-assistant/mac-runner",
            "actor": "council-bot@heyditto.ai",
        },
    )
    assert bad_no_poc.status_code == 422

    # 3. Record unpatched (fix_merged=False) security eval: redacted publicly
    ev_priv = await client.post(
        "/api/v1/admin/popi/evaluations",
        headers=ADMIN_HEADERS,
        json={
            "track": "mac_runner_security",
            "submission_id": "sec-0day-001",
            "miner_coldkey": "ck_sec",
            "miner_hotkey": "hk_sec",
            "source_sha256": SHA_A,
            "stage1_gate_passed": True,
            "stage1_score": 1.0,
            "council_votes": [
                _make_vote("gemini", "accept", "T3").model_dump(),
                _make_vote("openai", "accept", "T3").model_dump(),
            ],
            "public_rationale": "SENSITIVE: 0-day VM escape PoC details.",
            "fix_merged": False,
            "actor": "council-bot@heyditto.ai",
        },
    )
    assert ev_priv.status_code == 201
    ev_priv_body = ev_priv.json()
    assert ev_priv_body["recommended_tier"] == "T3"
    assert (
        ev_priv_body["disclosure_channel"] == "private_advisory_or_encrypted_submission"
    )
    assert ev_priv_body["reproducible_poc_required"] is True
    assert ev_priv_body["target_repo"] == "ditto-assistant/mac-runner"
    assert ev_priv_body["fix_merged"] is False
    assert ev_priv_body["gate_slice_eligible"] is False

    # Public endpoint must redact sensitive 0-day details until fix_merged=True
    pub_sec_ev = await client.get("/api/v1/public/popi/evaluations/sec-0day-001")
    assert pub_sec_ev.status_code == 200
    pub_item = pub_sec_ev.json()["items"][0]
    assert pub_item["redacted_for_responsible_disclosure"] is True
    assert "SENSITIVE" not in (pub_item["public_rationale"] or "")
    assert all(
        "Withheld under responsible disclosure" in v["rationale"]
        for v in pub_item["council_votes"]
    )

    # Admin endpoint preserves the full internal rationale for council/operator review
    adm_sec_ev = await client.get(
        "/api/v1/admin/popi/evaluations",
        headers=ADMIN_HEADERS,
        params={"submission_id": "sec-0day-001"},
    )
    assert adm_sec_ev.status_code == 200
    assert "SENSITIVE" in adm_sec_ev.json()["items"][0]["public_rationale"]

    # 4. Mint T1 (1), T2 (3), and T3 (8) receipts on mac_runner_security track
    for tier, slug, expected_credit in [
        ("T1", "mac-runner-pf-regression-guard", 1.0),
        ("T2", "mac-runner-sidecar-csrf-fix", 3.0),
        ("T3", "mac-runner-tier2-vm-escape-fix", 8.0),
    ]:
        mint = await client.post(
            "/api/v1/admin/popi/receipts",
            headers=ADMIN_HEADERS,
            json={
                "track": "mac_runner_security",
                "miner_coldkey": f"ck_{tier}",
                "miner_hotkey": f"hk_{tier}",
                "submission_id": f"sub-sec-{tier.lower()}",
                "source_sha256": SHA_B,
                "feature_slug": slug,
                "feature_title": f"Mac Runner Security {tier}",
                "feature_summary": f"Verified {tier} hardening fix in mac-runner.",
                "impact_tier": tier,
                "blog_post_url": f"https://heyditto.ai/security/{slug}",
                "private_merge_attestation_sha": ATT_A,
                "council_verdict": {
                    "consensus": "unanimous_accept",
                    "votes": [
                        _make_vote("gemini", "accept", tier).model_dump(),
                        _make_vote("openai", "accept", tier).model_dump(),
                    ],
                },
                "actor": "peyton@heyditto.ai",
                "shipped_at": "2026-12-20T00:00:00Z",
                "confirmation": f"MINT POPI RECEIPT {slug}",
            },
        )
        assert mint.status_code == 201
        m_body = mint.json()
        assert m_body["track"] == "mac_runner_security"
        assert m_body["tier_credit"] == expected_credit
        assert (
            m_body["disclosure_channel"] == "private_advisory_or_encrypted_submission"
        )
        assert m_body["target_repo"] == "ditto-assistant/mac-runner"

    # Capabilities catalog filters cleanly by track=mac_runner_security
    # (1 baseline seeded + 3 newly minted)
    sec_caps = await client.get(
        "/api/v1/public/popi/capabilities",
        params={"track": "mac_runner_security"},
    )
    assert sec_caps.status_code == 200
    assert sec_caps.json()["count"] == 4

    # Leaderboard weights route strictly into security_popi (never agent_popi)
    # and reflect 1:3:8 credit ratio for T1/T2/T3 security receipts.
    lb = await client.get("/api/v1/public/popi/leaderboard")
    assert lb.status_code == 200
    lb_body = lb.json()
    assert lb_body["bucket_utilization"]["agent_popi"]["active_load"] == pytest.approx(
        0.0
    )
    assert lb_body["bucket_utilization"]["security_popi"][
        "active_load"
    ] == pytest.approx(12.0, rel=1e-3)
    assert lb_body["bucket_utilization"]["security_popi"][
        "utilization"
    ] == pytest.approx(1.0)
    assert lb_body["bucket_utilization"]["gate_slice"]["active_load"] == pytest.approx(
        0.0
    )
    entries = {e["miner_hotkey"]: e for e in lb_body["entries"]}
    assert "hk_sec" not in entries
    assert entries["hk_T3"]["active_security_receipts"] == 1
    assert entries["hk_T3"]["agent_popi_weight"] == pytest.approx(0.0)
    assert entries["hk_T3"]["security_popi_weight"] == pytest.approx(
        entries["hk_T3"]["total_weight"]
    )
    assert entries["hk_T3"]["total_weight"] == pytest.approx(
        entries["hk_T1"]["total_weight"] * 8.0, rel=1e-3
    )
    assert entries["hk_T2"]["total_weight"] == pytest.approx(
        entries["hk_T1"]["total_weight"] * 3.0, rel=1e-3
    )


@pytest.mark.asyncio
async def test_baseline_capabilities_seeded_by_migration(
    popi_client: AsyncClient,
) -> None:
    resp = await popi_client.get("/api/v1/public/popi/capabilities")
    assert resp.status_code == 200
    body = resp.json()
    assert body["count"] == 16
    by_track: dict[str, int] = {}
    for item in body["items"]:
        by_track[item["track"]] = by_track.get(item["track"], 0) + 1
        assert item["created_by"] == "system"
    assert by_track == {"agent": 14, "generator": 1, "mac_runner_security": 1}


@pytest.mark.asyncio
async def test_popi_evaluation_retry_supersedes_preserves_audit_and_is_idempotent(
    popi_client: AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    client = popi_client
    agent_id = uuid4()
    async with session_maker() as session, session.begin():
        session.add(
            Agent(
                agent_id=agent_id,
                miner_hotkey="hk_stale",
                name="stale-agent",
                version=1,
                sha256=SHA_A,
                size_bytes=512,
                status=AgentStatus.SCORED,
                shadow=False,
            )
        )

    # Record a stale single-vote needs_human_review evaluation
    created = await client.post(
        "/api/v1/admin/popi/evaluations",
        headers=ADMIN_HEADERS,
        json={
            "track": "agent",
            "submission_id": str(agent_id),
            "miner_coldkey": "ck_stale",
            "miner_hotkey": "hk_stale",
            "source_sha256": SHA_A,
            "stage1_gate_passed": True,
            "stage1_score": 0.84,
            "council_votes": [_make_vote("openai", "accept", "T2").model_dump()],
            "override_status": "needs_human_review",
            "public_rationale": "Council error: gemini timed out",
            "actor": "platform:popi-council-loop",
        },
    )
    assert created.status_code == 201
    ev_id = created.json()["evaluation_id"]
    assert created.json()["superseded_at"] is None

    # Status reflects pending_human_review and gate_slice eligibility before retry
    status_before = (
        await client.get("/api/v1/admin/popi/status", headers=ADMIN_HEADERS)
    ).json()
    assert status_before["pending_human_review_count"] == 1
    assert status_before["gate_slice_active_submissions"] == 1

    # Validation guards: bad confirm -> 400, missing ID -> 404, short reason -> 422
    bad_confirm = await client.post(
        f"/api/v1/admin/popi/evaluations/{ev_id}/retry",
        headers=ADMIN_HEADERS,
        json={
            "reason": "Requeue stale Gemini timeout evaluation",
            "actor": "peyton@heyditto.ai",
            "confirmation": "WRONG PHRASE",
        },
    )
    assert bad_confirm.status_code == 400

    missing_id = uuid4()
    not_found = await client.post(
        f"/api/v1/admin/popi/evaluations/{missing_id}/retry",
        headers=ADMIN_HEADERS,
        json={
            "reason": "Requeue missing evaluation row",
            "actor": "peyton@heyditto.ai",
            "confirmation": f"RETRY POPI EVALUATION {missing_id}",
        },
    )
    assert not_found.status_code == 404

    short_reason = await client.post(
        f"/api/v1/admin/popi/evaluations/{ev_id}/retry",
        headers=ADMIN_HEADERS,
        json={
            "reason": "short",
            "actor": "peyton@heyditto.ai",
            "confirmation": f"RETRY POPI EVALUATION {ev_id}",
        },
    )
    assert short_reason.status_code == 422

    # Valid retry supersedes the row and preserves audit metadata
    retried = await client.post(
        f"/api/v1/admin/popi/evaluations/{ev_id}/retry",
        headers=ADMIN_HEADERS,
        json={
            "reason": "Pre-#3913 Gemini timeout left single-vote needs_human_review",
            "actor": "peyton@heyditto.ai",
            "confirmation": f"RETRY POPI EVALUATION {ev_id}",
        },
    )
    assert retried.status_code == 200
    retried_body = retried.json()
    assert retried_body["evaluation_id"] == ev_id
    assert retried_body["superseded_at"] is not None
    assert retried_body["superseded_by"] == "peyton@heyditto.ai"
    assert (
        retried_body["superseded_reason"]
        == "Pre-#3913 Gemini timeout left single-vote needs_human_review"
    )

    # Idempotent repeat call returns the exact same superseding metadata
    retried_again = await client.post(
        f"/api/v1/admin/popi/evaluations/{ev_id}/retry",
        headers=ADMIN_HEADERS,
        json={
            "reason": "Duplicate retry attempt should stay idempotent",
            "actor": "other@heyditto.ai",
            "confirmation": f"RETRY POPI EVALUATION {ev_id}",
        },
    )
    assert retried_again.status_code == 200
    assert retried_again.json()["superseded_at"] == retried_body["superseded_at"]
    assert retried_again.json()["superseded_by"] == "peyton@heyditto.ai"
    assert (
        retried_again.json()["superseded_reason"] == retried_body["superseded_reason"]
    )

    # Admin list excludes superseded by default; include_superseded=true shows them
    active_list = (
        await client.get(
            "/api/v1/admin/popi/evaluations",
            headers=ADMIN_HEADERS,
            params={"submission_id": str(agent_id)},
        )
    ).json()
    assert active_list["count"] == 0

    all_list = (
        await client.get(
            "/api/v1/admin/popi/evaluations",
            headers=ADMIN_HEADERS,
            params={
                "submission_id": str(agent_id),
                "include_superseded": "true",
            },
        )
    ).json()
    assert all_list["count"] == 1
    assert all_list["items"][0]["superseded_by"] == "peyton@heyditto.ai"

    # Public endpoint and status counts ignore superseded rows
    pub_evals = (await client.get(f"/api/v1/public/popi/evaluations/{agent_id}")).json()
    assert pub_evals["count"] == 0

    status_after = (
        await client.get("/api/v1/admin/popi/status", headers=ADMIN_HEADERS)
    ).json()
    assert status_after["pending_human_review_count"] == 0
    assert status_after["gate_slice_active_submissions"] == 0


@pytest.mark.asyncio
async def test_popi_evaluation_retry_rejects_ineligible_rows_without_superseding(
    popi_client: AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """Ineligible evaluations fail with 409 before mutating superseded_at."""
    client = popi_client
    now = datetime.now(UTC)

    inactive_gen_id = uuid4()
    shadow_agent_id = uuid4()
    async with session_maker() as session, session.begin():
        session.add(
            GeneratorSubmission(
                submission_id=inactive_gen_id,
                miner_hotkey="hk_gen_inactive",
                owner_key="coldkey:ck_gen_inactive",
                source_sha256=SHA_B,
                tree_sha256=SHA_C,
                source_bytes=b"tar",
                size_bytes=3,
                module="example.com/gen",
                go_version="1.23",
                file_count=1,
                status="superseded",
                next_run_at=now,
                submitted_at=now,
                updated_at=now,
                public_default=False,
                round_score=0.4,
            )
        )
        session.add(
            Agent(
                agent_id=shadow_agent_id,
                miner_hotkey="hk_shadow",
                name="shadow-agent",
                version=1,
                sha256=SHA_A,
                size_bytes=512,
                status=AgentStatus.SCORED,
                shadow=True,
            )
        )

    cases = [
        (
            "mac_runner_security",
            {
                "track": "mac_runner_security",
                "submission_id": "sec-advisory-1",
                "miner_coldkey": "ck_sec",
                "miner_hotkey": "hk_sec",
                "source_sha256": SHA_A,
                "stage1_gate_passed": True,
                "council_votes": [_make_vote("openai", "accept", "T2").model_dump()],
                "override_status": "needs_human_review",
                "disclosure_channel": "private_advisory_or_encrypted_submission",
                "reproducible_poc_required": True,
                "target_repo": "ditto-assistant/mac-runner",
                "actor": "peyton@heyditto.ai",
            },
        ),
        (
            "missing_backing_agent",
            {
                "track": "agent",
                "submission_id": str(uuid4()),
                "miner_coldkey": "ck_missing",
                "miner_hotkey": "hk_missing",
                "source_sha256": SHA_A,
                "stage1_gate_passed": True,
                "stage1_score": 0.85,
                "council_votes": [_make_vote("openai", "accept", "T2").model_dump()],
                "override_status": "needs_human_review",
                "actor": "platform:popi-council-loop",
            },
        ),
        (
            "shadow_agent",
            {
                "track": "agent",
                "submission_id": str(shadow_agent_id),
                "miner_coldkey": "ck_shadow",
                "miner_hotkey": "hk_shadow",
                "source_sha256": SHA_A,
                "stage1_gate_passed": True,
                "stage1_score": 0.85,
                "council_votes": [_make_vote("openai", "accept", "T2").model_dump()],
                "override_status": "needs_human_review",
                "actor": "platform:popi-council-loop",
            },
        ),
        (
            "inactive_generator",
            {
                "track": "generator",
                "submission_id": str(inactive_gen_id),
                "miner_coldkey": "ck_gen_inactive",
                "miner_hotkey": "hk_gen_inactive",
                "source_sha256": SHA_B,
                "stage1_gate_passed": True,
                "stage1_score": 0.4,
                "council_votes": [_make_vote("openai", "accept", "T2").model_dump()],
                "override_status": "needs_human_review",
                "actor": "platform:popi-council-loop",
            },
        ),
    ]

    for label, payload in cases:
        created = await client.post(
            "/api/v1/admin/popi/evaluations",
            headers=ADMIN_HEADERS,
            json=payload,
        )
        assert created.status_code == 201, label
        ev_id = created.json()["evaluation_id"]

        resp = await client.post(
            f"/api/v1/admin/popi/evaluations/{ev_id}/retry",
            headers=ADMIN_HEADERS,
            json={
                "reason": f"Attempt ineligible retry ({label})",
                "actor": "peyton@heyditto.ai",
                "confirmation": f"RETRY POPI EVALUATION {ev_id}",
            },
        )
        assert resp.status_code == 409, f"{label}: {resp.status_code} {resp.text}"

        # Row must remain unsuperseded in DB and visible in default admin list
        listed = (
            await client.get(
                "/api/v1/admin/popi/evaluations",
                headers=ADMIN_HEADERS,
                params={"submission_id": str(payload["submission_id"])},
            )
        ).json()
        assert listed["count"] == 1, label
        assert listed["items"][0]["superseded_at"] is None, label


@pytest.mark.asyncio
async def test_popi_generator_semver_receipts_and_capabilities(
    popi_client: AsyncClient,
) -> None:
    client = popi_client

    # Invalid semver formats are rejected on both capabilities and receipts
    for bad_ver in ("v20.1.0", "20.1", "20.1.0-alpha", "not-a-version"):
        bad_cap = await client.post(
            "/api/v1/admin/popi/capabilities",
            headers=ADMIN_HEADERS,
            json={
                "slug": "gen-bad-semver",
                "title": "Bad Semver",
                "summary": "Should fail validation.",
                "blog_post_url": "https://heyditto.ai/blog/gen-bad-semver",
                "track": "generator",
                "generator_semver": bad_ver,
                "actor": "peyton@heyditto.ai",
            },
        )
        assert bad_cap.status_code == 422, bad_ver

        bad_rcpt = await client.post(
            "/api/v1/admin/popi/receipts",
            headers=ADMIN_HEADERS,
            json={
                "track": "generator",
                "miner_coldkey": "ck_gen",
                "miner_hotkey": "hk_gen",
                "submission_id": "sub-gen-bad",
                "source_sha256": SHA_A,
                "feature_slug": "gen-bad-semver",
                "feature_title": "Bad Semver Receipt",
                "feature_summary": "Should fail validation.",
                "impact_tier": "T2",
                "blog_post_url": "https://heyditto.ai/blog/gen-bad-semver",
                "private_merge_attestation_sha": ATT_A,
                "council_verdict": {
                    "consensus": "unanimous_accept",
                    "votes": [
                        _make_vote("gemini", "accept", "T2").model_dump(),
                        _make_vote("openai", "accept", "T2").model_dump(),
                    ],
                },
                "generator_semver": bad_ver,
                "actor": "peyton@heyditto.ai",
                "confirmation": "MINT POPI RECEIPT gen-bad-semver",
            },
        )
        assert bad_rcpt.status_code == 422, bad_ver

    # Mint a Generator PoBI MINOR receipt with generator_semver="20.1.0"
    mint_gen = await client.post(
        "/api/v1/admin/popi/receipts",
        headers=ADMIN_HEADERS,
        json={
            "track": "generator",
            "miner_coldkey": "ck_gen",
            "miner_hotkey": "hk_gen",
            "submission_id": "sub-gen-2010",
            "source_sha256": SHA_A,
            "feature_slug": "calendar-conflict-simulator",
            "feature_title": "Calendar Conflict Failure-Mode Simulator",
            "feature_summary": "Adds timezone & recurrence conflict generator family.",
            "impact_tier": "T2",
            "blog_post_url": "https://heyditto.ai/blog/dittobench-20-1-0",
            "private_merge_attestation_sha": ATT_A,
            "council_verdict": {
                "consensus": "unanimous_accept",
                "votes": [
                    _make_vote("gemini", "accept", "T2").model_dump(),
                    _make_vote("openai", "accept", "T2").model_dump(),
                ],
            },
            "generator_semver": "20.1.0",
            "actor": "peyton@heyditto.ai",
            "shipped_at": "2026-12-20T00:00:00Z",
            "confirmation": "MINT POPI RECEIPT calendar-conflict-simulator",
        },
    )
    assert mint_gen.status_code == 201
    assert mint_gen.json()["generator_semver"] == "20.1.0"

    # Public receipts and auto-upserted capabilities both carry generator_semver
    pub_rcpts = (
        await client.get("/api/v1/public/popi/receipts", params={"track": "generator"})
    ).json()
    assert pub_rcpts["items"][0]["generator_semver"] == "20.1.0"

    pub_caps = (
        await client.get(
            "/api/v1/public/popi/capabilities", params={"track": "generator"}
        )
    ).json()
    by_slug = {c["slug"]: c for c in pub_caps["items"]}
    assert by_slug["calendar-conflict-simulator"]["generator_semver"] == "20.1.0"

    # Re-upserting without generator_semver preserves it; setting a new one updates it
    kept = await client.post(
        "/api/v1/admin/popi/capabilities",
        headers=ADMIN_HEADERS,
        json={
            "slug": "calendar-conflict-simulator",
            "title": "Calendar Conflict Failure-Mode Simulator (Updated)",
            "summary": "Updated summary.",
            "blog_post_url": "https://heyditto.ai/blog/dittobench-20-1-0",
            "track": "generator",
            "actor": "peyton@heyditto.ai",
        },
    )
    assert kept.status_code == 201
    assert kept.json()["generator_semver"] == "20.1.0"

    bumped = await client.post(
        "/api/v1/admin/popi/capabilities",
        headers=ADMIN_HEADERS,
        json={
            "slug": "calendar-conflict-simulator",
            "title": "Calendar Conflict Failure-Mode Simulator v21",
            "summary": "Promoted into major release.",
            "blog_post_url": "https://heyditto.ai/blog/dittobench-21-0-0",
            "track": "generator",
            "generator_semver": "21.0.0",
            "actor": "peyton@heyditto.ai",
        },
    )
    assert bumped.status_code == 201
    assert bumped.json()["generator_semver"] == "21.0.0"

    # Backward-compatible: minting without generator_semver leaves it None
    mint_agent = await client.post(
        "/api/v1/admin/popi/receipts",
        headers=ADMIN_HEADERS,
        json={
            "track": "agent",
            "miner_coldkey": "ck_agent",
            "miner_hotkey": "hk_agent",
            "submission_id": "sub-agent-nosemver",
            "source_sha256": SHA_B,
            "feature_slug": "agent-no-semver",
            "feature_title": "Agent Improvement",
            "feature_summary": "No generator_semver needed for agent track.",
            "impact_tier": "T1",
            "blog_post_url": "https://heyditto.ai/blog/agent-no-semver",
            "private_merge_attestation_sha": ATT_B,
            "council_verdict": {
                "consensus": "unanimous_accept",
                "votes": [
                    _make_vote("gemini", "accept", "T1").model_dump(),
                    _make_vote("openai", "accept", "T1").model_dump(),
                ],
            },
            "actor": "peyton@heyditto.ai",
            "shipped_at": "2026-12-20T00:00:00Z",
            "confirmation": "MINT POPI RECEIPT agent-no-semver",
            "impact_override_reason": "Semver test without a measurement",
            "impact_override_confirmation": "OVERRIDE POPI IMPACT agent-no-semver",
        },
    )
    assert mint_agent.status_code == 201
    assert mint_agent.json()["generator_semver"] is None


@pytest.mark.asyncio
async def test_popi_agent_stage1_quorum_1_caps_validator_tickets_under_enforce(
    popi_client: AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """Under PoPI enforce with agent_stage1_quorum=1, issue_ticket stops at 1 ticket."""
    from ditto.db.models import BenchmarkDataset
    from ditto.db.queries.tickets import issue_ticket

    client = popi_client
    now = datetime.now(UTC)

    # Setting agent_stage1_quorum < 3 outside enforce mode is rejected.
    bad = await client.put(
        "/api/v1/admin/popi/settings",
        headers=ADMIN_HEADERS,
        json={
            "expected_version": 0,
            "settings": {
                **PopiSettingsValues().model_dump(),
                "mode": "shadow",
                "agent_stage1_quorum": 1,
            },
            "reason": "Must fail outside enforce mode",
            "actor": "ops@heyditto.ai",
            "confirmation": popi_settings_confirmation("shadow"),
        },
    )
    assert bad.status_code == 422, bad.text

    # Under enforce mode, agent_stage1_quorum=1 is accepted.
    ok = await client.put(
        "/api/v1/admin/popi/settings",
        headers=ADMIN_HEADERS,
        json={
            "expected_version": 0,
            "settings": {
                **PopiSettingsValues().model_dump(),
                "mode": "enforce",
                "agent_stage1_quorum": 1,
            },
            "reason": "Single-pass Stage-1 quorum under PoPI enforce",
            "actor": "ops@heyditto.ai",
            "confirmation": popi_settings_confirmation("enforce"),
        },
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["settings"]["agent_stage1_quorum"] == 1

    # Seed one evaluating agent at bench v12 (non-dueling, no cohort pin).
    agent_id = uuid4()
    async with session_maker() as session, session.begin():
        session.add(
            Agent(
                agent_id=agent_id,
                miner_hotkey="hk_fast_miner",
                name="fast-popi-agent",
                version=1,
                sha256=SHA_A,
                size_bytes=512,
                status=AgentStatus.EVALUATING,
                screening_policy_version=99,
                created_at=now - timedelta(minutes=5),
                screened_image_sha256="aa" * 32,
                screened_image_size_bytes=1024,
                screened_image_id="sha256:" + "aa" * 32,
                screened_image_ref="registry.test/fast@sha256:" + "aa" * 32,
                screened_image_upload_id=uuid4(),
                screened_image_verified_at=now - timedelta(minutes=5),
            )
        )
        session.add(
            BenchmarkDataset(
                agent_id=agent_id,
                bench_version=7,
                seed=777,
                sha256="bb" * 32,
                run_size="full",
                seed_block=1000,
                seed_block_hash="0x" + "11" * 32,
            )
        )

    # First validator gets a ticket; second validator gets None because
    # effective_agent_stage1_quorum == 1.
    async with session_maker() as session, session.begin():
        t1 = await issue_ticket(
            session,
            validator_hotkey="hk_val_1",
            now=now,
            ttl=timedelta(hours=1),
            bench_version=7,
            artifact_mode="legacy",
        )
        assert t1 is not None
        assert t1.agent_id == agent_id

    async with session_maker() as session, session.begin():
        t2 = await issue_ticket(
            session,
            validator_hotkey="hk_val_2",
            now=now,
            ttl=timedelta(hours=1),
            bench_version=7,
            artifact_mode="legacy",
        )
        assert t2 is None

    # Rolling back to shadow restores effective quorum to 3, so validator 2 can claim.
    rollback = await client.put(
        "/api/v1/admin/popi/settings",
        headers=ADMIN_HEADERS,
        json={
            "expected_version": 1,
            "settings": {
                **PopiSettingsValues().model_dump(),
                "mode": "shadow",
                "agent_stage1_quorum": 1,
            },
            "reason": "Rollback to shadow restores k=3 quorum",
            "actor": "ops@heyditto.ai",
            "confirmation": popi_settings_confirmation("shadow"),
        },
    )
    assert rollback.status_code == 200, rollback.text

    async with session_maker() as session, session.begin():
        t2_after = await issue_ticket(
            session,
            validator_hotkey="hk_val_2",
            now=now,
            ttl=timedelta(hours=1),
            bench_version=7,
            artifact_mode="legacy",
        )
        assert t2_after is not None
        assert t2_after.agent_id == agent_id


@pytest.mark.asyncio
async def test_popi_public_tracks_skills_and_configurable_security_repos(
    popi_client: AsyncClient,
) -> None:
    import yaml

    client = popi_client

    # 1. Default tracks manifest serves all 3 tracks with rich defaults
    tracks_res = await client.get("/api/v1/public/popi/tracks")
    assert tracks_res.status_code == 200, tracks_res.text
    tracks_body = tracks_res.json()
    assert tracks_body["mode"] == "off"
    assert (
        tracks_body["already_shipped_capabilities_url"]
        == "/api/v1/public/popi/capabilities"
    )
    assert tracks_body["leaderboard_url"] == "/api/v1/public/popi/leaderboard"
    assert tracks_body["receipts_url"] == "/api/v1/public/popi/receipts"
    assert tracks_body["github_link_url"] == "https://dittobench.ai/reviews"
    # The Stage-1 floors and gate window are public, so /docs can show the live
    # numbers instead of a copy that drifts.
    assert tracks_body["agent_gate_quality_floor"] == 0.70
    assert tracks_body["generator_gate_discrimination_floor"] == 0.15
    assert tracks_body["gate_window_days"] == 14
    assert [t["track"] for t in tracks_body["tracks"]] == [
        "agent",
        "generator",
        "mac_runner_security",
    ]
    sec_track = tracks_body["tracks_by_id"]["mac_runner_security"]
    assert sec_track["target_repos"] == ["ditto-assistant/mac-runner"]
    assert sec_track["submission_channel"] == "github_private_vulnerability_reporting"
    assert (
        sec_track["submission_url"]
        == "https://github.com/ditto-assistant/mac-runner/security/advisories/new"
    )
    assert (
        sec_track["skill_url"]
        == "/api/v1/public/popi/tracks/mac_runner_security/SKILL.md"
    )
    assert any("dittobench.ai" in step for step in sec_track["how_to_submit"])
    assert "CLA v1" in sec_track["instructions_markdown"]

    # Leaderboard also includes track_instructions and security target_repos
    lb_res = await client.get("/api/v1/public/popi/leaderboard")
    assert lb_res.status_code == 200
    lb_body = lb_res.json()
    assert set(lb_body["track_instructions"].keys()) == {
        "agent",
        "generator",
        "mac_runner_security",
    }
    assert lb_body["security_track_policy"]["target_repos"] == [
        "ditto-assistant/mac-runner"
    ]

    # 2. Live SKILL.md renders valid YAML frontmatter + instructions for every track
    for track_name in ("agent", "generator", "mac_runner_security"):
        skill_res = await client.get(
            f"/api/v1/public/popi/tracks/{track_name}/SKILL.md"
        )
        assert skill_res.status_code == 200
        assert skill_res.headers["content-type"].startswith("text/markdown")
        text = skill_res.text
        assert text.startswith("---\n")
        _, fm_raw, body_md = text.split("---", 2)
        fm = yaml.safe_load(fm_raw)
        assert fm["track"] == track_name
        assert fm["mode"] == "off"
        assert "share_bps" in fm
        assert "submission_channel" in fm
        assert "api_endpoints" in fm
        assert fm["api_endpoints"]["skill"].endswith(
            f"/api/v1/public/popi/tracks/{track_name}/SKILL.md"
        )
        assert "## Live Tier Rubric" in body_md
        assert "## Quick API Commands" in body_md
        if track_name == "mac_runner_security":
            assert fm["target_repos"] == ["ditto-assistant/mac-runner"]
            assert "advisories/new" in body_md

    # 3. Unallowlisted target_repo fails closed (422) before settings update
    bad_repo_eval = await client.post(
        "/api/v1/admin/popi/evaluations",
        headers=ADMIN_HEADERS,
        json={
            "track": "mac_runner_security",
            "submission_id": "sec-ditto-app-early",
            "miner_coldkey": "ck_sec",
            "miner_hotkey": "hk_sec",
            "source_sha256": SHA_A,
            "stage1_gate_passed": True,
            "target_repo": "ditto-assistant/ditto-app",
            "actor": "ops@heyditto.ai",
        },
    )
    assert bad_repo_eval.status_code == 422

    # Invalid repo format rejected by model validator
    malformed_settings = await client.put(
        "/api/v1/admin/popi/settings",
        headers=ADMIN_HEADERS,
        json={
            "expected_version": 0,
            "settings": {
                **PopiSettingsValues().model_dump(),
                "security_target_repos": ["invalid-repo-no-slash"],
            },
            "reason": "Test invalid repo format rejected",
            "actor": "ops@heyditto.ai",
            "confirmation": popi_settings_confirmation("off"),
        },
    )
    assert malformed_settings.status_code == 422

    # 4. Expand security_target_repos to ditto-app and update track instructions
    base_settings = PopiSettingsValues().model_dump()
    custom_sec_instr = dict(base_settings["track_instructions"]["mac_runner_security"])
    custom_sec_instr["focus_areas"] = [
        "Electron IPC sandbox escapes in ditto-assistant/ditto-app",
        "Tier 2 VM escapes in ditto-assistant/mac-runner",
    ]
    custom_sec_instr["instructions_markdown"] = (
        "## Live Multi-Repo Security Scope\n\nTarget both mac-runner and ditto-app."
    )
    upd = await client.put(
        "/api/v1/admin/popi/settings",
        headers=ADMIN_HEADERS,
        json={
            "expected_version": 0,
            "settings": {
                **base_settings,
                "mode": "shadow",
                "security_target_repos": [
                    "ditto-assistant/mac-runner",
                    "ditto-assistant/ditto-app",
                    "ditto-assistant/mac-runner",
                ],
                "track_instructions": {
                    **base_settings["track_instructions"],
                    "mac_runner_security": custom_sec_instr,
                },
            },
            "reason": "Expand security PoPI allowlist to ditto-app with updated focus",
            "actor": "peyton@heyditto.ai",
            "confirmation": popi_settings_confirmation("shadow"),
        },
    )
    assert upd.status_code == 200, upd.text
    upd_settings = upd.json()["settings"]
    assert upd_settings["security_target_repos"] == [
        "ditto-assistant/mac-runner",
        "ditto-assistant/ditto-app",
    ]

    # Public security policy, tracks manifest, and SKILL.md reflect live update
    pol = await client.get("/api/v1/public/popi/security-policy")
    assert pol.status_code == 200
    assert pol.json()["target_repo"] == "ditto-assistant/mac-runner"
    assert pol.json()["target_repos"] == [
        "ditto-assistant/mac-runner",
        "ditto-assistant/ditto-app",
    ]

    sec_skill = await client.get(
        "/api/v1/public/popi/tracks/mac_runner_security/SKILL.md"
    )
    assert sec_skill.status_code == 200
    _, fm2_raw, body2_md = sec_skill.text.split("---", 2)
    fm2 = yaml.safe_load(fm2_raw)
    assert fm2["mode"] == "shadow"
    assert fm2["target_repos"] == [
        "ditto-assistant/mac-runner",
        "ditto-assistant/ditto-app",
    ]
    assert "Electron IPC sandbox escapes in ditto-assistant/ditto-app" in body2_md
    assert "Live Multi-Repo Security Scope" in body2_md

    # Admin /tracks mirrors public tracks manifest
    admin_tracks = await client.get("/api/v1/admin/popi/tracks", headers=ADMIN_HEADERS)
    assert admin_tracks.status_code == 200
    assert admin_tracks.json()["tracks_by_id"]["mac_runner_security"][
        "target_repos"
    ] == ["ditto-assistant/mac-runner", "ditto-assistant/ditto-app"]

    # 5. ditto-app evaluation and receipt succeed with redaction & private guard
    ev_app = await client.post(
        "/api/v1/admin/popi/evaluations",
        headers=ADMIN_HEADERS,
        json={
            "track": "mac_runner_security",
            "submission_id": "sec-ditto-app-001",
            "miner_coldkey": "ck_sec",
            "miner_hotkey": "hk_sec",
            "source_sha256": SHA_A,
            "stage1_gate_passed": True,
            "stage1_score": 1.0,
            "target_repo": "ditto-assistant/ditto-app",
            "public_rationale": "SENSITIVE IPC escape details.",
            "fix_merged": False,
            "actor": "peyton@heyditto.ai",
        },
    )
    assert ev_app.status_code == 201, ev_app.text
    assert ev_app.json()["target_repo"] == "ditto-assistant/ditto-app"
    assert (
        ev_app.json()["disclosure_channel"]
        == "private_advisory_or_encrypted_submission"
    )
    assert ev_app.json()["reproducible_poc_required"] is True

    # Public evaluation view redacts unpatched ditto-app finding
    pub_ev = await client.get("/api/v1/public/popi/evaluations/sec-ditto-app-001")
    assert pub_ev.status_code == 200
    pub_item = pub_ev.json()["items"][0]
    assert pub_item["redacted_for_responsible_disclosure"] is True
    assert "SENSITIVE" not in pub_item["public_rationale"]
    assert "ditto-assistant/ditto-app" in pub_item["public_rationale"]

    # Mint receipt targeting ditto-assistant/ditto-app succeeds
    mint_app = await client.post(
        "/api/v1/admin/popi/receipts",
        headers=ADMIN_HEADERS,
        json={
            "track": "mac_runner_security",
            "miner_coldkey": "ck_sec",
            "miner_hotkey": "hk_sec",
            "submission_id": "sec-ditto-app-001",
            "source_sha256": SHA_A,
            "feature_slug": "ditto-app-ipc-hardening",
            "feature_title": "Ditto App IPC Hardening",
            "feature_summary": "Hardens Electron IPC channel validation.",
            "impact_tier": "T2",
            "blog_post_url": "https://heyditto.ai/security/ditto-app-ipc-hardening",
            "private_merge_attestation_sha": ATT_B,
            "council_verdict": {
                "consensus": "human_override",
                "votes": [],
            },
            "target_repo": "ditto-assistant/ditto-app",
            "actor": "peyton@heyditto.ai",
            "confirmation": "MINT POPI RECEIPT ditto-app-ipc-hardening",
        },
    )
    assert mint_app.status_code == 201, mint_app.text
    assert mint_app.json()["target_repo"] == "ditto-assistant/ditto-app"

    # Unallowlisted repo still fails closed on receipt minting
    mint_disallowed = await client.post(
        "/api/v1/admin/popi/receipts",
        headers=ADMIN_HEADERS,
        json={
            "track": "mac_runner_security",
            "miner_coldkey": "ck_sec",
            "miner_hotkey": "hk_sec",
            "submission_id": "sec-unknown-repo",
            "source_sha256": SHA_A,
            "feature_slug": "unknown-repo-fix",
            "feature_title": "Unknown Repo Fix",
            "feature_summary": "Should be rejected by allowlist.",
            "impact_tier": "T1",
            "blog_post_url": "https://heyditto.ai/security/unknown",
            "private_merge_attestation_sha": ATT_B,
            "council_verdict": {"consensus": "human_override", "votes": []},
            "target_repo": "ditto-assistant/not-allowlisted",
            "actor": "peyton@heyditto.ai",
            "confirmation": "MINT POPI RECEIPT unknown-repo-fix",
        },
    )
    assert mint_disallowed.status_code == 422

    # SKILL.md endpoint uses a single settings snapshot (no second load_settings read)
    from unittest.mock import patch

    from ditto.api_server import popi as popi_lane

    load_calls = 0
    real_load = popi_lane.load_settings

    async def _counting_load_settings(*args, **kwargs):
        nonlocal load_calls
        load_calls += 1
        return await real_load(*args, **kwargs)

    with patch.object(popi_lane, "load_settings", side_effect=_counting_load_settings):
        skill_snap = await client.get(
            "/api/v1/public/popi/tracks/mac_runner_security/SKILL.md"
        )
    assert skill_snap.status_code == 200
    assert load_calls == 1


@pytest.mark.asyncio
async def test_mac_runner_security_excluded_from_gate_slice_read_and_write(
    popi_client: AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """Verify read-time exclusion of legacy rows + write-time default-false guard."""
    client = popi_client
    now = datetime.now(UTC)

    # Enable shadow mode so build_weight_envelope computes weights.
    st0 = (await client.get("/api/v1/admin/popi/status", headers=ADMIN_HEADERS)).json()
    ver0 = st0["settings_view"]["version"]
    shadow_settings = dict(st0["settings_view"]["settings"])
    shadow_settings["mode"] = "shadow"
    upd = await client.put(
        "/api/v1/admin/popi/settings",
        headers=ADMIN_HEADERS,
        json={
            "expected_version": ver0,
            "settings": shadow_settings,
            "reason": "Enable shadow mode for security gate-slice exclusion test.",
            "actor": "peyton@heyditto.ai",
            "confirmation": popi_settings_confirmation("shadow"),
        },
    )
    assert upd.status_code == 200, upd.text

    # Seed legacy DB state directly (no mutation of existing rows):
    # - 2 mac_runner_security evals stored with gate_slice_eligible=True
    # - 1 mac_runner_security receipt (must keep earning security_popi weight)
    # - 1 qualifying agent evaluation (should hold the sole gate_slice slot)
    legacy_sec_eval_id = uuid4()
    async with session_maker() as session, session.begin():
        session.add_all(
            [
                PopiEvaluation(
                    evaluation_id=legacy_sec_eval_id,
                    track="mac_runner_security",
                    submission_id="legacy-sec-1",
                    miner_coldkey="ck_sec_1",
                    miner_hotkey="hk_sec_1",
                    source_sha256=SHA_A,
                    stage1_gate_passed=True,
                    stage1_score=1.0,
                    council_status="accepted",
                    recommended_tier="T2",
                    council_votes_json=[],
                    gate_slice_eligible=True,
                    disclosure_channel="private_advisory_or_encrypted_submission",
                    reproducible_poc_required=True,
                    target_repo="ditto-assistant/mac-runner",
                    fix_merged=True,
                    recorded_by="admin_api",
                    evaluated_at=now - timedelta(days=1),
                ),
                PopiEvaluation(
                    evaluation_id=uuid4(),
                    track="mac_runner_security",
                    submission_id="legacy-sec-2",
                    miner_coldkey="ck_sec_2",
                    miner_hotkey="hk_sec_2",
                    source_sha256=SHA_B,
                    stage1_gate_passed=True,
                    stage1_score=1.0,
                    council_status="accepted",
                    recommended_tier="T1",
                    council_votes_json=[],
                    gate_slice_eligible=True,
                    disclosure_channel="private_advisory_or_encrypted_submission",
                    reproducible_poc_required=True,
                    target_repo="ditto-assistant/mac-runner",
                    fix_merged=True,
                    recorded_by="admin_api",
                    evaluated_at=now - timedelta(hours=12),
                ),
                _make_receipt(
                    hotkey="hk_sec_1",
                    coldkey="ck_sec_1",
                    track="mac_runner_security",
                    tier="T2",
                    shipped_at=now - timedelta(days=1),
                    slug="legacy-sec-receipt-1",
                ),
                PopiEvaluation(
                    evaluation_id=uuid4(),
                    track="agent",
                    submission_id="agent-novel-1",
                    miner_coldkey="ck_agent_1",
                    miner_hotkey="hk_agent_1",
                    source_sha256=SHA_C,
                    stage1_gate_passed=True,
                    stage1_score=0.84,
                    council_status="gate_only",
                    recommended_tier=None,
                    council_votes_json=[],
                    gate_slice_eligible=True,
                    recorded_by="admin_api",
                    evaluated_at=now - timedelta(days=2),
                ),
            ]
        )

    # 1. Admin status excludes legacy mac_runner_security rows from gate_slice
    st = (await client.get("/api/v1/admin/popi/status", headers=ADMIN_HEADERS)).json()
    assert st["gate_slice_active_submissions"] == 1
    assert st["active_security_receipts"] == 1
    assert st["bucket_utilization"]["gate_slice"]["active_load"] == pytest.approx(1.0)
    miners_by_hk = {m["miner_hotkey"]: m for m in st["top_miners"]}
    assert miners_by_hk["hk_agent_1"]["gate_slice_submissions"] == 1
    assert miners_by_hk["hk_agent_1"]["gate_slice_weight"] > 0.0
    assert miners_by_hk["hk_sec_1"]["gate_slice_submissions"] == 0
    assert miners_by_hk["hk_sec_1"]["gate_slice_weight"] == pytest.approx(0.0)
    assert miners_by_hk["hk_sec_1"]["active_security_receipts"] == 1
    assert miners_by_hk["hk_sec_1"]["security_popi_weight"] > 0.0
    assert "hk_sec_2" not in miners_by_hk

    # 2. Public leaderboard, weight envelope, and economics context agree
    lb = (await client.get("/api/v1/public/popi/leaderboard")).json()
    assert lb["bucket_utilization"]["gate_slice"]["active_load"] == pytest.approx(1.0)
    lb_by_hk = {e["miner_hotkey"]: e for e in lb["entries"]}
    assert lb_by_hk["hk_sec_1"]["gate_slice_submissions"] == 0
    assert lb_by_hk["hk_sec_1"]["gate_slice_weight"] == pytest.approx(0.0)
    assert lb_by_hk["hk_sec_1"]["security_popi_weight"] > 0.0
    assert "hk_sec_2" not in lb_by_hk

    async with session_maker() as session:
        envelope = await popi_lane.build_weight_envelope(session, as_of=now)
        assert envelope is not None
        assert envelope.bucket_utilization["gate_slice"].active_load == pytest.approx(
            1.0
        )
        assert "hk_sec_2" not in envelope.weights
        assert envelope.weights["hk_agent_1"] > 0.0
        assert envelope.weights["hk_sec_1"] > 0.0

        econ_ctx = await popi_economics._load_popi_context(session, now=now)
        assert econ_ctx.gate_slice_active_submissions == 1
        assert econ_ctx.active_security_receipts == 1

        # Legacy DB row itself was never mutated.
        raw_row = await session.get(PopiEvaluation, legacy_sec_eval_id)
        assert raw_row is not None
        assert raw_row.gate_slice_eligible is True

    # 3. Evaluation read endpoints report gate_slice_eligible=False for security rows
    adm_evals = (
        await client.get(
            "/api/v1/admin/popi/evaluations",
            headers=ADMIN_HEADERS,
            params={"submission_id": "legacy-sec-1"},
        )
    ).json()
    assert adm_evals["items"][0]["gate_slice_eligible"] is False
    pub_evals = (
        await client.get("/api/v1/public/popi/evaluations/legacy-sec-1")
    ).json()
    assert pub_evals["items"][0]["gate_slice_eligible"] is False

    # 4. Write-time enforcement via POST /api/v1/admin/popi/evaluations:
    # (a) Omitting gate_slice_eligible defaults to False for mac_runner_security
    ev_omitted = await client.post(
        "/api/v1/admin/popi/evaluations",
        headers=ADMIN_HEADERS,
        json={
            "track": "mac_runner_security",
            "submission_id": "sec-new-omitted",
            "miner_coldkey": "ck_sec_3",
            "miner_hotkey": "hk_sec_3",
            "source_sha256": SHA_A,
            "stage1_gate_passed": True,
            "fix_merged": True,
            "actor": "admin@heyditto.ai",
        },
    )
    assert ev_omitted.status_code == 201, ev_omitted.text
    assert ev_omitted.json()["gate_slice_eligible"] is False

    # (b) Explicitly passing gate_slice_eligible=True is forced to False
    ev_explicit_true = await client.post(
        "/api/v1/admin/popi/evaluations",
        headers=ADMIN_HEADERS,
        json={
            "track": "mac_runner_security",
            "submission_id": "sec-new-explicit-true",
            "miner_coldkey": "ck_sec_4",
            "miner_hotkey": "hk_sec_4",
            "source_sha256": SHA_B,
            "stage1_gate_passed": True,
            "gate_slice_eligible": True,
            "fix_merged": True,
            "actor": "admin@heyditto.ai",
        },
    )
    assert ev_explicit_true.status_code == 201, ev_explicit_true.text
    assert ev_explicit_true.json()["gate_slice_eligible"] is False

    # (c) Direct record_evaluation call bypassing model validation still persists False
    unvalidated = PopiEvaluationRecordRequest.model_construct(
        track="mac_runner_security",
        submission_id="sec-new-bypass",
        miner_coldkey="ck_sec_5",
        miner_hotkey="hk_sec_5",
        source_sha256=SHA_C,
        stage1_gate_passed=True,
        stage1_score=1.0,
        council_votes=[],
        override_status=None,
        override_tier=None,
        rejection_code=None,
        public_rationale=None,
        cited_blog_url=None,
        cited_submission_id=None,
        gate_slice_eligible=True,
        disclosure_channel="private_advisory_or_encrypted_submission",
        reproducible_poc_required=True,
        target_repo="ditto-assistant/mac-runner",
        fix_merged=True,
        council_billing_mode=None,
        actor="admin@heyditto.ai",
    )
    async with session_maker() as session, session.begin():
        persisted_bypass = await popi_lane.record_evaluation(
            session, unvalidated, now=now
        )
        assert persisted_bypass.gate_slice_eligible is False

    # Verify DB rows for all three newly recorded security evals have eligible=False
    async with session_maker() as session:
        for ev_id in (
            ev_omitted.json()["evaluation_id"],
            ev_explicit_true.json()["evaluation_id"],
            str(persisted_bypass.evaluation_id),
        ):
            db_ev = await session.get(PopiEvaluation, ev_id)
            assert db_ev is not None
            assert db_ev.gate_slice_eligible is False

    # (d) Agent evaluations still default to gate_slice_eligible=True when gate-passing
    ev_agent = await client.post(
        "/api/v1/admin/popi/evaluations",
        headers=ADMIN_HEADERS,
        json={
            "track": "agent",
            "submission_id": "agent-new-default",
            "miner_coldkey": "ck_agent_2",
            "miner_hotkey": "hk_agent_2",
            "source_sha256": SHA_A,
            "stage1_gate_passed": True,
            "stage1_score": 0.85,
            "actor": "admin@heyditto.ai",
        },
    )
    assert ev_agent.status_code == 201, ev_agent.text
    assert ev_agent.json()["gate_slice_eligible"] is True

    # Status now reflects 2 gate_slice owners (ck_agent_1 + ck_agent_2), 0 security
    st_final = (
        await client.get("/api/v1/admin/popi/status", headers=ADMIN_HEADERS)
    ).json()
    assert st_final["gate_slice_active_submissions"] == 2
    assert st_final["bucket_utilization"]["gate_slice"]["active_load"] == pytest.approx(
        2.0
    )
