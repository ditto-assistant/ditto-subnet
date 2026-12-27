"""The merged-contribution PoPI bucket: zero share, caps, guards and records."""

from __future__ import annotations

import hashlib
import json
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from pydantic import ValidationError
from sqlalchemy import CheckConstraint, Table, text, update
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_models.popi import (
    PopiContributionPolicy,
    PopiReceiptMintRequest,
    PopiSettingsValues,
    PopiWeightEnvelope,
)
from ditto.api_server import popi as lane
from ditto.api_server.dependencies import get_session
from ditto.db.models import (
    PopiCapability,
    PopiContribution,
    PopiContributionCheck,
    PopiContributionDecision,
    PopiContributionTask,
    PopiEvaluation,
    PopiReceipt,
    PopiSettings,
)

ADMIN_TOKEN = "test-popi-admin-token-at-least-32-chars"
HEADERS = {"Authorization": f"Bearer {ADMIN_TOKEN}"}
NOW = datetime(2026, 12, 27, tzinfo=UTC)

# Produced by main at 8a51b1d74, before the merged-contribution bucket existed,
# from the receipts and gate evaluation in ``_existing``. Never regenerate it to
# make a test pass: a difference means live payouts changed.
ENVELOPE_BEFORE_THE_BUCKET = (
    '{"mode":"hybrid","hybrid_popi_share_bps":5000,"weights":'
    '{"hk-a":0.38298002665236364,"hk-b":0.1904225610319579,'
    '"hk-c":0.09522721026231958,"hk-d":0.018154609435347267},'
    '"burn_fraction":0.3132155926180116,"effective_burn_bps":3132,'
    '"bucket_utilization":{"agent_popi":{"active_load":7.99763263493683,'
    '"target":10.0,"utilization":0.799763263493683,"paid_bps":5118,'
    '"burned_bps":1282},"generator_pobi":{"active_load":2.3806802565579894,'
    '"target":4.0,"utilization":0.5951700641394974,"paid_bps":952,'
    '"burned_bps":648},"security_popi":{"active_load":2.7854354241855863,'
    '"target":4.0,"utilization":0.6963588560463966,"paid_bps":557,'
    '"burned_bps":243},"gate_slice":{"active_load":1.0,"target":5.0,'
    '"utilization":0.2,"paid_bps":240,"burned_bps":960}},'
    '"disable_continual_retests":false,"disable_dueling_seasons":false,'
    '"disable_top5_confirmations":false,"single_pass_generator_gate":false,'
    '"agent_stage1_quorum":3,"settings_version":7,"as_of":"2026-12-27T00:00:00Z"}'
)


def _receipt(
    track: str,
    tier: str,
    hotkey: str,
    days: float,
    *,
    coldkey: str | None = None,
    github: int | None = None,
    **extra: Any,
) -> PopiReceipt:
    shipped = NOW - timedelta(days=days)
    return PopiReceipt(
        receipt_id=uuid4(),
        track=track,
        miner_coldkey=coldkey or f"ck-{hotkey}",
        miner_hotkey=hotkey,
        submission_id=str(uuid4()),
        source_sha256="a" * 64,
        feature_slug="feature",
        feature_title="Feature",
        feature_summary="Summary.",
        impact_tier=tier,
        blog_post_url="https://heyditto.ai/blog/feature",
        private_merge_attestation_sha="b" * 64,
        council_verdict_json={"consensus": "unanimous_accept", "votes": []},
        contributor_github_user_id=github,
        minted_by="operator@example.com",
        shipped_at=shipped,
        taper_started_at=shipped,
        version=1,
        created_at=shipped,
        **extra,
    )


def _contribution(tier: str, hotkey: str, days: float, **kwargs: Any) -> PopiReceipt:
    return _receipt("merged_contribution", tier, hotkey, days, **kwargs)


def _existing() -> tuple[list[PopiReceipt], list[PopiEvaluation]]:
    receipts = [
        _receipt("agent", "T3", "hk-a", 9),
        _receipt("agent", "T2", "hk-b", 3),
        _receipt("generator", "T2", "hk-c", 5),
        _receipt("mac_runner_security", "T2", "hk-a", 11),
        _receipt("mac_runner_security", "T1", "hk-d", 2),
    ]
    evaluation = PopiEvaluation(
        evaluation_id=uuid4(),
        track="agent",
        submission_id="s1",
        miner_coldkey="ck-hk-b",
        miner_hotkey="hk-b",
        source_sha256="a" * 64,
        stage1_gate_passed=True,
        council_status="gate_only",
        council_votes_json=[],
        gate_slice_eligible=True,
        recorded_by="operator@example.com",
        evaluated_at=NOW - timedelta(days=1),
    )
    return receipts, [evaluation]


