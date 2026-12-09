"""Hostile replay tests for the server-authoritative v9 evidence root."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, TypedDict
from uuid import UUID, uuid4

import pytest

from ditto.api_models.confirmation_bundles import (
    ConfirmationBundleMode,
    ConfirmationCompletionReport,
)
from ditto.api_server.confirmation_evidence import (
    ConfirmationEvidenceError,
    ConfirmationVerificationProfile,
    SyntheticBudgetPolicy,
    _validate_longmem,
    compute_subject_projection,
    confirmation_signing_message,
    evidence_digest,
    rebuild_confirmation_evidence,
)
from ditto.tests.confirmation_evidence_fixtures import (
    ARTIFACT_SHA256,
    ablation_envelope,
    longmem_envelope,
    unsigned_report,
    verification_profile,
)
from ditto_screening_protocol.confirmation_wire import longmem_envelope_from_go

_SETTINGS_SHA256 = "9" * 64


class SigningValues(TypedDict):
    reporter_hotkey: str
    bundle_id: UUID
    ticket_id: UUID
    deadline: datetime
    artifact_sha256: str
    profile_revision: str
    profile_checksum: str
    settings_revision: int
    settings_checksum: str
    retest_generation: int
    evidence_sha256: str


def rebuild(
    report: ConfirmationCompletionReport | None = None,
    *,
    mode: ConfirmationBundleMode = ConfirmationBundleMode.SHADOW,
    profile: ConfirmationVerificationProfile | None = None,
    artifact_sha256: str = ARTIFACT_SHA256,
    profile_revision: str | None = None,
    profile_checksum: str | None = None,
    settings_revision: int = 17,
    settings_checksum: str = _SETTINGS_SHA256,
    generation: int = 0,
):
    frozen = profile or verification_profile()
    return rebuild_confirmation_evidence(
        report or unsigned_report(artifact_sha256=artifact_sha256, mode=mode),
        artifact_sha256=artifact_sha256,
        profile_revision=profile_revision or frozen.revision,
        profile_checksum=profile_checksum or frozen.checksum(),
        settings_revision=settings_revision,
        settings_checksum=settings_checksum,
        retest_generation=generation,
        mode=mode,
        profile=frozen,
    )


class TestFrozenProfile:
    def test_checksum_binds_every_profile_component(self) -> None:
        profile = verification_profile()
        mutations = (
            replace(profile, revision="confirmation-v9-test-2"),
            replace(profile, longmem_profile_revision="longmem-v9-test-2"),
            replace(profile, longmem_profile_checksum="0" * 64),
            replace(profile, longmem_dataset_revision="dataset-2"),
            replace(profile, longmem_dataset_sha256="0" * 64),
            replace(profile, longmem_selector_revision="selector-v2"),
            replace(profile, longmem_selection_seed=388),
            replace(profile, longmem_cases_per_capability=3),
            replace(profile, longmem_seed_batch_pairs=32),
            replace(profile, longmem_projection_key_sha256="7" * 64),
            replace(
                profile,
                provider_lanes=(
                    replace(profile.provider_lanes[0], model="fallback/model"),
                    profile.provider_lanes[1],
                ),
            ),
            replace(
                profile,
                ablation_coordinator_policy=replace(
                    profile.ablation_coordinator_policy,
                    total_timeout_milliseconds=6_000,
                ),
            ),
            replace(profile, ablation_profile_revision="ablation-v9-test-2"),
            replace(profile, ablation_profile_checksum="0" * 64),
            replace(profile, ablation_dataset_sha256="0" * 64),
            replace(profile, ablation_threshold_manifest_sha256="0" * 64),
            replace(profile, ablation_selection_key_sha256="0" * 64),
            replace(profile, ablation_projection_key_sha256="8" * 64),
            replace(
                profile,
                embedding_ablation=replace(
                    profile.embedding_ablation, threshold_micros=300_000
                ),
            ),
            replace(
                profile,
                composite=replace(profile.composite, base_weight_bps=5_000),
            ),
        )
        for changed in mutations:
            if changed.composite.base_weight_bps + changed.composite.longmem_weight_bps:
                try:
                    checksum = changed.checksum()
                except ConfirmationEvidenceError:
                    continue
                assert checksum != profile.checksum()

    @pytest.mark.parametrize(
        "mutate,match",
        [
            (
                lambda p: replace(p, schema_version=2),
                "profile schema",
            ),
            (
                lambda p: replace(p, provider_lanes=()),
                "unconfigured",
            ),
            (
                lambda p: replace(
                    p, provider_lanes=(p.provider_lanes[0], p.provider_lanes[0])
                ),
                "duplicate",
            ),
            (
                lambda p: replace(
                    p,
                    composite=replace(p.composite, base_weight_bps=5_000),
                ),
                "sum",
            ),
        ],
    )
    def test_invalid_profiles_fail_closed(self, mutate, match: str) -> None:
        with pytest.raises(ConfirmationEvidenceError, match=match):
            mutate(verification_profile()).checksum()

    @pytest.mark.parametrize(
        "intervention,budget",
        [
            (
                "inference",
                SyntheticBudgetPolicy(8, 4096, 1, 0, 0),
            ),
            (
                "embedding",
                SyntheticBudgetPolicy(1, 0, 8, 16, 4096),
            ),
        ],
    )
    def test_ablation_budgets_cannot_mix_intervention_lanes(
        self,
        intervention: Literal["inference", "embedding"],
        budget: SyntheticBudgetPolicy,
    ) -> None:
        profile = verification_profile()
        policy = (
            profile.inference_ablation
            if intervention == "inference"
            else profile.embedding_ablation
        )
        if intervention == "inference":
            changed = replace(
                profile, inference_ablation=replace(policy, budget=budget)
            )
        else:
            changed = replace(
                profile, embedding_ablation=replace(policy, budget=budget)
            )
        with pytest.raises(ConfirmationEvidenceError, match="budget"):
            changed.checksum()


class TestLongMemReplay:
    def test_platform_accepts_real_go_official_zero_without_synthetic_receipts(
        self,
    ) -> None:
        path = (
            Path(__file__).resolve().parents[5]
            / "services"
            / "dittobench-api"
            / "internal"
            / "longmemeval"
            / "testdata"
            / "go_longmem_official_zero_v2.json"
        )
        envelope = longmem_envelope_from_go(json.loads(path.read_text()))
        base = verification_profile()
        lanes = tuple(
            sorted(envelope.evidence.provider_evidence, key=lambda row: row.lane)
        )
        policies = tuple(sorted(base.provider_lanes, key=lambda row: row.lane))
        profile = replace(
            base,
            longmem_profile_checksum=envelope.evidence.profile_checksum,
            longmem_dataset_revision=envelope.evidence.dataset_revision,
            longmem_dataset_sha256=envelope.evidence.dataset_sha256,
            provider_lanes=tuple(
                replace(
                    policy,
                    provider=row.provider,
                    profile_revision=row.profile_revision,
                    model=row.model,
                )
                for row, policy in zip(lanes, policies, strict=True)
            ),
        )

        verified = _validate_longmem(
            envelope,
            artifact_sha256=envelope.evidence.artifact_sha256,
            profile=profile,
        )
        assert verified.request_count == 0
        assert verified.provider_cost_microusd == 0
        assert all(
            row.receipt_set_sha256 == "" for row in verified.evidence.provider_evidence
        )

    def test_platform_accepts_exact_unused_reader_judged_official_zero(
        self,
    ) -> None:
        base = longmem_envelope()
        score = base.evidence.score.model_copy(
            update={
                "longmem_mean_micros": 0,
                "longmem_stderr_micros": 0,
                "per_capability": [
                    row.model_copy(update={"correct": 0, "mean_micros": 0})
                    for row in base.evidence.score.per_capability
                ],
            }
        )
        lanes = []
        for row in base.evidence.provider_evidence:
            if row.lane == "reader":
                lanes.append(
                    row.model_copy(
                        update={
                            "requests": 0,
                            "successes": 0,
                            "receipted_requests": 0,
                            "prompt_tokens": 0,
                            "completion_tokens": 0,
                            "total_tokens": 0,
                            "cost_usd_micros": 0,
                            "receipt_set_sha256": "",
                        }
                    )
                )
            else:
                lanes.append(
                    row.model_copy(
                        update={
                            "requests": 12,
                            "successes": 12,
                            "receipted_requests": 12,
                        }
                    )
                )
        evidence = base.evidence.model_copy(
            update={"score": score, "provider_evidence": lanes}
        )
        envelope = base.model_copy(
            update={
                "evidence": evidence,
                "evidence_sha256": evidence_digest(evidence),
                "request_count": 12,
                "input_tokens": 50,
                "output_tokens": 10,
                "provider_cost_microusd": 5_000,
            }
        )
        profile = verification_profile()
        profile = replace(
            profile,
            provider_lanes=tuple(
                replace(row, max_requests=12) if row.lane == "judge" else row
                for row in profile.provider_lanes
            ),
        )
        profile = replace(
            profile,
            longmem_profile_checksum=profile.longmem_checksum(),
        )
        evidence = evidence.model_copy(
            update={"profile_checksum": profile.longmem_profile_checksum}
        )
        envelope = envelope.model_copy(
            update={
                "evidence": evidence,
                "evidence_sha256": evidence_digest(evidence),
            }
        )
        verified = _validate_longmem(
            envelope,
            artifact_sha256=envelope.evidence.artifact_sha256,
            profile=profile,
        )
        assert verified.evidence.score.longmem_mean_micros == 0
        assert [row.requests for row in verified.evidence.provider_evidence] == [
            12,
            0,
        ]
        rebuilt = rebuild(
            unsigned_report().model_copy(update={"longmemeval": envelope}),
            profile=profile,
        )
        assert rebuilt.root.longmemeval.evidence.score.longmem_mean_micros == 0
        assert rebuilt.root.totals.request_count == 12
        assert rebuilt.root.totals.input_tokens == 50
        assert rebuilt.root.totals.output_tokens == 10
        assert rebuilt.root.totals.provider_cost_microusd == 5_000

        for changed in {
            "positive score": evidence.model_copy(
                update={"score": score.model_copy(update={"longmem_mean_micros": 1})}
            ),
            "judge count drift": evidence.model_copy(
                update={
                    "provider_evidence": [
                        row.model_copy(update={"requests": 11})
                        if row.lane == "judge"
                        else row
                        for row in lanes
                    ]
                }
            ),
        }.values():
            changed_envelope = envelope.model_copy(
                update={
                    "evidence": changed,
                    "evidence_sha256": evidence_digest(changed),
                }
            )
            with pytest.raises(
                (ConfirmationEvidenceError, ValueError),
                match="LongMem (macro mean|mixed provider form)",
            ):
                _validate_longmem(
                    changed_envelope,
                    artifact_sha256=changed.artifact_sha256,
                    profile=profile,
                )

    @pytest.mark.parametrize(
        "field,value,match",
        [
            ("artifact_sha256", "0" * 64, "artifact"),
            ("profile_checksum", "0" * 64, "profile"),
            ("dataset_sha256", "0" * 64, "dataset"),
        ],
    )
    def test_longmem_identity_tampering_is_rejected(
        self, field: str, value: object, match: str
    ) -> None:
        envelope = longmem_envelope()
        evidence = envelope.evidence.model_copy(update={field: value})
        report = unsigned_report().model_copy(
            update={"longmemeval": envelope.model_copy(update={"evidence": evidence})}
        )
        with pytest.raises(ConfirmationEvidenceError, match=match):
            rebuild(report)

    @pytest.mark.parametrize(
        "field,value,match",
        [
            ("longmem_mean_micros", 500_001, "macro mean"),
            ("longmem_stderr_micros", 204_125, "stderr"),
            ("case_count", 13, "case count"),
        ],
    )
    def test_longmem_aggregate_is_recomputed(
        self, field: str, value: int, match: str
    ) -> None:
        envelope = longmem_envelope()
        score = envelope.evidence.score.model_copy(update={field: value})
        evidence = envelope.evidence.model_copy(update={"score": score})
        report = unsigned_report().model_copy(
            update={"longmemeval": envelope.model_copy(update={"evidence": evidence})}
        )
        with pytest.raises(ConfirmationEvidenceError, match=match):
            rebuild(report)

    @pytest.mark.parametrize(
        "mutation,match",
        [
            ("reorder", "frozen order"),
            ("wrong_mean", "mean is not derived"),
            ("too_few", "needs two"),
        ],
    )
    def test_capability_rows_are_replayed(self, mutation: str, match: str) -> None:
        envelope = longmem_envelope()
        rows = list(envelope.evidence.score.per_capability)
        if mutation == "missing":
            rows.pop()
        elif mutation == "duplicate":
            rows[-1] = rows[0]
        elif mutation == "reorder":
            rows[0], rows[1] = rows[1], rows[0]
        elif mutation == "wrong_mean":
            rows[0] = rows[0].model_copy(update={"mean_micros": 500_001})
        else:
            rows[0] = rows[0].model_copy(update={"count": 1, "correct": 1})
        score = envelope.evidence.score.model_copy(
            update={"per_capability": tuple(rows)}
        )
        evidence = envelope.evidence.model_copy(update={"score": score})
        report = unsigned_report().model_copy(
            update={"longmemeval": envelope.model_copy(update={"evidence": evidence})}
        )
        with pytest.raises(ConfirmationEvidenceError, match=match):
            rebuild(report)

    @pytest.mark.parametrize(
        "field,value,match",
        [
            ("model", "fallback/model", "identity drift"),
            ("requests", 11, "frozen cap"),
            ("cost_usd_micros", 100_001, "frozen cap"),
        ],
    )
    def test_provider_lane_identity_and_caps_are_replayed(
        self, field: str, value: object, match: str
    ) -> None:
        envelope = longmem_envelope()
        lanes = list(envelope.evidence.provider_evidence)
        lanes[0] = lanes[0].model_copy(update={field: value})
        evidence = envelope.evidence.model_copy(update={"provider_evidence": lanes})
        report = unsigned_report().model_copy(
            update={"longmemeval": envelope.model_copy(update={"evidence": evidence})}
        )
        with pytest.raises(ConfirmationEvidenceError, match=match):
            rebuild(report)

    @pytest.mark.parametrize(
        "field,value",
        [
            ("request_count", 4),
            ("provider_cost_microusd", 15_001),
        ],
    )
    def test_longmem_envelope_totals_are_not_authoritative(
        self, field: str, value: int
    ) -> None:
        envelope = longmem_envelope().model_copy(update={field: value})
        report = unsigned_report().model_copy(update={"longmemeval": envelope})
        with pytest.raises(ConfirmationEvidenceError, match="envelope accounting"):
            rebuild(report)

    def test_nested_digest_is_reconstructed(self) -> None:
        envelope = longmem_envelope().model_copy(update={"evidence_sha256": "0" * 64})
        with pytest.raises(ConfirmationEvidenceError, match="digest"):
            rebuild(unsigned_report().model_copy(update={"longmemeval": envelope}))


class TestAblationReplay:
    @pytest.mark.parametrize(
        "field,value,match",
        [
            ("artifact_sha256", "0" * 64, "artifact"),
            ("profile_checksum", "0" * 64, "profile"),
            ("threshold_micros", 200_001, "profile"),
        ],
    )
    def test_ablation_profile_binding_is_replayed(
        self, field: str, value: object, match: str
    ) -> None:
        envelope = ablation_envelope("inference")
        evidence = envelope.evidence.model_copy(update={field: value})
        changed = envelope.model_copy(update={"evidence": evidence})
        report = unsigned_report().model_copy(update={"inference_ablation": changed})
        with pytest.raises(ConfirmationEvidenceError, match=match):
            rebuild(report)

    def test_mixed_run_coordinator_provenance_is_rejected(self) -> None:
        report = unsigned_report()
        evidence = report.inference_ablation.evidence.model_copy(
            update={"coordinator_sha256": "0" * 64}
        )
        inference = report.inference_ablation.model_copy(
            update={
                "evidence": evidence,
                "evidence_sha256": evidence_digest(evidence),
            }
        )
        changed = report.model_copy(update={"inference_ablation": inference})
        with pytest.raises(ConfirmationEvidenceError, match="one run coordinator"):
            rebuild(changed)

    def test_ablation_nested_digest_is_reconstructed(self) -> None:
        envelope = ablation_envelope("embedding").model_copy(
            update={"evidence_sha256": "0" * 64}
        )
        report = unsigned_report().model_copy(update={"embedding_ablation": envelope})
        with pytest.raises(ConfirmationEvidenceError, match="digest"):
            rebuild(report)


class TestSharedRootAndSubjectProjection:
    @pytest.mark.parametrize(
        "kwargs,match",
        [
            ({"artifact_sha256": "0" * 64}, "artifact"),
            ({"profile_checksum": "0" * 64}, "profile identity"),
            ({"settings_checksum": "not-a-sha"}, "settings checksum"),
        ],
    )
    def test_root_identity_cannot_be_substituted(
        self, kwargs: dict, match: str
    ) -> None:
        if "artifact_sha256" in kwargs:
            kwargs["report"] = unsigned_report()
        with pytest.raises(ConfirmationEvidenceError, match=match):
            rebuild(**kwargs)

    @pytest.mark.parametrize("factor", [1, 10001])
    def test_nonbinary_base_gate_is_rejected(self, factor: int) -> None:
        with pytest.raises(ConfirmationEvidenceError, match="binary|out of range"):
            compute_subject_projection(
                mode=ConfirmationBundleMode.ENFORCE,
                base_quality_micros=800_000,
                base_stderr_micros=20_000,
                base_model_factor_bps=factor,
                base_tool_factor_bps=10_000,
                verified=rebuild(mode=ConfirmationBundleMode.ENFORCE),
                composite=verification_profile().composite,
            )


class TestSigningDomain:
    def signing_values(self) -> SigningValues:
        return {
            "reporter_hotkey": "5Validator",
            "bundle_id": uuid4(),
            "ticket_id": uuid4(),
            "deadline": datetime(2026, 8, 8, 13, 4, 5, 6, tzinfo=UTC),
            "artifact_sha256": ARTIFACT_SHA256,
            "profile_revision": verification_profile().revision,
            "profile_checksum": verification_profile().checksum(),
            "settings_revision": 17,
            "settings_checksum": _SETTINGS_SHA256,
            "retest_generation": 0,
            "evidence_sha256": "0" * 64,
        }

    def test_naive_deadline_is_rejected(self) -> None:
        values = self.signing_values()
        values["deadline"] = datetime(2026, 8, 8)
        with pytest.raises(ConfirmationEvidenceError, match="timezone"):
            confirmation_signing_message(**values)
