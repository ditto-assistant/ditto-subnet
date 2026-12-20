"""Unit tests for Bench v20 scorer-side realization bank builder and guards."""

from __future__ import annotations

import asyncio
import hashlib
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.dueling import (
    DuelingRealizationBankFillRequest,
    DuelingRealizationSkeletonEntry,
)
from ditto.api_models.generator import GeneratorCompetitionSettings
from ditto.api_server.dueling_realization import (
    DEFAULT_REALIZER_MODEL,
    REALIZATION_ATTEMPTS_DETAIL_KEY,
    REALIZATION_BANK_CONTRACT,
    REALIZATION_BANK_DETAIL_KEY,
    REALIZATION_STATS_DETAIL_KEY,
    RealizationBankError,
    _build_batch_prompt,
    accumulate_slice_realization_stats,
    bank_digest,
    build_slice_realization_spec,
    check_decoy_skeleton,
    check_paraphrase_skeleton,
    fill_season_realization_bank,
)
from ditto.api_server.endpoints.admin_dueling import _PRIVATE_DETAIL_KEYS
from ditto.db.models import DuelingSeason, DuelingSlicePreparation


def _digest(text: str) -> str:
    return hashlib.sha256(" ".join(text.split()).encode("utf-8")).hexdigest()


def _make_season(
    *,
    bench_version: int = 20,
    season_index: int = 26300,
    status: str = "open",
) -> DuelingSeason:
    now = datetime.now(UTC)
    secret = b"0123456789abcdef0123456789abcdef"
    return DuelingSeason(
        id=uuid4(),
        bench_version=bench_version,
        season_index=season_index,
        shadow=False,
        status=status,
        commitment="a" * 64,
        secret=secret,
        committed_at=now,
        rounds_per_season=1,
        anchor_block=1000,
        anchor_block_hash="0x" + "b" * 64,
        season_seed="c" * 64 if status != "committed" else None,
        columns=[] if status != "committed" else None,
        opened_at=now if status != "committed" else None,
        detail={},
    )


def test_check_paraphrase_and_decoy_guards() -> None:
    orig = "{S0} switched from {S1} to {S2} after Monday at 'NorthDock'."
    assert (
        check_paraphrase_skeleton(
            orig, "After Monday at 'NorthDock', {S0} moved from {S1} over to {S2}."
        )
        is None
    )
    assert check_paraphrase_skeleton(orig, "{S0} moved to {S2}.") == "slot_mismatch"
    assert (
        check_paraphrase_skeleton(
            orig, "After Monday at 'NorthDock', {S0} never switched from {S1} to {S2}."
        )
        == "negation_flip"
    )
    assert (
        check_paraphrase_skeleton(
            orig, "{S0} likes {S1} and {S2} at 'NorthDock' on Monday."
        )
        == "dropped_change_cue"
    )
    assert (
        check_paraphrase_skeleton(
            orig, "After Monday, {S0} switched from {S1} to {S2}."
        )
        == "dropped_quoted_handle"
    )
    assert (
        check_paraphrase_skeleton("{S0} checks every {S1}.", "{S0} checks {S1}.")
        == "dropped_quantifier"
    )
    assert (
        check_paraphrase_skeleton("{S0} visited {S1}.", "{S0} visited {S1} {oops}.")
        == "stray_brace"
    )

    assert (
        check_decoy_skeleton(
            "{S0} is a regular at {S1}.",
            "{S0} walked past {S1} once and decided against going in.",
        )
        is None
    )
    assert (
        check_decoy_skeleton("{S0} is a regular at {S1}.", "{S0} is a regular at {S1}.")
        == "identical_to_original"
    )
    assert (
        check_decoy_skeleton("{S0} is a regular at {S1}.", "{S0} never went.")
        == "slot_mismatch"
    )