def _paying(share: int = 1000, **policy: Any) -> PopiSettingsValues:
    return PopiSettingsValues(
        mode="hybrid",
        agent_popi_share_bps=6400 - share,
        contribution_popi_share_bps=share,
        contribution_policy=PopiContributionPolicy(owner_confirmed=True, **policy),
    )


def test_a_zero_share_changes_no_byte_of_the_served_envelope() -> None:
    receipts, evaluations = _existing()
    contributions = [
        # New hotkeys and hotkeys the other buckets already pay.
        _contribution("T3", "hk-new", 1, github=1),
        _contribution("T3", "hk-a", 1, github=2),
        _contribution("T1", "hk-d", 90, github=3),
    ]
    for rows in (receipts, receipts + contributions, contributions + receipts):
        computed = lane.compute_popi_weights(
            receipts=rows,
            gate_evaluations=evaluations,
            settings=PopiSettingsValues(mode="hybrid"),
            as_of=NOW,
        )
        envelope = PopiWeightEnvelope(
            mode="hybrid",
            weights=computed.weights,
            burn_fraction=computed.burn_fraction,
            effective_burn_bps=computed.effective_burn_bps,
            bucket_utilization=computed.bucket_utilization,
            settings_version=7,
            as_of=NOW,
        )
        assert envelope.model_dump_json() == ENVELOPE_BEFORE_THE_BUCKET
        assert "contribution_popi" not in computed.effective_bucket_shares


def test_defaults_pay_nothing_and_shares_sum() -> None:
    settings = PopiSettingsValues()
    assert settings.contribution_popi_share_bps == 0
    assert settings.contribution_policy.owner_confirmed is False
    with pytest.raises(ValidationError, match="must equal 10000"):
        PopiSettingsValues(contribution_popi_share_bps=1)


def test_a_share_pays_credits_with_the_existing_taper() -> None:
    computed = lane.compute_popi_weights(
        receipts=[_contribution("T2", "hk-x", 30, github=1)],
        gate_evaluations=[],
        settings=_paying(),
        as_of=NOW,
    )
    credit = 3.0 * 2.0**-1.5
    assert computed.weights["hk-x"] == pytest.approx(0.1 * credit / 4.0)
    assert computed.rows[0].active_contribution_receipts == 1
    assert computed.bucket_utilization["contribution_popi"].target == 4.0


def test_one_person_cannot_raise_the_cap_with_more_keys() -> None:
    settings = _paying(max_active_credits_per_person=12.0)
    # GitHub 1 used two coldkeys, and the second coldkey also used GitHub 2.
    one_person = [
        _contribution("T3", "hk-1", 0, coldkey="ck-1", github=1),
        _contribution("T3", "hk-2", 0, coldkey="ck-2", github=1),
        _contribution("T3", "hk-3", 0, coldkey="ck-2", github=2),
    ]
    other = _contribution("T3", "hk-4", 0, coldkey="ck-4", github=4)
    credits = lane.contribution_active_credits(
        [*one_person, other], settings=settings, as_of=NOW
    )
    assert credits["hk-1"] + credits["hk-2"] + credits["hk-3"] == pytest.approx(12.0)
    assert credits["hk-4"] == pytest.approx(8.0)

    one_person[0].revoked_at = NOW
    after = lane.contribution_active_credits(one_person, settings=settings, as_of=NOW)
    assert "hk-1" not in after
    assert sum(after.values()) == pytest.approx(12.0)


def test_the_ordinary_mint_request_cannot_name_the_track() -> None:
    with pytest.raises(ValidationError, match="track"):
        PopiReceiptMintRequest.model_validate({"track": "merged_contribution"})


def test_policy_canonicalises_repos_and_operators() -> None:
    policy = PopiContributionPolicy.model_validate(
        {
            "target_repos": ["Ditto-Assistant/ditto-subnet"],
            "operators": [{"actor": " Op@Example.com ", "github_user_id": 5}],
        }
    )
    assert policy.target_repos == ["ditto-assistant/ditto-subnet"]
    assert policy.operators[0].actor == "op@example.com"
    with pytest.raises(ValidationError, match="one GitHub account"):
        PopiContributionPolicy.model_validate(
            {
                "operators": [
                    {"actor": "a@example.com", "github_user_id": 5},
                    {"actor": "b@example.com", "github_user_id": 5},
                ]
            }
        )
    with pytest.raises(ValidationError):
        PopiContributionPolicy(hold_days=6)


