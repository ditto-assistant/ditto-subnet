"""Versioned benchmark prerequisites shared by ticket and artifact APIs."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class BenchmarkContract:
    version: int
    minimum_screening_policy_version: int
    requires_screened_image: bool
    requires_inference_route_calibration: bool = False


_CONTRACTS = {
    # v2 predates screened images and must remain source-build compatible for
    # validators which do not update during the rolling v3 activation.
    2: BenchmarkContract(2, 1, False, False),
    # A v3 dataset is only released after a policy-9 screener has produced an
    # archive whose complete bytes were verified by the platform.
    3: BenchmarkContract(3, 9, True, False),
    # v4 supersedes v3 without relaxing any prerequisite: same policy-9 screener
    # floor and the same verified-archive requirement.
    4: BenchmarkContract(4, 9, True, False),
    # v5 adds chat-quality and trusted token-efficiency scoring. Shipping the
    # contract makes it a rollout target but does not activate it; the scorer
    # also withholds v5 capability until every provider baseline is calibrated.
    5: BenchmarkContract(5, 9, True, False),
    # v6 adds memory-as-data (stored-instruction) plus the multi-query,
    # non-verbatim, and passive-consolidation complexity cases. Same policy-9
    # screener floor and verified-archive requirement as v5; shipping the
    # contract makes it an operator rollout target without activating it.
    6: BenchmarkContract(6, 9, True, False),
    # v7 changes the consensus inference model to OpenRouter-served GPT-OSS
    # 20B and rotates the generated surface. Capability advertisement remains
    # separately gated on reviewed provider-specific starter-kit baselines;
    # this is the sole shipped era whose route contract includes calibration.
    7: BenchmarkContract(7, 9, True, True),
    # v8 is the urgent difficulty bump on the existing v7 infrastructure. It
    # keeps the policy-9 screener floor and verified archive requirement. The
    # deeper-history redesign is reserved for v9 rather than rushed into this
    # contract. Shipping this entry exposes an operator target; it does not
    # open or activate a rollout. Route admission is operational and
    # efficiency-ranked, not gated on the retired v7 calibration artifact.
    8: BenchmarkContract(8, 9, True, False),
    # v9 adds confirmation-gated scoring, LongMemEval evidence and an
    # agent-selected reasoning strategy. It retains the policy-9 screened-image
    # prerequisites. Publishing the contract only makes v9 discoverable to the
    # guarded rollout control plane; v8 remains authoritative until an operator
    # completes the existing rollout and activation workflow. Like v8, it uses
    # operational route health and efficiency rather than v7 calibration.
    9: BenchmarkContract(9, 9, True, False),
    # v10 replaces the closed generator surface with seed-scoped schemas,
    # state-dependent tool routing, computed memory, and linked metamorphic
    # programs. It retains policy-9 screened-image and post-v7 route
    # prerequisites. Shipping this contract exposes a guarded rollout target;
    # it does not open a rollout or change active benchmark authority.
    10: BenchmarkContract(10, 9, True, False),
    # v11 is the anti-template-fitting bump on the v9/v10 evidence stack: it keeps
    # LongMemEval and the trusted token-efficiency (curve-v3) path while rotating
    # the generated surface and adding metamorphic groups the champion emulators
    # cannot fit. It retains the same policy-9 screened-image and post-v7 route
    # prerequisites as v10. Shipping this contract exposes a guarded operator
    # rollout target; it does not open a rollout or change active benchmark
    # authority (activation remains a deliberate POST).
    11: BenchmarkContract(11, 9, True, False),
    # v12 is the anti-emulation bump on the v9..v11 evidence stack: it keeps
    # LongMemEval and the trusted token-efficiency path while adding the causal
    # model-dependence, answer-stuffing and inference-latency score gates, plus a
    # generated surface whose required operation is recoverable only from the
    # seeded records. It retains the same policy-9 screened-image and post-v7
    # route prerequisites as v11. Shipping this contract exposes a guarded
    # operator rollout target; it does not open a rollout or change active
    # benchmark authority (activation remains a deliberate POST).
    12: BenchmarkContract(12, 9, True, False),
    # v13 is the typed-semantic bump on the v9..v12 evidence stack (#1518): it
    # keeps LongMemEval, the trusted token-efficiency path and every v12 score
    # gate while grading through grader-only claim sets, a bounded monetary
    # share and an unregenerable surface pass; its own gates (catalog-present,
    # provenance, causal, cost factor, twin rule) ship behind shadow switches.
    # It retains the same policy-9 screened-image and post-v7 route
    # prerequisites as v12. Shipping this contract exposes a guarded operator
    # rollout target so the Platform can count v13-capable validators during
    # calibration; it does not open a rollout or change active benchmark
    # authority (activation remains a deliberate POST after the v13
    # qualification report).
    13: BenchmarkContract(13, 9, True, False),
    # v14 retains the v13 generator/grader surface with a distinct epoch and
    # action-scoped declarative over-call scoring. Availability is not activation.
    14: BenchmarkContract(14, 9, True, False),
    # v15 carries the v14 surface with a production-scale tool catalog
    # (connector tools the workspace has not linked) and opens the locked
    # decision lane to scored runs. Availability is not activation.
    15: BenchmarkContract(15, 9, True, False),
    # v16 is the dueling contract (docs/dueling-bench.md): a datagen half (the
    # v15 surface at the dueling profile) plus a five-column generator slice
    # delivered through dueling-slice-v1. Its tickets lease only with a ready
    # slice from an open dueling season, and only to validators that forward
    # 16 in dueling_slice_bench_versions. Availability is not activation.
    16: BenchmarkContract(16, 9, True, False),
    # v17 inherits the v16 dueling contract unchanged. Its own change is the
    # priced-cost-v2 scoring contract: $0.50 reference (down from $1.00), 0.3
    # floor (down from 0.6), and a steeper piecewise-linear penalty curve.
    # Zero-cost (zero-LLM-call) agents receive full factor 1.0 as before.
    17: BenchmarkContract(17, 9, True, False),
    # v18 is the accuracy contract: the v17 dueling contract with a hardened
    # first-party datagen half and the unlinked-connector reply rule (review
    # posture). Scoring is priced-cost-v2 unchanged. Availability is not
    # activation.
    18: BenchmarkContract(18, 9, True, False),
    # v19 is the generalization contract (DITTO-2736): eight shortcut and
    # multi-hop breaker families, full seeded phrase grammar, 75/25 held-out
    # dueling composite with 0.80 datagen qualifier, z-ai/glm-5.3-flash main
    # model on price-ordered ZDR, and priced-cost-v3 ($0.20 reference, 0.20
    # floor, $0.10 full-credit threshold, $0.50 run-budget cap). Availability
    # is not activation.
    19: BenchmarkContract(19, 9, True, False),
    # v20 is the anti-regex generalization contract: four Top-5 shortcut breaker
    # families in the first-party datagen half (implicit retraction, implicit
    # alias, implicit cover, semantic decoy chain), secret-seeded scorer-side
    # realization with timeline-placed semantic decoys, red-team rx per-case
    # discounting (0.25) on both agent columns and generator credit, and pack
    # policy 20 seed-sensitivity floor. Keeps v19's 75/25 composite, 0.80
    # datagen qualifier, and priced-cost-v3. Availability is not activation.
    20: BenchmarkContract(20, 9, True, False),
}


def benchmark_contract(version: int) -> BenchmarkContract:
    """Return the immutable contract for ``version``; unknown versions fail closed."""
    try:
        return _CONTRACTS[version]
    except KeyError as exc:
        raise ValueError(f"unsupported benchmark version: {version}") from exc


def benchmark_contracts() -> tuple[BenchmarkContract, ...]:
    """Return every shipped contract in stable version order.

    Shipping code makes a contract *available*; it does not activate or open a
    rollout. The authenticated operator control uses this registry for target
    discovery so future benchmark bumps do not require another API hardcode.
    """
    return tuple(_CONTRACTS[version] for version in sorted(_CONTRACTS))


def latest_benchmark_contract() -> BenchmarkContract:
    """Return the newest contract shipped by this platform release."""
    return _CONTRACTS[max(_CONTRACTS)]
