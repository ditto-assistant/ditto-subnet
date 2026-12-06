"""Canonical screening reason codes and how Platform classifies each one.

A screening attempt carries one bounded ``reason_code``. The screener worker
produces most of them, Platform stamps a few itself, and Platform decides from
the code whether a failed attempt retries automatically, backs off, or parks
for an operator. Those lists used to be hand-copied between the worker,
Platform's retry planner, its claim backoff and its public pipeline, and they
drifted: Platform listed a backoff code no worker emitted (#2458, #2518) and
docstrings promised retries the code did not do (#2449). Both sides now import
the codes and their classification from here.

This module records the classification Platform applies today; it does not
decide policy. Moving a code to ``FLEET_INFRA`` widens Platform's automatic
retry and is a deliberate policy change (#1201, #2449): every producer of the
code must be reachable only from fleet, transport or lock state, never from
the submitted artifact, a budget or a lease. The one bounded exception is a
code Platform caps per code (``INFRA_AUTO_RETRY_MAX_RETRIES_BY_CODE`` in its
infra planner): ``l2-late-result`` is retried once, so an artifact that makes
review slow can cost at most one extra screen. It also means updating the
partial index ``screening_attempts_infra_failed_idx`` in Platform
(``models.py``, a new migration, and ``_infra_failure_filters``) in the same
change.

A code absent from the registry is unclassified. Platform treats it as it
always has (an operator retry, no admission lane, and a detail-derived public
reason), so this registry adds no default.

The classification describes the code's failed (``retryable_infra``) form.
``l2-runtime-evidence-unavailable`` also reaches Platform as an INCONCLUSIVE
verdict with an ``expired`` attempt, which no retry list matches.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Final, Literal


class ReasonCodeClass(StrEnum):
    """How Platform treats an attempt that failed with a code."""

    FLEET_INFRA = "fleet_infra"
    """Fleet-owned and independent of the artifact. Platform's bounded infra
    planner retries it automatically within its backoff, breaker, age and
    streak caps (plus a per-code retry cap for a code an artifact can slow,
    such as ``l2-late-result``), and it never counts toward the inconclusive
    park cap."""

    PROVIDER_BACKOFF = "provider_backoff"
    """A provider or reviewer outage. Held on reclaim for a short backoff and,
    with peer-pass evidence, counted toward the inconclusive park cap. Never
    retried automatically."""

    OPERATOR_RETRY = "operator_retry"
    """Infrastructure-shaped, but a submission, a budget or a lease can reach
    it, so the attempt parks until an operator authorizes one exact retry."""

    AGENT_FAULT = "agent_fault"
    """The submitted artifact failed a deterministic contract; the miner owns
    the failure and Platform publishes code-specific guidance."""

    POLICY = "policy"
    """A review or Platform policy outcome without a fault finding: a hold, or
    the terminal V2 reject (``violation_proven: false``)."""


class ReasonCodeProducer(StrEnum):
    """Which component writes the code onto a screening attempt."""

    WORKER = "worker"
    PLATFORM = "platform"
    RETIRED = "retired"
    """No current producer. Kept so historical attempts still classify and
    render; removing one changes how those rows are treated."""


AdmissionLane = Literal["build", "runtime_smoke", "source_review"]
"""The Ditto-side admission lane a failure stopped in (Platform's public
``PublicAdmissionLane``)."""


@dataclass(frozen=True, slots=True)
class ScreeningReasonCode:
    """One registered reason code."""

    code: str
    classification: ReasonCodeClass
    producer: ReasonCodeProducer
    lane: AdmissionLane | None = None
    """Set only when the public pipeline can vouch for the lane that failed."""


# Codes imported by name in the worker or Platform.
DOCKER_BUILD_INFRASTRUCTURE: Final = "docker-build-infrastructure"
CATHEDRAL_BUILD_INFRASTRUCTURE: Final = "cathedral-build-infrastructure"
"""The opt-in Cathedral sealed build failed on Cathedral's side (API, transport,
room, timeout, or a part that did not match its hash). Never the miner's fault;
parks for an operator retry."""
WORKER_CLAIM_NOT_STARTED: Final = "worker-claim-not-started"
L2_RUNTIME_EVIDENCE_UNAVAILABLE: Final = "l2-runtime-evidence-unavailable"
SOURCE_REVIEW_ADJUDICATOR_KEY_UNAVAILABLE: Final = (
    "source-review-adjudicator-key-unavailable"
)
IMAGE_UPLOAD_PLATFORM_UNAVAILABLE: Final = "image-upload-platform-unavailable"
"""The screened-image upload hit a transport failure or a 5xx from Platform or
its object store on a submission-independent step (initiate, part mint, part
store) after the worker's own retries. A 4xx and any completion failure stay
``image-upload-failed`` on the operator retry."""
EXECUTOR_ISOLATION_UNAVAILABLE: Final = "executor-isolation-unavailable"
"""The worker's required rootless Docker executor was unreachable or did not
advertise rootless isolation before any submission build or container started
(for example, a cold-woken host whose rootless daemon was still initializing,
or a misconfigured socket). Fleet-owned and independent of the artifact;
retried automatically up to three times
(``screening_infra_retry.INFRA_AUTO_RETRY_MAX_RETRIES_BY_CODE``)."""
L2_LATE_RESULT: Final = "l2-late-result"
"""The L2/L3 deep review ran past its deadline (its own ``timeout_seconds`` or
the attempt lease); the private failure subcode names which bound fired and
the masked outcome. Retried automatically at most once
(``screening_infra_retry.INFRA_AUTO_RETRY_MAX_RETRIES_BY_CODE``)."""
TARGON_BUILD_UNAVAILABLE: Final = "targon-build-unavailable"
TARGON_RUNTIME_UNAVAILABLE: Final = "targon-runtime-unavailable"
TARGON_SOURCE_REVIEW_UNAVAILABLE: Final = "targon-source-review-unavailable"
CLOUDRUN_BUILD_UNAVAILABLE: Final = "cloudrun-build-unavailable"
CLOUDRUN_RUNTIME_UNAVAILABLE: Final = "cloudrun-runtime-unavailable"
SOURCE_REVIEW_MODEL_TIMEOUT: Final = "source-review-model-timeout"
SOURCE_REVIEW_PROVIDER_CREDITS_EXHAUSTED: Final = (
    "source-review-provider-credits-exhausted"
)
SOURCE_REVIEW_RETRYABLE_INFRA: Final = "source-review-retryable-infra"
WORKER_LEASE_ORPHANED: Final = "worker-lease-orphaned"
SCREENING_LEASE_EXPIRED: Final = "screening-lease-expired"
SOURCE_REVIEW_INCONCLUSIVE: Final = "source-review-inconclusive"
REPEATEDLY_INCONCLUSIVE: Final = "repeatedly-inconclusive"
STATIC_MALICIOUS_SOURCE: Final = "static-malicious-source"
"""The deterministic static malicious-source preflight found a decisive,
reachable match before any submission-controlled build or runtime started. With
model source review retired (2026-11-07) the mechanical lane rejects it outright
with file and line locations; no reviewer resolves it and nothing is held."""
SOURCE_REVIEW_CONFIRMED_VIOLATION: Final = "source-review-confirmed-violation"
"""A policy v13 invariant breach whose causal proof is complete and which the
independent L3 violation adjudicator confirmed after it could have refuted it.
The worker transports it as a hold; Platform records the terminal reject."""
VERIFICATION_INCOMPLETE_UNREVIEWABLE: Final = "verification-incomplete-unreviewable"
"""Historical platform verification rejection, retained for existing records.
Repeated inconclusive, infrastructure, and provider failures now stay parked for
manual review or retry; they do not produce this policy reason code."""
TOOL_CATALOG_CONTEXT_OVERFLOW: Final = "tool-catalog-context-overflow"
"""Handed a full-size benchmark tool catalog, the harness forwarded a model
request whose provable token lower bound exceeds the locked scoring model's
context window. Every provider refuses that request on every scored case that
serves such a catalog, so the miner owns it."""
V2_COMPLETE_STATIC_REVIEWS: Final = 2
"""Historical threshold retained for compatibility; no longer a rejection rule."""

_F = ReasonCodeClass.FLEET_INFRA
_P = ReasonCodeClass.PROVIDER_BACKOFF
_O = ReasonCodeClass.OPERATOR_RETRY
_A = ReasonCodeClass.AGENT_FAULT
_POLICY = ReasonCodeClass.POLICY
_WORKER = ReasonCodeProducer.WORKER
_PLATFORM = ReasonCodeProducer.PLATFORM
_RETIRED = ReasonCodeProducer.RETIRED

# Order is significant within a class: derived tuples keep it.
_REGISTRY: Final[tuple[ScreeningReasonCode, ...]] = (
    # --- FLEET_INFRA: Platform's automatic, bounded retry.
    # Docker daemon, BuildKit, or the build host failed (or the build lease
    # expired); the archive was never judged.
    ScreeningReasonCode(DOCKER_BUILD_INFRASTRUCTURE, _F, _WORKER, "build"),
    # Settled between claim and screen, before the artifact was fetched (#2446).
    ScreeningReasonCode(WORKER_CLAIM_NOT_STARTED, _F, _WORKER, "build"),
    # No signed scorer-cohort lease was attached at claim (#2444).
    ScreeningReasonCode(L2_RUNTIME_EVIDENCE_UNAVAILABLE, _F, _WORKER, "source_review"),
    # The node's source-review court key file was unusable; it is read before
    # the archive is opened (#2449).
    ScreeningReasonCode(
        SOURCE_REVIEW_ADJUDICATOR_KEY_UNAVAILABLE, _F, _WORKER, "source_review"
    ),
    # Platform restarting, its gateway, or object storage refused a fixed-size,
    # idempotent upload step (transport or 5xx). The image had already built
    # and passed; the request bodies are bounded metadata or a fixed-size part,
    # so the submission cannot choose the failure. The verdict-bearing
    # completion step and every 4xx stay ``image-upload-failed``. Storing the
    # screened image is the hand-off of the build lane's output.
    ScreeningReasonCode(IMAGE_UPLOAD_PLATFORM_UNAVAILABLE, _F, _WORKER, "build"),
    # The deep review ran past its stage budget or lease, typically while the
    # review provider kept failing (2026-11-02/03 gpt-6-sol ``server_error``).
    # An artifact can make a review slow, so Platform retries it only once
    # (operator ruling 2026-11-03); a second consecutive late result parks for
    # an operator. A miner never needs a manual retry for our timeout.
    ScreeningReasonCode(L2_LATE_RESULT, _F, _WORKER, "source_review"),
    # The worker's rootless Docker isolation check failed before any build or
    # container started (e.g. a cold-woken host whose rootless daemon was still
    # initializing after bounded local retries). Strictly host-owned and
    # unreachable from the submitted artifact.
    ScreeningReasonCode(EXECUTOR_ISOLATION_UNAVAILABLE, _F, _WORKER, "build"),
    # --- PROVIDER_BACKOFF: held on reclaim, counted with peer evidence.
    ScreeningReasonCode(TARGON_BUILD_UNAVAILABLE, _P, _RETIRED, "build"),
    ScreeningReasonCode(TARGON_RUNTIME_UNAVAILABLE, _P, _RETIRED, "runtime_smoke"),
    ScreeningReasonCode(
        TARGON_SOURCE_REVIEW_UNAVAILABLE, _P, _RETIRED, "source_review"
    ),
    ScreeningReasonCode(CLOUDRUN_BUILD_UNAVAILABLE, _P, _RETIRED, "build"),
    ScreeningReasonCode(CLOUDRUN_RUNTIME_UNAVAILABLE, _P, _RETIRED, "runtime_smoke"),
    # An L1 model turn timed out while the lease still had time (lease expiry
    # reports source-review-lease-budget-exhausted instead); immediate reclaim
    # would hot-loop against the same broken court (#2458).
    ScreeningReasonCode(SOURCE_REVIEW_MODEL_TIMEOUT, _P, _WORKER, "source_review"),
    # --- OPERATOR_RETRY: parks for an exact operator retry.
    # The model timeout's historical spelling, never emitted by a worker; kept
    # so older rows still render in the source-review lane (#2458, #2518).
    ScreeningReasonCode(SOURCE_REVIEW_RETRYABLE_INFRA, _O, _RETIRED, "source_review"),
    # Platform's orphan sweep: no live worker still reports the lease.
    ScreeningReasonCode(WORKER_LEASE_ORPHANED, _O, _PLATFORM),
    # Platform's expiry sweep; also counts toward the inconclusive park cap.
    ScreeningReasonCode(SCREENING_LEASE_EXPIRED, _O, _PLATFORM),
    ScreeningReasonCode("worker-platform-request-failed", _O, _WORKER),
    ScreeningReasonCode("worker-verdict-rejected", _O, _WORKER),
    ScreeningReasonCode("worker-verdict-auth-failed", _O, _WORKER),
    ScreeningReasonCode("worker-result-processing-failed", _O, _WORKER),
    ScreeningReasonCode("unexpected-infrastructure", _O, _WORKER),
    ScreeningReasonCode("lease-budget-exhausted", _O, _WORKER),
    ScreeningReasonCode("source-review-unavailable", _O, _WORKER),
    ScreeningReasonCode("l2-cache-lock-timeout", _O, _WORKER),
    # The review gateway answered HTTP 402: the account paying for review
    # inference is out of credits or its spend is not authorized. Fleet
    # billing, never the artifact, so it must never count toward a park cap;
    # the worker stops claiming until a probe succeeds, and the operator
    # retries the parked attempts once the account is funded.
    ScreeningReasonCode(SOURCE_REVIEW_PROVIDER_CREDITS_EXHAUSTED, _O, _WORKER),
    ScreeningReasonCode("static-preflight-audit-failed", _O, _WORKER),
    ScreeningReasonCode("replay-image-identity-mismatch", _O, _WORKER),
    ScreeningReasonCode("replay-image-load-failed", _O, _WORKER),
    ScreeningReasonCode("screened-image-export-failed", _O, _WORKER),
    ScreeningReasonCode("image-upload-failed", _O, _WORKER),
    # OPERATOR_RETRY codes intentionally leave admission lane unset (lanes are
    # reserved for INFRA_AUTO_RETRY / PROVIDER_BACKOFF codes).
    ScreeningReasonCode(CATHEDRAL_BUILD_INFRASTRUCTURE, _O, _WORKER),
    # --- AGENT_FAULT: deterministic, miner-owned rejections.
    ScreeningReasonCode("docker-build", _A, _WORKER),
    ScreeningReasonCode("docker-build-timeout", _A, _WORKER),
    ScreeningReasonCode("container-harness-contract", _A, _WORKER),
    # The static malicious-source safety preflight (mechanical lane).
    ScreeningReasonCode(STATIC_MALICIOUS_SOURCE, _A, _WORKER),
    # The Rust-only harness contract was replaced by the container contract.
    ScreeningReasonCode("rust-harness-contract", _A, _RETIRED),
    ScreeningReasonCode("exact-cross-miner-duplicate", _A, _WORKER),
    # An L3-confirmed policy v13 invariant breach (Platform rejects it).
    ScreeningReasonCode(SOURCE_REVIEW_CONFIRMED_VIOLATION, _A, _WORKER),
    # Seeding-probe rejections: the image could not serve POST /seed.
    ScreeningReasonCode("seed-readonly-write", _A, _WORKER),
    ScreeningReasonCode("seed-memory-cap", _A, _WORKER),
    ScreeningReasonCode("seed-exit", _A, _WORKER),
    ScreeningReasonCode("seed-ack-invalid", _A, _WORKER),
    ScreeningReasonCode("seed-http-error", _A, _WORKER),
    ScreeningReasonCode("seed-oversized-response", _A, _WORKER),
    ScreeningReasonCode("seed-unreachable", _A, _WORKER),
    # Tool-catalog probe rejection: the forwarded model request cannot fit the
    # scoring model's context window once the catalog is full size.
    ScreeningReasonCode(TOOL_CATALOG_CONTEXT_OVERFLOW, _A, _WORKER),
    # --- POLICY: held without a fault finding.
    ScreeningReasonCode(SOURCE_REVIEW_INCONCLUSIVE, _POLICY, _WORKER),
    # Platform's exhaustion hold after repeated inconclusive attempts.
    ScreeningReasonCode(REPEATEDLY_INCONCLUSIVE, _POLICY, _PLATFORM),
    # Platform's V2 reject once complete static reviews stay inconclusive.
    ScreeningReasonCode(VERIFICATION_INCOMPLETE_UNREVIEWABLE, _POLICY, _PLATFORM),
)

# Lowercase kebab case: safe to inline as a SQL literal (the infra planner's
# partial-index predicate does) and bounded like every wire reason code.
_CODE_SHAPE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


def _index(
    entries: tuple[ScreeningReasonCode, ...],
) -> Mapping[str, ScreeningReasonCode]:
    by_code: dict[str, ScreeningReasonCode] = {}
    for entry in entries:
        if _CODE_SHAPE.fullmatch(entry.code) is None:
            raise ValueError(f"malformed screening reason code {entry.code!r}")
        if entry.code in by_code:
            raise ValueError(f"duplicate screening reason code {entry.code!r}")
        by_code[entry.code] = entry
    return MappingProxyType(by_code)


SCREENING_REASON_CODES: Final[Mapping[str, ScreeningReasonCode]] = _index(_REGISTRY)
"""Every registered code, in registry order."""


def reason_codes(
    classification: ReasonCodeClass,
    *,
    producer: ReasonCodeProducer | None = None,
) -> tuple[str, ...]:
    """Registered codes in ``classification`` (optionally one producer's)."""
    return tuple(
        entry.code
        for entry in SCREENING_REASON_CODES.values()
        if entry.classification == classification
        and (producer is None or entry.producer == producer)
    )


def reason_code_class(code: str | None) -> ReasonCodeClass | None:
    """The registered classification of ``code``; ``None`` when unregistered."""
    entry = SCREENING_REASON_CODES.get(code) if code is not None else None
    return entry.classification if entry is not None else None


INFRA_AUTO_RETRY_REASON_CODES: Final[tuple[str, ...]] = reason_codes(
    ReasonCodeClass.FLEET_INFRA
)
"""Platform's automatic infra-retry allowlist (``screening_infra_retry``)."""

PROVIDER_BACKOFF_REASON_CODES: Final[tuple[str, ...]] = reason_codes(
    ReasonCodeClass.PROVIDER_BACKOFF
)
"""Platform's provider backoff list (``screening.py``)."""

ADMISSION_LANE_BY_REASON_CODE: Final[Mapping[str, AdmissionLane]] = MappingProxyType(
    {
        entry.code: entry.lane
        for entry in SCREENING_REASON_CODES.values()
        if entry.lane is not None
    }
)
"""The public pipeline's lane for each Ditto-side admission failure."""

SEED_PROBE_REASON_CODES: Final[tuple[str, ...]] = tuple(
    code
    for code in reason_codes(ReasonCodeClass.AGENT_FAULT)
    if code.startswith("seed-")
)
"""Seeding-probe rejections, each with its own public guidance in Platform."""

TOOL_CATALOG_PROBE_REASON_CODES: Final[tuple[str, ...]] = tuple(
    code
    for code in reason_codes(ReasonCodeClass.AGENT_FAULT)
    if code.startswith("tool-catalog-")
)
"""Tool-catalog probe rejections, each with its own public guidance in Platform."""
