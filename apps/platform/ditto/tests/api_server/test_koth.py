"""Contract tests for the public projection of ditto-subnet's KOTH fold."""

from __future__ import annotations

import json
import math
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from ditto.api_server.koth import (
    BLOCKS_PER_TEMPO,
    KothEntry,
    _dethrone_decision,
    _efficiency_stderr_scale,
    _paired_statistic,
    effective_composite,
    emission_allocation,
    emission_set,
    emission_shares,
    indistinguishable_from,
    koth_entries_from_ledger,
    project_koth,
    retest_cohort,
    tempo_index,
    top5_round_is_due,
)

_T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _entry(
    marker: int,
    composite: float,
    *,
    minutes: int,
    stderr: float | None = None,
    confirmations: tuple[float, ...] | None = None,
    seeds: tuple[int, ...] | None = None,
    bench_version: int = 1,
    quorum: tuple[float, ...] | None = None,
    waves: tuple[float, ...] | None = None,
    efficiency_bonus: float | None = None,
    efficiency_factor: float | None = None,
    efficiency_curve_version: int | None = None,
) -> KothEntry:
    return KothEntry(
        miner_hotkey="5" + str(marker) * 47,
        agent_id=UUID(int=marker),
        composite=composite,
        first_seen=_T0 + timedelta(minutes=minutes),
        raw_rank=marker,
        bench_version=bench_version,
        composite_stderr=stderr,
        quorum_composites=quorum,
        completed_wave_composites=waves,
        confirmation_composites=confirmations,
        confirmation_seeds=seeds,
        efficiency_bonus=efficiency_bonus,
        efficiency_factor=efficiency_factor,
        efficiency_curve_version=efficiency_curve_version,
    )


def test_wire_projection_uses_modern_continual_history_for_the_crown() -> None:
    """The pin projection must crown the same agent as the validator fold."""
    from ditto.api_models import LedgerEntry

    tea_id = UUID("2b38d4ba-84c3-42a5-8536-5b6808c28da8")
    aceron_id = UUID("d2db3c2d-845a-49dd-a5a7-220565105640")
    tea_history = [
        0.579671,
        0.781746,
        0.708357,
        0.771431,
        0.672000,
        0.691532,
        0.773150,
        0.757889,
        0.754746,
        0.728296,
        0.723026,
        0.680713,
        0.772821,
        0.700503,
        0.756775,
    ]
    aceron_history = [
        0.780463,
        0.777087,
        0.709116,
        0.698918,
        0.740944,
        0.719711,
        0.779429,
        0.772639,
        0.739666,
        0.756713,
        0.766487,
        0.755073,
        0.769070,
        0.781538,
        0.762603,
    ]

    def wire(
        *,
        agent_id: UUID,
        hotkey_digit: str,
        composite: float,
        quorum: tuple[float, float, float],
        history: list[float],
        minutes: int,
    ) -> LedgerEntry:
        return LedgerEntry.model_validate(
            {
                "miner_hotkey": "5" + hotkey_digit * 47,
                "agent_id": str(agent_id),
                "composite": composite,
                "n": 351,
                "first_seen": (_T0 + timedelta(minutes=minutes)).isoformat(),
                "sha256": "ab" * 32,
                "run_id": f"run-{hotkey_digit}",
                "seed": 1,
                "validator_hotkey": "5" + "9" * 47,
                "status": "scored",
                "bench_version": 12,
                "score_proofs": [
                    {
                        "validator_hotkey": "5" + str(index + 1) * 47,
                        "run_id": f"proof-{index}",
                        "composite": value,
                        "seed": index,
                    }
                    for index, value in enumerate(quorum)
                ],
                "confirmation_history": [
                    {
                        "seed": index,
                        "composite": value,
                        "validator_hotkey": "5" + "8" * 47,
                        "bench_version": 12,
                    }
                    for index, value in enumerate(history)
                ],
                "continual_aggregate_method": "mean_after_quorum",
            }
        )

    tea = wire(
        agent_id=tea_id,
        hotkey_digit="1",
        composite=0.773685,
        quorum=(0.750677, 0.773685, 0.780940),
        history=tea_history,
        minutes=0,
    )
    aceron = wire(
        agent_id=aceron_id,
        hotkey_digit="2",
        composite=0.717829,
        quorum=(0.507748, 0.717829, 0.737537),
        history=aceron_history,
        minutes=60,
    )

    lifted = koth_entries_from_ledger([tea, aceron])
    projection = project_koth(lifted, incumbent_agent_id=tea_id)

    assert [entry.raw_rank for entry in lifted] == [1, 2]
    assert effective_composite(lifted[0]) == pytest.approx(0.7309976666666667)
    assert effective_composite(lifted[1]) == pytest.approx(0.7373650555555555)
    assert projection is not None
    assert projection.champion.agent_id == aceron_id
    assert projection.tail[0].agent_id == tea_id
    decision = _dethrone_decision(lifted[1], lifted[0])
    assert decision.method == "paired"
    assert decision.dethrones