def test_build_slice_realization_spec_gates_version_and_posture() -> None:
    season_v19 = _make_season(bench_version=19)
    season_v20 = _make_season(bench_version=20)
    settings_off = GeneratorCompetitionSettings(realizer_posture="off")
    settings_shadow = GeneratorCompetitionSettings(
        realizer_posture="shadow",
        realizer_decoys_per_case=2,
        rx_solved_weight=0.25,
    )
    settings_enforce = GeneratorCompetitionSettings(
        realizer_posture="enforce",
        realizer_model="openai/gpt-oss-20b",
        realizer_decoys_per_case=3,
        rx_solved_weight=0.3,
    )

    assert (
        build_slice_realization_spec(season=season_v19, settings=settings_enforce)
        is None
    )
    assert (
        build_slice_realization_spec(season=season_v20, settings=settings_off) is None
    )

    shadow_spec = build_slice_realization_spec(
        season=season_v20, settings=settings_shadow
    )
    assert shadow_spec is not None
    assert shadow_spec.posture == "shadow"
    assert shadow_spec.model == DEFAULT_REALIZER_MODEL
    assert shadow_spec.decoys_per_case == 2
    assert shadow_spec.rx_solved_weight == 0.25
    assert shadow_spec.season_secret_hex == season_v20.secret.hex()
    assert shadow_spec.bank is not None
    assert shadow_spec.bank.contract == REALIZATION_BANK_CONTRACT

    enforce_spec = build_slice_realization_spec(
        season=season_v20, settings=settings_enforce
    )
    assert enforce_spec is not None
    assert enforce_spec.posture == "enforce"
    assert enforce_spec.model == "openai/gpt-oss-20b"
    assert enforce_spec.decoys_per_case == 3
    assert enforce_spec.rx_solved_weight == 0.3

    assert REALIZATION_BANK_DETAIL_KEY in _PRIVATE_DETAIL_KEYS
    assert REALIZATION_ATTEMPTS_DETAIL_KEY in _PRIVATE_DETAIL_KEYS
    assert REALIZATION_STATS_DETAIL_KEY not in _PRIVATE_DETAIL_KEYS


def test_bank_digest_matches_go_digest() -> None:
    # Exact SHA-256 parity with Go challenge.RealizationBank.Digest()
    # (pinned in research/dittobench-datagen/challenge/realize_test.go).
    full_bank = {
        "contract": REALIZATION_BANK_CONTRACT,
        "model": "google/gemini-2.5-flash",
        "style_key": "season-style-1",
        "paraphrases": {
            "b": ["{S0} < {S1} & {S2} > ok\u2028line\u2029end"],
            "a": ["plain {S0}"],
        },
        "decoys": {"b": ["decoy {S0} & {S1}"]},
    }
    assert (
        bank_digest(full_bank)
        == "fcb39a930af469501c8afb34843b98d201ede240f0b696aaa4db4b724d0b1c61"
    )

    minimal_bank = {
        "contract": REALIZATION_BANK_CONTRACT,
        "model": "",
        "style_key": "",
        "paraphrases": {"a": ["only para {S0}"]},
        "decoys": {},
    }
    assert (
        bank_digest(minimal_bank)
        == "74408de72d412d623df6a2d409d66406976195bf6705cd45b54b1c78019c2fdb"
    )


def test_build_batch_prompt_honors_decoys_per_case() -> None:
    entry = DuelingRealizationSkeletonEntry(
        digest=_digest("{S0} visits {S1}."),
        kind="record",
        skeleton="{S0} visits {S1}.",
    )
    sys0, _ = _build_batch_prompt([entry], style_key="k0", decoys_per_case=0)
    assert 'For kind="record", return "decoys": [].' in sys0
    assert "DECOY" not in sys0

    sys1, _ = _build_batch_prompt([entry], style_key="k1", decoys_per_case=1)
    assert "generate 1 distinct semantic DECOY template" in sys1

    sys4, _ = _build_batch_prompt([entry], style_key="k4", decoys_per_case=4)
    assert "generate 4 distinct semantic DECOY templates" in sys4


