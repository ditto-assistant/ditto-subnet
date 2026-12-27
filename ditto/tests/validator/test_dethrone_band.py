"""Statistically-principled (indifference-band) KOTH dethroning.

A challenger must beat the incumbent by more than the **indifference band** =
max(fixed composite-point margin, z·√(se_c² + se_champ²)). With no per-entry
``composite_stderr`` the band is exactly the fixed composite-point margin.
"""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from ditto.validator.crn import confirmation_seeds
from ditto.validator.weights import (
    _beats,
    _dethrone_scores,
    _effective_composite,
    _effective_score_ceiling,
    _efficiency_stderr_scale,
    _entry_confirmations,
    _entry_seed_composites,
    _paired_dethrone,
    compute_weights,
    contested_confirmation_set,
    top5_confirmation_set,
)

_T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _e(
    miner: str,
    composite: float,
    *,
    stderr: float | None = None,
    confirmations: list[float] | None = None,
    seeds: list[int] | None = None,
    quorum_scores: list[float] | None = None,
    wave_scores: dict[int, list[float]] | None = None,
    continual_method: str | None = None,
    efficiency_bonus: float | None = None,
    efficiency_factor: float | None = None,
    efficiency_curve_version: int | None = None,
    v9_full_composite: float | None = None,
    bench_version: int | None = None,
    minutes: int = 0,
) -> Any:
    """A duck-typed ledger entry. ``stderr=None`` models a platform that does not
    surface ``composite_stderr`` (the field is simply absent); likewise
    ``confirmations=None`` / ``seeds=None`` model an absent
    ``confirmation_composites`` / ``confirmation_seeds``."""
    ns = SimpleNamespace(
        miner_hotkey=miner,
        agent_id=uuid4(),
        composite=composite,
        first_seen=_T0 + timedelta(minutes=minutes),
        sha256="ab" * 32,
    )
    if stderr is not None:
        ns.composite_stderr = stderr
    if confirmations is not None:
        ns.confirmation_composites = confirmations
    if seeds is not None:
        ns.confirmation_seeds = seeds
    if quorum_scores is not None:
        ns.score_proofs = [SimpleNamespace(composite=value) for value in quorum_scores]
    if wave_scores is not None:
        ns.confirmation_history = [
            SimpleNamespace(seed=seed, composite=value)
            for seed, values in wave_scores.items()
            for value in values
        ]
    if continual_method is not None:
        ns.continual_aggregate_method = continual_method
    if efficiency_bonus is not None:
        ns.efficiency_bonus = efficiency_bonus
    if efficiency_factor is not None:
        ns.efficiency_factor = efficiency_factor
    if efficiency_curve_version is not None:
        ns.efficiency_curve_version = efficiency_curve_version
    if v9_full_composite is not None:
        ns.v9_confirmation = SimpleNamespace(
            full_effective_micros=round(v9_full_composite * 1_000_000)
        )
    if bench_version is not None:
        ns.bench_version = bench_version
    return ns


# champ is first-seen (minutes=0); challenger comes later (minutes=1).
def _champ() -> Any:
    return _e("champ", 0.80, stderr=0.03, minutes=0)


class TestCappedStatisticalBand:
    _SHARES = (0.65, 0.14, 0.10, 0.07, 0.04)

    def test_ceiling_deadlock_does_not_admit_erratic_cohort_member(self) -> None:
        seeds = list(range(15))
        champion = _e("champ", 0.9975, confirmations=[0.9975] * 15, seeds=seeds)
        erratic = _e(
            "erratic",
            11 / 15,
            confirmations=[1.0] * 11 + [0.0] * 4,
            seeds=seeds,
            minutes=1,
        )

        weights = compute_weights(
            [champion, erratic],
            margin=0.007,
            tail_size=4,
            rank_shares=self._SHARES,
            dethrone_z=1.64,
            tie_pooling=True,
            statistical_band_cap=True,
        )
        assert weights == {"champ": 0.65, "erratic": 0.14}


class TestEfficiencyStderrScale:
    @pytest.mark.parametrize(
        ("factor", "expected"), [(0.85, 0.85), (1.0, 1.0), (1.1, 0.9)]
    )
    def test_curve_v3_uses_quality_transform_slope(
        self, factor: float, expected: float
    ) -> None:
        entry = _e(
            "a",
            0.5,
            bench_version=9,
            efficiency_factor=factor,
            v9_full_composite=0.5,
        )

        assert _efficiency_stderr_scale(entry) == pytest.approx(expected)