_LEGACY_LEDGER = json.loads(
    (
        Path(__file__).resolve().parents[5]
        / "ditto/tests/fixtures/legacy_confirmation_ledger.json"
    ).read_text()
)["cases"]


@pytest.mark.parametrize(
    "case", _LEGACY_LEDGER, ids=[case["name"] for case in _LEGACY_LEDGER]
)
def test_pin_folds_legacy_confirmation_arrays_as_the_validator_does(
    case: dict[str, Any],
) -> None:
    """#2990: legacy in-row arrays with no modern history are a median, not
    completed waves. ``ditto/tests/validator/test_dethrone_band.py`` folds these
    exact served bytes through the validator and asserts the same shares."""
    from ditto.api_models import LedgerEntry
    from ditto.api_server.ledger_pin import pin_expected_shares

    for item in case["entries"]:
        assert LedgerEntry.model_validate(item).model_dump(mode="json") == item
    pin = SimpleNamespace(
        entries=case["entries"], context={"served": {}}, incumbent_agent_id=None
    )
    projection = project_koth(
        koth_entries_from_ledger(
            [LedgerEntry.model_validate(item) for item in case["entries"]]
        )
    )
    shares = pin_expected_shares(pin)

    assert projection is not None
    assert projection.champion.miner_hotkey == case["champion"]
    assert shares is not None
    assert sorted(shares, key=lambda hotkey: -shares[hotkey]) == case["order"]
    assert shares == pytest.approx(case["expected_miner_shares"])


@pytest.mark.parametrize("bench_version", [9, 14])
def test_wire_projection_crowns_on_the_receipt_for_every_confirmation_version(
    bench_version: int,
) -> None:
    """The #2989 scenario: the pin crowns the receipt leader, not raw quorum.

    The validator fold reads the same receipt for every confirmation-capable
    version (``ditto/tests/validator/test_v9_reward_projection.py``); before
    #2989 it read it only at v9 and crowned ``a`` here while this projection
    crowned ``b``, so every weight receipt failed ``ledger_pin_mismatch``.
    """
    from ditto.api_models import LedgerEntry
    from ditto.api_models.validator import V9ConfirmationReceipt

    def wire(marker: int, raw: float, receipt_micros: int) -> LedgerEntry:
        entry = LedgerEntry.model_validate(
            {
                "miner_hotkey": "5" + str(marker) * 47,
                "agent_id": str(UUID(int=marker)),
                "composite": raw,
                "n": 351,
                "first_seen": (_T0 + timedelta(minutes=marker)).isoformat(),
                "sha256": "ab" * 32,
                "run_id": f"run-{marker}",
                "seed": 1,
                "validator_hotkey": "5" + "9" * 47,
                "status": "scored",
                "bench_version": bench_version,
                "score_proofs": [
                    {
                        "validator_hotkey": "5" + str(index + 1) * 47,
                        "run_id": f"proof-{index}",
                        "composite": raw,
                        "seed": index,
                    }
                    for index in range(3)
                ],
            }
        )
        # Only ``full_effective_micros`` reaches the projection; signature and
        # evidence-root verification is the validator transport's job.
        receipt = V9ConfirmationReceipt.model_construct(
            full_effective_micros=receipt_micros
        )
        return entry.model_copy(update={"v9_confirmation": receipt})

    a = wire(1, 0.80, 700_000)
    b = wire(2, 0.75, 780_000)
    lifted = koth_entries_from_ledger([a, b])
    projection = project_koth(lifted, incumbent_agent_id=None)

    assert [entry.composite for entry in lifted] == [0.70, 0.78]
    assert projection is not None
    assert projection.champion.agent_id == b.agent_id