@pytest.fixture
def api(
    app: FastAPI,
    client: AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> AsyncClient:
    app.state.config = replace(app.state.config, admin_api_token=ADMIN_TOKEN)

    async def _session() -> AsyncIterator[AsyncSession]:
        async with session_maker() as session:
            yield session

    app.dependency_overrides[get_session] = _session
    return client


async def _put(
    api: AsyncClient, version: int, settings: dict[str, Any], **extra: Any
) -> Any:
    return await api.put(
        "/api/v1/admin/popi/settings",
        headers=HEADERS,
        json={
            "expected_version": version,
            "settings": {"mode": "off", **settings},
            "reason": "Exercise the contribution policy",
            "actor": "operator@example.com",
            "confirmation": "APPLY POPI OFF",
            **extra,
        },
    )


async def test_a_share_needs_the_owner_and_its_own_phrase(api: AsyncClient) -> None:
    split = {"agent_popi_share_bps": 6300, "contribution_popi_share_bps": 100}
    refused = await _put(api, 0, split)
    assert refused.status_code == 422
    assert "owner_confirmed" in refused.text

    confirmed = {**split, "contribution_policy": {"owner_confirmed": True}}
    refused = await _put(api, 0, confirmed)
    assert refused.status_code == 400
    assert "PAY CONTRIBUTION BUCKET 100" in refused.text

    applied = await _put(
        api,
        0,
        confirmed,
        contribution_share_confirmation="PAY CONTRIBUTION BUCKET 100",
    )
    assert applied.status_code == 200, applied.text
    assert applied.json()["settings"]["contribution_popi_share_bps"] == 100

    # A client that predates the bucket sends four shares that sum to 10000.
    old_client = await _put(api, 1, {"agent_popi_share_bps": 6400})
    assert old_client.status_code == 422
    assert "contribution_popi_share_bps is 100" in old_client.text

    zeroed = await _put(api, 1, {"contribution_popi_share_bps": 0})
    assert zeroed.status_code == 200, zeroed.text


async def test_a_partial_write_keeps_the_rest_of_the_policy(api: AsyncClient) -> None:
    first = await _put(
        api,
        0,
        {"contribution_policy": {"hold_days": 10, "staff_github_user_ids": [9]}},
    )
    assert first.status_code == 200, first.text
    assert (await _put(api, 1, {})).status_code == 200
    third = await _put(api, 2, {"contribution_policy": {"preview_share_bps": 200}})
    policy = third.json()["settings"]["contribution_policy"]
    assert policy["hold_days"] == 10
    assert policy["staff_github_user_ids"] == [9]
    assert policy["preview_share_bps"] == 200


async def _published(session: AsyncSession) -> tuple[Any, Any]:
    task_id, contribution_id = uuid4(), uuid4()
    session.add(
        PopiContributionTask(
            task_id=task_id,
            repo="ditto-assistant/ditto-subnet",
            issue_number=1,
            slug="fix-one",
            title="Fix one",
            scope="Scope.",
            acceptance_evidence="A test.",
            max_tier="T2",
            task_digest="c" * 64,
            published_by="operator@example.com",
            publish_reason="Wanted work",
            published_at=NOW - timedelta(days=20),
        )
    )
    await session.flush()
    session.add(
        PopiContribution(
            contribution_id=contribution_id,
            task_id=task_id,
            repo="ditto-assistant/ditto-subnet",
            pr_number=2,
            github_user_id=77,
            github_login="contributor",
            pr_created_at=NOW - timedelta(days=19),
            registered_by="operator@example.com",
            registered_at=NOW,
        )
    )
    await session.flush()
    return task_id, contribution_id


async def test_stored_receipts_leave_the_built_envelope_unchanged(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    receipts, _ = _existing()
    async with session_maker() as session, session.begin():
        await session.execute(update(PopiSettings).values(mode="hybrid"))
        session.add_all(receipts)
    async with session_maker() as session:
        before = await lane.build_weight_envelope(session, as_of=NOW)
    async with session_maker() as session, session.begin():
        task_id, contribution_id = await _published(session)
        session.add(
            _contribution(
                "T3",
                "hk-a",
                1,
                github=77,
                contribution_id=contribution_id,
                contribution_task_id=task_id,
            )
        )
    async with session_maker() as session:
        after = await lane.build_weight_envelope(session, as_of=NOW)
    assert before is not None and after is not None
    assert after.model_dump_json() == before.model_dump_json()
    assert "contribution" not in json.dumps(after.model_dump(mode="json"))


async def test_the_database_binds_receipts_to_a_registered_contribution(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    async with session_maker() as session, session.begin():
        task_id, contribution_id = await _published(session)
    bound = {"contribution_id": contribution_id, "contribution_task_id": task_id}

    async def refused(*receipts: PopiReceipt) -> None:
        with pytest.raises(IntegrityError):
            async with session_maker() as session, session.begin():
                session.add_all(receipts)

    await refused(_contribution("T1", "hk", 1))
    await refused(_contribution("T1", "hk", 1, github=78, **bound))
    await refused(_receipt("agent", "T1", "hk", 1, github=77, **bound))
    unproven = _contribution("T1", "hk", 1, github=77, **bound)
    unproven.private_merge_attestation_sha = None
    await refused(unproven)
    # One active receipt for a task.
    await refused(
        _contribution("T1", "hk", 1, github=77, **bound),
        _contribution("T1", "hk", 1, github=77, **bound),
    )


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE popi_contribution_tasks SET max_tier = 'T3'",
        "UPDATE popi_contribution_tasks SET max_tier = 'T3', closed_at = now(), "
        "closed_by = 'x', close_reason = 'y'",
        "DELETE FROM popi_contribution_tasks",
        "UPDATE popi_contributions SET github_user_id = 5",
        "DELETE FROM popi_contributions",
    ],
)
async def test_published_records_cannot_be_rewritten(
    session_maker: async_sessionmaker[AsyncSession], statement: str
) -> None:
    async with session_maker() as session, session.begin():
        await _published(session)
    with pytest.raises(DBAPIError):
        async with session_maker() as session, session.begin():
            await session.execute(text(statement))


async def test_a_contribution_receipt_keeps_its_proof_payee_and_no_catalog_entry(
    api: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    async with session_maker() as session, session.begin():
        task_id, contribution_id = await _published(session)
        receipt = _contribution(
            "T1",
            "hk",
            1,
            github=77,
            contribution_id=contribution_id,
            contribution_task_id=task_id,
        )
        receipt.shipped_at = None
        session.add(receipt)
        await session.flush()
        receipt_id = receipt.receipt_id

    async def change(version: int, **fields: Any) -> Any:
        return await api.post(
            f"/api/v1/admin/popi/receipts/{receipt_id}/update",
            headers=HEADERS,
            json={
                "expected_version": version,
                "reason": "Exercise the update action",
                "actor": "operator@example.com",
                "confirmation": f"UPDATE POPI RECEIPT {receipt_id}",
                **fields,
            },
        )

    for proof in (None, hashlib.sha256(b"another merge").hexdigest()):
        refused = await change(1, private_merge_attestation_sha=proof)
        assert refused.status_code == 409, refused.text
        assert "merge proof" in refused.text

    # The other shipping details still update, and never enter the catalog.
    updated = await change(1, blog_post_url="https://heyditto.ai/blog/a-fix")
    assert updated.status_code == 200, updated.text
    assert updated.json()["state"] == "merged"
    async with session_maker() as session:
        assert await session.get(PopiCapability, "feature") is None

    for column in (
        "contribution_id = NULL",
        "contribution_task_id = NULL",
        "contributor_github_user_id = 78",
    ):
        with pytest.raises(DBAPIError, match="payout fields cannot change"):
            async with session_maker() as session, session.begin():
                await session.execute(text(f"UPDATE popi_receipts SET {column}"))


async def test_a_task_closes_once(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    close = text(
        "UPDATE popi_contribution_tasks SET closed_at = now(), closed_by = 'x', "
        "close_reason = 'done'"
    )
    async with session_maker() as session, session.begin():
        await _published(session)
        await session.execute(close)
    with pytest.raises(DBAPIError):
        async with session_maker() as session, session.begin():
            await session.execute(close)


def inspect_table(model: Any) -> Table:
    return model.__table__


async def test_models_declare_the_constraints_the_database_has(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    async with session_maker() as session:
        rows = await session.execute(
            text(
                "SELECT conrelid::regclass::text, conname FROM pg_constraint "
                "WHERE contype = 'c' AND conrelid::regclass::text LIKE "
                "'popi_contribution%'"
            )
        )
        stored = {(table, name) for table, name in rows}
    # Postgres shortens long names; the dialect knows how the migration did it.
    preparer = postgresql.dialect().identifier_preparer
    declared = {
        (table.name, preparer.format_constraint(constraint))
        for table in map(
            inspect_table,
            (
                PopiContributionTask,
                PopiContribution,
                PopiContributionCheck,
                PopiContributionDecision,
            ),
        )
        for constraint in table.constraints
        if isinstance(constraint, CheckConstraint)
    }
    assert stored and declared == stored