class TestTop5ConfirmationSet:
    def test_extends_past_the_legacy_sixteen_seed_horizon(self) -> None:
        champion = _e(
            "champ",
            0.9,
            bench_version=6,
        )
        seed_family = confirmation_seeds([str(champion.agent_id)], version=6, count=17)
        champion.confirmation_composites = [0.80, 1.00] * 8
        champion.confirmation_seeds = seed_family[:16]
        tail = _e(
            "tail",
            0.8,
            bench_version=6,
            minutes=1,
            confirmations=[0.70, 0.90] * 8,
            seeds=seed_family[:16],
        )

        plan = top5_confirmation_set(
            [tail, champion],
            current_version=6,
            margin=0.02,
            dethrone_z=1.64,
            tail_size=4,
            baseline_seeds=3,
            max_seeds=32,
        )

        assert plan is not None
        assert plan.anchor_seeds == tuple(seed_family)
        assert {member.seeds_to_score for member in plan.members} == {
            (seed_family[16],)
        }

    def test_stops_at_eight_when_seed_variance_is_already_tight(self) -> None:
        champion = _e("champ", 0.9, bench_version=6)
        seeds = confirmation_seeds([str(champion.agent_id)], version=6, count=8)
        champion.confirmation_composites = [0.9] * 8
        champion.confirmation_seeds = seeds
        tail = _e(
            "tail",
            0.8,
            bench_version=6,
            minutes=1,
            confirmations=[0.8] * 8,
            seeds=seeds,
        )

        assert (
            top5_confirmation_set(
                [tail, champion],
                current_version=6,
                margin=0.007,
                dethrone_z=1.64,
                tail_size=4,
                baseline_seeds=3,
                max_seeds=32,
            )
            is None
        )

    def test_ignores_stale_benchmark_entries(self) -> None:
        stale = _e("stale", 0.99, bench_version=5)
        assert (
            top5_confirmation_set(
                [stale],
                current_version=6,
                margin=0.02,
                dethrone_z=1.64,
                tail_size=4,
                baseline_seeds=3,
                max_seeds=16,
            )
            is None
        )

    @staticmethod
    def _ranked_pool(count: int) -> list[Any]:
        return [
            _e(f"m{rank:02d}", 0.90 - rank / 100, bench_version=6, minutes=rank)
            for rank in range(count)
        ]

    @staticmethod
    def _plan(pool: list[Any], **overrides: Any) -> Any:
        return top5_confirmation_set(
            pool,
            current_version=6,
            margin=0.02,
            dethrone_z=1.64,
            tail_size=4,
            baseline_seeds=3,
            max_seeds=16,
            catch_up_rate=2,
            **overrides,
        )

    def test_clamps_a_cohort_outside_the_agreed_band(self) -> None:
        """A platform cannot shrink the round below five or run a validator dry."""
        pool = self._ranked_pool(40)

        assert len(self._plan(pool, cohort_size=1).members) == 5
        assert len(self._plan(pool, cohort_size=999).members) == 25
        assert len(self._plan(pool, cohort_size=999, max_cohort_size=10).members) == 10


class TestEntryConfirmations:
    def test_out_of_range_or_non_finite_treated_as_absent(self) -> None:
        # A malformed list must degrade to the raw composite, never poison the
        # deterministic fold with a value one validator accepts and another does not.
        assert _entry_confirmations(_e("a", 0.5, confirmations=[0.4, 1.5])) is None
        assert _entry_confirmations(_e("a", 0.5, confirmations=[-0.1, 0.6])) is None
        assert (
            _entry_confirmations(_e("a", 0.5, confirmations=[float("nan"), 0.6]))
            is None
        )


