from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from ditto.api_server.confirmation_bundles import (
    ConfirmationCandidate,
    ConfirmationEligibilityMode,
    ConfirmationMode,
    ConfirmationPolicyError,
    ConfirmationState,
    full_confirmation_eligible,
    plausibly_crosses_base_cutoff,
    reward_eligible,
    select_confirmation_candidates,
)

_T0 = datetime(2026, 8, 8, 12, tzinfo=UTC)


def candidate(
    index: int,
    score: float,
    *,
    owner: str | None = None,
    stderr: float | None = 0.01,
    state: ConfirmationState = ConfirmationState.BASE_ONLY,
    full: float | None = None,
    version: int = 9,
    digest: str | None = None,
    minute: int | None = None,
) -> ConfirmationCandidate:
    return ConfirmationCandidate(
        agent_id=f"agent-{index:02d}",
        owner_id=owner or f"owner-{index:02d}",
        artifact_sha256=(f"{index + 1:064x}" if digest is None else digest),
        bench_version=version,
        base_composite=score,
        base_stderr=stderr,
        first_seen=_T0 + timedelta(minutes=index if minute is None else minute),
        confirmation_state=state,
        full_composite=full,
    )


def ids(rows: tuple[ConfirmationCandidate, ...]) -> list[str]:
    return [row.agent_id for row in rows]


class TestCandidateValidation:
    @pytest.mark.parametrize("owner_id", [None])
    def test_requires_owner_id(self, owner_id: str | None) -> None:
        with pytest.raises(ConfirmationPolicyError, match="agent and owner ids"):
            ConfirmationCandidate(
                agent_id="agent",
                owner_id=owner_id,  # type: ignore[arg-type]
                artifact_sha256="a" * 64,
                bench_version=9,
                base_composite=0.8,
                base_stderr=0.01,
                first_seen=_T0,
            )

    @pytest.mark.parametrize(
        "score",
        [
            float("nan"),
        ],
    )
    def test_rejects_invalid_base_composite(self, score: float) -> None:
        with pytest.raises(ConfirmationPolicyError, match="base_composite"):
            candidate(1, score)

    @pytest.mark.parametrize(
        "stderr",
        [
            float("nan"),
        ],
    )
    def test_rejects_invalid_base_stderr(self, stderr: float) -> None:
        with pytest.raises(ConfirmationPolicyError, match="base_stderr"):
            candidate(1, 0.8, stderr=stderr)

    @pytest.mark.parametrize(
        "full",
        [
            float("nan"),
        ],
    )
    def test_rejects_invalid_full_composite(self, full: float) -> None:
        with pytest.raises(ConfirmationPolicyError, match="full_composite"):
            candidate(1, 0.8, full=full)

    def test_requires_timezone_aware_first_seen(self) -> None:
        with pytest.raises(ConfirmationPolicyError, match="timezone-aware"):
            ConfirmationCandidate(
                agent_id="agent",
                owner_id="owner",
                artifact_sha256="a" * 64,
                bench_version=9,
                base_composite=0.8,
                base_stderr=0.01,
                first_seen=datetime(2026, 8, 8, 12),
            )

    def test_requires_enum_state(self) -> None:
        with pytest.raises(ConfirmationPolicyError, match="ConfirmationState"):
            candidate(1, 0.8, state="completed")  # type: ignore[arg-type]


class TestRewardEligibility:
    @pytest.mark.parametrize("version", range(1, 9))
    @pytest.mark.parametrize("mode", list(ConfirmationMode))
    def test_pre_v9_remains_authoritatively_eligible_without_bundle(
        self, version: int, mode: ConfirmationMode
    ) -> None:
        assert reward_eligible(candidate(1, 0.8, version=version), mode=mode)

    @pytest.mark.parametrize("mode", [ConfirmationMode.SHADOW])
    def test_nonactivation_modes_preserve_existing_v9_base_authority(
        self, mode: ConfirmationMode
    ) -> None:
        assert reward_eligible(candidate(1, 0.8), mode=mode)
        assert not full_confirmation_eligible(candidate(1, 0.8))

    def test_completed_without_full_composite_fails_closed(self) -> None:
        row = candidate(1, 0.99, state=ConfirmationState.COMPLETED, full=None)
        assert not full_confirmation_eligible(row)
        assert not reward_eligible(row, mode=ConfirmationMode.ENFORCE)


class TestBaseCutoffComparison:
    def test_exact_tie_crosses_even_without_uncertainty(self) -> None:
        challenger = candidate(2, 0.80, stderr=None)
        cutoff = candidate(1, 0.80, stderr=None)
        assert plausibly_crosses_base_cutoff(challenger, cutoff, challenger_z=1.64) == (
            True,
            False,
        )

    @pytest.mark.parametrize(
        "z",
        [
            float("nan"),
        ],
    )
    def test_rejects_invalid_z(self, z: float) -> None:
        with pytest.raises(ConfirmationPolicyError, match="challenger_z"):
            plausibly_crosses_base_cutoff(
                candidate(1, 0.8), candidate(2, 0.8), challenger_z=z
            )


