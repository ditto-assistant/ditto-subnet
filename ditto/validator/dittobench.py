"""Async client for the hosted dittobench-api scoring engine.

Drives the v8 run-size pipeline over HTTP: ``POST /v2/score`` with the platform's
presigned ``tarball_url`` and pinned dataset, then polls
``GET /v1/runs/{id}`` until the job is ``done`` and parses the ``ScoreReport``.

The returned report is the platform :class:`ScoreReport` shape (the dittobench
wire contract is identical by design), so it round-trips straight back into
``POST /validator/agent/{id}/score``.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal, NamedTuple, cast
from uuid import UUID, uuid4

import httpx
from pydantic import ValidationError

from ditto.api_models.benchmark_progress import (
    MAX_BENCHMARK_CHECKS,
    BenchmarkProgressStage,
)
from ditto.api_models.generator_round_validator import (
    GENERATOR_FRONTIER_ORACLE_DATASET_MODE,
    GENERATOR_FRONTIER_ORACLE_FEATURE,
    GENERATOR_FRONTIER_ORACLE_FULL_MEMORY_FEATURE,
    GENERATOR_ROUND_BENCH_FEATURE_PREFIX,
    GENERATOR_ROUND_BENCH_VERSIONS,
    GENERATOR_ROUND_MAX_CASES_FEATURE_PREFIX,
    MAX_ROUND_COLUMN_CASES,
)
from ditto.api_models.validator import (
    ArtifactResponse,
    BenchmarkRuntimeSettings,
    HarnessMemoryTelemetry,
    JobResponse,
    ScoreReport,
)
from ditto.api_models.validator_capabilities import (
    ScoredRuntimeEnvEvidence,
    ScorerBenchmarkCapability,
    ScorerLivenessProbe,
    ScorerProbeOutcome,
    ScorerProbeReason,
    V14ScoredRuntimeEnvEvidence,
    V15ScoredRuntimeEnvEvidence,
    V16ScoredRuntimeEnvEvidence,
    ValidatorStackIdentity,
)
from ditto.api_models.validator_confirmation import (
    ConfirmationBundleMode,
    V9ConfirmationJobResponse,
    V9ConfirmationScorerReadiness,
    V9ConfirmationScorerRequest,
    V9ConfirmationScorerResult,
)
from ditto.validator.cathedral_attestation import (
    verify_score_report_enclave_attestation,
)
from ditto.validator.config import (
    LEASE_REPORT_MARGIN_SECONDS,
    lease_budget_seconds,
    run_budget_seconds,
)
from ditto.validator.errors import (
    ConfirmationScorerError,
    DittobenchError,
    LeaseDeadlineError,
    SandboxOomError,
    ValidatorInfrastructureError,
)
from ditto_screening_protocol.bench_v9 import (
    SUPPORTED_BENCH_VERSIONS as _SHARED_SUPPORTED_BENCH_VERSIONS,
)
from ditto_screening_protocol.bench_v9 import supports_confirmation
from ditto_screening_protocol.confirmation_transport import (
    CONFIRMATION_DIMENSION_FAILURE_CLASS_VALUES,
    CONFIRMATION_EXECUTION_FAILURE_CLASS_VALUES,
    CONFIRMATION_EXECUTOR_FAILURE_CLASS_VALUES,
)
from ditto_screening_protocol.dueling import (
    DUELING_MIN_BENCH_VERSION,
    DUELING_SLICE_MODE,
    DuelingReport,
    is_dueling_bench_version,
)

if TYPE_CHECKING:
    from ditto.validator.config import ValidatorConfig

logger = logging.getLogger(__name__)

# Dataset modes /v2/score accepts with private bytes: the Platform-private
# benchmark artifact and a generator-competition round dataset.
_PRIVATE_DATASET_MODES = frozenset(
    {
        "platform-private-v1",
        "generator-round-v1",
        GENERATOR_FRONTIER_ORACLE_DATASET_MODE,
    }
)
# Private modes that carry a generator-round dataset: a panel run or a
# frontier oracle run on the round's unsolved cases.
_ROUND_DATASET_MODES = frozenset(
    {"generator-round-v1", GENERATOR_FRONTIER_ORACLE_DATASET_MODE}
)
# The scorer runs a screened image without the source tarball. Advertised
# upward so Platform stops handing this validator miner source.
SOURCE_FREE_SCREENED_IMAGE_FEATURE = "screened-image-source-free-v1"

_ROUND_MAX_CASES_FEATURE = re.compile(
    re.escape(GENERATOR_ROUND_MAX_CASES_FEATURE_PREFIX) + r"([1-9][0-9]{0,3})"
)


# ``ScorerBenchmarkCapability.generator_frontier_oracle_models`` holds at most
# this many models.
MAX_FRONTIER_ORACLE_MODELS = 4
_FRONTIER_ORACLE_MODEL_FEATURE = re.compile(
    r"generator-frontier-oracle-model:([a-z0-9][a-z0-9._/:-]{2,127})"
)


def scorer_frontier_oracle_models(features: object) -> tuple[str, ...] | None:
    """The models the scorer lets a frontier oracle run answer on.

    The scorer advertises ``generator-frontier-oracle-model:<model>`` for each
    pinned oracle route it accepts (``llm.FrontierOracleModel``). ``None`` when
    it advertises none: Platform then runs the oracle on the bench contract's
    harness model only. More than the capability's limit is a scorer contract
    error: nothing is forwarded (never a partial list Platform would read as
    the scorer's whole support), so this validator's oracle runs stay on the
    contract model, and the overflow is logged.
    """
    if not isinstance(features, list):
        return None
    models = sorted(
        {
            match.group(1)
            for feature in features
            if isinstance(feature, str)
            and (match := _FRONTIER_ORACLE_MODEL_FEATURE.fullmatch(feature))
        }
    )
    if len(models) > MAX_FRONTIER_ORACLE_MODELS:
        logger.warning(
            "scorer advertises %d frontier oracle models, more than the %d a "
            "capability carries; forwarding none",
            len(models),
            MAX_FRONTIER_ORACLE_MODELS,
        )
        return None
    return tuple(models) or None


def scorer_generator_round_max_cases(features: object) -> int | None:
    """The round column size both the scorer and this validator can run.

    The scorer advertises ``generator-round-max-cases-<n>`` (its pack
    contract's ``challenge.MaxCases``); this validator's own job and result
    models bound a column at ``MAX_ROUND_COLUMN_CASES``. ``None`` when the
    scorer advertises no size, which Platform reads as the legacy column.
    """
    if not isinstance(features, list):
        return None
    sizes = [
        int(match.group(1))
        for feature in features
        if isinstance(feature, str)
        and (match := _ROUND_MAX_CASES_FEATURE.fullmatch(feature))
    ]
    if not sizes:
        return None
    return min(max(sizes), MAX_ROUND_COLUMN_CASES)


_ROUND_BENCH_FEATURE = re.compile(
    re.escape(GENERATOR_ROUND_BENCH_FEATURE_PREFIX) + r"([1-9][0-9]{0,3})"
)


def scorer_generator_round_bench_versions(
    features: object, observed_versions: tuple[int, ...]
) -> tuple[int, ...] | None:
    """The round bench versions both the scorer and this validator can run.

    The scorer advertises ``generator-round-bench-<n>`` for each version its
    ``generator-round-v1`` mode runs; this validator runs only its own round
    contracts (``GENERATOR_ROUND_BENCH_VERSIONS``) that the scorer is also
    verified for. ``None`` when the scorer advertises no version, which
    Platform reads as the original v13-only round mode.
    """
    if not isinstance(features, list):
        return None
    advertised = {
        int(match.group(1))
        for feature in features
        if isinstance(feature, str)
        and (match := _ROUND_BENCH_FEATURE.fullmatch(feature))
    }
    if not advertised:
        return None
    return tuple(
        sorted(
            advertised & set(GENERATOR_ROUND_BENCH_VERSIONS) & set(observed_versions)
        )
    )


# A scorer advertises ``dueling-slice-v1`` plus one ``dueling-slice-bench-<n>``
# per bench version >= 16 it runs with a generator slice (spec 7.5).
DUELING_SLICE_FEATURE = DUELING_SLICE_MODE
_DUELING_SLICE_BENCH_FEATURE = re.compile(r"dueling-slice-bench-([1-9][0-9]{0,3})")
# ``challenge.MaxRoundDatasetBytes``: the largest slice /v2/score accepts.
MAX_DUELING_SLICE_BYTES = 32 << 20


def scorer_dueling_slice_bench_versions(
    features: object, observed_versions: tuple[int, ...]
) -> tuple[int, ...] | None:
    """The dueling bench versions both the scorer and this validator can run.

    Requires the ``dueling-slice-v1`` mode feature, then keeps every advertised
    ``dueling-slice-bench-<n>`` that is a dueling version (``>= 16``) and that
    this validator is verified to run (``observed_versions`` is already capped
    at its ``SUPPORTED_BENCH_VERSIONS``). ``None`` when nothing survives, so a
    validator that cannot score a dueling lease signs the exact bytes it
    always did and Platform leases it no ``>= 16`` ticket.
    """
    if not isinstance(features, list) or DUELING_SLICE_FEATURE not in features:
        return None
    advertised = {
        int(match.group(1))
        for feature in features
        if isinstance(feature, str)
        and (match := _DUELING_SLICE_BENCH_FEATURE.fullmatch(feature))
    }
    versions = tuple(
        sorted(
            version
            for version in advertised & set(observed_versions)
            if is_dueling_bench_version(version)
        )
    )
    return versions or None


@dataclass(frozen=True)
class DuelingSlice:
    """A verified bench >= 16 generator slice to forward on ``/v2/score``."""

    slice_bytes: bytes
    expected_slice_sha256: str
    owner_key: str
    season_id: str
    mode: str = DUELING_SLICE_MODE


class DuelingSliceError(ValueError):
    """A dueling lease the validator refuses to score; ``code`` is the reason."""

    def __init__(self, message: str, *, code: str) -> None:
        super().__init__(message)
        self.code = code


def dueling_slice_from_lease(job: JobResponse) -> DuelingSlice | None:
    """Decode and verify a lease's dueling slice, or ``None`` below v16.

    A ``bench_version >= 16`` lease must carry all five dueling fields and
    bytes that hash to ``expected_slice_sha256``; anything else raises
    :class:`DuelingSliceError` so the caller hands the ticket back as
    infrastructure instead of scoring a run the scorer would refuse. Below v16
    the fields are never forwarded: a stray one is logged and dropped.
    """
    fields = (
        job.dueling_slice_mode,
        job.dueling_slice_bytes,
        job.expected_slice_sha256,
        job.dueling_owner_key,
        job.dueling_season_id,
    )
    if job.bench_version is None or not is_dueling_bench_version(job.bench_version):
        if any(value is not None for value in fields):
            logger.warning(
                "lease for agent %s at bench_version %r carries dueling slice "
                "fields; a pre-v%d lease never forwards them",
                job.agent_id,
                job.bench_version,
                DUELING_MIN_BENCH_VERSION,
            )
        return None
    if (
        job.dueling_slice_mode != DUELING_SLICE_MODE
        or not job.dueling_slice_bytes
        or job.expected_slice_sha256 is None
        or job.dueling_owner_key is None
        or job.dueling_season_id is None
    ):
        raise DuelingSliceError(
            f"bench v{job.bench_version} lease for agent {job.agent_id} is "
            "missing its dueling slice",
            code="dueling_slice_missing",
        )
    try:
        slice_bytes = base64.b64decode(job.dueling_slice_bytes, validate=True)
    except ValueError as exc:
        raise DuelingSliceError(
            f"dueling slice for agent {job.agent_id} is not valid base64",
            code="dueling_slice_undecodable",
        ) from exc
    if not slice_bytes or len(slice_bytes) > MAX_DUELING_SLICE_BYTES:
        raise DuelingSliceError(
            f"dueling slice for agent {job.agent_id} is empty or oversized",
            code="dueling_slice_size",
        )
    if hashlib.sha256(slice_bytes).hexdigest() != job.expected_slice_sha256:
        raise DuelingSliceError(
            f"dueling slice for agent {job.agent_id} does not hash to "
            f"{job.expected_slice_sha256}",
            code="dueling_slice_digest_mismatch",
        )
    # The slice names its own season; a lease that pins another one would only
    # be caught after a full scoring run (verify_dueling_report), so refuse it
    # before anything runs.
    try:
        header = json.loads(slice_bytes)
    except (ValueError, RecursionError) as exc:  # UnicodeDecodeError, deep nesting
        raise DuelingSliceError(
            f"dueling slice for agent {job.agent_id} is not valid JSON",
            code="dueling_slice_undecodable",
        ) from exc
    if not isinstance(header, dict):
        raise DuelingSliceError(
            f"dueling slice for agent {job.agent_id} is not a JSON object",
            code="dueling_slice_undecodable",
        )
    if header.get("season_id") != job.dueling_season_id:
        raise DuelingSliceError(
            f"dueling slice for agent {job.agent_id} does not match its lease "
            f"season {job.dueling_season_id}",
            code="dueling_slice_season_mismatch",
        )
    return DuelingSlice(
        slice_bytes=slice_bytes,
        expected_slice_sha256=job.expected_slice_sha256,
        owner_key=job.dueling_owner_key,
        season_id=job.dueling_season_id,
    )


def verify_dueling_report(
    report: ScoreReport, dueling_slice: DuelingSlice, *, bench_version: int
) -> None:
    """Refuse a dueling report that does not describe the forwarded slice.

    The scorer echoes the slice digest, owner and season in ``details.dueling``
    (spec 7.5), weighted for the lease's bench version (column weight 0.15 and
    the datagen qualifier from v19). A missing or contradicting block means the
    run did not score the leased slice, so it must not be signed.
    """
    details = report.details if isinstance(report.details, dict) else {}
    try:
        dueling = DuelingReport.model_validate(details.get("dueling"))
    except ValueError as exc:
        raise ValidatorInfrastructureError(
            "scorer report carries no valid details.dueling block",
            code="dueling_report_invalid",
        ) from exc
    if (
        dueling.slice_sha256 != dueling_slice.expected_slice_sha256
        or dueling.owner_key != dueling_slice.owner_key
        or dueling.season_id != dueling_slice.season_id
    ):
        raise ValidatorInfrastructureError(
            "scorer details.dueling does not match the leased slice",
            code="dueling_report_mismatch",
        )
    try:
        dueling.check_bench_version(bench_version)
    except ValueError as exc:
        raise ValidatorInfrastructureError(
            "scorer details.dueling is not weighted for the leased bench version",
            code="dueling_report_mismatch",
        ) from exc


# Terminal job states reported by dittobench-api's store.
_DONE = "done"
_FAILED = "failed"

# Hard bound on the best-effort run cancellation that follows an abort. Small
# by design: it is spent out of the lease's reporting margin.
_CANCEL_TIMEOUT_SECONDS = 15.0
_UNCHANGED_PROGRESS_TIMEOUT_SECONDS = 15 * 60.0
# Consecutive unreadable polls (transport error, 5xx, or 404 for our own run)
# tolerated before the run is handed back as validator infrastructure.
_SCORER_UNAVAILABLE_POLL_LIMIT = 3
_CONFIRMATION_FAILURE_CLASS_HEADER = "X-Ditto-Confirmation-Failure-Class"
_CONFIRMATION_FAILURE_STATUS_HEADER = "X-Ditto-Confirmation-Failure-Status"
_CONFIRMATION_ZERO_STATUS_FAILURES = frozenset(
    {
        "longmem_seed_request",
        "longmem_seed_response_too_large",
        "longmem_seed_incomplete_ack",
        "longmem_run_request",
        "longmem_run_response_too_large",
        "longmem_run_missing_final_text",
        "longmem_run_tool_endpoint",
        # Executor-stage classes. These name a stage of the scorer's own
        # pipeline rather than a harness boundary, so there is no HTTP exchange
        # behind them and 0 is the only status they may carry. Imported rather
        # than restated: this set is the admission gate, and a class the shared
        # contract allows but this gate rejects is silently unreportable --
        # which is the exact blindness the executor classes exist to remove.
        *CONFIRMATION_EXECUTOR_FAILURE_CLASS_VALUES,
        # Coordinator steps and LongMemEval executor phases: likewise points in
        # the scorer's own pipeline, never an HTTP exchange, so 0 only.
        *CONFIRMATION_DIMENSION_FAILURE_CLASS_VALUES,
        *CONFIRMATION_EXECUTION_FAILURE_CLASS_VALUES,
    }
)
_CONFIRMATION_HTTP_STATUS_FAILURES = frozenset(
    {"longmem_seed_http_status", "longmem_run_http_status"}
)
_CONFIRMATION_MALFORMED_STATUS_FAILURES = frozenset(
    {"longmem_seed_malformed_json", "longmem_run_malformed_json"}
)
_CONFIRMATION_RESPONSE_READ_FAILURES = frozenset(
    {"longmem_seed_response_read", "longmem_run_response_read"}
)

_PROGRESS_STAGE_BY_STATUS: dict[str, BenchmarkProgressStage] = {
    "queued": "preparing",
    "building": "building_harness",
    "generating": "generating_dataset",
    "seeding": "starting_harness",
    "running": "running_benchmark",
    "waiting_for_relay": "waiting_for_relay",
    "scoring": "finalizing",
    "done": "finalizing",
    "failed": "failed_retrying",
}
_STABLE_COUNT_STATUSES = {"running", "waiting_for_relay", "scoring", "done"}
_PROGRESS_STAGE_ORDER: dict[BenchmarkProgressStage, int] = {
    "preparing": 0,
    "building_harness": 1,
    "generating_dataset": 2,
    "starting_harness": 3,
    "running_benchmark": 4,
    "waiting_for_relay": 4,
    "finalizing": 5,
    "submitting_result": 6,
    "failed_retrying": 7,
}


class ConfirmationFailureDiagnostic(NamedTuple):
    """One accepted scorer class/status pair, ready for the signed hand-back."""

    failure_class: str
    failure_status: int

    def suffix(self) -> str:
        """The host-log form, kept so an operator on the box reads it unchanged."""
        return (
            f" [failure_class={self.failure_class} "
            f"failure_status={self.failure_status}]"
        )


def _confirmation_failure_diagnostic(
    response: httpx.Response,
) -> ConfirmationFailureDiagnostic | None:
    """Return one bounded scorer diagnostic, or nothing for any drift.

    The confirmation response body deliberately remains stage-only. These
    purpose-specific headers cross only the protected local scorer boundary,
    and are accepted solely when their class/status pair matches a shape the
    Go scorer can emit from its reviewed allowlist.

    Returned structurally rather than pre-formatted because the caller now owes
    this pair to Platform as well as to the log line: formatting it into the
    message first is what made the class unrecoverable from anywhere but the
    host. The four shape checks below are the only admission gate, so whatever
    survives them is exactly what may be signed.
    """
    failure_class = response.headers.get(_CONFIRMATION_FAILURE_CLASS_HEADER)
    raw_status = response.headers.get(_CONFIRMATION_FAILURE_STATUS_HEADER)
    if failure_class is None or raw_status is None:
        return None
    if (
        not raw_status
        or len(raw_status) > 3
        or not raw_status.isascii()
        or not raw_status.isdecimal()
    ):
        return None
    status = int(raw_status)
    if raw_status != str(status) or status > 599:
        return None
    if failure_class in _CONFIRMATION_ZERO_STATUS_FAILURES:
        valid = status == 0
    elif failure_class in _CONFIRMATION_HTTP_STATUS_FAILURES:
        valid = 100 <= status <= 599
    elif failure_class in _CONFIRMATION_MALFORMED_STATUS_FAILURES:
        valid = 200 <= status <= 299
    elif failure_class in _CONFIRMATION_RESPONSE_READ_FAILURES:
        valid = status == 0 or 100 <= status <= 599
    else:
        valid = False
    if not valid:
        return None
    return ConfirmationFailureDiagnostic(failure_class, status)


_SOURCE_REVISION = re.compile(r"^[0-9a-f]{40}$")
_SOFTWARE_VERSION = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._+/-]{0,63}$")

# Executable scorer contracts. This is deliberately separate from the
# platform-selected active benchmark: validators can advertise and execute v9
# before the rollout control plane starts issuing v9 tickets.
#
# This list is intersected with what the scorer advertises
# (``scorer_benchmark_capability``), so a version the scorer supports is dropped
# from the validator's signed heartbeat unless it also appears here. It must
# track the dittobench-api ``supportedBenchVersions`` set: v11 shipped there and
# in the Platform, but was omitted here, so validators advertised only [8, 9, 10]
# and the Platform counted zero v11-capable validators while v8/9/10 kept working.
#
# It is therefore no longer retyped here. The shared protocol package derives it
# from the one hand-typed epoch enumeration (``V9EvidenceBenchVersion``) and
# ``ditto/tests/test_bench_version_pins.py`` diffs that derivation against the
# scorer, datagen, Platform, starter-kit and Backroom pins, so a bump that
# reaches the scorer but not this file fails CI instead of the fleet. Being
# *ahead* of the scorer is harmless -- the intersection below drops what the
# scorer does not offer -- being behind it is the outage. On-chain activation
# remains a separate Platform rollout step.
SUPPORTED_BENCH_VERSIONS: tuple[int, ...] = _SHARED_SUPPORTED_BENCH_VERSIONS


# Scorer identity faults. Both stop benchmark advertisement and both
# surface as an ``identity_mismatch`` scorer status in the heartbeat; the names
# exist so an operator can tell the two causes apart in logs and telemetry.
#
# ``scorer_revision_mismatch``: the scorer reports a different revision than the
# committed pin — the ordinary, already-detectable case.
# ``scorer_image_stale``: the scorer reports the pinned revision but is not
# running it. Either it says so itself (binary and environment disagree) or it
# cannot serve the benchmark version its pinned revision is known to support.
_SCORER_REVISION_MISMATCH = "scorer_revision_mismatch"
_SCORER_IMAGE_STALE = "scorer_image_stale"

# ``source_revision_origin`` value meaning the revision was compiled into the
# running binary. Any other value — including its absence on an older scorer —
# means the revision is only asserted by the process environment.
_ORIGIN_BINARY = "binary"

_SANDBOX_INFRASTRUCTURE_CODES = {
    # Legacy: a scorer before the deterministic OOM rule sent every OOM kill
    # as this code with no cap or host evidence. It stays no-fault.
    "sandbox_oom",
    "sandbox_tmpfs_exhausted",
    # An OOM kill the evidence cannot pin on the harness's own cap: its cgroup
    # never recorded an ``oom``, and its peak stayed below the cap or host
    # MemAvailable fell under the published floor before the kill. Genuine
    # validator infrastructure, retried. docs/RUNTIME-ENVELOPE.md publishes it.
    "host_memory_pressure",
    # A SIGKILL (exit 137) with no OOM flag. Nothing proves who sent it, so the
    # attempt is no-fault; Platform counts a repeat on a second validator as
    # the harness's own failure.
    "harness_killed_137",
    # The scorer could not establish its validator-owned sandbox network path:
    # either the egress network was missing at container start or the observed
    # tool listener could not self-verify. This is validator infrastructure,
    # not the agent's fault, so it must end the sweep and back off rather than
    # blame and re-lease the agent in a tight resubmit loop.
    "sandbox_network_unavailable",
    # ``docker run`` could not find the scorer's own request-scoped
    # ``dittobench-sub:`` tag at container start or compatibility restart: a host
    # image prune, disk-pressure cleanup, or restart race removed it after Build.
    # The tag is validator-owned, so the miner is not at fault. Current scorers
    # send ``screened_image_unavailable`` for this so validators that predate
    # this entry also back off; it is listed for scorers that still send it.
    "sandbox_image_unavailable",
    # The ticket inference route failed or its upstream provider degraded
    # mid-run. Also validator-side infrastructure, so
    # back off instead of failing the agent and re-leasing it in a loop.
    "model_relay_unavailable",
    # The platform-owned hosted embedding route failed or could not prove
    # complete delivery. The scorer fails closed and the validator retries the
    # whole ticket later; the agent must never receive a score for this attempt.
    "embedding_provider_unavailable",
    # The scorer could not ACQUIRE the screened image the platform itself
    # produced -- transport error, object-store 5xx/429, a local scratch-disk
    # fault, or a stream truncated mid-download. Charging that to the miner
    # spends one of their finite attempts on an outage they did not cause and
    # could not have influenced: every failure carrying this code happens
    # strictly before ``docker run``, so the harness has not executed an
    # instruction. Verification failures (sha256/size/image-id mismatch,
    # malformed archive, 4xx other than 429, docker image load) are deliberately
    # NOT given this code by the scorer -- they are deterministic in the bytes
    # the platform stored, and a no-fault verdict would re-lease a permanently
    # broken image without bound.
    "screened_image_unavailable",
    # The scorer could not enter its validator-owned seed store for the full
    # bounded 600-second lock wait. The harness never ran, so consuming the
    # miner's attempt would charge them for shared scorer infrastructure.
    "seed_store_lock_timeout",
    # The harness died on SIGILL before it ever became healthy: this host's CPU
    # lacks an instruction the screened image uses, and the same image starts on
    # other validators. Platform parks the ticket for this validator only, so it
    # is not re-leased here without bound.
    "sandbox_cpu_unsupported",
}


# The other half of the same dittobench-api change, recorded here because this
# set is where a future edit would be tempted to "finish the job".
#
# Note what is deliberately NOT here: a code for inference-lane saturation.
# dittobench-api distinguishes a saturated platform lane in the failure's
# DIAGNOSTICS and keeps ``model_relay_unavailable`` as the code, precisely so it
# needs no entry in this set. Adding a code here only helps validators that have
# already rolled; ``_sandbox_infrastructure_failure_code`` returns None for
# anything outside this set, and None becomes fail_job("scoring_error"), so a
# NEW no-fault code charges the miner on every validator that predates it. The
# fleet lags scorer releases by design. Agent codes have no such hazard -- an
# old validator's terminal default is already the intended outcome for them --
# which is why only this direction needs the care.
#
# The scorer emits three terminal, agent-attributable inference codes:
#
# - ``inference_allowance_exhausted`` when the harness spent the request-count
#   or token allowance its own ticket granted, or sent one request too large to
#   reserve (platform decline codes 4102/4104/4109).
# - ``inference_request_rejected`` when the platform refused the harness's
#   request bytes before reserving capacity (schema, size, unsupported field).
#   That is the agent's bytes, but it is not a spent grant.
# - ``model_inference_required`` when the broker stayed healthy but observed no
#   authoritative chat request during the scored interval AND the scorer could
#   not prove the harness was able to reach the broker at all.
#
# The lease and broker were healthy in both cases. A fresh grant therefore
# cannot repair the same harness behaviour.
#
# Read the second one carefully, because it no longer means "the agent ran no
# inference". On every gated version (v9, v10, v11) a zero-inference run whose
# route disposition the scorer DID prove -- one routed discarded challenge, or
# both supported selectors challenged and missed -- is not a failure at all. It
# comes back through the ordinary ``/score`` path as an accepted, signed
# composite of 0.00 with the model-use gate reading ``zero_inference``, and this
# validator submits it like any other score. Nothing here special-cases it, and
# nothing should: a 0.00 is a score, and the ledger needs it to exist so the
# agent stops being ranked on its previous bench version's composite.
#
# ``model_inference_required`` is therefore now the strictly narrower residue:
# a zero-chat interval the scorer could not distinguish from an inference-adapter
# mismatch. That ambiguity is exactly why it must not be scored 0.00 -- and also
# why it must not become retryable, since re-leasing re-runs the same image
# against the same selectors.
#
# It MUST NOT be added to ``_SANDBOX_INFRASTRUCTURE_CODES``. Every code in that
# set is no-fault: it mints a retry grant, RAISES the attempt cap, and
# re-leases. An agent that reliably exhausts its own allowance would therefore
# re-lease itself forever -- exactly the loop that let the mnemox family reach
# far past its attempt budget with zero scores while holding validator slots.
#
# Belt and braces: the scorer sends this as ``sandbox_failure`` /
# ``retryable: false``, and ``_sandbox_infrastructure_failure_code`` requires
# ``validator_infrastructure`` AND ``retryable is True`` before it even looks at
# the code. So the agent codes are excluded three independent ways. The test
# ``test_agent_attributable_inference_failures_stay_the_agents`` pins all three.
_ADMISSION_CODES = frozenset(
    {
        "request_too_large",
        "invalid_json",
        "invalid_schema",
        "stale_session",
        "model_not_allowed",
        "grant_not_servable",
        "grant_rate_denied",
        "platform_capacity",
        "provider_failure",
    }
)
_MINER_REQUEST_ADMISSION_CODES = frozenset(
    {"request_too_large", "invalid_json", "invalid_schema", "model_not_allowed"}
)
_NON_AGENT_ADMISSION_CODES = _ADMISSION_CODES - _MINER_REQUEST_ADMISSION_CODES


def _admission_suffix(payload: dict[str, object]) -> str | None:
    """The dominant sanitized admission code, if the scorer counted one."""
    failure = payload.get("failure")
    if not isinstance(failure, dict):
        return None
    diagnostics = failure.get("diagnostics")
    if not isinstance(diagnostics, dict):
        return None
    taxonomy = diagnostics.get("admission_taxonomy")
    if not isinstance(taxonomy, dict) or not taxonomy:
        return None
    counts: dict[str, int] = {}
    for code, bucket in taxonomy.items():
        if not isinstance(code, str) or code not in _ADMISSION_CODES:
            continue
        count = bucket.get("count") if isinstance(bucket, dict) else None
        if not isinstance(count, int) or count <= 0:
            continue
        counts[code] = count
    if not counts:
        return None
    # Generic 409 and 429 responses do not prove a miner fault: the Platform
    # can also return them for route/grant state or capacity. Any such refusal
    # prevents attributing this mixed run solely to the miner.
    candidates = _NON_AGENT_ADMISSION_CODES & counts.keys()
    if not candidates:
        candidates = frozenset(counts)
    return max(candidates, key=lambda code: (counts[code], code))


_AGENT_ATTRIBUTABLE_INFERENCE_CODES = frozenset(
    {
        "inference_allowance_exhausted",
        "inference_request_rejected",
        "model_inference_required",
    }
)

# The one sandbox resource verdict that is the agent's, as a failed run and
# never an infra retry: an OOM kill at the harness's own cap -- proven by its
# cgroup's memory.events ``oom``, or a peak at the cap while the host kept
# headroom. The scorer sends it as terminal ``sandbox_failure`` /
# ``retryable: false`` so the wire kind matches the charge; it reaches Platform
# as ``sandbox_oom`` with this detail.
_HARNESS_OOM = "harness_oom"

assert not (_AGENT_ATTRIBUTABLE_INFERENCE_CODES & _SANDBOX_INFRASTRUCTURE_CODES)
assert _HARNESS_OOM not in _SANDBOX_INFRASTRUCTURE_CODES


def _sandbox_infrastructure_failure_code(payload: dict[str, object]) -> str | None:
    """Accept only the scorer's narrow, source-free resource classifier."""
    failure = payload.get("failure")
    if not isinstance(failure, dict):
        return None
    if (
        failure.get("kind") != "validator_infrastructure"
        or failure.get("retryable") is not True
    ):
        return None
    code = failure.get("code")
    return (
        code
        if isinstance(code, str) and code in _SANDBOX_INFRASTRUCTURE_CODES
        else None
    )


_ROUTE_PROOF_UNAVAILABLE = "route_proof_unavailable"


def _platform_route_proof_gap(payload: dict[str, object]) -> bool:
    """Whether the scorer reported an unfinished platform route challenge.

    Deliberately its own narrow shape rather than a new entry in
    ``_SANDBOX_INFRASTRUCTURE_CODES``: every code in that set is no-fault and
    mints a retry grant that RAISES the attempt cap, which is the unbounded
    re-lease loop. This one must retry inside the ORDINARY attempt budget --
    recoverable, because the next run challenges the route again, but bounded,
    because a systematically unprobeable submission must still run out of
    attempts instead of holding validator slots forever.
    """
    return _bounded_retry_failure_code(payload) == _ROUTE_PROOF_UNAVAILABLE


_SEED_DEADLINE_EXCEEDED = "seed_deadline_exceeded"

# Scorer failures that are not the agent's to own but must still retry inside
# the ORDINARY attempt budget. Never a subset of
# ``_SANDBOX_INFRASTRUCTURE_CODES``: those mint a grant and raise the cap.
#
# ``seed_deadline_exceeded``: the harness did not acknowledge ``/seed`` within
# the scorer's own deadline. A loaded validator host and a harness that embeds
# too slowly are indistinguishable from inside one run, so the cause is named on
# the ticket (it used to arrive as an anonymous ``scoring_error``) without
# granting the unbounded re-lease a no-fault code would.
_BOUNDED_RETRY_CODES = frozenset({_ROUTE_PROOF_UNAVAILABLE, _SEED_DEADLINE_EXCEEDED})

assert not (_BOUNDED_RETRY_CODES & _SANDBOX_INFRASTRUCTURE_CODES)


def _bounded_retry_failure_code(payload: dict[str, object]) -> str | None:
    """The scorer's bounded-retry infrastructure code, if it sent one."""
    failure = payload.get("failure")
    if not isinstance(failure, dict):
        return None
    if (
        failure.get("kind") != "validator_infrastructure"
        or failure.get("retryable") is not True
    ):
        return None
    code = failure.get("code")
    return code if isinstance(code, str) and code in _BOUNDED_RETRY_CODES else None


def _agent_attributable_failure_code(payload: dict[str, object]) -> str | None:
    """Accept only the scorer's terminal, source-free agent classifier.

    This is deliberately the mirror image of
    :func:`_sandbox_infrastructure_failure_code`: the kind must be the terminal
    sandbox class and ``retryable`` must be exactly false.  Keeping the code
    through :class:`DittobenchError` lets ``failure_detail`` publish the safe
    reason instead of collapsing it into an opaque ``scoring_error`` string.
    """
    failure = payload.get("failure")
    if not isinstance(failure, dict):
        return None
    if (
        failure.get("kind") != "sandbox_failure"
        or failure.get("retryable") is not False
    ):
        return None
    code = failure.get("code")
    return (
        code
        if isinstance(code, str)
        and (code in _AGENT_ATTRIBUTABLE_INFERENCE_CODES or code == _HARNESS_OOM)
        else None
    )


_RELAY_CAUSES = frozenset(
    {
        "inference_lane_saturated",
        "provider_recovery_exhausted",
        "grant_decline_evidence_mismatch",
        "budget_evidence_absent",
    }
)


def _sandbox_infrastructure_failure_detail(
    payload: dict[str, object], code: str
) -> str:
    """Keep the deployed code stable while preserving an allowlisted cause."""
    failure = payload.get("failure")
    if not isinstance(failure, dict):
        return code
    diagnostics = failure.get("diagnostics")
    if not isinstance(diagnostics, dict):
        return code
    cause = diagnostics.get("relay_cause")
    if not isinstance(cause, str) or cause not in _RELAY_CAUSES:
        return code
    return f"{code}:{cause}"


def _container_log_tail(payload: dict[str, object]) -> str | None:
    """Lift the harness's own bounded, redacted output off the failure envelope.

    The scorer attaches this to EVERY failed sandbox run -- pre-health exits,
    mid-run crashes, and classified platform faults alike -- already tailed to
    ``sandbox.ContainerLogTailBytes`` with injected credentials masked and URL
    query strings stripped. Nothing here re-bounds or re-redacts it: doing so
    would silently diverge from the scorer's rules. The wire bound is applied
    once, on the way out, by :func:`errors.container_log_tail`.

    Unlike :func:`_sandbox_infrastructure_failure_detail` there is no allowlist,
    because there is nothing to allowlist against: the value is free-form miner
    output by definition. That is exactly why it travels in its own field and
    never in ``failure_detail``, which stays machine-groupable.
    """
    failure = payload.get("failure")
    if not isinstance(failure, dict):
        return None
    diagnostics = failure.get("diagnostics")
    if not isinstance(diagnostics, dict):
        return None
    tail = diagnostics.get("container_log_tail")
    return tail if isinstance(tail, str) and tail.strip() else None


@dataclass(frozen=True)
class DittobenchProgressSnapshot:
    """Allowlisted progress extracted from an otherwise private scorer job."""

    stage: BenchmarkProgressStage
    completed: int | None = None
    total: int | None = None
    # Opaque per-run identity, derived from the dittobench run id. Set by the
    # poll loop once the run exists so the worker can tell a fresh re-attempt
    # apart from the same still-live lease. Absent (None) means unknown.
    run_token: str | None = None


@dataclass(frozen=True)
class InferenceBrokerSession:
    session_id: str
    activation_secret: str
    broker_public_key: str


ProgressCallback = Callable[[DittobenchProgressSnapshot], Awaitable[None]]


def safe_progress_snapshot(payload: object) -> DittobenchProgressSnapshot | None:
    """Extract only status and aggregate counts from a DittoBench poll response.

    Pre-running totals can change while the generated suite is assembled, so
    counts remain unknown until the raw scorer reaches ``running``. Malformed
    counts degrade to unknown without affecting the benchmark.
    """
    if not isinstance(payload, dict):
        return None
    raw_status = payload.get("status")
    if not isinstance(raw_status, str):
        return None
    stage = _PROGRESS_STAGE_BY_STATUS.get(raw_status)
    if stage is None or raw_status not in _STABLE_COUNT_STATUSES:
        return None if stage is None else DittobenchProgressSnapshot(stage=stage)

    raw_progress = payload.get("progress")
    if not isinstance(raw_progress, dict):
        return DittobenchProgressSnapshot(stage=stage)
    completed = raw_progress.get("done")
    total = raw_progress.get("total")
    if (
        type(completed) is not int
        or type(total) is not int
        or completed < 0
        or total < 1
        or completed > total
        or total > MAX_BENCHMARK_CHECKS
    ):
        return DittobenchProgressSnapshot(stage=stage)
    return DittobenchProgressSnapshot(stage=stage, completed=completed, total=total)


class DittobenchClient:
    """HTTP client for one dittobench-api base URL."""

    def __init__(self, config: ValidatorConfig, client: httpx.AsyncClient) -> None:
        self._config = config
        self._client = client
        # Raw, opaque ``details`` blob from the most recent scored run (bench
        # version, paraphrase/injection telemetry, token totals). Not part of the
        # signed/DB ScoreReport contract — captured here only so the validator can
        # surface it in aggregate W&B telemetry.
        self.last_details: dict[str, object] = {}
        # Verified transcript bytes are keyed by immutable run id. Multi-seed
        # confirmation may select a representative that was not evaluated last,
        # so one mutable slot is insufficient. Keep a small insertion-ordered
        # cache; publication consumes the selected entry.
        self._transcripts: dict[str, bytes] = {}
        # SN-500: each run's harness memory, keyed by run id like transcripts,
        # because concurrent slots share this client.
        self._harness_memory: dict[str, HarnessMemoryTelemetry] = {}
        # Backward-compatible diagnostic view of the most recent run.
        self.last_transcript: bytes | None = None
        self.full_run_capacity = (
            int(getattr(config, "benchmark_capacity", 1))
            if getattr(config, "dittobench_mock", False)
            else 1
        )
        # Why the scorer's running identity could not be verified, or ``None``
        # while it verifies. Read by telemetry and by the log de-duplication
        # below; the heartbeat carries the same finding as an
        # ``identity_mismatch`` scorer status.
        self.scorer_identity_fault: str | None = None
        self._scorer_identity_fault_logged: str | None = None
        # Liveness evidence for the heartbeat: when the scorer last answered
        # with a capability document this validator could read whole, and how
        # many probes have failed to get one since. Process-local by design —
        # after a restart the validator knows nothing about the past and says
        # so, rather than carrying a claim it cannot support.
        self._scorer_last_served_at: int | None = None
        self._scorer_probe_failures = 0

    def take_transcript(self, run_id: str) -> bytes | None:
        """Consume the verified transcript belonging to exactly ``run_id``."""
        return self._transcripts.pop(run_id, None)

    def take_harness_memory(self, run_id: str) -> HarnessMemoryTelemetry | None:
        """Consume the harness memory the scorer measured for ``run_id``."""
        return self._harness_memory.pop(run_id, None)

    def _remember_harness_memory(self, run_id: str, job: dict) -> None:
        """Keep a terminal run's harness memory, ignoring a malformed block."""
        raw = job.get("harness_memory")
        if not isinstance(raw, dict):
            return
        try:
            memory = HarnessMemoryTelemetry.model_validate(raw)
        except ValidationError:
            logger.warning("run %s harness memory block was malformed", run_id)
            return
        # The scorer's percentiles are ordered and clamped to the peak by
        # construction; a block that is not is dropped here rather than
        # rejected at the Platform wire, where it would fail the score it
        # rides with.
        if memory.p50_bytes > memory.p95_bytes or (
            memory.peak_bytes > 0 and memory.p95_bytes > memory.peak_bytes
        ):
            logger.warning("run %s harness memory percentiles are inconsistent", run_id)
            return
        self._harness_memory[run_id] = memory
        while len(self._harness_memory) > 64:
            self._harness_memory.pop(next(iter(self._harness_memory)))

    def _control_headers(self) -> dict[str, str]:
        """Authorize this validator on the scorer's control plane.

        The scorer requires this bearer on every control-plane route except
        ``GET /health`` (logged in shadow mode, rejected under
        ``DITTOBENCH_CONTROL_AUTH_MODE=enforce``), so every scorer call in
        this client sends it. The scorer joins sandbox-docker's network
        namespace while this worker stays on the Compose bridge, so the call
        always arrives from a private-bridge address and the bearer is the
        only thing that can authorize it. Sent on the control plane alone —
        the shared ``httpx.AsyncClient`` also talks to the platform, so this
        must never become a client-wide default header.
        """
        token = str(getattr(self._config, "dittobench_control_token", "") or "")
        return {"Authorization": f"Bearer {token}"} if token else {}

    async def v9_confirmation_readiness(
        self,
    ) -> V9ConfirmationScorerReadiness | None:
        """Return the exact internal profile, without advertising benchmark v9."""
        try:
            response = await self._client.get(
                f"{self._config.dittobench_api_url}/v1/confirmation/readiness",
                headers=self._control_headers(),
            )
        except httpx.HTTPError as error:
            raise ValidatorInfrastructureError(
                f"v9 confirmation readiness failed: {error}"
            ) from error
        if response.status_code == 503:
            return None
        if response.status_code != 200:
            raise ValidatorInfrastructureError(
                f"v9 confirmation readiness rejected ({response.status_code})"
            )
        try:
            return V9ConfirmationScorerReadiness.model_validate(response.json())
        except (TypeError, ValueError) as error:
            raise ValidatorInfrastructureError(
                "v9 confirmation readiness response was invalid"
            ) from error

    async def execute_v9_confirmation(
        self,
        *,
        job: V9ConfirmationJobResponse,
        artifact: ArtifactResponse,
        inference_session_id: str,
        progress_callback: Callable[[int, int], Awaitable[None]] | None = None,
    ) -> V9ConfirmationScorerResult:
        """Execute one costly bundle through the protected local control plane."""
        if (
            job.purpose != "v9_confirmation_bundle"
            or not supports_confirmation(job.bench_version)
            or artifact.agent_id != job.agent_id
            or artifact.sha256 != job.artifact_sha256
            or not supports_confirmation(artifact.bench_version)
            or artifact.bench_version != job.bench_version
        ):
            raise DittobenchError("v9 confirmation job/artifact identity mismatch")
        screened_identity = (
            artifact.screened_image_url,
            artifact.screened_image_sha256,
            artifact.screened_image_size_bytes,
            artifact.screened_image_id,
            artifact.screened_image_ref,
        )
        if any(value is None for value in screened_identity):
            raise DittobenchError(
                "v9 confirmation requires a complete screened image identity"
            )
        assert artifact.screened_image_url is not None
        assert artifact.screened_image_sha256 is not None
        assert artifact.screened_image_size_bytes is not None
        assert artifact.screened_image_id is not None
        assert artifact.screened_image_ref is not None
        if job.mode is ConfirmationBundleMode.OFF:
            raise DittobenchError("v9 confirmation execution cannot run in off mode")
        mode = cast(Literal["shadow", "enforce"], job.mode.value)
        request = V9ConfirmationScorerRequest(
            purpose=job.purpose,
            bundle_id=job.bundle_id,
            ticket_id=job.ticket_id,
            agent_id=job.agent_id,
            slot_id=job.slot_id,
            inference_session_id=inference_session_id,
            artifact_url=artifact.download_url,
            artifact_sha256=job.artifact_sha256,
            screened_image_url=artifact.screened_image_url,
            screened_image_sha256=artifact.screened_image_sha256,
            screened_image_size_bytes=artifact.screened_image_size_bytes,
            screened_image_id=artifact.screened_image_id,
            screened_image_ref=artifact.screened_image_ref,
            bench_version=job.bench_version,
            deadline=job.deadline,
            profile_revision=job.execution_profile.revision,
            profile_checksum=job.execution_profile.checksum,
            settings_revision=job.settings_revision,
            settings_checksum=job.settings_checksum,
            retest_generation=job.retest_generation,
            mode=mode,
            per_bundle_request_cap=job.per_bundle_request_cap,
            per_bundle_token_cap=job.per_bundle_token_cap,
            execution_profile=job.execution_profile,
        )
        budget = lease_budget_seconds(job.deadline)
        if budget <= 0:
            raise LeaseDeadlineError(
                "v9 confirmation ticket cannot fund execution while preserving "
                "its reporting margin"
            )
        poll_task: asyncio.Task[None] | None = None
        if progress_callback is not None:
            poll_task = asyncio.create_task(
                self._poll_confirmation_progress(progress_callback)
            )
        try:
            response = await self._client.post(
                f"{self._config.dittobench_api_url}/v1/confirmation/execute",
                headers=self._control_headers(),
                json=request.model_dump(mode="json"),
                # This protected call owns the complete bounded confirmation
                # execution.  The client's ordinary short request timeout is
                # suitable for control calls but would kill a valid LongMem
                # run, so bind this one call to the ticket-derived budget.
                timeout=budget,
            )
        except httpx.HTTPError as error:
            raise ValidatorInfrastructureError(
                f"v9 confirmation execution failed: {error}"
            ) from error
        finally:
            if poll_task is not None:
                poll_task.cancel()
                # wait() does not swallow a parent CancelledError the way
                # suppress(CancelledError) can on 3.11+.
                await asyncio.wait({poll_task})
        if response.status_code != 200:
            diagnostic = _confirmation_failure_diagnostic(response)
            message = (
                "v9 confirmation execution rejected "
                f"({response.status_code}): {response.text[:200]}"
            )
            if diagnostic is None:
                raise DittobenchError(message)
            raise ConfirmationScorerError(
                f"{message}{diagnostic.suffix()}",
                scorer_failure_class=diagnostic.failure_class,
                scorer_failure_status=diagnostic.failure_status,
            )
        try:
            return V9ConfirmationScorerResult.model_validate(response.json())
        except (TypeError, ValueError) as error:
            raise DittobenchError("v9 confirmation result was invalid") from error

    async def _poll_confirmation_progress(
        self, callback: Callable[[int, int], Awaitable[None]]
    ) -> None:
        """Best-effort LongMem case counts; never gates the blocking execute."""
        while True:
            await asyncio.sleep(2)
            try:
                response = await self._client.get(
                    f"{self._config.dittobench_api_url}/v1/confirmation/progress",
                    headers=self._control_headers(),
                    timeout=5,
                )
            except httpx.HTTPError:
                continue
            if response.status_code != 200:
                continue
            try:
                body = response.json()
            except ValueError:
                continue
            if not isinstance(body, dict) or body.get("ready") is not True:
                continue
            completed = body.get("done")
            total = body.get("total")
            if (
                type(completed) is not int
                or type(total) is not int
                or completed < 0
                or total < 1
                or completed > total
            ):
                continue
            try:
                await callback(completed, total)
            except Exception:  # noqa: BLE001 - progress is fail-open
                logger.warning(
                    "confirmation progress callback failed; execution continues"
                )

    async def prepare_inference_session(self) -> InferenceBrokerSession:
        """Create a trusted memory-only broker key before claiming provider access."""
        try:
            response = await self._client.post(
                f"{self._config.dittobench_api_url}/v1/inference/session",
                headers=self._control_headers(),
            )
        except httpx.HTTPError as error:
            raise ValidatorInfrastructureError(
                f"inference broker preparation failed: {error}"
            ) from error
        if response.status_code != 201:
            raise ValidatorInfrastructureError("inference broker preparation rejected")
        try:
            body = response.json()
            return InferenceBrokerSession(
                session_id=str(body["session_id"]),
                activation_secret=str(body["activation_secret"]),
                broker_public_key=str(body["broker_public_key"]),
            )
        except (KeyError, TypeError, ValueError) as error:
            raise ValidatorInfrastructureError(
                "inference broker returned an invalid session"
            ) from error

    async def activate_inference_session(
        self,
        session: InferenceBrokerSession,
        *,
        grant_id: UUID,
        agent_id: UUID,
        slot_id: str,
        ticket_deadline: datetime,
        bearer: str,
        proxy_url: str,
        generation: int,
        expires_at: datetime,
        provider: str | None,
        profile_revision: str | None,
        model: str | None,
        request_budget: int | None = None,
        token_budget: int | None = None,
        embedding_request_budget: int | None = None,
        embedding_token_budget: int | None = None,
        max_output_tokens: int | None = None,
        cost_ceiling_microusd: int | None = None,
        cost_ceiling_mode: str | None = None,
        seed_model: str | None = None,
        seed_cost_ceiling_microusd: int | None = None,
        seed_request_budget: int | None = None,
        seed_token_budget: int | None = None,
    ) -> None:
        """Deliver the platform capability directly to the trusted broker."""
        try:
            activation: dict[str, object] = {
                "activation_secret": session.activation_secret,
                "grant_id": str(grant_id),
                "agent_id": str(agent_id),
                "slot_id": slot_id,
                "ticket_deadline": ticket_deadline.isoformat(),
                "bearer": bearer,
                "proxy_url": proxy_url,
                "generation": generation,
                "expires_at": expires_at.isoformat(),
            }
            if provider is not None:
                activation["provider"] = provider
            if profile_revision is not None:
                activation["profile_revision"] = profile_revision
            if model is not None:
                activation["model"] = model
            for name, value in (
                ("request_budget", request_budget),
                ("token_budget", token_budget),
                ("embedding_request_budget", embedding_request_budget),
                ("embedding_token_budget", embedding_token_budget),
                ("max_output_tokens", max_output_tokens),
                ("cost_ceiling_microusd", cost_ceiling_microusd),
                ("cost_ceiling_mode", cost_ceiling_mode),
                ("seed_model", seed_model),
                ("seed_cost_ceiling_microusd", seed_cost_ceiling_microusd),
                ("seed_request_budget", seed_request_budget),
                ("seed_token_budget", seed_token_budget),
            ):
                if value is not None:
                    activation[name] = value
            response = await self._client.post(
                f"{self._config.dittobench_api_url}/v1/inference/session/"
                f"{session.session_id}/activate",
                json=activation,
                headers=self._control_headers(),
            )
        except httpx.HTTPError as error:
            raise ValidatorInfrastructureError(
                f"inference broker activation failed: {error}"
            ) from error
        if response.status_code != 200:
            raise ValidatorInfrastructureError("inference broker activation rejected")

    async def activate_confirmation_inference_session(
        self,
        session: InferenceBrokerSession,
        *,
        job: V9ConfirmationJobResponse,
    ) -> None:
        """Atomically install the three purpose-bound confirmation grants."""
        payload = {
            "activation_secret": session.activation_secret,
            "agent_id": str(job.agent_id),
            "slot_id": job.slot_id,
            "ticket_deadline": job.deadline.isoformat(),
            "grants": [grant.model_dump(mode="json") for grant in job.inference_grants],
        }
        try:
            response = await self._client.post(
                f"{self._config.dittobench_api_url}/v1/inference/session/"
                f"{session.session_id}/activate-confirmation",
                json=payload,
                headers=self._control_headers(),
            )
        except httpx.HTTPError as error:
            raise ValidatorInfrastructureError(
                f"confirmation inference broker activation failed: {error}"
            ) from error
        if response.status_code != 200:
            raise ValidatorInfrastructureError(
                "confirmation inference broker activation rejected"
            )

    async def cancel_inference_session(self, session_id: str) -> None:
        """Best-effort deletion for pre-run failures and completed sessions."""
        with contextlib.suppress(httpx.HTTPError):
            await self._client.delete(
                f"{self._config.dittobench_api_url}/v1/inference/session/{session_id}",
                headers=self._control_headers(),
            )

    def _record_scorer_probe(
        self,
        outcome: ScorerProbeOutcome,
        *,
        observed_at: int,
        http_status: int | None = None,
        reason: ScorerProbeReason | None = None,
    ) -> ScorerLivenessProbe:
        """Fold one probe result into the liveness this heartbeat reports.

        ``last_served_at`` advances only on a fully readable document. A reply
        the validator had to narrow is evidence the scorer is answering, not
        evidence it is serving what it claims — the difference that made a whole
        fleet look healthy while it had silently lost the active benchmark.

        ``not_probed`` is neither: mock mode observes nothing, so it neither
        counts a failure nor claims service.
        """
        if outcome == "served":
            self._scorer_probe_failures = 0
            self._scorer_last_served_at = observed_at
        elif outcome != "not_probed":
            self._scorer_probe_failures += 1
        return ScorerLivenessProbe(
            outcome=outcome,
            observed_at=observed_at,
            http_status=http_status,
            reason=reason,
            last_served_at=self._scorer_last_served_at,
            consecutive_failures=self._scorer_probe_failures,
        )

    async def scorer_benchmark_capability(
        self, stack: ValidatorStackIdentity
    ) -> ScorerBenchmarkCapability:
        """Observe scorer support and remember what was advertised.

        The observation itself lives in
        :meth:`_observe_scorer_benchmark_capability`, which has many fail-closed
        exits. This wrapper is the single place that latches the result, so
        :meth:`preflight` can never read a stale advertisement from an earlier
        sweep no matter which exit was taken.
        """
        return await self._observe_scorer_benchmark_capability(stack)

    async def _observe_scorer_benchmark_capability(
        self, stack: ValidatorStackIdentity
    ) -> ScorerBenchmarkCapability:
        """Observe scorer support and bind it to signed stack identity.

        Missing routes, malformed replies, timeouts, source mismatches, and
        retired-only capability claims advertise no work. Forward-version claims
        may accompany v8/v9, but this validator publishes only the intersection
        of contracts it can execute.

        The revision the scorer reports is only trustworthy when it is a
        property of the running binary. ``source_revision_origin`` says which it
        is, and ``source_revision_mismatch`` reports that the binary and the
        environment disagreed — the signature of a container recreated against a
        cached image. When the claim is merely environment-asserted, the
        capability set the scorer actually serves is the remaining evidence: a
        scorer that cannot advertise the version its pinned revision is known to
        support is not running that revision. Either way the result is a
        *reported* mismatch, never a crash: the validator keeps heartbeating,
        advertises no work and shows up degraded instead of scoring blind.
        """
        observed_at = int(time.time())
        if self._config.dittobench_mock:
            # Local plumbing mode performs no observation. Reporting one would
            # be an invention, so it reports that none was made.
            return ScorerBenchmarkCapability(
                status="unreachable",
                supported_bench_versions=(),
                probe=self._record_scorer_probe("not_probed", observed_at=observed_at),
            )
        self.full_run_capacity = 1
        try:
            response = await self._client.get(
                f"{self._config.dittobench_api_url}/v1/capabilities",
                headers=self._control_headers(),
                timeout=getattr(
                    self._config, "dittobench_capabilities_timeout_seconds", 3.0
                ),
            )
        except httpx.HTTPError as error:
            # A deadline and a refused connection are both "no answer", but they
            # are different faults with different fixes: one is a wedged scorer,
            # the other is a scorer that is not listening at all.
            return ScorerBenchmarkCapability(
                status="unreachable",
                supported_bench_versions=(),
                probe=self._record_scorer_probe(
                    "timeout"
                    if isinstance(error, httpx.TimeoutException)
                    else "connect_error",
                    observed_at=observed_at,
                ),
            )
        if response.status_code == 404:
            return ScorerBenchmarkCapability(
                status="unreachable",
                supported_bench_versions=(),
                probe=self._record_scorer_probe(
                    "http_error", observed_at=observed_at, http_status=404
                ),
            )
        if response.status_code != 200:
            return ScorerBenchmarkCapability(
                status="unreachable",
                supported_bench_versions=(),
                probe=self._record_scorer_probe(
                    "http_error",
                    observed_at=observed_at,
                    http_status=response.status_code,
                ),
            )
        try:
            payload = response.json()
        except ValueError:
            return ScorerBenchmarkCapability(
                status="unreachable",
                supported_bench_versions=(),
                probe=self._record_scorer_probe(
                    "unreadable",
                    observed_at=observed_at,
                    http_status=200,
                    reason="invalid_json",
                ),
            )
        if not isinstance(payload, dict):
            return ScorerBenchmarkCapability(
                status="unreachable",
                supported_bench_versions=(),
                probe=self._record_scorer_probe(
                    "unreadable",
                    observed_at=observed_at,
                    http_status=200,
                    reason="malformed_capabilities",
                ),
            )
        software_version = payload.get("software_version")
        source_revision = payload.get("source_revision")
        versions = payload.get("supported_bench_versions")
        full_run_capacity = payload.get("full_run_capacity", 1)
        if (
            not isinstance(software_version, str)
            or _SOFTWARE_VERSION.fullmatch(software_version) is None
            or not isinstance(source_revision, str)
            or _SOURCE_REVISION.fullmatch(source_revision) is None
            or not isinstance(versions, list)
            or not versions
            or any(type(version) is not int for version in versions)
            or any(version <= 0 for version in versions)
            or type(full_run_capacity) is not int
            or not 1 <= full_run_capacity <= 8
        ):
            return ScorerBenchmarkCapability(
                status="unreachable",
                supported_bench_versions=(),
                probe=self._record_scorer_probe(
                    "unreadable",
                    observed_at=observed_at,
                    http_status=200,
                    reason="malformed_capabilities",
                ),
            )
        advertised_versions = tuple(sorted(set(versions)))
        # Capability negotiation is an intersection, not an assertion that both
        # processes advertise identical histories. During a rolling update an
        # older scorer may still describe a retired contract alongside v8. The
        # validator must ignore that extra metadata and expose only contracts it
        # can actually execute; retired-only scorers still fail the
        # empty-intersection check below.
        observed_versions = tuple(
            version
            for version in advertised_versions
            if version in SUPPORTED_BENCH_VERSIONS
        )
        if not observed_versions:
            return ScorerBenchmarkCapability(
                status="unreachable",
                supported_bench_versions=(),
                probe=self._record_scorer_probe(
                    "unreadable",
                    observed_at=observed_at,
                    http_status=200,
                    reason="unsupported_bench_version",
                ),
            )
        expected_revision = stack.components.dittobench_api.source_revision
        fault = self._scorer_identity_fault(
            payload,
            source_revision=source_revision,
            expected_revision=expected_revision,
        )
        if fault is not None:
            self._log_scorer_identity_fault(
                fault,
                source_revision=source_revision,
                expected_revision=expected_revision,
                software_version=software_version,
                observed_versions=observed_versions,
                origin=payload.get("source_revision_origin"),
            )
            return ScorerBenchmarkCapability(
                status="identity_mismatch",
                supported_bench_versions=(),
                observed_at=observed_at,
                software_version=software_version,
                source_revision=source_revision,
                probe=self._record_scorer_probe(
                    "served_degraded",
                    observed_at=observed_at,
                    http_status=200,
                    reason="identity_mismatch",
                ),
            )
        self._log_scorer_identity_fault(
            None,
            source_revision=source_revision,
            expected_revision=expected_revision,
            software_version=software_version,
            observed_versions=observed_versions,
            origin=payload.get("source_revision_origin"),
        )
        self.full_run_capacity = full_run_capacity
        scored_runtime_env = None
        if 13 in observed_versions and payload.get("scored_runtime_env") is not None:
            try:
                # The v13 type pins bench_version, so a v14 packet in this
                # legacy slot is invalid and ignored like any other bad packet.
                candidate = ScoredRuntimeEnvEvidence.model_validate(
                    payload["scored_runtime_env"]
                )
                if candidate.source_revision == source_revision:
                    scored_runtime_env = candidate
            except ValueError:
                # An invalid optional packet cannot upgrade the verified
                # scorer identity or authorize a source review clearance.
                pass
        v14_scored_runtime_env = None
        if (
            14 in observed_versions
            and payload.get("v14_scored_runtime_env") is not None
        ):
            try:
                v14_candidate = V14ScoredRuntimeEnvEvidence.model_validate(
                    payload["v14_scored_runtime_env"]
                )
                if v14_candidate.source_revision == source_revision:
                    v14_scored_runtime_env = v14_candidate
            except ValueError:
                pass
        v15_scored_runtime_env = None
        if (
            15 in observed_versions
            and payload.get("v15_scored_runtime_env") is not None
        ):
            try:
                v15_candidate = V15ScoredRuntimeEnvEvidence.model_validate(
                    payload["v15_scored_runtime_env"]
                )
                if v15_candidate.source_revision == source_revision:
                    v15_scored_runtime_env = v15_candidate
            except ValueError:
                pass
        v16_scored_runtime_env = None
        if (
            16 in observed_versions
            and payload.get("v16_scored_runtime_env") is not None
        ):
            try:
                v16_candidate = V16ScoredRuntimeEnvEvidence.model_validate(
                    payload["v16_scored_runtime_env"]
                )
                if v16_candidate.source_revision == source_revision:
                    v16_scored_runtime_env = v16_candidate
            except ValueError:
                pass
        try:
            generator_rounds = (
                13 in observed_versions
                and isinstance(payload.get("features"), list)
                and "generator-round-v1" in payload["features"]
            )
            source_free_screened_images = (
                isinstance(payload.get("features"), list)
                and SOURCE_FREE_SCREENED_IMAGE_FEATURE in payload["features"]
            )
            return ScorerBenchmarkCapability(
                status="fresh_verified",
                deterministic_v13_datasets=(
                    13 in observed_versions
                    and isinstance(payload.get("features"), list)
                    and "v13-deterministic-enterprise-v1" in payload["features"]
                ),
                private_datasets=(
                    13 in observed_versions
                    and isinstance(payload.get("features"), list)
                    and "platform-private-v1" in payload["features"]
                ),
                generator_rounds=generator_rounds,
                generator_frontier_oracle=(
                    generator_rounds
                    and GENERATOR_FRONTIER_ORACLE_FEATURE in payload["features"]
                ),
                generator_frontier_oracle_full_memory=(
                    generator_rounds
                    and GENERATOR_FRONTIER_ORACLE_FEATURE in payload["features"]
                    and GENERATOR_FRONTIER_ORACLE_FULL_MEMORY_FEATURE
                    in payload["features"]
                ),
                generator_frontier_oracle_models=(
                    scorer_frontier_oracle_models(payload.get("features"))
                    if generator_rounds
                    and GENERATOR_FRONTIER_ORACLE_FEATURE in payload["features"]
                    else None
                ),
                source_free_screened_images=source_free_screened_images,
                generator_round_max_cases=(
                    scorer_generator_round_max_cases(payload.get("features"))
                    if generator_rounds
                    else None
                ),
                generator_round_bench_versions=(
                    scorer_generator_round_bench_versions(
                        payload.get("features"), observed_versions
                    )
                    if generator_rounds
                    else None
                ),
                dueling_slice_bench_versions=scorer_dueling_slice_bench_versions(
                    payload.get("features"), observed_versions
                ),
                supported_bench_versions=observed_versions,
                observed_at=observed_at,
                software_version=software_version,
                source_revision=source_revision,
                scored_runtime_env=scored_runtime_env,
                v14_scored_runtime_env=v14_scored_runtime_env,
                v15_scored_runtime_env=v15_scored_runtime_env,
                v16_scored_runtime_env=v16_scored_runtime_env,
                probe=self._record_scorer_probe(
                    "served",
                    observed_at=observed_at,
                    http_status=200,
                ),
            )
        except ValueError:
            # Defensive: every constraint above is already satisfied here. If a
            # future one is not, the reply was not usable after all, so report
            # that rather than a capability nothing verified.
            return ScorerBenchmarkCapability(
                status="unreachable",
                supported_bench_versions=(),
                probe=self._record_scorer_probe(
                    "unreadable",
                    observed_at=observed_at,
                    http_status=200,
                    reason="malformed_capabilities",
                ),
            )

    def _scorer_identity_fault(
        self,
        payload: dict[str, object],
        *,
        source_revision: str,
        expected_revision: str | None,
    ) -> str | None:
        """Name why the running scorer is not the pinned one, or ``None``.

        Strongest evidence first. A revision that differs from the pin is a
        plain mismatch. A scorer reporting that its binary and its environment
        named different commits is a stale image by its own admission. A
        revision compiled into the running binary and equal to the pin is proof
        and ends the check. Anything else is an assertion by the environment,
        which is exactly what lied during the v0.29.3 incident — so when the pin
        is one that stamps its identity at build time, an unstamped answer means
        the running image is not that pin.
        """
        if source_revision != expected_revision:
            return _SCORER_REVISION_MISMATCH
        # Always emitted by a scorer new enough to have an opinion, so ``False``
        # is never ambiguous with an older scorer that omits it.
        if payload.get("source_revision_mismatch") is True:
            return _SCORER_IMAGE_STALE
        if payload.get("source_revision_origin") == _ORIGIN_BINARY:
            return None
        # Absent (older scorer) or "env" (nothing was linked in, including the
        # case where a mistyped -X silently produced an unstamped binary). Both
        # mean the same thing: this is not provably the pinned revision.
        return (
            _SCORER_IMAGE_STALE
            if getattr(self._config, "scorer_require_binary_provenance", False)
            else None
        )

    def _log_scorer_identity_fault(
        self,
        fault: str | None,
        *,
        source_revision: str,
        expected_revision: str | None,
        software_version: str,
        observed_versions: tuple[int, ...],
        origin: object,
    ) -> None:
        """Surface an identity fault once per transition, never once per sweep.

        The scorer capability probe runs on every heartbeat, so an unconditional
        warning would bury the change itself in repetition. Recovery is logged
        too: an operator watching for the fix needs to see it clear.
        """
        self.scorer_identity_fault = fault
        if fault == self._scorer_identity_fault_logged:
            return
        self._scorer_identity_fault_logged = fault
        if fault is None:
            logger.info(
                "scorer identity verified: revision=%s (provenance=%s) "
                "version=%s bench=%s",
                source_revision,
                origin if isinstance(origin, str) else "unstamped",
                software_version,
                list(observed_versions),
            )
            return
        logger.error(
            "%s: the running scorer is not the pinned dittobench-api revision "
            "(reported revision=%s with provenance=%s, pinned revision=%s, "
            "reported version=%s, advertised bench versions=%s). The validator "
            "is degraded and will advertise no benchmark work until the scorer "
            "image is rebuilt from the pin; restarting the validator will not "
            "help. See docs/VALIDATOR.md, 'Stale scorer image'.",
            fault,
            source_revision,
            origin if isinstance(origin, str) else "unstamped",
            expected_revision,
            software_version,
            list(observed_versions),
        )

    async def score_tarball(
        self,
        *,
        tarball_url: str | None,
        tarball_sha256: str | None = None,
        seed: int | None = None,
        dataset_sha256: str | None = None,
        private_dataset_mode: str | None = None,
        private_dataset_bytes: bytes | None = None,
        run_size: str | None = None,
        bench_version: int | None = None,
        progress_callback: ProgressCallback | None = None,
        screened_image_url: str | None = None,
        screened_image_sha256: str | None = None,
        screened_image_size_bytes: int | None = None,
        screened_image_id: str | None = None,
        screened_image_ref: str | None = None,
        inference_session_id: str | None = None,
        inference_grant_id: UUID | None = None,
        inference_agent_id: UUID | None = None,
        inference_slot_id: str | None = None,
        inference_ticket_deadline: datetime | None = None,
        ticket_deadline: datetime | None = None,
        benchmark_runtime: BenchmarkRuntimeSettings | None = None,
        dueling_slice: DuelingSlice | None = None,
        expected_relay_receipt_set_sha256: str | None = None,
    ) -> ScoreReport:
        """Score a submission by its presigned tarball URL (mode B).

        Submits the scoring inputs, then polls until the run finishes.
        Raises :class:`DittobenchError` on a failed run or the overall timeout.

        ``ticket_deadline`` is the lease this run is being scored under. It
        bounds the poll independently of ``inference_ticket_deadline``, which
        travels to the inference broker. The scoring lease is independent, so
        the abort must not depend on whether a broker session was established.

        ``tarball_sha256`` (the digest the platform registered at upload) is
        forwarded so the scorer re-verifies the fetched bytes against it and
        pins the Docker build tag to the content hash.

        ``seed`` pins the dataset seed. ``dataset_sha256`` selects the CANONICAL
        validator path: this posts to dittobench-api **/v2/score** with
        the platform-pinned ``seed`` + ``dataset_sha256`` (+ ``run_size``), so the
        engine regenerates that exact dataset and FAILS the run on a hash mismatch
        (tamper-evidence — every k=3 validator provably scored the platform's
        dataset). The deprecated unversioned scoring and implicit practice
        routes are not used.

        ``dueling_slice`` is the verified bench >= 16 generator slice
        (:func:`dueling_slice_from_lease`). It is forwarded only at a dueling
        version and the report's ``details.dueling`` must echo it.
        """
        if bench_version is None or bench_version not in SUPPORTED_BENCH_VERSIONS:
            raise DittobenchError(f"unsupported benchmark version {bench_version!r}")
        if self._config.dittobench_mock:
            self.last_details = {}
            if private_dataset_mode is not None or private_dataset_bytes is not None:
                raise DittobenchError("private datasets cannot use mock scoring")
            self.last_transcript = None
            return self._mock_report()
        run_id = await self._submit(
            tarball_url=tarball_url,
            tarball_sha256=tarball_sha256,
            seed=seed,
            dataset_sha256=dataset_sha256,
            private_dataset_mode=private_dataset_mode,
            private_dataset_bytes=private_dataset_bytes,
            run_size=run_size,
            bench_version=bench_version,
            screened_image_url=screened_image_url,
            screened_image_sha256=screened_image_sha256,
            screened_image_size_bytes=screened_image_size_bytes,
            screened_image_id=screened_image_id,
            screened_image_ref=screened_image_ref,
            inference_session_id=inference_session_id,
            inference_grant_id=inference_grant_id,
            inference_agent_id=inference_agent_id,
            inference_slot_id=inference_slot_id,
            inference_ticket_deadline=inference_ticket_deadline,
            ticket_deadline=ticket_deadline,
            benchmark_runtime=benchmark_runtime,
            dueling_slice=dueling_slice,
        )
        return await self._poll_attaching_memory(
            run_id,
            progress_callback=progress_callback,
            expected_bench_version=bench_version,
            ticket_deadline=ticket_deadline,
            dueling_slice=dueling_slice,
            expected_agent_id=(
                str(inference_agent_id) if inference_agent_id is not None else None
            ),
            expected_screened_image_sha256=screened_image_sha256 or tarball_sha256,
            expected_dataset_sha256=dataset_sha256,
            expected_seed=seed,
            expected_relay_receipt_set_sha256=expected_relay_receipt_set_sha256,
        )

    async def run_generator_round(
        self,
        *,
        tarball_url: str | None,
        tarball_sha256: str,
        dataset_bytes: bytes,
        dataset_sha256: str,
        seed: int,
        screened_image_url: str | None,
        screened_image_sha256: str | None,
        screened_image_size_bytes: int | None,
        screened_image_id: str | None,
        screened_image_ref: str | None,
        inference_session_id: str | None,
        inference_grant_id: UUID | None,
        inference_agent_id: UUID | None,
        inference_slot_id: str | None,
        inference_ticket_deadline: datetime | None,
        ticket_deadline: datetime,
        bench_version: int = 13,
        benchmark_runtime: BenchmarkRuntimeSettings | None = None,
        progress_callback: ProgressCallback | None = None,
        oracle_case_ids: list[str] | None = None,
    ) -> tuple[str, list[dict[str, Any]]]:
        """Run a generator-round dataset against one screened image at the
        round's frozen ``bench_version`` (Platform's job carries it).

        With ``oracle_case_ids`` this is a frontier oracle run
        (``generator-frontier-oracle-v1``): only those cases, each answered
        from its bounded oracle context.

        Returns the scorer run id and the raw per-case results (case ids are
        ``column/case``; faults carry the ``generator_round_fault`` category).
        """
        if self._config.dittobench_mock:
            raise DittobenchError("generator rounds cannot use mock scoring")
        run_id = await self._submit(
            tarball_url=tarball_url,
            tarball_sha256=tarball_sha256,
            seed=seed,
            dataset_sha256=dataset_sha256,
            private_dataset_mode=(
                GENERATOR_FRONTIER_ORACLE_DATASET_MODE
                if oracle_case_ids is not None
                else "generator-round-v1"
            ),
            private_dataset_bytes=dataset_bytes,
            oracle_case_ids=oracle_case_ids,
            run_size="full",
            bench_version=bench_version,
            screened_image_url=screened_image_url,
            screened_image_sha256=screened_image_sha256,
            screened_image_size_bytes=screened_image_size_bytes,
            screened_image_id=screened_image_id,
            screened_image_ref=screened_image_ref,
            inference_session_id=inference_session_id,
            inference_grant_id=inference_grant_id,
            inference_agent_id=inference_agent_id,
            inference_slot_id=inference_slot_id,
            inference_ticket_deadline=inference_ticket_deadline,
            ticket_deadline=ticket_deadline,
            benchmark_runtime=benchmark_runtime,
        )
        report = await self._poll_run(
            run_id,
            progress_callback=progress_callback,
            expected_bench_version=bench_version,
            ticket_deadline=ticket_deadline,
            raw=True,
        )
        assert isinstance(report, dict)
        per_case = report.get("per_case")
        if not isinstance(per_case, list) or not all(
            isinstance(case, dict) for case in per_case
        ):
            raise DittobenchError("round report carries no per-case results")
        return str(report.get("run_id") or run_id), per_case

    def _mock_report(self) -> ScoreReport:
        """Canned report for ``VALIDATOR_DITTOBENCH_MOCK`` (local plumbing tests)."""
        logger.info("dittobench mock enabled: returning canned ScoreReport")
        return ScoreReport(
            run_id=f"mock-{uuid4().hex[:12]}",
            seed=0,
            composite=0.9,
            tool_mean=0.9,
            memory_mean=0.9,
            median_ms=100,
            n=10,
            generated_at=datetime.now(UTC),
            per_case=[],
            structural_fingerprint=None,
            details=None,
        )

    async def _submit(
        self,
        *,
        tarball_url: str | None,
        tarball_sha256: str | None = None,
        seed: int | None = None,
        dataset_sha256: str | None = None,
        private_dataset_mode: str | None = None,
        private_dataset_bytes: bytes | None = None,
        run_size: str | None = None,
        bench_version: int | None = None,
        screened_image_url: str | None = None,
        screened_image_sha256: str | None = None,
        screened_image_size_bytes: int | None = None,
        screened_image_id: str | None = None,
        screened_image_ref: str | None = None,
        inference_session_id: str | None = None,
        inference_grant_id: UUID | None = None,
        inference_agent_id: UUID | None = None,
        inference_slot_id: str | None = None,
        inference_ticket_deadline: datetime | None = None,
        ticket_deadline: datetime | None = None,
        benchmark_runtime: BenchmarkRuntimeSettings | None = None,
        dueling_slice: DuelingSlice | None = None,
        oracle_case_ids: list[str] | None = None,
    ) -> str:
        del ticket_deadline  # Manual retry policy forbids admission replay.
        if (oracle_case_ids is not None) != (
            private_dataset_mode == GENERATOR_FRONTIER_ORACLE_DATASET_MODE
        ):
            raise DittobenchError("oracle cases require the frontier oracle mode")
        if bench_version is None or bench_version not in SUPPORTED_BENCH_VERSIONS:
            raise DittobenchError(f"unsupported benchmark version {bench_version!r}")
        body: dict[str, object] = {"run_size": run_size or self._config.run_size}
        # Platform withholds source from a source-free scorer; the screened
        # image is then the only artifact the scorer fetches.
        if tarball_url is not None:
            body["tarball_url"] = tarball_url
        if tarball_sha256:
            body["tarball_sha256"] = tarball_sha256
        screened_image_fields = (
            screened_image_url,
            screened_image_sha256,
            screened_image_size_bytes,
            screened_image_id,
            screened_image_ref,
        )
        if any(value is not None for value in screened_image_fields):
            if any(value is None for value in screened_image_fields):
                raise DittobenchError("screened image metadata must be complete")
            if not all(
                (
                    screened_image_url,
                    screened_image_sha256,
                    screened_image_id,
                    screened_image_ref,
                )
            ):
                raise DittobenchError("screened image identity fields cannot be empty")
            body.update(
                {
                    "screened_image_url": screened_image_url,
                    "screened_image_sha256": screened_image_sha256,
                    "screened_image_size_bytes": screened_image_size_bytes,
                    "screened_image_id": screened_image_id,
                    "screened_image_ref": screened_image_ref,
                }
            )
        else:
            raise DittobenchError(
                f"benchmark v{bench_version} requires a verified screened image"
            )
        if seed is not None:
            body["seed"] = seed
        inference_identity = (
            inference_grant_id,
            inference_agent_id,
            inference_slot_id,
            inference_ticket_deadline,
        )
        if inference_session_id is not None:
            body["inference_session_id"] = inference_session_id
            if any(value is not None for value in inference_identity):
                if any(value is None for value in inference_identity):
                    raise DittobenchError("ticket inference identity must be complete")
                body.update(
                    {
                        "inference_grant_id": str(inference_grant_id),
                        "inference_agent_id": str(inference_agent_id),
                        "inference_slot_id": inference_slot_id,
                        "inference_ticket_deadline": (
                            inference_ticket_deadline.isoformat()
                            if inference_ticket_deadline is not None
                            else None
                        ),
                    }
                )
            else:
                raise DittobenchError(
                    f"benchmark v{bench_version} requires ticket inference identity"
                )
        elif any(value is not None for value in inference_identity):
            raise DittobenchError(
                "ticket inference identity requires an inference session"
            )
        if not dataset_sha256:
            raise DittobenchError(
                f"benchmark v{bench_version} requires a pinned dataset"
            )
        body["dataset_sha256"] = dataset_sha256
        if private_dataset_mode is not None or private_dataset_bytes is not None:
            # The Platform-private artifact is a v13 contract; a generator round
            # runs at any round contract (the pack grading policies) it froze.
            allowed_versions = (
                GENERATOR_ROUND_BENCH_VERSIONS
                if private_dataset_mode in _ROUND_DATASET_MODES
                else (13,)
            )
            if (
                private_dataset_mode not in _PRIVATE_DATASET_MODES
                or bench_version not in allowed_versions
                or not private_dataset_bytes
                or len(private_dataset_bytes) > 32 << 20
            ):
                raise DittobenchError("private dataset input is incomplete")
            if hashlib.sha256(private_dataset_bytes).hexdigest() != dataset_sha256:
                raise DittobenchError("private dataset digest mismatch")
            body["private_dataset_mode"] = private_dataset_mode
            body["private_dataset_bytes"] = base64.b64encode(
                private_dataset_bytes
            ).decode("ascii")
            if oracle_case_ids is not None:
                body["oracle_case_ids"] = list(oracle_case_ids)
        # A canonical bench >= 16 run carries its season slice (spec 7.5); a
        # generator round at a dueling version is a private pack dataset and
        # never does. Below v16 the fields are never sent.
        if is_dueling_bench_version(bench_version) and private_dataset_mode is None:
            if dueling_slice is None:
                raise DittobenchError(
                    f"benchmark v{bench_version} requires a dueling slice"
                )
            if dueling_slice.mode != DUELING_SLICE_MODE:
                raise DittobenchError("dueling slice mode mismatch")
            if (
                not dueling_slice.slice_bytes
                or len(dueling_slice.slice_bytes) > MAX_DUELING_SLICE_BYTES
            ):
                raise DittobenchError("dueling slice is empty or oversized")
            if (
                hashlib.sha256(dueling_slice.slice_bytes).hexdigest()
                != dueling_slice.expected_slice_sha256
            ):
                raise DittobenchError("dueling slice digest mismatch")
            body["dueling_slice_mode"] = dueling_slice.mode
            body["dueling_slice_bytes"] = base64.b64encode(
                dueling_slice.slice_bytes
            ).decode("ascii")
            body["expected_slice_sha256"] = dueling_slice.expected_slice_sha256
            body["dueling_owner_key"] = dueling_slice.owner_key
        elif dueling_slice is not None:
            raise DittobenchError(
                f"benchmark v{bench_version} does not take a dueling slice"
            )
        body["bench_version"] = bench_version
        if benchmark_runtime is not None:
            body["benchmark_runtime"] = benchmark_runtime.model_dump(mode="json")
        endpoint = "/v2/score"
        url = f"{self._config.dittobench_api_url}{endpoint}"
        try:
            resp = await self._client.post(
                url, json=body, headers=self._control_headers()
            )
        except httpx.HTTPError as e:
            # The local scorer is ours: unreachable means our infrastructure,
            # not the miner's artifact (SN-445 / SN-426).
            raise ValidatorInfrastructureError(
                f"scorer unreachable at submit: {e}", code="scorer_unreachable"
            ) from e
        if resp.status_code >= 500 and resp.status_code != 503:
            raise ValidatorInfrastructureError(
                f"scorer failed at submit ({resp.status_code}): {resp.text[:200]}",
                code="scorer_submit_unavailable",
            )
        if resp.status_code in (429, 503):
            raise ValidatorInfrastructureError(
                f"scorer admission unavailable ({resp.status_code}); "
                "operator retry required"
            )
        if resp.status_code not in (200, 202):
            raise DittobenchError(
                f"submit rejected ({resp.status_code}): {resp.text[:200]}"
            )
        data = resp.json()
        run_id = data.get("run_id")
        if not run_id:
            raise DittobenchError("submit response missing run_id")
        logger.info(
            "dittobench run %s started for %s",
            run_id,
            "screened image" if screened_image_url else "tarball build",
        )
        return str(run_id)

    async def _poll_attaching_memory(
        self,
        run_id: str,
        *,
        progress_callback: ProgressCallback | None = None,
        expected_bench_version: int,
        ticket_deadline: datetime | None = None,
        dueling_slice: DuelingSlice | None = None,
        expected_agent_id: str | None = None,
        expected_screened_image_sha256: str | None = None,
        expected_dataset_sha256: str | None = None,
        expected_seed: int | str | None = None,
        expected_relay_receipt_set_sha256: str | None = None,
    ) -> ScoreReport:
        """:meth:`_poll` plus dueling verification, with a failed run's
        harness memory on its error.

        SN-500: the worker that reports a failure never sees the run id, so
        the memory measured for that run rides on the raised error. That
        includes a done run whose report then fails dueling verification. A
        scored run's memory stays keyed by run id for
        :meth:`take_harness_memory`.
        """
        try:
            report = await self._poll(
                run_id,
                progress_callback=progress_callback,
                expected_bench_version=expected_bench_version,
                ticket_deadline=ticket_deadline,
            )
            if dueling_slice is not None:
                verify_dueling_report(
                    report, dueling_slice, bench_version=expected_bench_version
                )
            attest_mode = getattr(self._config, "cathedral_attestation_mode", "off")
            if attest_mode in {"shadow", "enforce"}:
                verdict = verify_score_report_enclave_attestation(
                    report,
                    cert_bundle_path=self._config.cathedral_cert_bundle_path,
                    approved_measurements_path=(
                        self._config.cathedral_approved_measurements_path
                    ),
                    expected_bench_version=expected_bench_version,
                    expected_agent_id=expected_agent_id,
                    expected_screened_image_sha256=expected_screened_image_sha256,
                    expected_dataset_sha256=expected_dataset_sha256,
                    expected_seed=expected_seed,
                    expected_egress_policy_sha256=(
                        self._config.cathedral_egress_policy_sha256
                    ),
                    expected_relay_receipt_set_sha256=(
                        expected_relay_receipt_set_sha256
                    ),
                    pinned_ark_sha256=self._config.cathedral_ark_sha256,
                    pinned_measurements_pubkey_hex=(
                        self._config.cathedral_measurements_pubkey_hex
                    ),
                    expected_dueling_slice_sha256=(
                        dueling_slice.expected_slice_sha256
                        if dueling_slice is not None
                        else ""
                    ),
                )
                if verdict.passed:
                    logger.info(
                        "run %s: cathedral enclave attestation PASS (%s) "
                        "hotel=%s commitment=%s",
                        run_id,
                        attest_mode,
                        verdict.hotel_id,
                        verdict.commitment_sha256,
                    )
                else:
                    logger.warning(
                        "run %s: cathedral enclave attestation FAIL (%s) "
                        "code=%s detail=%s",
                        run_id,
                        attest_mode,
                        verdict.code,
                        verdict.detail,
                    )
                    if attest_mode == "enforce":
                        raise ValidatorInfrastructureError(
                            f"cathedral enclave attestation failed: "
                            f"{verdict.code}: {verdict.detail}",
                            code="enclave_attestation_failed",
                        )
            return report
        except DittobenchError as failed:
            failed.harness_memory = self._harness_memory.pop(run_id, None)
            raise

    async def _poll(
        self,
        run_id: str,
        *,
        progress_callback: ProgressCallback | None = None,
        expected_bench_version: int | None = None,
        ticket_deadline: datetime | None = None,
    ) -> ScoreReport:
        result = await self._poll_run(
            run_id,
            progress_callback=progress_callback,
            expected_bench_version=expected_bench_version,
            ticket_deadline=ticket_deadline,
            raw=False,
        )
        assert isinstance(result, ScoreReport)
        return result

    async def _poll_run(
        self,
        run_id: str,
        *,
        progress_callback: ProgressCallback | None,
        expected_bench_version: int | None,
        ticket_deadline: datetime | None,
        raw: bool,
    ) -> ScoreReport | dict[str, Any]:
        if (
            expected_bench_version is None
            or expected_bench_version not in SUPPORTED_BENCH_VERSIONS
        ):
            raise DittobenchError(
                f"unsupported benchmark version {expected_bench_version!r}"
            )
        url = f"{self._config.dittobench_api_url}/v1/runs/{run_id}"
        # Wall clock, and lease-derived. The previous budget was accumulated
        # ``dittobench_poll_seconds`` units, which charged nothing for the poll
        # request itself (bounded only by ``http_timeout_seconds``), the
        # progress callback, or the heartbeat it publishes -- so the nominal cap
        # had no upper bound in real time at all. And it started counting here,
        # leaving everything before it (artifact fetch, inference grant
        # exchange, submit) chargeable to the lease but not to the cap.
        started = time.monotonic()
        last_progress_at = started
        progress_stage = _PROGRESS_STAGE_ORDER["preparing"]
        progress_completed: int | None = None
        budget = run_budget_seconds(
            self._config.dittobench_timeout_seconds, ticket_deadline
        )
        lease_bound = (
            ticket_deadline is not None
            and budget < self._config.dittobench_timeout_seconds
        )
        # Opaque, stable-per-run token every progress heartbeat for this run
        # carries, so the platform can distinguish a fresh re-attempt of the same
        # lease from continued progress on the previous run and rebaseline the
        # monotonicity guard accordingly.
        run_token = hashlib.sha256(run_id.encode()).hexdigest()[:16]
        unavailable_polls = 0
        detail = ""
        try:
            while time.monotonic() - started <= budget:
                # The scorer is validator-owned. A transport error, 5xx, or a
                # 404 for the run id we were just handed (the scorer restarted
                # and lost it) says nothing about the miner's artifact: ride
                # out a short blip, then hand back as infrastructure so the
                # miner's attempt is not charged (SN-445 / SN-426).
                try:
                    resp = await self._client.get(url, headers=self._control_headers())
                    unavailable = resp.status_code == 404 or resp.status_code >= 500
                    detail = f"{resp.status_code}: {resp.text[:200]}"
                except httpx.HTTPError as e:
                    unavailable, detail = True, f"transport: {e}"
                if unavailable:
                    unavailable_polls += 1
                    remaining = budget - (time.monotonic() - started)
                    # Below the limit with budget left: ride out the blip. With
                    # no budget left the run's fate is unknowable, and that is
                    # still our outage, not a miner timeout.
                    if unavailable_polls < _SCORER_UNAVAILABLE_POLL_LIMIT and (
                        remaining > 0
                    ):
                        await asyncio.sleep(
                            min(self._config.dittobench_poll_seconds, remaining)
                        )
                        continue
                    await self._cancel(run_id)
                    raise ValidatorInfrastructureError(
                        f"scorer unavailable while polling run {run_id} "
                        f"({unavailable_polls} consecutive polls; last {detail})",
                        code="scorer_poll_unavailable",
                    )
                unavailable_polls = 0
                # A poll that cannot be read says nothing about the run itself,
                # which is still live in the sandbox. Cancel it like every other
                # non-terminal exit so it cannot keep the sandbox after the
                # ticket has been handed back.
                if resp.status_code != 200:
                    await self._cancel(run_id)
                    raise DittobenchError(
                        f"poll rejected ({resp.status_code}): {resp.text[:200]}"
                    )
                try:
                    data = resp.json()
                except ValueError:
                    data = None
                if not isinstance(data, dict):
                    await self._cancel(run_id)
                    raise DittobenchError("poll response was not a JSON object")
                snapshot = safe_progress_snapshot(data)
                if snapshot is not None:
                    snapshot = replace(snapshot, run_token=run_token)
                if snapshot is not None and progress_callback is not None:
                    try:
                        await progress_callback(snapshot)
                    except Exception:  # noqa: BLE001 - telemetry never gates scoring
                        logger.warning(
                            "dittobench progress callback failed; scoring continues"
                        )
                status = data.get("status")
                if status in (_DONE, _FAILED) and not raw:
                    # Raw polls are generator rounds: no consumer takes their
                    # memory, so caching it would only evict a scored run's.
                    self._remember_harness_memory(run_id, data)
                if status == _DONE:
                    rep = data.get("report")
                    details = rep.get("details") if isinstance(rep, dict) else None
                    reported_version = (
                        details.get("bench_version")
                        if isinstance(details, dict)
                        else None
                    )
                    job_version = data.get("bench_version")
                    # Fail CLOSED on any version. Enumerating 2 and 3 with no
                    # fallthrough meant a lease at an unknown version -- 4 after
                    # the next bump, or None -- was scored with no job/report
                    # verification at all. The check is the same for every
                    # version, so express it once rather than per-version.
                    if (
                        job_version != expected_bench_version
                        or reported_version != expected_bench_version
                    ):
                        raise DittobenchError(
                            "benchmark version mismatch: "
                            f"ticket={expected_bench_version!r} "
                            f"job={job_version!r} report={reported_version!r}"
                        )
                    if raw:
                        # Generator-round runs carry no transcript or v9 base
                        # evidence: their per-case results go to the round
                        # matrix, never into a signed agent score.
                        if not isinstance(rep, dict):
                            raise DittobenchError("round report was not an object")
                        return rep
                    # Offline reproducibility: fetch the run's transcript
                    # artifact and bind its digest into the report details, so
                    # the score signature covers it and the worker can publish
                    # the bytes. V8 keeps its legacy best-effort behavior. V9
                    # makes the transcript and typed base root part of the
                    # signed contract, so either must fail closed as validator
                    # infrastructure rather than escaping later from signing.
                    digest = await self._fetch_transcript(
                        run_id, data.get("transcript_sha256")
                    )
                    if expected_bench_version >= 9 and digest is None:
                        raise ValidatorInfrastructureError(
                            "benchmark v9+ transcript evidence unavailable"
                        )
                    if digest is not None and isinstance(rep, dict):
                        details = rep.get("details")
                        if not isinstance(details, dict):
                            details = {}
                        details["transcript_sha256"] = digest
                        rep["details"] = details
                    if expected_bench_version >= 9 and isinstance(rep, dict):
                        # Stamp before validation. ``model_copy(update=...)``
                        # deliberately skips validation, which previously let
                        # a V9 report bypass ScoreReport's typed base-evidence
                        # invariant and fail only when the worker signed it.
                        rep["bench_version"] = expected_bench_version
                        try:
                            parsed = self._parse_report(data)
                        except DittobenchError as parse_error:
                            self.last_transcript = None
                            self._transcripts.pop(run_id, None)
                            raise ValidatorInfrastructureError(
                                "benchmark v9 base evidence unavailable"
                            ) from parse_error
                    else:
                        parsed = self._parse_report(data)
                        # Preserve the V8 signing-domain stamp without making
                        # its legacy report shape subject to V9-only evidence.
                        parsed = parsed.model_copy(
                            update={"bench_version": expected_bench_version}
                        )
                    self.last_details = (
                        parsed.details if isinstance(parsed.details, dict) else {}
                    )
                    return parsed
                if status == _FAILED:
                    error = str(data.get("error", "unknown"))
                    agent_failure_code = _agent_attributable_failure_code(data)
                    infrastructure_code = _sandbox_infrastructure_failure_code(data)
                    # Read once and attach to every raise below. The scorer puts
                    # it on every failed sandbox run regardless of class, so
                    # binding it to one branch would lose it on exactly the
                    # failures that are hardest to read from the outside.
                    log_tail = _container_log_tail(data)
                    if agent_failure_code == _HARNESS_OOM:
                        raise SandboxOomError(
                            f"run {run_id} exceeded its published sandbox memory cap",
                            code=_HARNESS_OOM,
                            container_log_tail=log_tail,
                        )
                    if agent_failure_code is not None:
                        if agent_failure_code == "model_inference_required":
                            message = f"run {run_id} made no authoritative model call"
                        elif agent_failure_code == "inference_request_rejected":
                            admission = _admission_suffix(data)
                            if admission is not None:
                                agent_failure_code = (
                                    f"inference_request_rejected:{admission}"
                                )
                            message = (
                                f"run {run_id} had an inference request rejected "
                                f"before reservation ({admission or 'unclassified'})"
                            )
                            logger.info(
                                "inference admission taxonomy run=%s code=%s",
                                run_id,
                                admission or "unclassified",
                            )
                        else:
                            message = f"run {run_id} exhausted its inference allowance"
                        raise DittobenchError(
                            message,
                            code=agent_failure_code,
                            container_log_tail=log_tail,
                        )
                    # `code=` is what stops the scorer's own classifier from
                    # dying here. All five infrastructure codes collapse into
                    # one `infrastructure` hand-back, so without it the specific
                    # code survives only in a validator-host log line -- which is
                    # why ditto-subnet#279 could not name the ~60-minute
                    # `mnemo*` killer. It now reaches the ticket as
                    # `failure_detail`.
                    if infrastructure_code is not None:
                        infrastructure_detail = _sandbox_infrastructure_failure_detail(
                            data, infrastructure_code
                        )
                        raise ValidatorInfrastructureError(
                            f"run {run_id} reported validator infrastructure "
                            f"failure: {infrastructure_code}",
                            code=infrastructure_detail,
                            container_log_tail=log_tail,
                        )
                    if _platform_route_proof_gap(data):
                        # Not the agent's: the platform never finished proving
                        # the route disposition. Carrying the code keeps it out
                        # of an opaque ``scoring_error`` and puts the real
                        # reason on the ticket's ``failure_detail``.
                        raise DittobenchError(
                            f"run {run_id} could not prove its model route "
                            "disposition; the platform challenge was unfinished",
                            code=_ROUTE_PROOF_UNAVAILABLE,
                            container_log_tail=log_tail,
                        )
                    if _bounded_retry_failure_code(data) == _SEED_DEADLINE_EXCEEDED:
                        raise DittobenchError(
                            f"run {run_id} harness did not acknowledge /seed "
                            "within the scorer's seed deadline",
                            code=_SEED_DEADLINE_EXCEEDED,
                            container_log_tail=log_tail,
                        )
                    # The unclassified branch, and the one agent 5fdadd33 landed
                    # in: no agent code, no infrastructure code, just the
                    # scorer's message. Before the tail rode along, this was the
                    # hand-back that reached an operator as bare `scoring_error`.
                    raise DittobenchError(
                        f"run {run_id} failed: {error}",
                        container_log_tail=log_tail,
                    )
                observed_at = time.monotonic()
                if snapshot is not None:
                    observed_stage = _PROGRESS_STAGE_ORDER[snapshot.stage]
                    stage_advanced = observed_stage > progress_stage
                    count_advanced = (
                        observed_stage == progress_stage
                        and snapshot.completed is not None
                        and (
                            progress_completed is None
                            and snapshot.completed > 0
                            or progress_completed is not None
                            and snapshot.completed > progress_completed
                        )
                    )
                    if stage_advanced or count_advanced:
                        last_progress_at = observed_at
                        progress_stage = observed_stage
                        progress_completed = snapshot.completed
                if (
                    observed_at - last_progress_at
                    >= _UNCHANGED_PROGRESS_TIMEOUT_SECONDS
                ):
                    await self._cancel(run_id)
                    raise ValidatorInfrastructureError(
                        f"run {run_id} made no scoring progress for "
                        f"{_UNCHANGED_PROGRESS_TIMEOUT_SECONDS:.0f}s",
                        code="scorer_progress_stalled",
                    )
                # Never sleep past the budget: the abort must keep the whole
                # reporting margin, not the margin minus a poll interval.
                remaining = budget - (time.monotonic() - started)
                if remaining <= 0:
                    break
                await asyncio.sleep(
                    min(self._config.dittobench_poll_seconds, remaining)
                )
        except httpx.HTTPError as e:
            await self._cancel(run_id)
            raise ValidatorInfrastructureError(
                f"poll failed: {e}", code="scorer_poll_unavailable"
            ) from e
        except asyncio.CancelledError:
            await self._cancel(run_id)
            raise
        await self._cancel(run_id)
        if unavailable_polls:
            # The budget ran out while the scorer was still unreadable.
            raise ValidatorInfrastructureError(
                f"scorer unavailable while polling run {run_id} when its budget "
                f"ran out ({unavailable_polls} consecutive polls; last {detail})",
                code="scorer_poll_unavailable",
            )
        elapsed = time.monotonic() - started
        if lease_bound and ticket_deadline is not None:
            # Name the binding constraint. An operator reading this must be able
            # to tell "your harness cap fired" from "the lease ran out first",
            # because only the second one means the cap was never the real
            # bound.
            raise LeaseDeadlineError(
                f"run {run_id} did not finish within the {budget:.0f}s its "
                f"lease could fund (ticket deadline "
                f"{ticket_deadline.isoformat()}, less a "
                f"{LEASE_REPORT_MARGIN_SECONDS:.0f}s reporting margin); "
                f"aborting after {elapsed:.0f}s so the ticket is resolved "
                "rather than left to expire"
            )
        raise DittobenchError(
            f"run {run_id} did not finish within "
            f"{self._config.dittobench_timeout_seconds}s"
        )

    async def _fetch_transcript(self, run_id: str, declared: object) -> str | None:
        """Fetch + digest-verify the run's transcript; stash it on the client.

        Returns the verified digest, or ``None`` (with ``last_transcript``
        cleared) when the run declared no transcript, the fetch failed, or the
        bytes do not hash to the declared digest. This helper never raises;
        the caller applies the active benchmark's evidence policy.
        """
        self.last_transcript = None
        self._transcripts.pop(run_id, None)
        if not isinstance(declared, str) or not declared:
            return None
        url = f"{self._config.dittobench_api_url}/v1/runs/{run_id}/transcript"
        try:
            resp = await self._client.get(url, headers=self._control_headers())
        except httpx.HTTPError as e:
            logger.warning("run %s transcript fetch failed: %s", run_id, e)
            return None
        if resp.status_code != 200:
            logger.warning(
                "run %s transcript fetch rejected (%d)", run_id, resp.status_code
            )
            return None
        body = resp.content
        digest = hashlib.sha256(body).hexdigest()
        if digest != declared:
            logger.warning(
                "run %s transcript digest mismatch (declared %s, got %s); "
                "dropping the artifact",
                run_id,
                declared,
                digest,
            )
            return None
        self.last_transcript = body
        self._transcripts[run_id] = body
        while len(self._transcripts) > 16:
            self._transcripts.pop(next(iter(self._transcripts)))
        return digest

    async def _cancel(self, run_id: str) -> None:
        """Best-effort cancellation so a timed-out run cannot keep the sandbox.

        Older scorer revisions do not expose DELETE yet; a failed cancellation
        is logged but never hides the original validator timeout.

        Bounded well inside the reporting margin on purpose. This runs *after*
        the abort decision, so a scorer wedged badly enough to have caused the
        abort must not be able to spend the seconds the failure report needs.
        """
        url = f"{self._config.dittobench_api_url}/v1/runs/{run_id}"
        try:
            resp = await self._client.delete(
                url, headers=self._control_headers(), timeout=_CANCEL_TIMEOUT_SECONDS
            )
            if resp.status_code not in (200, 202, 404, 405):
                logger.warning(
                    "dittobench run %s cancellation rejected (%d): %s",
                    run_id,
                    resp.status_code,
                    resp.text[:200],
                )
        except httpx.HTTPError as e:
            logger.warning("dittobench run %s cancellation failed: %s", run_id, e)

    @staticmethod
    def _parse_report(job: dict) -> ScoreReport:
        report = job.get("report")
        if not isinstance(report, dict):
            raise DittobenchError("done run missing report object")
        # The dittobench ScoreReport omits the seed (it lives on the job); the
        # platform ScoreReport carries it, so inject it before validating.
        report.setdefault("seed", job.get("seed", 0))
        try:
            return ScoreReport.model_validate(report)
        except Exception as e:  # noqa: BLE001 - surface any shape drift as our error
            raise DittobenchError(f"could not parse ScoreReport: {e}") from e