class TestEffectiveComposite:
    def test_efficiency_bonus_multiplies_the_continual_mean(self) -> None:
        entry = _e(
            "a",
            0.8,
            quorum_scores=[0.7, 0.8, 0.9],
            wave_scores={10: [0.6], 20: [0.9]},
            continual_method="mean_after_quorum",
            efficiency_bonus=0.1,
        )

        assert _effective_composite(entry) == pytest.approx(0.78 * 1.1)

    @pytest.mark.parametrize("bonus", [-0.1, 0.1001, float("nan")])
    def test_invalid_efficiency_bonus_fails_closed(self, bonus: float) -> None:
        assert _effective_composite(
            _e("a", 0.73, efficiency_bonus=bonus)
        ) == pytest.approx(0.73)

    @pytest.mark.parametrize("factor", [0.8499, 1.1001, float("nan")])
    def test_invalid_efficiency_factor_fails_closed(self, factor: float) -> None:
        assert _effective_composite(
            _e(
                "a",
                0.73,
                efficiency_bonus=0.1,
                efficiency_factor=factor,
                v9_full_composite=0.73,
                bench_version=9,
            )
        ) == pytest.approx(0.73)

    def test_efficiency_factor_is_v9_only(self) -> None:
        entry = _e("a", 0.8, efficiency_factor=0.85, bench_version=8)

        assert _effective_composite(entry) == pytest.approx(0.8)

    def test_efficiency_factor_requires_full_v9_confirmation(self) -> None:
        entry = _e("a", 0.8, efficiency_factor=0.85, bench_version=9)

        assert _effective_composite(entry) == pytest.approx(0.8)

    def test_curve_v4_cannot_cross_a_higher_quality_tier(self) -> None:
        cheaper_lower = _e(
            "cheap-lower",
            0.99,
            efficiency_factor=100.0,
            efficiency_curve_version=4,
            v9_full_composite=0.99,
            bench_version=10,
            minutes=0,
        )
        higher = _e(
            "higher",
            0.997,
            efficiency_factor=1.0,
            efficiency_curve_version=4,
            v9_full_composite=0.997,
            bench_version=10,
            minutes=5,
        )

        assert _effective_composite(cheaper_lower) > _effective_composite(higher)
        weights = compute_weights(
            [cheaper_lower, higher],
            margin=0.007,
            tail_size=0,
            rank_shares=(1.0,),
            dethrone_z=1.64,
        )
        assert weights == {"higher": pytest.approx(1.0)}


class TestBeats:
    def test_curve_v3_upside_uses_headroom_slope_for_unpaired_stderr(self) -> None:
        champ = _e(
            "champ",
            0.4,
            stderr=0.04,
            bench_version=9,
            efficiency_factor=1.1,
            v9_full_composite=0.4,
        )
        challenger = _e(
            "challenger",
            0.5,
            stderr=0.04,
            bench_version=9,
            efficiency_factor=1.1,
            v9_full_composite=0.5,
            minutes=1,
        )
        lead = _effective_composite(challenger) - _effective_composite(champ)
        transformed_band = 1.64 * math.sqrt(2 * (0.04 * 0.9) ** 2)
        factor_scaled_band = 1.64 * math.sqrt(2 * (0.04 * 1.1) ** 2)

        assert transformed_band < lead < factor_scaled_band
        assert _beats(challenger, champ, margin=0.02, dethrone_z=1.64)


class TestEntrySeedComposites:
    def test_none_without_seeds(self) -> None:
        # confirmations present but no aligned seeds -> not pairable.
        assert _entry_seed_composites(_e("a", 0.8, confirmations=[0.8, 0.82])) is None

    def test_duplicate_or_negative_seed_is_absent(self) -> None:
        dup = _e("a", 0.8, confirmations=[0.9, 0.7, 0.8], seeds=[10, 10, 30])
        neg = _e("a", 0.8, confirmations=[0.9, 0.7, 0.8], seeds=[10, -1, 30])
        assert _entry_seed_composites(dup) is None
        assert _entry_seed_composites(neg) is None


class TestPairedDethrone:
    def test_none_when_no_shared_seeds(self) -> None:
        chal = _e("chal", 0.9, confirmations=[0.9, 0.92], seeds=[1, 2])
        champ = _e("champ", 0.8, confirmations=[0.8, 0.81], seeds=[3, 4])
        assert _paired_dethrone(chal, champ, 1.64) is None