def test_bounded_factor_is_v9_only() -> None:
    entry = _entry(1, 0.8, minutes=0, bench_version=8, efficiency_factor=0.85)

    assert effective_composite(entry) == pytest.approx(0.8)


@pytest.mark.parametrize(("factor", "expected"), [(0.85, 0.85), (1.1, 0.9)])
def test_curve_v3_stderr_scale_is_quality_transform_slope(
    factor: float, expected: float
) -> None:
    entry = _entry(1, 0.8, minutes=0, bench_version=9, efficiency_factor=factor)

    assert _efficiency_stderr_scale(entry) == pytest.approx(expected)


def test_curve_v4_unclamped_factor_uses_asymptotic_headroom() -> None:
    entry = _entry(
        1,
        0.997012,
        minutes=0,
        bench_version=10,
        efficiency_factor=1.5,
        efficiency_curve_version=4,
    )

    assert effective_composite(entry) == pytest.approx(
        0.997012 + (1.0 - 0.997012) * (1.0 - 1.0 / 1.5)
    )
    assert effective_composite(entry) < 1.0
    assert _efficiency_stderr_scale(entry) == pytest.approx(1.0 / 1.5)


def test_curve_v4_does_not_retie_at_the_old_cap() -> None:
    cheap = _entry(
        1,
        0.997012,
        minutes=10,
        bench_version=10,
        efficiency_factor=1.5,
        efficiency_curve_version=4,
    )
    dear = _entry(
        2,
        0.997012,
        minutes=0,
        bench_version=10,
        efficiency_factor=1.1,
        efficiency_curve_version=4,
    )

    projection = project_koth([dear, cheap])

    assert projection is not None
    assert projection.champion == dear
    assert projection.raw_leader == cheap
    assert effective_composite(cheap) > effective_composite(dear)
    assert projection.raw_leader_decision is not None
    assert projection.raw_leader_decision.dethrones is False


def test_curve_v3_still_neutralizes_a_factor_above_the_old_cap() -> None:
    entry = _entry(1, 0.8, minutes=0, bench_version=9, efficiency_factor=1.5)

    assert effective_composite(entry) == pytest.approx(0.8)


def test_indistinguishable_uses_headroom_slope_for_upside_stderr() -> None:
    cutoff = _entry(
        1, 0.5, minutes=0, stderr=0.04, bench_version=9, efficiency_factor=1.1
    )
    candidate = _entry(
        2, 0.4, minutes=1, stderr=0.04, bench_version=9, efficiency_factor=1.1
    )
    gap = effective_composite(cutoff) - effective_composite(candidate)
    transformed_tolerance = 1.64 * math.sqrt(2 * (0.04 * 0.9) ** 2)
    factor_scaled_tolerance = 1.64 * math.sqrt(2 * (0.04 * 1.1) ** 2)

    assert transformed_tolerance < gap < factor_scaled_tolerance
    assert not indistinguishable_from(candidate, cutoff, tolerance_z=1.64)


def test_ceiling_deadlock_pays_every_best_score_tie_beyond_tail_cutoff() -> None:
    entries = [
        _entry(1, 0.996348, minutes=0),
        *[_entry(marker, 0.997012, minutes=marker) for marker in range(2, 7)],
    ]
    projection = project_koth(entries, distinct_hotkeys=True)

    allocation = emission_allocation(entries, projection, tie_pooling=True)

    assert allocation.mode == "score_ceiling_pool"
    assert [entry.agent_id.int for entry in allocation.members] == [2, 3, 4, 5, 6]
    assert allocation.shares == pytest.approx((0.20,) * 5)


def test_attainable_threshold_keeps_ranked_tie_pooling() -> None:
    entries = [
        _entry(1, 0.90, minutes=0),
        *[_entry(marker, 0.905, minutes=marker) for marker in range(2, 6)],
    ]
    projection = project_koth(entries, distinct_hotkeys=True)

    allocation = emission_allocation(entries, projection, tie_pooling=True)

    assert allocation.mode == "ranked"
    assert allocation.shares == pytest.approx((0.65, 0.0875, 0.0875, 0.0875, 0.0875))


