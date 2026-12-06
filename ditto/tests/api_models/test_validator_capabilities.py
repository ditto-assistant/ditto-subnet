"""Validation boundaries for the fixed heartbeat protocol-v7 contract."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from ditto.api_models.validator import ValidatorHeartbeatRequest
from ditto.api_models.validator_capabilities import (
    ComponentProvenance,
    ScorerBenchmarkCapability,
    ScorerLivenessProbe,
    ValidatorCapabilities,
    ValidatorComponentIdentity,
    ValidatorStackComponents,
    ValidatorStackIdentity,
)

_DIGEST = "sha256:" + "12" * 32
_REVISION = "ab" * 20
_V7_VECTOR = Path(__file__).parents[1] / "contract/validator_heartbeat_v7.json"
_V9_VECTOR = Path(__file__).parents[1] / "contract/validator_heartbeat_v9.json"


def _component(
    provenance: ComponentProvenance = "signed_descriptor",
) -> ValidatorComponentIdentity:
    return ValidatorComponentIdentity(
        image_digest=_DIGEST,
        source_revision=_REVISION,
        version="1.2.3",
        provenance=provenance,
    )


def _components(
    provenance: ComponentProvenance = "signed_descriptor",
) -> dict[str, ValidatorComponentIdentity]:
    return {
        name: _component(provenance)
        for name in (
            "ditto_subnet",
            "dittobench_api",
            "sandbox_docker",
            "model_relay",
            "pylon",
            "ollama",
        )
    }


def test_managed_stack_accepts_transition_and_current_component_sets() -> None:
    stack = ValidatorStackIdentity(
        mode="managed",
        compose_schema=1,
        release_descriptor_digest=_DIGEST,
        components=ValidatorStackComponents(**_components()),
    )
    assert stack.components.ollama is not None
    assert stack.components.ollama.image_digest == _DIGEST
    current = _components()
    current.pop("model_relay")
    current.pop("ollama")
    current_stack = ValidatorStackIdentity(
        mode="managed",
        compose_schema=1,
        release_descriptor_digest=_DIGEST,
        components=ValidatorStackComponents(**current),
    )
    assert current_stack.components.model_relay is None
    assert current_stack.components.ollama is None
    with_extra = ValidatorStackComponents(
        **(_components() | {"unexpected": _component()})
    )
    assert "unexpected" not in with_extra.model_dump()
    with pytest.raises(ValidationError):
        ValidatorStackIdentity(
            mode="managed",
            compose_schema=1,
            release_descriptor_digest=_DIGEST,
            components=ValidatorStackComponents(**_components("local_unverified")),
        )


def test_source_stack_cannot_claim_signed_descriptor_provenance() -> None:
    with pytest.raises(ValidationError):
        ValidatorStackIdentity(
            mode="source",
            compose_schema=1,
            release_descriptor_digest=None,
            components=ValidatorStackComponents(**_components()),
        )


def test_screened_image_capabilities_reject_unsafe_combinations() -> None:
    with pytest.raises(ValidationError):
        ValidatorCapabilities(
            screened_images=False,
            require_screened_image=True,
            source_build_fallback=False,
            full_stack_managed=False,
            stack_updater=False,
            sandbox_egress_restricted=True,
            executor_isolation="privileged_dind",
        )
    with pytest.raises(ValidationError):
        ValidatorCapabilities(
            screened_images=True,
            require_screened_image=False,
            source_build_fallback=True,
            full_stack_managed=False,
            stack_updater=True,
            sandbox_egress_restricted=True,
            executor_isolation="privileged_dind",
        )
    with pytest.raises(ValidationError):
        ValidatorCapabilities(
            screened_images=True,
            require_screened_image=False,
            source_build_fallback=False,
            full_stack_managed=False,
            stack_updater=False,
            sandbox_egress_restricted=True,
            executor_isolation="privileged_dind",
        )
    with pytest.raises(ValidationError):
        ValidatorCapabilities(
            screened_images=True,
            require_screened_image=True,
            source_build_fallback=True,
            full_stack_managed=False,
            stack_updater=False,
            sandbox_egress_restricted=True,
            executor_isolation="privileged_dind",
        )


def test_component_rejects_empty_or_unbounded_identity() -> None:
    with pytest.raises(ValidationError):
        ValidatorComponentIdentity(provenance="local_unverified")
    with pytest.raises(ValidationError):
        ValidatorComponentIdentity(version="x" * 65, provenance="local_unverified")


def test_scorer_benchmark_capability_fails_closed_without_verified_identity() -> None:
    verified = ScorerBenchmarkCapability(
        status="fresh_verified",
        supported_bench_versions=(2, 3),
        observed_at=1,
        software_version="1.2.3",
        source_revision=_REVISION,
    )
    assert verified.supported_bench_versions == (2, 3)
    verified_v4 = ScorerBenchmarkCapability(
        status="fresh_verified",
        supported_bench_versions=(2, 3, 4),
        observed_at=1,
        software_version="1.2.3",
        source_revision=_REVISION,
    )
    assert verified_v4.supported_bench_versions == (2, 3, 4)
    # Every post-v2 advertisement must be identity-bound. Pinning only v3 here
    # let (2, 4) — and any later bump — skip the fresh-verified requirement.
    for versions in ((2, 3), (2, 4), (2, 3, 4), (4,), (3,)):
        for status in ("legacy_v2", "unreachable", "identity_mismatch"):
            with pytest.raises(ValidationError):
                ScorerBenchmarkCapability(
                    status=status, supported_bench_versions=versions
                )

    with pytest.raises(ValidationError, match="v7 support requires exact"):
        ScorerBenchmarkCapability(
            status="fresh_verified",
            supported_bench_versions=(2, 7),
            observed_at=1,
            software_version="1.2.3",
            source_revision=_REVISION,
        )


def test_deterministic_v13_capability_preserves_old_signatures_and_is_strict() -> None:
    legacy = {
        "status": "fresh_verified",
        "supported_bench_versions": (13,),
        "observed_at": 1,
        "software_version": "1.2.3",
        "source_revision": _REVISION,
    }
    baseline = ScorerBenchmarkCapability.model_validate(legacy)
    assert "deterministic_v13_datasets" not in baseline.model_dump(mode="json")
    assert "v14_scored_runtime_env" not in baseline.model_dump(mode="json")
    assert (
        baseline.model_dump_json()
        == ScorerBenchmarkCapability.model_validate(
            legacy | {"deterministic_v13_datasets": False}
        ).model_dump_json()
    )
    assert ScorerBenchmarkCapability.model_validate(
        legacy | {"deterministic_v13_datasets": True}
    ).deterministic_v13_datasets
    for invalid in ("true", 1, None):
        with pytest.raises(ValidationError):
            ScorerBenchmarkCapability.model_validate(
                legacy | {"deterministic_v13_datasets": invalid}
            )
    with pytest.raises(ValidationError):
        ScorerBenchmarkCapability.model_validate(
            legacy
            | {"supported_bench_versions": (12,), "deterministic_v13_datasets": True}
        )


def test_dueling_slice_capability_is_additive_and_bounded() -> None:
    legacy = {
        "status": "fresh_verified",
        "supported_bench_versions": (15, 16),
        "observed_at": 1,
        "software_version": "1.2.3",
        "source_revision": _REVISION,
    }
    baseline = ScorerBenchmarkCapability.model_validate(legacy)
    # Absent unless advertised: an older validator signs the exact same bytes.
    assert "dueling_slice_bench_versions" not in baseline.model_dump(mode="json")
    dueling = ScorerBenchmarkCapability.model_validate(
        legacy | {"dueling_slice_bench_versions": [16]}
    )
    assert dueling.dueling_slice_bench_versions == (16,)
    for invalid in (
        legacy | {"dueling_slice_bench_versions": [15]},  # below the floor
        legacy | {"dueling_slice_bench_versions": [17]},  # not run by the scorer
        legacy
        | {
            "status": "unreachable",
            "supported_bench_versions": (),
            "dueling_slice_bench_versions": [],
        },
    ):
        with pytest.raises(ValidationError):
            ScorerBenchmarkCapability.model_validate(invalid)


def _runtime_env_packet(version: int) -> dict[str, object]:
    keys = ["DITTOBENCH_DB", "DITTOBENCH_MODEL"]
    material = f"scored-runtime-env-v1\n{version}\n{_REVISION}\n" + "\n".join(keys)
    return {
        "bench_version": version,
        "scope": "scorer-injected-env-only",
        "source_revision": _REVISION,
        "injected_keys": keys,
        "sha256": hashlib.sha256(material.encode()).hexdigest(),
    }


def test_heartbeat_protocol_v7_requires_both_typed_identity_sections() -> None:
    payload = json.loads(_V7_VECTOR.read_text())["request"]
    payload["signature"] = "ab" * 64
    assert ValidatorHeartbeatRequest.model_validate(payload).protocol_version == 7

    for missing in ("capabilities", "stack"):
        incomplete = payload.copy()
        incomplete.pop(missing)
        with pytest.raises(ValidationError):
            ValidatorHeartbeatRequest.model_validate(incomplete)

    legacy = payload | {"protocol_version": 6}
    with pytest.raises(ValidationError):
        ValidatorHeartbeatRequest.model_validate(legacy)

    v8_without_scorer = payload | {"protocol_version": 8}
    with pytest.raises(ValidationError):
        ValidatorHeartbeatRequest.model_validate(v8_without_scorer)

    v8 = json.loads(json.dumps(v8_without_scorer))
    v8["capabilities"]["scorer_benchmarks"] = {
        "status": "fresh_verified",
        "supported_bench_versions": (2, 3),
        "observed_at": 1,
        "software_version": "1.2.3",
        "source_revision": _REVISION,
    }
    assert ValidatorHeartbeatRequest.model_validate(v8).protocol_version == 8

    v7_with_scorer = v8 | {"protocol_version": 7}
    with pytest.raises(ValidationError):
        ValidatorHeartbeatRequest.model_validate(v7_with_scorer)


def test_heartbeat_protocol_v9_requires_per_component_stack_health() -> None:
    for fixture in json.loads(_V9_VECTOR.read_text()).values():
        payload = fixture["request"] | {"signature": "ab" * 64}
        request = ValidatorHeartbeatRequest.model_validate_json(json.dumps(payload))
        assert request.protocol_version == 9
        assert request.stack_health is not None

        without_health = {
            key: value for key, value in payload.items() if key != "stack_health"
        }
        with pytest.raises(ValidationError):
            ValidatorHeartbeatRequest.model_validate_json(json.dumps(without_health))

        downgraded = payload | {"protocol_version": 8}
        with pytest.raises(ValidationError):
            ValidatorHeartbeatRequest.model_validate_json(json.dumps(downgraded))

        v8 = without_health | {"protocol_version": 8}
        assert (
            ValidatorHeartbeatRequest.model_validate_json(
                json.dumps(v8)
            ).protocol_version
            == 8
        )


def test_a_scorer_probe_cannot_report_evidence_it_does_not_have() -> None:
    """The probe is evidence, so it must not be able to contradict itself.

    Both incidents behind heartbeat v15 looked identical on the wire: a status
    with every identity field null. The probe is what separates them, which is
    only worth anything if a broken scorer cannot describe itself as a working
    one.
    """
    served = ScorerLivenessProbe(
        outcome="served",
        observed_at=1_784_020_800,
        http_status=200,
        last_served_at=1_784_020_800,
    )
    assert served.consecutive_failures == 0

    with pytest.raises(ValidationError, match="no outstanding probe failures"):
        ScorerLivenessProbe(
            outcome="served",
            observed_at=1_784_020_800,
            http_status=200,
            last_served_at=1_784_020_800,
            consecutive_failures=2,
        )
    with pytest.raises(ValidationError, match="exactly when it got an answer"):
        ScorerLivenessProbe(
            outcome="connect_error", observed_at=1_784_020_800, http_status=502
        )
    with pytest.raises(ValidationError, match="must name its reason"):
        ScorerLivenessProbe(
            outcome="served_degraded",
            observed_at=1_784_020_800,
            http_status=200,
            consecutive_failures=1,
        )
    with pytest.raises(ValidationError, match="must have served its probe"):
        ScorerBenchmarkCapability(
            status="fresh_verified",
            supported_bench_versions=(2, 3),
            observed_at=1,
            software_version="1.2.3",
            source_revision=_REVISION,
            probe=ScorerLivenessProbe(
                outcome="timeout",
                observed_at=1_784_020_800,
                consecutive_failures=1,
            ),
        )