class TestOwnerGrouping:
    def test_one_base_representative_per_owner(self) -> None:
        rows = [
            candidate(1, 0.90, owner="same"),
            candidate(2, 0.80, owner="same"),
            candidate(3, 0.70, owner="other"),
        ]
        selection = select_confirmation_candidates(rows, top_n=5)
        assert ids(selection.base_board) == ["agent-01", "agent-03"]


class TestCandidateSelection:
    def test_score_threshold_can_select_more_than_legacy_top_n_cap(self) -> None:
        rows = [candidate(i, 0.99 - (i / 10_000)) for i in range(1, 20)]
        selection = select_confirmation_candidates(
            rows,
            top_n=1,
            eligibility_mode=ConfirmationEligibilityMode.SCORE_THRESHOLD,
            min_base_score_micros=950_000,
        )
        assert len(selection.selected) == 19

    @pytest.mark.parametrize(
        "threshold",
        [
            1_000_001,
        ],
    )
    def test_rejects_invalid_score_threshold(self, threshold: object) -> None:
        with pytest.raises(ConfirmationPolicyError, match="min_base_score_micros"):
            select_confirmation_candidates(
                [candidate(1, 0.99)],
                eligibility_mode=ConfirmationEligibilityMode.SCORE_THRESHOLD,
                min_base_score_micros=threshold,  # type: ignore[arg-type]
            )

    @pytest.mark.parametrize(
        "mode",
        [
            "rank",
        ],
    )
    def test_rejects_untyped_eligibility_mode(self, mode: object) -> None:
        with pytest.raises(
            ConfirmationPolicyError, match="ConfirmationEligibilityMode"
        ):
            select_confirmation_candidates(
                [candidate(1, 0.99)],
                eligibility_mode=mode,  # type: ignore[arg-type]
            )

    def test_top_n_selected_regardless_of_missing_uncertainty(self) -> None:
        rows = [candidate(i, 1 - i / 100, stderr=None) for i in range(1, 7)]
        selection = select_confirmation_candidates(rows, top_n=5)
        assert ids(selection.selected) == [f"agent-{i:02d}" for i in range(1, 6)]
        assert selection.missing_uncertainty_agent_ids == frozenset({"agent-06"})

    def test_challenger_outside_base_frontier_is_not_added(self) -> None:
        rows = [
            candidate(1, 0.90, stderr=0.001),
            candidate(2, 0.80, stderr=0.001),
            candidate(3, 0.70, stderr=0.001),
            candidate(4, 0.60, stderr=0.001),
            candidate(5, 0.50, stderr=0.001),
            candidate(6, 0.49, stderr=0.001),
        ]
        selection = select_confirmation_candidates(rows, top_n=5)
        assert selection.challenger_agent_ids == frozenset()
        assert "agent-06" not in ids(selection.selected)

    def test_pending_contains_only_not_reward_eligible_selected_rows(self) -> None:
        rows = [
            candidate(
                1,
                0.90,
                state=ConfirmationState.COMPLETED,
                full=0.90,
            ),
            candidate(2, 0.80),
        ]
        selection = select_confirmation_candidates(rows, top_n=2)
        assert ids(selection.pending) == ["agent-02"]

        # Bundle-key dedupe, tested separately, reuses the paid evidence. Owner
        # grouping must not erase either public submission from candidate state.

    def test_all_plausible_challengers_are_selected_deterministically(self) -> None:
        rows = [candidate(i, 0.9 - i / 100, stderr=0.05) for i in range(1, 15)]
        selection = select_confirmation_candidates(rows, top_n=5)
        assert ids(selection.selected) == [f"agent-{i:02d}" for i in range(1, 15)]

    def test_rejects_mixed_benchmark_versions(self) -> None:
        with pytest.raises(ConfirmationPolicyError, match="mix bench versions"):
            select_confirmation_candidates(
                [candidate(1, 0.9, version=9), candidate(2, 0.8, version=10)]
            )

    @pytest.mark.parametrize("version", [8])
    def test_rejects_pre_contract_candidate_axis(self, version: int) -> None:
        with pytest.raises(ConfirmationPolicyError, match="carrying base evidence"):
            select_confirmation_candidates([candidate(1, 0.9, version=version)])

    @pytest.mark.parametrize(
        "top_n",
        [
            11,
        ],
    )
    def test_rejects_invalid_top_n(self, top_n: int) -> None:
        with pytest.raises(ConfirmationPolicyError, match="top_n"):
            select_confirmation_candidates([candidate(1, 0.9)], top_n=top_n)