def test_paired_statistical_tie_pools_but_unpaired_stderr_does_not() -> None:
    incumbent = _entry(
        1,
        0.900,
        minutes=0,
        stderr=0.2,
        confirmations=(0.88, 0.90, 0.92),
        seeds=(1, 2, 3),
    )
    challenger = _entry(
        2,
        0.905,
        minutes=1,
        stderr=0.2,
        confirmations=(0.89, 0.895, 0.93),
        seeds=(1, 2, 3),
    )
    projection = project_koth([incumbent, challenger])

    assert projection is not None
    assert emission_shares(projection, tie_pooling=True) == pytest.approx(
        (0.395, 0.395)
    )

    without_pairs = project_koth(
        [
            _entry(1, 0.900, minutes=0, stderr=0.2),
            _entry(2, 0.905, minutes=1, stderr=0.2),
        ]
    )
    assert without_pairs is not None
    assert emission_shares(without_pairs, tie_pooling=True) == (0.65, 0.14)


def test_erratic_paired_member_cannot_join_tie_or_ceiling_cohort() -> None:
    seeds = tuple(range(15))
    champion = _entry(1, 0.9975, minutes=0, confirmations=(0.9975,) * 15, seeds=seeds)
    erratic = _entry(
        2,
        11 / 15,
        minutes=1,
        confirmations=(1.0,) * 11 + (0.0,) * 4,
        seeds=seeds,
    )
    projection = project_koth(
        [champion, erratic], distinct_hotkeys=True, statistical_band_cap=True
    )

    assert projection is not None
    assert emission_shares(projection, tie_pooling=True, statistical_band_cap=True) == (
        0.65,
        0.14,
    )
    allocation = emission_allocation(
        [champion, erratic],
        projection,
        tie_pooling=True,
        statistical_band_cap=True,
    )
    assert allocation.mode == "ranked"
    assert allocation.shares == (0.65, 0.14)


@pytest.mark.parametrize("champion_score", [0.90, 0.9975])
def test_low_variance_difference_below_margin_does_not_join_tie_or_cohort(
    champion_score: float,
) -> None:
    seeds = tuple(range(15))
    champion = _entry(
        1, champion_score, minutes=0, confirmations=(champion_score,) * 15, seeds=seeds
    )
    candidate_score = champion_score - 0.004
    candidate = _entry(
        2,
        candidate_score,
        minutes=1,
        confirmations=tuple(
            champion_score - (0.003 if seed % 2 else 0.005) for seed in seeds
        ),
        seeds=seeds,
    )
    paired = _paired_statistic(candidate, champion)
    assert paired is not None
    assert 0.0 < 1.64 * paired.standard_error < abs(paired.mean_difference) < 0.007
    projection = project_koth(
        [champion, candidate], distinct_hotkeys=True, statistical_band_cap=True
    )

    assert projection is not None
    assert projection.champion == champion
    if champion_score > 0.99:
        assert _dethrone_decision(
            candidate, champion, statistical_band_cap=True
        ).ceiling_deadlocked
    assert emission_shares(projection, tie_pooling=True, statistical_band_cap=True) == (
        0.65,
        0.14,
    )
    allocation = emission_allocation(
        [champion, candidate],
        projection,
        tie_pooling=True,
        statistical_band_cap=True,
    )
    assert allocation.mode == "ranked"
    assert allocation.shares == (0.65, 0.14)


def test_tie_aware_projection_deduplicates_hotkey_destinations() -> None:
    incumbent = _entry(1, 0.90, minutes=0)
    first = _entry(2, 0.80, minutes=1)
    duplicate = replace(_entry(3, 0.79, minutes=2), miner_hotkey=first.miner_hotkey)
    next_distinct = _entry(4, 0.70, minutes=3)

    projection = project_koth(
        [incumbent, first, duplicate, next_distinct], distinct_hotkeys=True
    )

    assert projection is not None
    assert [entry.miner_hotkey for entry in emission_set(projection)] == [
        incumbent.miner_hotkey,
        first.miner_hotkey,
        next_distinct.miner_hotkey,
    ]


def test_unpaired_dethrone_uses_headroom_slope_for_upside_stderr() -> None:
    incumbent = _entry(
        2, 0.4, minutes=0, stderr=0.04, bench_version=9, efficiency_factor=1.1
    )
    challenger = _entry(
        1, 0.5, minutes=1, stderr=0.04, bench_version=9, efficiency_factor=1.1
    )

    decision = _dethrone_decision(challenger, incumbent)
    expected_statistical_lead = 1.64 * math.sqrt(2 * (0.04) ** 2)

    assert decision.method == "unpaired"
    assert decision.statistical_lead == pytest.approx(expected_statistical_lead)
    assert decision.challenger_lead == pytest.approx(0.1)
    assert decision.dethrones