class TestContestedConfirmationSet:
    """Near-band contested-dethrone selection: the champion + every
    current-version challenger inside the unpaired indifference band, skipped
    once the paired statistic can already decide every contested pair."""

    _KW: dict[str, Any] = {"current_version": 1, "margin": 0.02, "dethrone_z": 0.0}

    def test_in_band_challenger_selects_champion_and_challenger(self) -> None:
        champ = _e("5A" + "a" * 44, 0.80)
        chall = _e("5B" + "b" * 44, 0.79, minutes=1)  # deficit 0.01 <= band 0.02
        got = contested_confirmation_set([champ, chall], **self._KW)
        assert [e.agent_id for e in got] == [champ.agent_id, chall.agent_id]

    def test_clear_loss_is_not_contested(self) -> None:
        champ = _e("5A" + "a" * 44, 0.80)
        chall = _e("5B" + "b" * 44, 0.70, minutes=1)  # deficit 0.10 > band
        assert contested_confirmation_set([champ, chall], **self._KW) == []

    def test_stale_challenger_is_the_version_sweeps_job(self) -> None:
        champ = _e("5A" + "a" * 44, 0.80)
        chall = _e("5B" + "b" * 44, 0.79, minutes=1)
        champ.bench_version = 2
        # challenger carries no bench_version -> DEFAULT_BENCH_VERSION (1) < 2.
        got = contested_confirmation_set(
            [champ, chall], current_version=2, margin=0.02, dethrone_z=0.0
        )
        assert got == []

    def test_single_entry_ledger_has_no_contest(self) -> None:
        assert contested_confirmation_set([_e("5A" + "a" * 44, 0.8)], **self._KW) == []


class TestCeilingCappedBand:
    """The band must never ask for more score than the challenger can reach.

    The exponential decay is open-loop: it shrinks the band toward an assumed
    perfect 1.0 without reading the challenger's actual ceiling, so on a
    saturated benchmark it can require a score above the maximum and freeze the
    crown for good. These lock the closed-loop cap that fixes that.
    """

    # Bench v9/v10 memory scores in half-point steps over 251 cases, so the
    # smallest possible composite change is 0.25/251 -- one "score step".
    _STEP = 0.25 / 251
    _SATURATED = 0.997012  # the live plateau: 1.5 memory misses

    @staticmethod
    def _required(challenger: Any, champion: Any, *, clamp: bool) -> float:
        _observed, required = _dethrone_scores(
            challenger, champion, 0.007, 1.64, ceiling_band_clamp=clamp
        )
        return required

    def test_legacy_and_mixed_version_folds_are_byte_identical(self) -> None:
        # The cap rides the same v6+ opt-in as the decay it corrects.
        for challenger_version, champion_version in ((5, 5), (5, 9), (9, 5)):
            champ = _e("5A" + "a" * 44, self._SATURATED, bench_version=champion_version)
            chall = _e(
                "5B" + "b" * 44,
                self._SATURATED,
                bench_version=challenger_version,
                minutes=1,
            )
            assert self._required(chall, champ, clamp=True) == self._required(
                chall, champ, clamp=False
            )

    def test_efficiency_ceiling_sets_the_headroom(self) -> None:
        # Headroom is measured against the challenger's OWN score ceiling --
        # the live board runs on legacy bonuses, where that is 1 + bonus.
        champ = _e(
            "5A" + "a" * 44, self._SATURATED, bench_version=9, efficiency_bonus=0.10
        )
        chall = _e(
            "5B" + "b" * 44,
            self._SATURATED,
            bench_version=9,
            efficiency_bonus=0.02,
            minutes=1,
        )
        assert _effective_score_ceiling(chall) == pytest.approx(1.02)
        # The incumbent already scores above everything this challenger can
        # reach, so no positive band is clearable and none is charged.
        assert self._required(chall, champ, clamp=True) == pytest.approx(
            _effective_composite(champ)
        )
        assert not _beats(chall, champ, 0.007, 1.64, ceiling_band_clamp=True)


class TestCrownIncumbency:
    """``crown_mode: incumbent`` defends the crown from the served incumbent.

    The 2026-09-09 flap: UID 104's lineage anchor was older than UID 43's, so
    the classic walk made 104 the provisional champion on every read and 43 held
    the crown only while its official lead exceeded the (clamped) band. As the
    continual mean wobbled by a quantum the crown flipped 43 -> 104 -> 43 and
    eight validators took 0.42 vTrust twice. With the incumbent served, 43 opens
    the walk and 104 has to *clear* the band to take it back.
    """

    _SHARES = (0.65, 0.14, 0.10, 0.07, 0.04)

    def _flap(self) -> tuple[Any, Any]:
        # Senior lineage (older first_seen) trailing the holder by less than
        # the decayed 0.007 band at 0.80 -- exactly the shape of the live flap.
        senior = _e("5A" + "a" * 44, 0.7981, bench_version=12, minutes=0)
        holder = _e("5B" + "b" * 44, 0.8010, bench_version=12, minutes=60)
        return senior, holder


_LEGACY_LEDGER = json.loads(
    (
        Path(__file__).resolve().parents[1] / "fixtures/legacy_confirmation_ledger.json"
    ).read_text()
)["cases"]
