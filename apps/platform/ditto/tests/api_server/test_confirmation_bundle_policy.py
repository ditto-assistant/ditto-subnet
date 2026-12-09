from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from ditto.api_server.confirmation_bundles import (
    MAX_TOP_N,
    CheckedSettings,
    ConfirmationBundleKey,
    ConfirmationBundleSettings,
    ConfirmationCandidate,
    ConfirmationEligibilityMode,
    ConfirmationMode,
    ConfirmationPolicyError,
    ConfirmationProfileRef,
    ConfirmationState,
    authorize_retest,
    reusable_completed_evidence,
    transition_confirmation_state,
)

_PROFILE = ConfirmationProfileRef(revision="launch-v1", checksum="a" * 64)
_T0 = datetime(2026, 8, 8, 12, tzinfo=UTC)


def settings(**overrides: object) -> ConfirmationBundleSettings:
    values: dict[str, object] = {
        "mode": ConfirmationMode.SHADOW,
        "eligibility_mode": ConfirmationEligibilityMode.RANK,
        "top_n": 5,
        "min_base_score_micros": 950_000,
        "daily_bundle_cap": 20,
        "daily_dollar_cap_microusd": 5_000_000,
        "per_bundle_request_cap": 100,
        "per_bundle_token_cap": 1_000_000,
        "profile": _PROFILE,
        "challenger_z": 1.64,
    }
    values.update(overrides)
    return ConfirmationBundleSettings(**values)  # type: ignore[arg-type]


def bundle_key(
    *,
    digest: str = "b" * 64,
    version: int = 9,
    profile_revision: str = "launch-v1",
    profile_checksum: str = "a" * 64,
    generation: int = 0,
) -> ConfirmationBundleKey:
    return ConfirmationBundleKey(
        artifact_sha256=digest,
        bench_version=version,
        profile_revision=profile_revision,
        profile_checksum=profile_checksum,
        retest_generation=generation,
    )


class TestProfileValidation:
    @pytest.mark.parametrize("revision", ["", "x" * 129])
    def test_rejects_invalid_revision(self, revision: str) -> None:
        with pytest.raises(ConfirmationPolicyError, match="profile revision"):
            ConfirmationProfileRef(revision=revision, checksum="a" * 64)


class TestSettingsValidation:
    @pytest.mark.parametrize(
        "mode", [ConfirmationMode.SHADOW, ConfirmationMode.ENFORCE]
    )
    @pytest.mark.parametrize(
        "field,value",
        [("daily_bundle_cap", 0), ("daily_dollar_cap_microusd", 0)],
    )
    def test_active_mode_requires_positive_daily_caps(
        self, mode: ConfirmationMode, field: str, value: int
    ) -> None:
        with pytest.raises(ConfirmationPolicyError, match="positive daily"):
            settings(mode=mode, **{field: value})

    @pytest.mark.parametrize(
        "mode",
        [
            "shadow",
        ],
    )
    def test_requires_mode_enum(self, mode: object) -> None:
        with pytest.raises(ConfirmationPolicyError, match="ConfirmationMode"):
            settings(mode=mode)

    @pytest.mark.parametrize(
        "top_n",
        [
            MAX_TOP_N + 1,
            True,
        ],
    )
    def test_rejects_top_n_outside_hard_bounds(self, top_n: object) -> None:
        with pytest.raises(ConfirmationPolicyError, match="top_n"):
            settings(top_n=top_n)

    @pytest.mark.parametrize(
        "mode",
        [
            "rank",
        ],
    )
    def test_requires_eligibility_mode_enum(self, mode: object) -> None:
        with pytest.raises(
            ConfirmationPolicyError, match="ConfirmationEligibilityMode"
        ):
            settings(eligibility_mode=mode)

    @pytest.mark.parametrize(
        "threshold",
        [
            1_000_001,
        ],
    )
    def test_rejects_min_base_score_outside_bounds(self, threshold: object) -> None:
        with pytest.raises(ConfirmationPolicyError, match="min_base_score_micros"):
            settings(min_base_score_micros=threshold)

    @pytest.mark.parametrize(
        "cap",
        [
            1_001,
        ],
    )
    def test_rejects_daily_bundle_cap_outside_bounds(self, cap: object) -> None:
        with pytest.raises(ConfirmationPolicyError, match="daily_bundle_cap"):
            settings(daily_bundle_cap=cap)

    @pytest.mark.parametrize(
        "cap",
        [
            2_000_000_001,
        ],
    )
    def test_rejects_daily_dollar_cap_outside_bounds(self, cap: object) -> None:
        with pytest.raises(ConfirmationPolicyError, match="daily_dollar"):
            settings(daily_dollar_cap_microusd=cap)

    @pytest.mark.parametrize(
        "cap",
        [
            0,
        ],
    )
    def test_rejects_request_cap_outside_bounds(self, cap: object) -> None:
        with pytest.raises(ConfirmationPolicyError, match="per_bundle_request_cap"):
            settings(per_bundle_request_cap=cap)

    @pytest.mark.parametrize(
        "cap",
        [
            0,
        ],
    )
    def test_rejects_token_cap_outside_bounds(self, cap: object) -> None:
        with pytest.raises(ConfirmationPolicyError, match="per_bundle_token_cap"):
            settings(per_bundle_token_cap=cap)

    @pytest.mark.parametrize(
        "z",
        [
            float("nan"),
        ],
    )
    def test_rejects_invalid_challenger_z(self, z: float) -> None:
        with pytest.raises(ConfirmationPolicyError, match="challenger_z"):
            settings(challenger_z=z)