def test_bounded_factor_scales_each_paired_seeds_headroom_before_comparison() -> None:
    incumbent = _entry(
        2,
        0.99,
        minutes=0,
        confirmations=(0.99, 0.95, 0.90),
        seeds=(10, 20, 30),
        bench_version=9,
        efficiency_factor=1.1,
    )
    challenger = _entry(
        1,
        0.99,
        minutes=1,
        confirmations=(1.0, 1.0, 1.0),
        seeds=(10, 20, 30),
        bench_version=9,
        efficiency_factor=1.0,
    )

    statistic = _paired_statistic(challenger, incumbent)

    assert statistic is not None
    assert statistic.champion_reference == pytest.approx((0.99 + 0.95 + 0.90) / 3)
    assert statistic.mean_difference == pytest.approx(
        1.0 - statistic.champion_reference
    )
    assert len(statistic.differences) == 3


def _ranked_pool(count: int) -> list[KothEntry]:
    return [
        _entry(rank, 0.90 - rank / 100, minutes=rank) for rank in range(1, count + 1)
    ]


class TestTieTolerantEligibility:
    """The band exists so a rank cutoff cannot split an identical score."""

    def test_an_exact_tie_at_the_boundary_is_never_split(self) -> None:
        """Peyton's case: number 11 holds the same score as number 10.

        No stderr anywhere and a tolerance of zero -- the narrowest possible
        band. An exact tie still has to come in, because the only thing that
        separated the two was ``first_seen``.
        """
        pool = [_entry(rank, 0.90 - rank / 100, minutes=rank) for rank in range(1, 10)]
        tenth = _entry(10, 0.50, minutes=10)
        eleventh = _entry(11, 0.50, minutes=11)
        twelfth = _entry(12, 0.40, minutes=12)
        pool += [tenth, eleventh, twelfth]
        projection = project_koth(pool)

        assert len(retest_cohort(pool, projection, size=10)) == 10
        cohort = retest_cohort(pool, projection, size=10, max_size=25, tolerance_z=0.0)

        ids = [member.agent_id for member in cohort]
        assert ids[:10] == [UUID(int=i) for i in range(1, 11)]
        assert UUID(int=11) in ids
        # 12 is genuinely behind, so the band stops there rather than running on.
        assert UUID(int=12) not in ids


def _due_reign_tempos(
    max_tempo: int, *, base: int, doubling_k: int, cap: int, crown_block: int = 0
) -> list[int]:
    """Reign-tempos (from the crown) at which a round is due, for assertions."""
    return [
        t
        for t in range(max_tempo + 1)
        if top5_round_is_due(
            crown_block + t * BLOCKS_PER_TEMPO,
            crown_block,
            base=base,
            doubling_k=doubling_k,
            cap=cap,
        )
    ]


def test_backoff_disabled_when_base_non_positive() -> None:
    assert top5_round_is_due(0, 0, base=0, doubling_k=20, cap=8) is False
    assert top5_round_is_due(1440, 0, base=-1, doubling_k=20, cap=8) is False


def test_tempo_index_counts_360_block_windows() -> None:
    assert tempo_index(0) == 0
    assert tempo_index(359) == 0
    assert tempo_index(360) == 1
    assert tempo_index(1440) == 4


class TestCeilingCappedBand:
    """The projection must mirror the validator's ceiling-aware band cap.

    This is the number the board shows a miner as "what you need to score", so
    a projection that disagrees with the fold is worse than no explanation.
    """

    _SATURATED = 0.997012

    def _pair(self) -> tuple[KothEntry, KothEntry]:
        champion = _entry(1, self._SATURATED, minutes=0, bench_version=9)
        challenger = _entry(2, self._SATURATED, minutes=1, bench_version=9)
        return challenger, champion


class TestCrownIncumbency:
    """The projection must open the walk from the served incumbent, like the fold.

    The 2026-09-09 flap: a senior lineage inside the band retook the crown on
    every read as the continual mean wobbled. With an incumbent the senior
    lineage must clear the band to take it back.
    """

    def _flap(self) -> tuple[KothEntry, KothEntry]:
        senior = _entry(1, 0.7981, minutes=0, bench_version=12)
        holder = _entry(2, 0.8010, minutes=60, bench_version=12)
        return senior, holder