@pytest.mark.asyncio
async def test_fill_season_realization_bank_monotonic_and_guarded(
    session: AsyncSession,
) -> None:
    season = _make_season(bench_version=20, status="open")
    season_id = season.id
    lease_id = uuid4()
    now = datetime.now(UTC)
    prep = DuelingSlicePreparation(
        id=uuid4(),
        season_id=season_id,
        run_seed=42,
        status="leased",
        lease_id=lease_id,
        lease_expires_at=now + timedelta(minutes=10),
        attempts=1,
    )
    session.add_all([season, prep])
    await session.commit()

    rec_skel = "{S0} is a regular at {S1}."
    q_skel = "Where is {S0} a regular?"
    rec_digest = _digest(rec_skel)
    q_digest = _digest(q_skel)
    req = DuelingRealizationBankFillRequest(
        lease_id=lease_id,
        season_id=season_id,
        skeletons=[
            DuelingRealizationSkeletonEntry(
                digest=rec_digest, kind="record", skeleton=rec_skel
            ),
            DuelingRealizationSkeletonEntry(
                digest=q_digest, kind="question", skeleton=q_skel
            ),
        ],
    )

    # Off posture refuses fill.
    with pytest.raises(RealizationBankError) as off_exc:
        await fill_season_realization_bank(
            session,
            payload=req,
            settings=GeneratorCompetitionSettings(realizer_posture="off"),
            inference_config=None,
        )
    assert off_exc.value.status_code == 409

    # Wrong lease refuses fill.
    with pytest.raises(RealizationBankError) as bad_lease:
        await fill_season_realization_bank(
            session,
            payload=req.model_copy(update={"lease_id": uuid4()}),
            settings=GeneratorCompetitionSettings(realizer_posture="shadow"),
            inference_config=None,
        )
    assert bad_lease.value.status_code == 409

    calls = 0

    async def fake_realizer(
        entries: list[DuelingRealizationSkeletonEntry],
        model: str,
        style_key: str,
        decoys_per_case: int,
    ) -> dict[str, dict[str, list[str]]]:
        nonlocal calls
        calls += 1
        assert model == "test/realizer-flash"
        assert decoys_per_case == 2
        assert style_key
        out: dict[str, dict[str, list[str]]] = {}
        for e in entries:
            if e.kind == "record":
                out[e.digest] = {
                    "paraphrases": [
                        "{S0} drops by {S1} all the time.",
                        "{S0} never visits {S1}.",  # rejected by negation_flip
                    ],
                    "decoys": [
                        "{S0} passed by {S1} last week and skipped going in.",
                        "{S0} heard about {S1} from a friend but never went.",
                        "{S0} is a regular at {S1}.",  # rejected as identical
                    ],
                }
            else:
                out[e.digest] = {
                    "paraphrases": ["Which spot counts {S0} as a regular?"],
                    "decoys": [],
                }
        return out

    settings = GeneratorCompetitionSettings(
        realizer_posture="shadow",
        realizer_model="test/realizer-flash",
        realizer_decoys_per_case=2,
    )
    resp1 = await fill_season_realization_bank(
        session,
        payload=req,
        settings=settings,
        inference_config=None,
        realizer_fn=fake_realizer,
    )
    assert calls == 1
    assert resp1.newly_realized == 2
    assert resp1.bank.paraphrases[rec_digest] == ["{S0} drops by {S1} all the time."]
    assert resp1.bank.decoys[rec_digest] == [
        "{S0} passed by {S1} last week and skipped going in.",
        "{S0} heard about {S1} from a friend but never went.",
    ]
    assert resp1.bank.paraphrases[q_digest] == ["Which spot counts {S0} as a regular?"]

    # Second call with same skeletons is a 100% cache hit (0 LLM calls).
    resp2 = await fill_season_realization_bank(
        session,
        payload=req,
        settings=settings,
        inference_config=None,
        realizer_fn=fake_realizer,
    )
    assert calls == 1
    assert resp2.newly_realized == 0
    assert resp2.bank_sha256 == resp1.bank_sha256

    # Verify stats accumulator.
    refreshed = await session.get(DuelingSeason, season_id)
    assert refreshed is not None
    accumulate_slice_realization_stats(
        refreshed,
        [
            {
                "posture": "shadow",
                "model": "test/realizer-flash",
                "bank_sha256": resp1.bank_sha256,
                "total_records": 30,
                "realized_records": 29,
                "fallback_records": 1,
                "total_questions": 35,
                "realized_questions": 35,
                "fallback_questions": 0,
                "decoys_injected": 70,
                "dropped_cases": 0,
                "rx_discounted_cases": 1,
            }
        ],
    )
    stats = (refreshed.detail or {}).get(REALIZATION_STATS_DETAIL_KEY)
    assert stats is not None
    assert stats["slices_realized"] == 1
    assert stats["decoys_injected"] == 70
    assert stats["rx_discounted_cases"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("decoy_count", [0, 1, 4])
async def test_fill_season_realization_bank_decoys_count_zero_one_and_four(
    session: AsyncSession,
    decoy_count: int,
) -> None:
    season = _make_season(
        bench_version=20, season_index=26400 + decoy_count, status="open"
    )
    season_id = season.id
    lease_id = uuid4()
    now = datetime.now(UTC)
    prep = DuelingSlicePreparation(
        id=uuid4(),
        season_id=season_id,
        run_seed=100 + decoy_count,
        status="leased",
        lease_id=lease_id,
        lease_expires_at=now + timedelta(minutes=10),
        attempts=1,
    )
    session.add_all([season, prep])
    await session.commit()

    rec_skel = "{S0} ordered {S1}."
    rec_digest = _digest(rec_skel)
    req = DuelingRealizationBankFillRequest(
        lease_id=lease_id,
        season_id=season_id,
        skeletons=[
            DuelingRealizationSkeletonEntry(
                digest=rec_digest, kind="record", skeleton=rec_skel
            )
        ],
    )
    seen_counts: list[int] = []

    async def fake_realizer(
        entries: list[DuelingRealizationSkeletonEntry],
        _model: str,
        _style_key: str,
        requested_decoys: int,
    ) -> dict[str, dict[str, list[str]]]:
        seen_counts.append(requested_decoys)
        return {
            entries[0].digest: {
                "paraphrases": ["{S0} placed an order for {S1}."],
                # Overproduce decoys to verify merge caps at decoys_per_case.
                "decoys": [
                    f"{{S0}} considered {{S1}} option {idx} and declined."
                    for idx in range(requested_decoys + 3)
                ],
            }
        }

    resp = await fill_season_realization_bank(
        session,
        payload=req,
        settings=GeneratorCompetitionSettings(
            realizer_posture="shadow",
            realizer_decoys_per_case=decoy_count,
        ),
        inference_config=None,
        realizer_fn=fake_realizer,
    )
    assert seen_counts == [decoy_count]
    assert len(resp.bank.decoys.get(rec_digest, [])) == decoy_count


@pytest.mark.asyncio
async def test_fill_season_realization_bank_caps_rejected_retries_and_refunds_transient(
    session: AsyncSession,
) -> None:
    season = _make_season(bench_version=20, status="open")
    season_id = season.id
    lease_id = uuid4()
    now = datetime.now(UTC)
    prep = DuelingSlicePreparation(
        id=uuid4(),
        season_id=season_id,
        run_seed=777,
        status="leased",
        lease_id=lease_id,
        lease_expires_at=now + timedelta(minutes=10),
        attempts=1,
    )
    session.add_all([season, prep])
    await session.commit()

    bad_skel = "{S0} works at {S1}."
    bad_digest = _digest(bad_skel)
    req = DuelingRealizationBankFillRequest(
        lease_id=lease_id,
        season_id=season_id,
        skeletons=[
            DuelingRealizationSkeletonEntry(
                digest=bad_digest, kind="record", skeleton=bad_skel
            )
        ],
    )
    settings = GeneratorCompetitionSettings(
        realizer_posture="shadow",
        realizer_decoys_per_case=2,
    )

    # Transient upstream failure must refund the reserved attempt.
    transient_calls = 0

    async def transient_fail_realizer(
        _entries: list[DuelingRealizationSkeletonEntry],
        _model: str,
        _style_key: str,
        _decoys: int,
    ) -> dict[str, dict[str, list[str]]]:
        nonlocal transient_calls
        transient_calls += 1
        raise RealizationBankError("upstream 503", status_code=503)

    with pytest.raises(RealizationBankError) as exc_info:
        await fill_season_realization_bank(
            session,
            payload=req,
            settings=settings,
            inference_config=None,
            realizer_fn=transient_fail_realizer,
        )
    assert exc_info.value.status_code == 503
    assert transient_calls == 1

    # Cancellation during external generation must also refund the attempt.
    async def cancelled_realizer(
        _entries: list[DuelingRealizationSkeletonEntry],
        _model: str,
        _style_key: str,
        _decoys: int,
    ) -> dict[str, dict[str, list[str]]]:
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await fill_season_realization_bank(
            session,
            payload=req,
            settings=settings,
            inference_config=None,
            realizer_fn=cancelled_realizer,
        )

    # Structurally rejected outputs consume attempts and stop retrying after the limit.
    rejected_calls = 0

    async def always_invalid_realizer(
        entries: list[DuelingRealizationSkeletonEntry],
        _model: str,
        _style_key: str,
        _decoys: int,
    ) -> dict[str, dict[str, list[str]]]:
        nonlocal rejected_calls
        rejected_calls += 1
        return {
            entries[0].digest: {
                "paraphrases": ["{S0} never works at {S1}."],  # negation_flip
                "decoys": ["{S0} works at {S1}."],  # identical_to_original
            }
        }

    for _ in range(4):
        resp = await fill_season_realization_bank(
            session,
            payload=req,
            settings=settings,
            inference_config=None,
            realizer_fn=always_invalid_realizer,
        )
        assert resp.newly_realized == 0
        assert bad_digest not in resp.bank.paraphrases

    # Capped at _MAX_ATTEMPTS_PER_SKELETON (2) paid calls despite 4 replays.
    assert rejected_calls == 2


@pytest.mark.asyncio
async def test_fill_season_realization_bank_partial_chunk_failure_keeps_successes(
    session: AsyncSession,
) -> None:
    season = _make_season(bench_version=20, season_index=26450, status="open")
    season_id = season.id
    lease_id = uuid4()
    now = datetime.now(UTC)
    prep = DuelingSlicePreparation(
        id=uuid4(),
        season_id=season_id,
        run_seed=888,
        status="leased",
        lease_id=lease_id,
        lease_expires_at=now + timedelta(minutes=10),
        attempts=1,
    )
    session.add_all([season, prep])
    await session.commit()

    # 12 skeletons split into two chunks (8 + 4) under _MAX_SKELETONS_PER_LLM_BATCH=8.
    entries = [
        DuelingRealizationSkeletonEntry(
            digest=_digest(f"{{S0}} visited place {idx} at {{S1}}."),
            kind="record",
            skeleton=f"{{S0}} visited place {idx} at {{S1}}.",
        )
        for idx in range(12)
    ]
    req = DuelingRealizationBankFillRequest(
        lease_id=lease_id,
        season_id=season_id,
        skeletons=entries,
    )
    chunk_calls = 0

    async def flaky_chunk_realizer(
        chunk: list[DuelingRealizationSkeletonEntry],
        _model: str,
        _style_key: str,
        _decoys: int,
    ) -> dict[str, dict[str, list[str]]]:
        nonlocal chunk_calls
        chunk_calls += 1
        if chunk_calls == 2:
            raise RealizationBankError("chunk 2 malformed JSON", status_code=503)
        return {
            e.digest: {
                "paraphrases": [f"Stopped by: {e.skeleton}"],
                "decoys": [
                    f"Skipped going: {e.skeleton}",
                    f"Ruled out: {e.skeleton}",
                ],
            }
            for e in chunk
        }

    settings = GeneratorCompetitionSettings(
        realizer_posture="shadow",
        realizer_decoys_per_case=2,
    )
    resp1 = await fill_season_realization_bank(
        session,
        payload=req,
        settings=settings,
        inference_config=None,
        realizer_fn=flaky_chunk_realizer,
    )
    assert chunk_calls == 2
    assert resp1.newly_realized == 8
    assert len(resp1.bank.paraphrases) == 8

    # Failed chunk 2's attempts were refunded; next fill gets the remaining 4.
    resp2 = await fill_season_realization_bank(
        session,
        payload=req,
        settings=settings,
        inference_config=None,
        realizer_fn=flaky_chunk_realizer,
    )
    assert chunk_calls == 3
    assert resp2.newly_realized == 4
    assert len(resp2.bank.paraphrases) == 12