class TestSettingsChecksum:
    def test_checked_settings_factory_accepts_exact_checksum(self) -> None:
        value = settings()
        checked = CheckedSettings.create(value)
        assert checked.settings == value
        assert checked.checksum == value.checksum

    def test_checked_settings_rejects_payload_mismatch(self) -> None:
        first = settings(top_n=5)
        second = settings(top_n=6)
        with pytest.raises(ConfirmationPolicyError, match="does not match"):
            CheckedSettings(settings=second, checksum=first.checksum)

    @pytest.mark.parametrize(
        "checksum",
        [
            "A" * 64,
        ],
    )
    def test_checked_settings_rejects_malformed_checksum(self, checksum: str) -> None:
        with pytest.raises(ConfirmationPolicyError, match="settings checksum"):
            CheckedSettings(settings=settings(), checksum=checksum)


class TestBundleKey:
    @pytest.mark.parametrize(
        "digest",
        [
            "B" * 64,
        ],
    )
    def test_rejects_invalid_artifact_digest(self, digest: str) -> None:
        with pytest.raises(ConfirmationPolicyError, match="artifact sha256"):
            bundle_key(digest=digest)

    @pytest.mark.parametrize(
        "version",
        [
            0,
        ],
    )
    def test_rejects_invalid_version(self, version: int) -> None:
        with pytest.raises(ConfirmationPolicyError, match="bench_version"):
            bundle_key(version=version)

    @pytest.mark.parametrize(
        "generation",
        [
            -1,
        ],
    )
    def test_rejects_invalid_generation(self, generation: int) -> None:
        with pytest.raises(ConfirmationPolicyError, match="retest_generation"):
            bundle_key(generation=generation)

    def test_for_candidate_changes_with_artifact(self) -> None:
        a = ConfirmationCandidate(
            agent_id="one",
            owner_id="owner",
            artifact_sha256="d" * 64,
            bench_version=9,
            base_composite=0.8,
            base_stderr=0.01,
            first_seen=_T0,
        )
        b = replace(a, agent_id="two", artifact_sha256="e" * 64)
        assert ConfirmationBundleKey.for_candidate(
            a, _PROFILE
        ) != ConfirmationBundleKey.for_candidate(b, _PROFILE)


class TestEvidenceReuse:
    def test_exact_completed_key_is_reusable(self) -> None:
        key = bundle_key()
        assert reusable_completed_evidence(key, ConfirmationState.COMPLETED, key)


class TestRetestGeneration:
    def test_retest_generation_is_not_reusable_as_original(self) -> None:
        original = bundle_key()
        retest = authorize_retest(
            original, ConfirmationState.COMPLETED, operator_authorized=True
        )
        assert not reusable_completed_evidence(
            original, ConfirmationState.COMPLETED, retest
        )

    def test_retest_requires_operator_authorization(self) -> None:
        with pytest.raises(ConfirmationPolicyError, match="requires operator"):
            authorize_retest(
                bundle_key(),
                ConfirmationState.COMPLETED,
                operator_authorized=False,
            )

    @pytest.mark.parametrize(
        "state",
        [
            ConfirmationState.FAILED,
        ],
    )
    def test_retest_requires_completed_evidence(self, state: ConfirmationState) -> None:
        with pytest.raises(ConfirmationPolicyError, match="only completed"):
            authorize_retest(bundle_key(), state, operator_authorized=True)


class TestStateTransitions:
    @pytest.mark.parametrize("state", list(ConfirmationState))
    def test_self_transition_is_invalid(self, state: ConfirmationState) -> None:
        with pytest.raises(ConfirmationPolicyError, match="invalid confirmation"):
            transition_confirmation_state(state, state)

    def test_budget_block_can_resume_without_fabricating_lease(self) -> None:
        state = transition_confirmation_state(
            ConfirmationState.BASE_ONLY, ConfirmationState.BLOCKED_BUDGET
        )
        state = transition_confirmation_state(state, ConfirmationState.PENDING)
        state = transition_confirmation_state(state, ConfirmationState.LEASED)
        assert state == ConfirmationState.LEASED
