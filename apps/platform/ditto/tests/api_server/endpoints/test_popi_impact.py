"""Tests for the measured-impact rule on agent PoPI receipts."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime
from hashlib import sha256
from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_models.popi import PopiImpactThresholds
from ditto.api_server.dependencies import get_session
from ditto.api_server.popi_impact import assess_blind, assess_impact
from ditto.db.models import PopiReceipt

ADMIN_TOKEN = "test-popi-admin-token-at-least-32-chars"
ADMIN_HEADERS = {"Authorization": f"Bearer {ADMIN_TOKEN}"}
ADMIN = "/api/v1/admin/popi"
PUBLIC = "/api/v1/public/popi"
SHA = "a" * 64
SLUG = "feature-one"
SUB = "sub-one"

GAIN = {
    "sample_size": 2000,
    "off_value": 0.70,
    "on_value": 0.74,
    "interval_low": 0.02,
    "interval_high": 0.06,
}
NEUTRAL = {
    "sample_size": 2000,
    "off_value": 0.70,
    "on_value": 0.70,
    "interval_low": -0.005,
    "interval_high": 0.005,
}
HARM = {
    "sample_size": 2000,
    "off_value": 0.70,
    "on_value": 0.66,
    "interval_low": -0.06,
    "interval_high": -0.02,
}
PREFERRED = {"on_preferred": 140, "off_preferred": 60, "ties": 0}


# --- The rule itself --------------------------------------------------------


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        (GAIN, "gain"),
        (NEUTRAL, "neutral"),
        (HARM, "harm"),
        # Exactly 2 points, which is not exact in binary floating point.
        ({**GAIN, "on_value": 0.72, "interval_low": 0.001}, "gain"),
        # Real but smaller than the smallest gain that counts.
        ({**GAIN, "on_value": 0.71, "interval_low": 0.001}, "neutral"),
        # Interval touches zero.
        ({**GAIN, "interval_low": 0.0}, "neutral"),
        ({**HARM, "interval_high": 0.0}, "not_measured"),
        # A small drop whose interval excludes zero is still a drop.
        (
            {
                **HARM,
                "on_value": 0.696,
                "interval_low": -0.007,
                "interval_high": -0.001,
            },
            "harm",
        ),
        # Too little data is never neutral, and never a gain.
        ({**NEUTRAL, "sample_size": 999}, "not_measured"),
        ({**GAIN, "sample_size": 999}, "not_measured"),
        ({**GAIN, "confidence_level": 0.90}, "not_measured"),
        # A drop of exactly 1 point is allowed; more than that is not.
        ({**NEUTRAL, "interval_low": -0.01, "interval_high": 0.01}, "neutral"),
        # Enough samples, but too noisy to rule out a 1 point drop.
        ({**NEUTRAL, "interval_low": -0.011, "interval_high": 0.011}, "not_measured"),
        ({**NEUTRAL, "interval_low": -0.04, "interval_high": 0.04}, "not_measured"),
    ],
)
def test_outcomes(changes: dict[str, Any], expected: str) -> None:
    values: dict[str, Any] = {
        "confidence_level": 0.95,
        "blind_on_preferred": None,
        "blind_off_preferred": None,
        "blind_ties": None,
        "thresholds": PopiImpactThresholds(),
    } | changes
    assert assess_impact(**values).outcome == expected


@pytest.mark.parametrize(
    ("on", "off", "ties", "expected"),
    [
        (None, None, None, "not_run"),
        (140, 60, 0, "preferred"),
        (60, 40, 0, "preferred"),
        (59, 41, 0, "no_clear_preference"),
        (99, 0, 0, "no_clear_preference"),  # one short of the minimum
        (60, 140, 0, "no_clear_preference"),
        (60, 10, 930, "no_clear_preference"),  # almost everyone saw no difference
    ],
)
def test_blind_preference(
    on: int | None, off: int | None, ties: int | None, expected: str
) -> None:
    assert (
        assess_blind(
            on_preferred=on,
            off_preferred=off,
            ties=ties,
            thresholds=PopiImpactThresholds(),
        )
        == expected
    )


# --- API --------------------------------------------------------------------


@pytest.fixture
def api(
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


async def _evaluation(api: AsyncClient, *, track: str = "agent") -> str:
    resp = await api.post(
        f"{ADMIN}/evaluations",
        headers=ADMIN_HEADERS,
        json={
            "track": track,
            "submission_id": SUB,
            "miner_coldkey": "ck",
            "miner_hotkey": "hk",
            "source_sha256": SHA,
            "stage1_gate_passed": True,
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["evaluation_id"]


async def _record(api: AsyncClient, body: dict[str, Any], **extra: Any) -> Response:
    payload = {
        "metric": "answer_correctness",
        "eval_set_commitment": "e" * 64,
        "code_revision": "c" * 40,
        "actor": "op@heyditto.ai",
        "confirmation": f"RECORD POPI IMPACT {SLUG}",
    }
    return await api.post(
        f"{ADMIN}/impact", headers=ADMIN_HEADERS, json=payload | body | extra
    )


async def _mint(api: AsyncClient, **extra: Any) -> Response:
    payload: dict[str, Any] = {
        "track": "agent",
        "miner_coldkey": "ck",
        "miner_hotkey": "hk",
        "submission_id": SUB,
        "source_sha256": SHA,
        "feature_slug": SLUG,
        "feature_title": "Feature",
        "feature_summary": "Summary.",
        "impact_tier": "T1",
        "blog_post_url": "https://heyditto.ai/blog/feature-one",
        "private_merge_attestation_sha": sha256(b"merge").hexdigest(),
        # The council override must not get around the impact rule.
        "council_verdict": {"consensus": "human_override", "votes": []},
        "actor": "op@heyditto.ai",
        "confirmation": f"MINT POPI RECEIPT {SLUG}",
    }
    return await api.post(
        f"{ADMIN}/receipts", headers=ADMIN_HEADERS, json=payload | extra
    )


OVERRIDE = {
    "impact_override_reason": "Owner approved before the test finished",
    "impact_override_confirmation": f"OVERRIDE POPI IMPACT {SLUG}",
}


async def test_unmeasured_agent_receipt_is_refused_and_writes_nothing(
    api: AsyncClient,
) -> None:
    refused = await _mint(api)
    assert refused.status_code == 409
    assert "no impact record" in refused.text
    assert (await api.get(f"{PUBLIC}/receipts")).json()["count"] == 0
    slugs = {
        c["slug"] for c in (await api.get(f"{PUBLIC}/capabilities")).json()["items"]
    }
    assert SLUG not in slugs


@pytest.mark.parametrize(
    ("body", "blind", "status"),
    [
        (GAIN, None, 201),
        (NEUTRAL, PREFERRED, 201),
        (NEUTRAL, None, 409),
        (NEUTRAL, {"on_preferred": 100, "off_preferred": 100}, 409),
        (HARM, PREFERRED, 409),
        ({**GAIN, "sample_size": 50}, PREFERRED, 409),
    ],
)
async def test_mint_follows_the_measured_outcome(
    api: AsyncClient,
    body: dict[str, Any],
    blind: dict[str, int] | None,
    status: int,
) -> None:
    evaluation_id = await _evaluation(api)
    recorded = await _record(
        api,
        body,
        evaluation_id=evaluation_id,
        feature_slug=SLUG,
        blind_comparison=blind,
    )
    assert recorded.status_code == 201, recorded.text
    assert recorded.json()["mintable"] is (status == 201)

    minted = await _mint(api)
    assert minted.status_code == status, minted.text
    if status == 201:
        row = minted.json()
        assert row["impact_record_id"] == recorded.json()["impact_record_id"]
        assert row["impact"]["outcome"] == recorded.json()["outcome"]
        assert row["impact_override"] is False


async def test_a_record_only_covers_its_own_feature_and_source(
    api: AsyncClient,
) -> None:
    evaluation_id = await _evaluation(api)
    await _record(api, GAIN, evaluation_id=evaluation_id, feature_slug=SLUG)
    other_feature = await _mint(
        api, feature_slug="feature-two", confirmation="MINT POPI RECEIPT feature-two"
    )
    assert other_feature.status_code == 409
    other_source = await _mint(api, source_sha256="b" * 64)
    assert other_source.status_code == 409
    assert "different source_sha256" in other_source.text
    overridden = await _mint(api, source_sha256="b" * 64, **OVERRIDE)
    assert overridden.status_code == 201, overridden.text
    assert overridden.json()["impact"]["outcome"] == "not_measured"
    assert overridden.json()["impact_record_id"] is None


async def test_override_is_explicit_and_public(api: AsyncClient) -> None:
    for incomplete in (
        {"impact_override_reason": OVERRIDE["impact_override_reason"]},
        OVERRIDE | {"impact_override_confirmation": f"MINT POPI RECEIPT {SLUG}"},
    ):
        assert (await _mint(api, **incomplete)).status_code == 400
    # A confirmation without a reason is not an override.
    phrase_only = {
        "impact_override_confirmation": OVERRIDE["impact_override_confirmation"]
    }
    assert (await _mint(api, **phrase_only)).status_code == 409
    blank = OVERRIDE | {"impact_override_reason": " " * 20}
    assert (await _mint(api, **blank)).status_code == 422

    minted = await _mint(api, **OVERRIDE)
    assert minted.status_code == 201, minted.text
    public = (await api.get(f"{PUBLIC}/receipts")).json()["items"][0]
    assert public["impact_override"] is True
    assert public["impact_override_reason"] == OVERRIDE["impact_override_reason"]
    assert public["impact"]["label"] == "Impact not measured"
    status = (await api.get(f"{ADMIN}/status", headers=ADMIN_HEADERS)).json()
    assert status["agent_receipts_impact_override"] == 1
    assert status["agent_receipts_impact_not_measured"] == 1


async def test_override_is_refused_when_it_is_not_needed(api: AsyncClient) -> None:
    evaluation_id = await _evaluation(api)
    await _record(api, GAIN, evaluation_id=evaluation_id, feature_slug=SLUG)
    assert (await _mint(api, **OVERRIDE)).status_code == 409


@pytest.mark.parametrize("track", ["generator", "mac_runner_security"])
async def test_other_tracks_keep_their_rules(api: AsyncClient, track: str) -> None:
    assert (await _mint(api, track=track, **OVERRIDE)).status_code == 422
    minted = await _mint(api, track=track)
    assert minted.status_code == 201, minted.text
    assert minted.json()["impact"] is None

    evaluation_id = await _evaluation(api, track=track)
    recorded = await _record(api, GAIN, evaluation_id=evaluation_id, feature_slug=SLUG)
    assert recorded.status_code == 422


async def test_corrections_append_and_the_newest_record_decides(
    api: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    evaluation_id = await _evaluation(api)
    subject = {"evaluation_id": evaluation_id, "feature_slug": SLUG}
    first = (await _record(api, GAIN, **subject)).json()

    # A second result cannot be added quietly beside the first.
    assert (await _record(api, HARM, **subject)).status_code == 409
    no_reason = await _record(
        api, HARM, **subject, supersedes_id=first["impact_record_id"]
    )
    assert no_reason.status_code == 422

    correction = {
        "supersedes_id": first["impact_record_id"],
        "correction_reason": "The first run used the wrong build",
    }
    second = await _record(api, HARM, **subject, **correction)
    assert second.status_code == 201, second.text
    # The chain cannot fork from a replaced record.
    assert (await _record(api, GAIN, **subject, **correction)).status_code == 409
    assert (await _mint(api)).status_code == 409

    history = (
        await api.get(
            f"{ADMIN}/impact", headers=ADMIN_HEADERS, params={"submission_id": SUB}
        )
    ).json()
    assert [r["outcome"] for r in history["items"]] == ["harm", "gain"]
    assert history["items"][0]["correction_reason"] == correction["correction_reason"]
    assert history["items"][1]["superseded_by_id"] == second.json()["impact_record_id"]
    assert history["items"][1]["mintable"] is False
    current = await api.get(
        f"{ADMIN}/impact",
        headers=ADMIN_HEADERS,
        params={"include_superseded": False},
    )
    assert [r["outcome"] for r in current.json()["items"]] == ["harm"]

    evaluations = (await api.get(f"{PUBLIC}/evaluations/{SUB}")).json()["items"]
    label = evaluations[0]["impact"][0]
    assert label["outcome"] == "harm"
    # Only the label is public. The feature may not be announced yet.
    assert label["feature_slug"] is None
    assert set(label) == {"outcome", "label", "feature_slug"}
    assert (await api.get(f"{PUBLIC}/impact")).status_code == 404

    for statement in (
        "UPDATE popi_impact_records SET outcome = 'gain'",
        "DELETE FROM popi_impact_records",
        "TRUNCATE popi_impact_records CASCADE",
    ):
        async with session_maker() as session:
            with pytest.raises(DBAPIError, match="append-only"):
                await session.execute(text(statement))


async def test_existing_receipt_is_labelled_without_being_rewritten(
    api: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    now = datetime.now(UTC)
    receipt_id = uuid4()
    async with session_maker() as session, session.begin():
        session.add(
            PopiReceipt(
                receipt_id=receipt_id,
                track="agent",
                miner_coldkey="ck",
                miner_hotkey="hk",
                submission_id=SUB,
                source_sha256=SHA,
                feature_slug=SLUG,
                feature_title="Feature",
                feature_summary="Summary.",
                impact_tier="T2",
                blog_post_url="https://heyditto.ai/blog/feature-one",
                private_merge_attestation_sha="1" * 64,
                council_verdict_json={"consensus": "unanimous_accept", "votes": []},
                shipped_at=now,
                minted_by="op@heyditto.ai",
                created_at=now,
            )
        )

    async def weight() -> float:
        board = (await api.get(f"{PUBLIC}/leaderboard")).json()
        return board["entries"][0]["agent_popi_weight"]

    before = (await api.get(f"{PUBLIC}/receipts")).json()["items"][0]
    assert before["impact"]["outcome"] == "not_measured"
    assert before["impact"]["label"] == "Impact not measured"
    assert before["impact_override"] is False
    paid = await weight()
    assert paid > 0

    # A later re-test changes the label only. Payout stays an operator decision.
    recorded = await _record(api, HARM, receipt_id=str(receipt_id))
    assert recorded.status_code == 201, recorded.text
    after = (await api.get(f"{PUBLIC}/receipts")).json()["items"][0]
    assert after["impact"] == {
        "outcome": "harm",
        "label": "Measured drop",
        "feature_slug": SLUG,
    }
    assert after["impact_record_id"] is None
    assert after["revoked_at"] is None
    assert await weight() == pytest.approx(paid, rel=1e-4)


@pytest.mark.parametrize(
    "bad",
    [
        {"interval_low": 0.0400001, "interval_high": 0.0399999},
        {"interval_low": 0.05},  # interval does not contain the effect
        {"eval_set_commitment": "short"},
        {"code_revision": "main"},
        {"outcome": "gain"},  # the server decides the outcome
        {"receipt_id": str(uuid4())},  # two subjects
        {"sample_size": 0},
    ],
)
async def test_invalid_records_are_refused(
    api: AsyncClient, bad: dict[str, Any]
) -> None:
    evaluation_id = await _evaluation(api)
    resp = await _record(
        api, {**GAIN, "evaluation_id": evaluation_id, "feature_slug": SLUG} | bad
    )
    assert resp.status_code == 422


async def _set(
    api: AsyncClient, version: int, settings: dict[str, Any]
) -> dict[str, Any]:
    resp = await api.put(
        f"{ADMIN}/settings",
        headers=ADMIN_HEADERS,
        json={
            "expected_version": version,
            "settings": settings,
            "reason": "Adjust impact thresholds",
            "actor": "op@heyditto.ai",
            "confirmation": "APPLY POPI OFF",
        },
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


async def test_thresholds_are_audited_and_apply_when_minting(
    api: AsyncClient,
) -> None:
    evaluation_id = await _evaluation(api)
    recorded = await _record(api, GAIN, evaluation_id=evaluation_id, feature_slug=SLUG)
    assert recorded.json()["settings_version"] == 0

    strict = PopiImpactThresholds(min_sample_size=5000).model_dump()
    await _set(api, 0, {"impact_thresholds": strict})
    refused = await _mint(api)
    assert refused.status_code == 409
    assert "current thresholds" in refused.text
    # The recorded outcome and the numbers that decided it do not move.
    stored = (await api.get(f"{ADMIN}/impact", headers=ADMIN_HEADERS)).json()["items"][
        0
    ]
    assert stored["outcome"] == "gain"
    assert stored["thresholds"]["min_sample_size"] == 1000

    # A client that does not know the field must not reset it.
    kept = await _set(api, 1, {"mode": "off"})
    assert kept["settings"]["impact_thresholds"]["min_sample_size"] == 5000

    status = (await api.get(f"{ADMIN}/status", headers=ADMIN_HEADERS)).json()
    audit = status["recent_audit"][-1]
    assert audit["before"]["impact_thresholds"]["min_sample_size"] == 1000
    assert audit["after"]["impact_thresholds"]["min_sample_size"] == 5000
    tracks = (await api.get(f"{PUBLIC}/tracks")).json()
    assert tracks["impact_thresholds"]["min_sample_size"] == 5000
    skill = (await api.get(f"{PUBLIC}/tracks/agent/SKILL.md")).text
    assert "at least 5000 questions" in skill
    assert "proposed and may change" in skill

    approved = PopiImpactThresholds(owner_confirmed=True).model_dump()
    confirmed = await _set(api, 2, {"impact_thresholds": approved})
    assert confirmed["settings"]["impact_thresholds"] == approved
    skill = (await api.get(f"{PUBLIC}/tracks/agent/SKILL.md")).text
    assert "proposed and may change" not in skill


async def test_ready_to_reward_offers_a_mint_that_works_as_is(
    api: AsyncClient,
) -> None:
    async def ready() -> list[dict[str, Any]]:
        resp = await api.get(f"{ADMIN}/ready-to-reward", headers=ADMIN_HEADERS)
        assert resp.status_code == 200, resp.text
        assert resp.json()["count"] == len(resp.json()["items"])
        return resp.json()["items"]

    async def evaluate(submission_id: str, status: str) -> str:
        vote = {
            "novelty": 4,
            "generalizability": 4,
            "product_fit": 4,
            "verdict": "accept",
            "impact_tier": "T2",
            "rationale": "Links records by time.",
        }
        resp = await api.post(
            f"{ADMIN}/evaluations",
            headers=ADMIN_HEADERS,
            json={
                "track": "agent",
                "submission_id": submission_id,
                "miner_coldkey": "ck",
                "miner_hotkey": "hk",
                "source_sha256": SHA,
                "stage1_gate_passed": True,
                "council_votes": [
                    vote | {"model_family": "gemini", "model_id": "g"},
                    vote | {"model_family": "openai", "model_id": "o"},
                ],
                "override_status": status,
                "override_tier": "T2" if status == "accepted" else None,
            },
        )
        assert resp.status_code == 201, resp.text
        return resp.json()["evaluation_id"]

    accepted = await evaluate(SUB, "accepted")
    pending = await evaluate("sub-pending", "needs_human_review")
    assert await ready() == []  # accepted, but not measured
    first = await _record(api, HARM, evaluation_id=accepted, feature_slug=SLUG)
    await _record(api, GAIN, evaluation_id=pending, feature_slug=SLUG)
    assert await ready() == []  # measured a drop; the other is not accepted
    await _record(
        api,
        GAIN,
        evaluation_id=accepted,
        feature_slug=SLUG,
        supersedes_id=first.json()["impact_record_id"],
        correction_reason="Fixed and measured again",
    )
    [item] = await ready()
    assert item["evaluation_id"] == accepted
    assert item["impact"]["outcome"] == "gain"
    draft = item["mint_request"]
    assert draft["feature_title"] == "Feature one"
    assert draft["feature_summary"] == "Links records by time."
    assert draft["council_verdict"]["consensus"] == "unanimous_accept"
    assert "shipped_at" not in draft

    minted = await api.post(
        f"{ADMIN}/receipts",
        headers=ADMIN_HEADERS,
        json=draft | {"confirmation": item["confirmation"], "actor": "op@x.ai"},
    )
    assert minted.status_code == 201, minted.text
    assert minted.json()["state"] == "confirmed"
    assert minted.json()["impact_tier"] == "T2"
    assert await ready() == []
