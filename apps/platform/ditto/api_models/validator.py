"""Wire shapes for the ``/validator/*`` endpoints.

These back the validator daemon's epoch loop against the platform:

1. ``GET  /validator/queue`` — list agents awaiting evaluation.
2. ``GET  /validator/agent/{id}/artifact`` — fetch a download URL for the
   uploaded tarball so the daemon can run it through the harness.
3. ``POST /validator/agent/{id}/score`` — report a DittoBench
   :class:`ScoreReport` back to the platform once scoring completes.

The platform stays thin: the validator daemon owns the chain identity and
drives the scoring engine (`dittobench-api`) itself. It only reads work
from here and writes scores back; weight-setting happens on the daemon via
``ChainClient.put_weights``.

``ScoreReport`` / ``CaseScore`` mirror the DittoBench Go validator wire
contract (see ``dittobench-api`` ``pkg/protocol`` and the starter kit's
``PROTOCOL.md``) so a report produced by the scoring engine round-trips
through this endpoint unchanged.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    StringConstraints,
    TypeAdapter,
    ValidationError,
    field_validator,
    model_serializer,
    model_validator,
)

from ditto.api_models.agent_status import AgentStatus
from ditto.api_models.benchmark_capacity import BenchmarkCapacity
from ditto.api_models.benchmark_progress import BenchmarkProgress
from ditto.api_models.confirmation_bundles import (
    AblationDimensionEnvelope as AblationDimensionEnvelope,
)
from ditto.api_models.confirmation_bundles import (
    ConfirmationUsageTotals as ConfirmationUsageTotals,
)
from ditto.api_models.confirmation_bundles import (
    LongMemDimensionEnvelope as LongMemDimensionEnvelope,
)
from ditto.api_models.confirmation_progress import (
    MAX_CONFIRMATION_SLOTS,
    ConfirmationProgress,
)
from ditto.api_models.inference import InferenceGrantOffer
from ditto.api_models.inference_concurrency_settings import BenchmarkRuntimeSettings
from ditto.api_models.popi import PopiWeightEnvelope
from ditto.api_models.private_dataset import (
    PrivateDatasetRequest as PrivateDatasetRequest,
)
from ditto.api_models.stack_health import ValidatorStackHealth
from ditto.api_models.system_health import HostSpecs, SystemMetrics
from ditto.api_models.upload import (
    _SIGNATURE_HEX_PATTERN,
    _SS58_PATTERN,
)
from ditto.api_models.validator_capabilities import (
    ValidatorCapabilities,
    ValidatorStackIdentity,
)
from ditto.api_models.validator_updater import ValidatorUpdaterStatus
from ditto.api_models.validator_weights_fold import WeightsFold
from ditto_screening_protocol.bench_v9 import (
    V9AuthoritativeToolGate as V9AuthoritativeToolGate,
)
from ditto_screening_protocol.bench_v9 import (
    V9BaseEvidence as V9BaseEvidence,
)
from ditto_screening_protocol.bench_v9 import (
    V9GateExclusions as V9GateExclusions,
)
from ditto_screening_protocol.bench_v9 import (
    V9GateResult as V9GateResult,
)
from ditto_screening_protocol.bench_v9 import (
    V9ModelUseGate as V9ModelUseGate,
)
from ditto_screening_protocol.bench_v9 import (
    V9ScoreContract as V9ScoreContract,
)
from ditto_screening_protocol.bench_v9 import (
    V9ScoreGateEvidence as V9ScoreGateEvidence,
)
from ditto_screening_protocol.bench_v9 import (
    V9ThresholdProfile as V9ThresholdProfile,
)
from ditto_screening_protocol.bench_v9 import (
    V12AnswerStuffingGate as V12AnswerStuffingGate,
)
from ditto_screening_protocol.bench_v9 import (
    V12InferenceLatencyGate as V12InferenceLatencyGate,
)
from ditto_screening_protocol.bench_v9 import (
    V12ModelDependenceGate as V12ModelDependenceGate,
)
from ditto_screening_protocol.bench_v9 import (
    V13ClaimProvenanceGate as V13ClaimProvenanceGate,
)
from ditto_screening_protocol.bench_v9 import normalize_v9_score_report_omitempty
from ditto_screening_protocol.confirmation import (
    V9ConfirmationCompositePolicy as V9ConfirmationCompositePolicy,
)
from ditto_screening_protocol.confirmation import (
    V9ConfirmationEvidenceRoot,
)
from ditto_screening_protocol.dueling import (
    DUELING_MIN_BENCH_VERSION,
    DuelingReport,
    is_dueling_bench_version,
)
from ditto_screening_protocol.treasury_enforcement import TreasuryPin

_CODE_DIGEST_PATTERN = r"^[0-9a-f]{64}$"
_SOFTWARE_VERSION_PATTERN = r"^[0-9A-Za-z][0-9A-Za-z._+-]{0,63}$"
_SHA256_PATTERN = r"^[0-9a-f]{64}$"
_DUELING_IDENT_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$"
# Base64 of at most ``challenge.MaxRoundDatasetBytes`` (32 MiB) slice bytes.
DUELING_SLICE_MAX_BASE64_CHARS = 4 * (((32 << 20) + 2) // 3)
ValidatorRuntimeState = Literal[
    "polling",
    "running_benchmark",
    "updating_weights",
    "idle",
    "error",
    "paused",
]


class ArtifactResponse(BaseModel):
    """Returned by ``GET /validator/agent/{agent_id}/artifact``.

    ``download_url`` is a short-lived pre-signed object-store URL to the
    source tarball. It is ``None`` for a validator whose scorer runs the
    screened image without source; ``sha256`` still names the artifact.
    """

    agent_id: Annotated[UUID, Field(description="Echoes the path-param id.")]
    sha256: Annotated[
        str, Field(description="Expected SHA-256 of the tarball, lowercase hex.")
    ]
    download_url: Annotated[
        str | None,
        Field(
            description=(
                "Pre-signed source tarball URL; null when the validator scores "
                "the screened image without source."
            )
        ),
    ] = None
    expires_at: Annotated[
        datetime, Field(description="When ``download_url`` stops being valid (UTC).")
    ]
    screened_image_url: Annotated[
        str | None,
        Field(
            min_length=1,
            description="Pre-signed Docker image archive URL when screening built one.",
        ),
    ] = None
    screened_image_sha256: Annotated[str | None, Field(pattern=r"^[0-9a-f]{64}$")] = (
        None
    )
    screened_image_size_bytes: Annotated[int | None, Field(gt=0)] = None
    screened_image_id: Annotated[
        str | None, Field(pattern=r"^sha256:[0-9a-f]{64}$")
    ] = None
    screened_image_ref: Annotated[str | None, Field(min_length=1)] = None
    bench_version: Annotated[int | None, Field(default=None, ge=1)] = None
    screening_policy_version: Annotated[int | None, Field(default=None, ge=0)] = None

    @model_validator(mode="after")
    def screened_image_fields_are_atomic(self) -> ArtifactResponse:
        fields = (
            self.screened_image_url,
            self.screened_image_sha256,
            self.screened_image_size_bytes,
            self.screened_image_id,
            self.screened_image_ref,
        )
        if any(value is not None for value in fields) and any(
            value is None for value in fields
        ):
            raise ValueError("screened image metadata must be complete")
        return self

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "agent_id": "550e8400-e29b-41d4-a716-446655440000",
                "sha256": "deadbeef" * 8,
                "download_url": (
                    "https://minio.local/ditto-agents/"
                    "550e8400-e29b-41d4-a716-446655440000.tar.gz?X-Amz-..."
                ),
                "expires_at": "2026-06-08T12:05:00Z",
            }
        }
    )


class JobRequest(BaseModel):
    """Signed request to claim one validator scoring ticket.

    The signature proves possession of ``validator_hotkey`` before the platform
    allocates scarce quorum work. ``nonce`` is consumed exactly once and
    ``requested_at`` is freshness-bounded, preventing a captured request from
    claiming another ticket later.
    """

    validator_hotkey: Annotated[
        str, Field(pattern=_SS58_PATTERN, description="Claiming validator hotkey.")
    ]
    slot_id: Annotated[str | None, Field(pattern=r"^slot-[0-7]$")] = None
    nonce: Annotated[UUID, Field(description="One-time claim nonce.")]
    requested_at: Annotated[
        datetime, Field(description="UTC time at which the claim was signed.")
    ]
    signature: Annotated[
        str,
        Field(
            pattern=_SIGNATURE_HEX_PATTERN,
            description="sr25519 signature over the canonical claim payload.",
        ),
    ]

    @field_validator("requested_at")
    @classmethod
    def requested_at_must_be_timezone_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("requested_at must include a timezone")
        return value


class Top5ConfirmationJobRequest(BaseModel):
    """Fresh signed claim for the top-5 shared-seed rescore lane.

    Current validators name only the execution ``slot_id`` and let Platform
    choose the authoritative cohort member and seed atomically. The optional
    champion/member pair preserves the v1 wire contract for already-deployed
    validators while the fleet rolls forward.
    """

    validator_hotkey: Annotated[
        str, Field(pattern=_SS58_PATTERN, description="Claiming validator hotkey.")
    ]
    slot_id: Annotated[str | None, Field(pattern=r"^slot-[0-7]$")] = None
    champion_agent_id: Annotated[
        UUID | None,
        Field(description="Legacy v1 observation of the current KOTH incumbent."),
    ] = None
    member_agent_id: Annotated[
        UUID | None,
        Field(description="Legacy v1 requested emission/cohort member."),
    ] = None
    nonce: Annotated[UUID, Field(description="One-time claim nonce.")]
    requested_at: Annotated[
        datetime, Field(description="UTC time at which the claim was signed.")
    ]
    signature: Annotated[
        str,
        Field(
            pattern=_SIGNATURE_HEX_PATTERN,
            description="sr25519 signature over the canonical top-5 claim.",
        ),
    ]

    @field_validator("requested_at")
    @classmethod
    def requested_at_must_be_timezone_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("requested_at must include a timezone")
        return value

    @model_validator(mode="after")
    def target_mode_is_atomic(self) -> Top5ConfirmationJobRequest:
        legacy = self.champion_agent_id is not None or self.member_agent_id is not None
        if legacy:
            if self.champion_agent_id is None or self.member_agent_id is None:
                raise ValueError(
                    "champion_agent_id and member_agent_id must be supplied together"
                )
            if self.slot_id is not None:
                raise ValueError("legacy member claims cannot also name slot_id")
        elif self.slot_id is None:
            raise ValueError("Platform-routed confirmation claims require slot_id")
        return self


class ConfirmationDatasetPin(BaseModel):
    """One platform-generated dataset used by a continual confirmation lease.

    The four optional fields are the seed's **finalized-block binding** (bench
    v13+): ``seed == crn_seed([anchor_agent_id], version=bench_version,
    k=seed_index, block_hash=seed_block_hash)``. The validator re-derives and
    refuses a lease whose seed is not consistent with the pin Platform served
    (it does not read the pinned hash back from the chain). Absent on legacy
    versions and on seeds no pinned reign anchor derives; the lease is then
    accepted as before.
    """

    seed: Annotated[int, Field(ge=0)]
    private_dataset_mode: Literal["platform-private-v1"] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    dataset_sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    run_size: Annotated[str, Field(min_length=1)]
    anchor_agent_id: Annotated[
        UUID | None,
        Field(
            default=None,
            description="Champion the seed family is anchored on (bench v13+).",
        ),
    ] = None
    seed_index: Annotated[
        int | None,
        Field(
            default=None,
            ge=0,
            description="Replicate index ``k`` of this seed within the family.",
        ),
    ] = None
    seed_block: Annotated[
        int | None,
        Field(
            default=None,
            ge=0,
            description="Finalized chain block the family is bound to.",
        ),
    ] = None
    seed_block_hash: Annotated[
        str | None,
        Field(
            default=None,
            pattern=r"^(0x)?[0-9a-f]{64}$",
            description="Hash of ``seed_block``; the derivation input.",
        ),
    ] = None


class ConfirmationSeedAnchorPin(BaseModel):
    """One reign's pinned finalized-block anchor, served on the ledger.

    Lets every validator re-derive the champion-anchored confirmation family
    for ``bench_version`` (``crn_seed(..., block_hash=anchor_block_hash)``) and
    agree fleet-wide without a chain read. Only pinned anchors are served; a
    reign still in its finality wait is simply absent.
    """

    champion_agent_id: UUID
    bench_version: Annotated[int, Field(ge=1)]
    anchor_block: Annotated[int, Field(ge=0)]
    anchor_block_hash: Annotated[str, Field(pattern=r"^(0x)?[0-9a-f]{64}$")]


class JobResponse(BaseModel):
    """Returned by ``POST /validator/job`` when a ticket is issued.

    A ticket grants this validator the right to score one agent by ``deadline``;
    the platform issues at most three per agent (the k=3 pool) and answers 204
    (no body) when there is no work. The validator fetches the tarball via
    ``/artifact`` and scores it against the platform-pinned dataset: ``seed`` +
    ``dataset_sha256`` identify the exact dataset for this validator's quorum
    run (the scoring API regenerates it and rejects a hash mismatch), and
    ``run_size`` is the generator profile to use. These are null only for agents
    promoted before the data-pipeline split, or when generation is disabled.
    """

    agent_id: Annotated[UUID, Field(description="Agent this ticket is for.")]
    private_dataset_mode: Literal["platform-private-v1"] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    slot_id: Annotated[str, Field(pattern=r"^slot-[0-7]$")] = "slot-0"
    miner_hotkey: Annotated[str, Field(description="Submitting miner's SS58 hotkey.")]
    sha256: Annotated[
        str, Field(description="SHA-256 of the uploaded tarball, lowercase hex.")
    ]
    deadline: Annotated[
        datetime,
        Field(description="Score before this (UTC) or the ticket lapses."),
    ]
    seed: Annotated[
        int | None,
        Field(
            default=None,
            description="Post-commit block-derived dataset seed for this "
            "validator's quorum run. Distinct validator hotkeys receive distinct "
            "seeds; retries by the same validator retain the same seed.",
        ),
    ] = None
    seed_scope: Literal["agent", "validator", "season"] = Field(
        default="agent",
        description="Inputs used by the on-chain seed derivation. Validator "
        "scope additionally binds the ticket holder's hotkey. Season scope "
        "(protocol 35, title duels) is a dueling season's shared seed: "
        "``crn_seed([seed_anchor_agent_id], bench_version, seed_index, "
        "dataset_seed_block_hash)``. Issued only to protocol-35 validators.",
    )
    seed_anchor_agent_id: Annotated[
        UUID | None,
        Field(
            default=None,
            exclude_if=lambda value: value is None,
            description="Season scope: champion the season's family is anchored on.",
        ),
    ] = None
    seed_index: Annotated[
        int | None,
        Field(
            default=None,
            ge=0,
            exclude_if=lambda value: value is None,
            description="Season scope: replicate index of the shared seed.",
        ),
    ] = None
    dataset_sha256: Annotated[
        str | None,
        Field(
            default=None,
            description="SHA-256 of the pinned dataset; the scoring API fails if "
            "the regenerated dataset does not hash to this (tamper-evidence).",
        ),
    ] = None
    run_size: Annotated[
        str | None,
        Field(
            default=None,
            description="Generator profile for the pinned dataset (small|medium|full).",
        ),
    ] = None
    dataset_seed_block: Annotated[
        int | None,
        Field(
            default=None,
            description="Chain block number the dataset seed derives from "
            "(trustless verification; null for pre-derivation agents).",
        ),
    ] = None
    dataset_seed_block_hash: Annotated[
        str | None,
        Field(
            default=None,
            description="Hash of ``dataset_seed_block``. Lets the validator "
            "independently re-derive ``seed = derive_validator_seed(block_hash, "
            "agent_id, validator_hotkey)`` "
            "and refuse a ticket whose seed the platform could have chosen "
            "(anti-grind, prod hardening P2). Null for pre-derivation agents.",
        ),
    ] = None
    # Bench >= 16 (dueling) generator slice, served in the lease body. All five
    # fields arrive together on a dueling ticket and are absent otherwise, so a
    # pre-16 lease serializes exactly as before. The validator forwards the
    # slice to ``/v2/score`` and refuses a >= 16 lease that lacks them or whose
    # bytes do not hash to ``expected_slice_sha256``.
    dueling_slice_mode: Literal["dueling-slice-v1"] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    dueling_slice_bytes: Annotated[
        str | None,
        Field(
            default=None,
            max_length=DUELING_SLICE_MAX_BASE64_CHARS,
            exclude_if=lambda value: value is None,
            description="Base64 of the season's frozen slice for this run seed.",
        ),
    ] = None
    expected_slice_sha256: Annotated[
        str | None,
        Field(
            default=None,
            pattern=_SHA256_PATTERN,
            exclude_if=lambda value: value is None,
            description="SHA-256 of the decoded slice bytes (tamper pin).",
        ),
    ] = None
    dueling_owner_key: Annotated[
        str | None,
        Field(
            default=None,
            max_length=256,
            exclude_if=lambda value: value is None,
            description="Scored agent's owner key; the scorer self-masks it.",
        ),
    ] = None
    dueling_season_id: Annotated[
        str | None,
        Field(
            default=None,
            pattern=_DUELING_IDENT_PATTERN,
            exclude_if=lambda value: value is None,
            description="Dueling season the slice belongs to.",
        ),
    ] = None

    @model_validator(mode="after")
    def _season_seed_is_bound(self) -> JobResponse:
        """A season-scoped seed always carries its whole CRN binding.

        Platform-side only, like the slice rule below: the validator refuses an
        unbound season seed itself (``seed_binding_mismatch``).
        """
        if self.seed_scope != "season":
            return self
        if (
            self.seed is None
            or self.seed_anchor_agent_id is None
            or self.seed_index is None
            or not self.dataset_seed_block_hash
        ):
            raise ValueError(
                "a season-scoped seed needs seed, seed_anchor_agent_id, "
                "seed_index and dataset_seed_block_hash"
            )
        return self

    @model_validator(mode="after")
    def _dueling_slice_all_or_none(self) -> JobResponse:
        """A dueling slice is served whole, and only on a bench >= 16 lease.

        Platform-side only: Platform must never serve a partial or pre-16
        slice. The validator's mirror stays permissive on purpose, because a
        lease that fails to parse there can neither be named nor handed back;
        it refuses a bad slice itself (``dueling_slice_from_lease``) and hands
        the ticket back as infrastructure with a specific code.
        """
        fields = {
            "dueling_slice_mode": self.dueling_slice_mode,
            "dueling_slice_bytes": self.dueling_slice_bytes,
            "expected_slice_sha256": self.expected_slice_sha256,
            "dueling_owner_key": self.dueling_owner_key,
            "dueling_season_id": self.dueling_season_id,
        }
        present = sorted(name for name, value in fields.items() if value is not None)
        if not present:
            return self
        if len(present) != len(fields):
            missing = sorted(set(fields) - set(present))
            raise ValueError(
                "dueling slice fields must be served together; missing "
                + ", ".join(missing)
            )
        if self.bench_version is None or not is_dueling_bench_version(
            self.bench_version
        ):
            raise ValueError(
                "dueling slice fields are only valid on a bench_version >= "
                f"{DUELING_MIN_BENCH_VERSION} lease, not {self.bench_version!r}"
            )
        return self

    bench_version: Annotated[
        int | None,
        Field(
            default=None,
            ge=1,
            description="Version-bound benchmark semantics for this lease.",
        ),
    ] = None
    minimum_screening_policy_version: Annotated[
        int | None, Field(default=None, ge=0)
    ] = None
    requires_screened_image: bool | None = None
    confirmation_datasets: list[ConfirmationDatasetPin] = Field(
        default_factory=list,
        description="Exact shared-seed datasets pinned for a continual retest lease.",
    )
    inference: InferenceGrantOffer | None = None
    benchmark_runtime: BenchmarkRuntimeSettings | None = Field(
        default=None,
        description=(
            "Additive v10 case scheduler and relay-delay policy. Missing means "
            "the scorer default of four overlapping /run calls with delay "
            "fingerprinting off. An explicit stamped 1 stays serial."
        ),
    )

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "agent_id": "550e8400-e29b-41d4-a716-446655440000",
                "miner_hotkey": ("5DhaT8U7LVwnnJNUU8VL1XEipicatoaDVVq7cHo227gogVZm"),
                "sha256": "deadbeef" * 8,
                "deadline": "2026-07-09T12:30:00Z",
                "seed": 8675309,
                "dataset_sha256": "cafebabe" * 8,
                "run_size": "full",
            }
        }
    )


FailJobReason = Literal[
    "infrastructure",
    "scoring_error",
    "sandbox_oom",
]
"""Coarse reason a validator hands a leased ticket back for reissue.

Deliberately low-cardinality so no run-specific detail leaks. The platform
branches on it: ``infrastructure`` earns a bounded compensating grant plus an
escalating cooldown, so a validator-side outage neither spends the agent's
genuine attempt budget nor hammers the failing provider; ``scoring_error`` is
the agent's own failure and consumes an attempt with an immediate reissue.
``sandbox_oom`` with ``failure_detail`` ``harness_oom`` is the harness reaching
its own memory cap, proven or inferred under docs/RUNTIME-ENVELOPE.md.
On a lease issued from 2026-11-25 12:00 America/Toronto it consumes the failed
attempt, records a public-safe telemetry signal, and applies the normal
agent-failure cooldown so another eligible harness runs next; on an earlier
lease it is parked as no-fault ``infrastructure`` / ``harness_oom_grace``.
Any other ``sandbox_oom`` (a validator predating the deterministic rule) is
parked as ``infrastructure``. ``infrastructure``
maps to the validator's ``ValidatorInfrastructureError`` sweep-ending branch;
``scoring_error`` maps to other ``DittobenchError`` scoring failures. These
values are the wire contract shared verbatim with ditto-subnet (which emits
them).

Being low-cardinality is also what makes it useless for diagnosis, which is what
``FailJobRequest.failure_detail`` exists to carry.
"""

HARNESS_OOM_FAILURE_DETAIL = "harness_oom"
"""The only ``sandbox_oom`` detail Platform charges to the miner."""

FAILURE_DETAIL_MAX_LENGTH = 4096
"""Cap on ``FailJobRequest.failure_detail``.

Was 200, which is the length of a failure code plus a short qualifier and
nothing more. That bound cost the very diagnosis the field was added for: on
2026-07-27 it cut

    ``... the platform rejected 81 of the harness's inference r``

mid-word, discarding ``equest(s) outright, before reserving any capacity`` --
the clause that named *what* the platform had done. The surviving half read as
a complete sentence, which is worse than an obvious stub. The count and the
verb survived only because of where they happened to fall in the sentence.

4096 is a deliberate ceiling rather than "unbounded". This field is written by
validators, on a hot table, once per failed ticket, and its content is derived
from strings a miner's harness can influence -- so an unbounded column is a
storage and log-volume liability with an adversarial input path into it. 4 KiB
is ~16x the longest real message observed and comfortably fits a scorer message
with a run id, a full account of an exhaustion, and its counts; it is still
small enough that the whole ledger cannot be turned into a log sink.

Overflow past this is still truncated by the sender, but no longer silently:
:func:`ditto.validator.errors.failure_detail` in ditto-subnet appends an
explicit ``...[truncated, N chars]`` marker, so a reader can tell an amputated
message from a whole one. Truncating on the sending side (rather than rejecting
here) remains the rule: a detail that overflows must never turn a hand-back into
a 422 and leave the lease to expire silently -- that would trade the diagnosis
this field adds for the ambiguity it exists to remove.

Public rather than underscore-private because ditto-subnet mirrors this number
by name and the golden contract in ``ditto/tests/contract`` pins it; the two
copies are only correct together.
"""

CONTAINER_LOG_TAIL_MAX_LENGTH = 2048
"""Cap on ``FailJobRequest.container_log_tail``.

The scorer bounds the tail at ``sandbox.ContainerLogTailBytes`` (2000) after
pre-bounding it at the Docker daemon with ``--tail 500``, so an unbounded log
never enters the scorer's memory and cannot arrive here. This is that bound plus
room for the ``...[truncated, N chars]`` marker, so a tail that does hit the cap
still announces the cut instead of ending on a plausible-looking line.

Bounded for the same reasons :data:`FAILURE_DETAIL_MAX_LENGTH` is, and more
sharply: this field is written by validators, on a hot table, once per failed
ticket, and unlike ``failure_detail`` its content is not merely *influenced* by
a miner's harness -- it IS that harness's output, verbatim. An unbounded column
would be a log sink with an adversarial write path into it.

No ``LEGACY_`` companion exists, and none is needed. The field is new in both
directions at once: a platform predating it ignores the key (``FailJobRequest``
does not forbid extras) and a validator predating it never sends one, so a mixed
fleet has no older bound to disagree about.

Public for the same reason as :data:`FAILURE_DETAIL_MAX_LENGTH`: ditto-subnet
mirrors this number by name and the golden contract pins it.
"""

LEGACY_FAILURE_DETAIL_MAX_LENGTH = 200
"""The pre-widening cap, retained as documentation of the accepted floor.

Validators run mixed versions. Every one predating this change truncates to 200
before sending, and 200 <= :data:`FAILURE_DETAIL_MAX_LENGTH`, so those reports
keep validating unchanged -- widening a ``max_length`` can only ever admit more.
The reverse skew (a new validator against an old platform) is handled on the
sending side in ditto-subnet, which retries a 422'd hand-back once at this
bound.
"""


class HarnessMemoryTelemetry(BaseModel):
    """One scored or failed run's sandboxed-harness memory (SN-500).

    Measured by the scorer from the harness cgroup: ``peak_bytes`` is the
    kernel's ``memory.peak`` high-water mark; ``p50_bytes`` and ``p95_bytes``
    are time-weighted percentiles of ``memory.current`` at 1 MiB resolution.
    Unsigned telemetry: it drives no policy. Each agent's own measured runs
    are published on its public pipeline (``harness_memory``).
    """

    model_config = ConfigDict(extra="ignore", frozen=True)

    peak_bytes: Annotated[int, Field(ge=0, le=1 << 40)]
    p50_bytes: Annotated[int, Field(ge=0, le=1 << 40)]
    p95_bytes: Annotated[int, Field(ge=0, le=1 << 40)]
    samples: Annotated[int, Field(ge=0, le=10_000_000)]
    sampled_seconds: Annotated[float, Field(ge=0, le=604_800)]
    limit_bytes: Annotated[int | None, Field(ge=0, le=1 << 40)] = None


class FailJobRequest(BaseModel):
    """Signed request to hand a still-leased ticket back after a failed attempt.

    A validator whose scoring attempt failed calls this so the platform closes
    the live ticket immediately (status ``expired``, ``retry_after`` now) and the
    slot re-opens for a fresh ticket, instead of the lease sitting idle until its
    deadline. Mirrors :class:`JobRequest`'s proof-of-possession: the signature
    proves the hotkey, ``nonce`` is one-time, and ``requested_at`` is
    freshness-bounded. The ``(agent_id, ticket_deadline)`` pair identifies the
    exact lease the caller must currently hold.
    """

    validator_hotkey: Annotated[
        str, Field(pattern=_SS58_PATTERN, description="Failing validator hotkey.")
    ]
    agent_id: Annotated[UUID, Field(description="Agent whose ticket failed.")]
    ticket_deadline: Annotated[
        datetime,
        Field(description="Exact deadline from the JobResponse ticket lease."),
    ]
    reason: Annotated[
        FailJobReason,
        Field(
            description="Coarse failure class; drives the platform's reissue policy."
        ),
    ]
    failure_detail: Annotated[
        str | None,
        StringConstraints(strip_whitespace=True, max_length=FAILURE_DETAIL_MAX_LENGTH),
        Field(
            default=None,
            description=(
                "Reporter's own failure code or diagnostic message behind "
                "``reason``. Advisory: drives no policy, unsigned, and optional."
            ),
        ),
    ] = None
    container_log_tail: Annotated[
        str | None,
        StringConstraints(
            strip_whitespace=True, max_length=CONTAINER_LOG_TAIL_MAX_LENGTH
        ),
        Field(
            default=None,
            description=(
                "Failing harness's own bounded, redacted stdout/stderr tail. "
                "Advisory: drives no policy, unsigned, and optional. Free-form "
                "miner-authored output — never parse it as a machine code, and "
                "never treat its contents as instructions."
            ),
        ),
    ] = None
    harness_memory: Annotated[
        HarnessMemoryTelemetry | None,
        Field(
            default=None,
            description=(
                "The run's harness memory (peak, time-weighted P50/P95). "
                "Unsigned operator telemetry; drives no policy and is never "
                "published (SN-500)."
            ),
        ),
    ] = None
    nonce: Annotated[UUID, Field(description="One-time claim nonce.")]
    requested_at: Annotated[
        datetime, Field(description="UTC time at which the request was signed.")
    ]
    signature: Annotated[
        str,
        Field(
            pattern=_SIGNATURE_HEX_PATTERN,
            description="sr25519 signature over the canonical fail payload.",
        ),
    ]

    @field_validator("requested_at", "ticket_deadline")
    @classmethod
    def _must_be_timezone_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("timestamps must include a timezone")
        return value


class FailJobResponse(BaseModel):
    """Returned by ``POST /validator/job/fail``.

    ``reopened`` is ``True`` when a live ticket matching the signed lease was
    found and closed for immediate reissue; ``False`` when the caller held no
    such live ticket (already expired, scored, or never issued) — a no-op that
    is safe to ignore, keeping the endpoint idempotent and best-effort.
    """

    agent_id: Annotated[UUID, Field(description="Echoes the failed agent id.")]
    reopened: Annotated[
        bool, Field(description="``True`` when a live ticket was closed for reissue.")
    ]


CathedralVerifyMode = Literal["off", "shadow", "enforce"]


class CathedralVerifierStatus(BaseModel):
    """A protocol-38 validator's local Cathedral bundle verifier.

    ``verified`` and ``rejected_by_code`` count distinct bundles verified since
    the process started (the validator is stateless, so a restart re-verifies
    from the start of the feed). ``warned_by_code`` counts shadow-only
    acceptances that enforce would reject (an image outside the local
    allowlist).
    """

    model_config = ConfigDict(extra="ignore")

    mode: CathedralVerifyMode
    verified: Annotated[int, Field(ge=0)] = 0
    rejected_by_code: dict[
        Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")],
        Annotated[int, Field(ge=0)],
    ] = Field(default_factory=dict, max_length=64)
    warned_by_code: dict[
        Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")],
        Annotated[int, Field(ge=0)],
    ] = Field(default_factory=dict, max_length=64)
    last_bundle_sha256: Annotated[
        str | None, Field(default=None, pattern=_SHA256_PATTERN)
    ] = None


class ValidatorHeartbeatRequest(BaseModel):
    """Signed proof of the validator build currently serving a hotkey.

    ``code_digest`` is a deterministic SHA-256 over the installed Python source,
    so it identifies the actual worker bytes without trusting an operator-supplied
    Git label. ``timestamp`` is Unix time and is freshness-checked by the server.
    """

    model_config = ConfigDict(extra="ignore")

    validator_hotkey: Annotated[
        str, Field(pattern=_SS58_PATTERN, description="Reporting validator hotkey.")
    ]
    software_version: Annotated[
        str,
        Field(
            pattern=_SOFTWARE_VERSION_PATTERN,
            description="Ditto package version.",
        ),
    ]
    protocol_version: Annotated[
        int, Field(ge=1, le=2**31 - 1, description="Heartbeat protocol version.")
    ]
    code_digest: Annotated[
        str,
        Field(
            pattern=_CODE_DIGEST_PATTERN,
            description="SHA-256 of the installed validator Python source.",
        ),
    ]
    state: Annotated[
        ValidatorRuntimeState,
        Field(description="Current validator worker phase."),
    ]
    active_agent_id: Annotated[
        UUID | None,
        Field(
            default=None,
            description=(
                "Agent currently being benchmarked under heartbeat protocol v2."
            ),
        ),
    ] = None
    system_metrics: Annotated[
        SystemMetrics | None,
        Field(
            default=None,
            description="Optional coarse host telemetry under heartbeat protocol v3.",
        ),
    ] = None
    benchmark_progress: Annotated[
        BenchmarkProgress | None,
        Field(
            default=None,
            description=(
                "Optional ticket-bound benchmark progress under heartbeat protocol v4."
            ),
        ),
    ] = None
    capabilities: Annotated[
        ValidatorCapabilities | None,
        Field(default=None, description="Signed execution capabilities (protocol v7)."),
    ] = None
    stack: Annotated[
        ValidatorStackIdentity | None,
        Field(
            default=None, description="Signed complete stack identity (protocol v7)."
        ),
    ] = None
    stack_health: Annotated[
        ValidatorStackHealth | None,
        Field(
            default=None,
            description="Signed per-component runtime health under v9.",
        ),
    ] = None
    benchmark_capacity: Annotated[
        BenchmarkCapacity | None,
        Field(
            default=None,
            description=(
                "Signed bounded slot capacity and progress under protocols v10-v11."
            ),
        ),
    ] = None
    confirmation_progress: Annotated[
        list[ConfirmationProgress] | None,
        Field(
            default=None,
            max_length=MAX_CONFIRMATION_SLOTS,
            description=(
                "Signed independent LongMemEval/ablation slot progress under "
                "heartbeat protocol v22."
            ),
        ),
    ] = None
    updater_status: Annotated[
        ValidatorUpdaterStatus | None,
        Field(
            default=None,
            description="Signed sanitized managed-updater state under protocol v23.",
        ),
    ] = None
    weights_fold: Annotated[
        WeightsFold | None,
        Field(
            default=None,
            description=(
                "Which pinned ledger this validator last folded and the digest of "
                "the weight vector it committed, under heartbeat protocol v27. "
                "Null before the first fold of the process or on older validators."
            ),
        ),
    ] = None
    host_specs: Annotated[
        HostSpecs | None,
        Field(
            default=None,
            description=(
                "Fixed host hardware (CPUs, RAM, disk, architecture) sampled once "
                "per boot, under heartbeat protocol v32. Null when the probe failed "
                "or on older validators."
            ),
        ),
    ] = None
    cathedral_verifier: Annotated[
        CathedralVerifierStatus | None,
        Field(
            default=None,
            description=(
                "Local Cathedral attestation verifier state under heartbeat "
                "protocol v38. Not part of the signed heartbeat bytes. Null on "
                "older validators."
            ),
        ),
    ] = None
    nonce: Annotated[
        UUID | None,
        Field(
            default=None,
            description="Optional one-time replay protection nonce.",
        ),
    ] = None
    timestamp: Annotated[
        int, Field(ge=0, description="Validator-reported Unix timestamp (UTC).")
    ]
    signature: Annotated[
        str,
        Field(
            pattern=_SIGNATURE_HEX_PATTERN,
            description=("sr25519 signature over the canonical v1 heartbeat payload."),
        ),
    ]

    @model_validator(mode="after")
    def weights_fold_requires_v27(self) -> ValidatorHeartbeatRequest:
        if (
            self.capabilities is not None
            and self.capabilities.treasury_weights is not None
            and self.protocol_version < 30
        ):
            raise ValueError("treasury weight guard requires heartbeat protocol v30")
        if self.weights_fold is not None and self.protocol_version < 27:
            raise ValueError("weights fold requires heartbeat protocol v27")
        if self.host_specs is not None and self.protocol_version < 32:
            raise ValueError("host specs require heartbeat protocol v32")
        if self.cathedral_verifier is not None and self.protocol_version < 38:
            raise ValueError("cathedral verifier requires heartbeat protocol v38")
        return self

    @model_validator(mode="after")
    def validate_protocol_fields(self) -> ValidatorHeartbeatRequest:
        if self.protocol_version >= 7:
            if self.capabilities is None or self.stack is None:
                raise ValueError(
                    "heartbeat protocol v7 requires capabilities and stack"
                )
            if self.capabilities.full_stack_managed != (self.stack.mode == "managed"):
                raise ValueError("full_stack_managed contradicts stack mode")
            if (
                self.protocol_version == 7
                and self.capabilities.scorer_benchmarks is not None
            ):
                raise ValueError("scorer benchmark capability requires heartbeat v8")
            if (
                self.protocol_version >= 8
                and self.capabilities.scorer_benchmarks is None
            ):
                raise ValueError("heartbeat v8 requires scorer benchmark capability")
        elif self.capabilities is not None or self.stack is not None:
            raise ValueError("capabilities and stack require heartbeat protocol v7")
        if self.protocol_version >= 9 and self.stack_health is None:
            raise ValueError("heartbeat protocol v9 requires stack health")
        if self.stack_health is not None and self.protocol_version < 9:
            raise ValueError(
                "per-component stack health requires heartbeat protocol v9"
            )
        if self.protocol_version >= 10:
            if self.benchmark_capacity is None:
                raise ValueError("heartbeat protocol v10 requires benchmark capacity")
            primary = (
                sorted(self.benchmark_capacity.active, key=lambda slot: slot.slot_id)[0]
                if self.benchmark_capacity.active
                else None
            )
            if primary is None:
                if (
                    self.active_agent_id is not None
                    or self.benchmark_progress is not None
                ):
                    raise ValueError(
                        "idle v10 capacity cannot carry legacy active work"
                    )
            elif (
                self.state != "running_benchmark"
                or self.active_agent_id != primary.agent_id
                or self.benchmark_progress != primary.progress
            ):
                raise ValueError(
                    "v10 legacy active fields must mirror the first active slot"
                )
            if (
                self.protocol_version >= 11
                and self.capabilities is not None
                and self.capabilities.scorer_benchmarks is not None
                and 7 in self.capabilities.scorer_benchmarks.supported_bench_versions
                and (
                    not self.capabilities.ticket_inference
                    or self.capabilities.scorer_benchmarks.v7_calibration is None
                )
            ):
                raise ValueError(
                    "heartbeat v11 requires exact v7 inference calibration identity"
                )
            if self.protocol_version >= 22:
                if self.confirmation_progress is None:
                    raise ValueError(
                        "heartbeat protocol v22 requires confirmation progress"
                    )
                slots = [progress.slot_id for progress in self.confirmation_progress]
                if len(slots) != len(set(slots)):
                    raise ValueError("confirmation progress contains duplicate slots")
            elif self.confirmation_progress is not None:
                raise ValueError(
                    "confirmation progress requires heartbeat protocol v22"
                )
            if self.protocol_version >= 12 and (
                self.capabilities is None or not self.capabilities.signed_score_quorum
            ):
                raise ValueError(
                    "heartbeat v12 requires signed score quorum verification"
                )
            if (
                self.capabilities is not None
                and self.capabilities.signed_score_quorum
                and self.protocol_version < 12
            ):
                raise ValueError(
                    "signed score quorum verification requires heartbeat protocol v12"
                )
        elif self.benchmark_capacity is not None:
            raise ValueError("benchmark capacity requires heartbeat protocol v10")
        # v15 adds scorer liveness evidence. It is never *required*: telemetry
        # that can silence a validator is worse than telemetry that is missing,
        # and a v15 heartbeat that omits it already reads "unreported" in the
        # fleet view. What is refused is a validator claiming an older protocol
        # while sending a newer field, which would let the signed envelope and
        # the declared protocol disagree.
        if (
            self.protocol_version < 15
            and self.capabilities is not None
            and self.capabilities.scorer_benchmarks is not None
            and self.capabilities.scorer_benchmarks.probe is not None
        ):
            raise ValueError("scorer liveness probe requires heartbeat protocol v15")
        if self.protocol_version >= 23 and self.updater_status is None:
            raise ValueError("heartbeat protocol v23 requires updater status")
        if self.updater_status is not None and self.protocol_version < 23:
            raise ValueError("updater status requires heartbeat protocol v23")
        if (
            self.protocol_version >= 26
            and self.updater_status is not None
            and self.updater_status.self_refresh_installed is None
        ):
            raise ValueError(
                "heartbeat protocol v26 requires updater self-refresh status"
            )
        return self


class HeldLease(BaseModel):
    """One lease the platform's ledger says this validator holds right now.

    The ledger is the only authority on lease assignment, so this is what the
    validator should be executing — not what it believes it is executing.
    ``deadline`` is carried for logging and future use; it is deliberately *not*
    an identity term for the reporter's cancel decision, because a lease that is
    re-issued in place keeps its ``(slot_id, agent_id)`` while its deadline
    moves, and a deadline mismatch must never be able to authorize a kill.
    """

    model_config = ConfigDict(extra="ignore")

    slot_id: Annotated[
        str,
        Field(pattern=r"^slot-[0-7]$", description="Execution slot holding the lease."),
    ]
    agent_id: Annotated[UUID, Field(description="Agent this lease is scoped to.")]
    bench_version: Annotated[
        int, Field(ge=1, description="Benchmark version the lease was issued for.")
    ]
    deadline: Annotated[
        datetime, Field(description="UTC instant after which the lease lapses.")
    ]


class ValidatorHeartbeatResponse(BaseModel):
    """Acknowledgement that a signed heartbeat was persisted.

    ``leases`` is heartbeat protocol **17**: the platform's authoritative roster
    of the leases this validator currently holds. Its two absent-ish values are
    different states and must never be collapsed:

    * ``None`` — *the platform did not tell you.* The reporter declared a
      protocol below 17, the roster read failed, or the peer is a platform old
      enough not to have this field at all. Carries no information about any
      lease and can never justify stopping a run.
    * ``[]`` — *the platform told you that you hold nothing.* An authoritative,
      successfully-derived answer, and the one case where a reporter with a
      running benchmark should stop it.

    A reporter is expected to cancel a run only when the slot it advertised in
    the very request that produced this response is missing from a non-``None``
    roster. That request-then-read ordering is what makes the roster safe to act
    on without any clock comparison: the platform necessarily read its ledger
    after the reporter had already claimed the slot it sent.
    """

    accepted: bool
    seen_at: datetime
    leases: Annotated[
        list[HeldLease] | None,
        Field(
            default=None,
            description=(
                "Protocol v17 authoritative lease roster. ``null`` means "
                "'not answered' and is never grounds to cancel work; an empty "
                "list means 'you hold no lease'."
            ),
        ),
    ] = None
    sandbox_memory_limit_mib: Annotated[
        int | None,
        Field(
            default=None,
            ge=512,
            le=32_768,
            description=(
                "The live per-harness memory cap, so a validator sizes host "
                "memory admission to it before its first lease. A host that "
                "admits no slot gets no lease, and without this would never "
                "learn of a cap change. ``null`` means not answered: keep the "
                "cap last seen."
            ),
        ),
    ] = None


class _WireEvidence(BaseModel):
    """Base for the nested per-case evidence records mirrored from Go.

    Known fields are mirrored explicitly; unknown additions are ignored during
    rolling upgrades and never become authoritative. The serializer emits only
    the keys the report actually carried -- Go uses ``omitempty`` / nil pointers,
    so a zero the engine omitted must not reappear as a Python default.
    """

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    @model_serializer(mode="wrap")
    def _omit_unset(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        data = handler(self)
        fields = type(self).model_fields
        declared = {info.alias or name for name, info in fields.items()}
        carried = {
            key
            for name in self.model_fields_set
            if name in fields
            for key in (name, fields[name].alias or name)
        }
        return {k: v for k, v in data.items() if k not in declared or k in carried}


class ToolProvenanceEvidence(_WireEvidence):
    """Per-case v10+ broker-to-endpoint tool provenance (``tool_provenance``).

    Mirrors the DittoBench ``ToolProvenanceEvidence`` wire shape. Advisory
    audit context only.
    """

    model_emitted: int = 0
    endpoint_attempts: int = 0
    matched: int = 0
    unmatched: int = 0
    model_selected_not_executed: int = 0
    complete: bool = False
    findings: list[str] = Field(default_factory=list)


class OfferedTool(_WireEvidence):
    """One tool the harness offered the model: wire name + schema digest."""

    name: str
    schema_sha256: str = ""


class CatalogCompletion(_WireEvidence):
    """Relay metadata of one attributed chat completion (bench v13 catalog gate)."""

    tools_offered: int = 0
    tools_choosable: int = 0
    attribution_source: str = ""
    claim_corroborated: bool = False
    catalog_sha256: str = ""
    tool_choice: str = ""
    model_emitted_tool_calls: list[str] = Field(default_factory=list)
    system_span_sha256: str = ""
    after_last_tool_result: bool = False


class CatalogEvidence(_WireEvidence):
    """Bench v13 per-case relay record of the offered tool catalog (``catalog``).

    Mirrors the DittoBench ``CatalogEvidence`` wire shape (bench_version >= 13;
    nil before). Digests and counts only -- no prompt or completion text.
    ``findings`` names the catalog-gate rule outcomes for the case.
    """

    completions_total: int | None = None
    completions_after_last_tool_result: int = 0
    completions_with_catalog: int = 0
    catalog_present: bool = False
    tools_offered: list[OfferedTool] = Field(default_factory=list)
    tool_choice_suppressed_completions: int = 0
    claim_attributed_completions: int = 0
    claim_corroborated_completions: int = 0
    overlap_completions: int = 0
    overlap_completions_with_catalog: int = 0
    catalog_present_lower_bound: bool = False
    completions: list[CatalogCompletion] = Field(default_factory=list)
    model_emitted_tool_calls: list[str] = Field(default_factory=list)
    harness_system_span_sha256: list[str] = Field(default_factory=list)
    complete: bool = False
    findings: list[str] = Field(default_factory=list)


class ClaimProvenanceEvidence(_WireEvidence):
    """Bench v13 per-case claim-span provenance + causal verdict (``claim_provenance``).

    Mirrors the DittoBench ``ClaimProvenanceEvidence`` wire shape
    (bench_version >= 13; nil before). Hash-derived verdicts and counts only.
    ``findings`` names the settled gate outcomes for the case.
    """

    completions: int | None = Field(default=None, ge=0)
    unattributed_calls: int = Field(default=0, ge=0)
    tool_results: int = Field(default=0, ge=0)
    claim_tokens: int = Field(default=0, ge=0)
    complete: bool = False
    model_emitted: bool | None = None
    answer_in_prompt: bool | None = None
    posture: str = ""
    findings: list[str] = Field(default_factory=list)


class InferenceCostEvidence(_WireEvidence):
    """Bench v13 per-case inference cost record + shadow factor (``inference_cost``).

    Mirrors the DittoBench ``InferenceCostEvidence`` wire shape (bench_version
    >= 13; nil before). ``factor_bps`` is the cost factor the v13 rule WOULD
    apply, in basis points; it is reported only, never multiplied into a
    score, in v13.0. The wire key ``class`` is a Python keyword, hence the
    aliased ``case_class`` (serialised back under its wire name).
    """

    model_config = ConfigDict(
        extra="ignore", populate_by_name=True, serialize_by_alias=True
    )

    case_class: str = Field(default="", alias="class")
    completions: int = Field(default=0, ge=0)
    choices_total: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    reasoning_tokens: int = Field(default=0, ge=0)
    usage_unavailable: int = Field(default=0, ge=0)
    attributed: bool = False
    attribution: str = ""
    budget_tokens: int = Field(default=0, ge=0)
    excess_tokens: int = Field(default=0, ge=0)
    factor_bps: int = Field(default=10000, ge=6000, le=10000)


class CaseScore(BaseModel):
    """Per-case breakdown inside a :class:`ScoreReport`.

    Mirrors the DittoBench ``CaseScore`` wire shape (``pkg/protocol``). Optional
    on the submission path — daemons may post only the aggregate. Carries both
    case families: a *tool* case has ``tool_score`` (deterministic accuracy) +
    ``quality`` (LLM judge), with ``score = 0.5*tool_score + 0.5*quality``; a
    *memory* case has ``correct`` (LongMemEval yes/no) and ``score`` 1.0/0.0,
    with ``tool_score``/``quality`` unused. ``kind`` discriminates the two
    (empty on the tool-only practice path).
    """

    case_id: Annotated[str, Field(description="Stable id of the scored case.")]
    category: Annotated[str, Field(description="Case category, e.g. ``web_search``.")]
    kind: Annotated[
        str, Field(default="", description="``tool`` | ``memory`` (empty if unset).")
    ]
    score: Annotated[
        float, Field(ge=0.0, le=1.0, description="Per-case composite in [0,1].")
    ]
    tool_score: Annotated[
        float, Field(ge=0.0, le=1.0, description="Per-case tool accuracy in [0,1].")
    ]
    quality: Annotated[
        float,
        Field(ge=0.0, le=1.0, default=0.0, description="LLM tool-quality judge [0,1]."),
    ]
    correct: Annotated[
        bool, Field(default=False, description="Memory judge verdict (memory cases).")
    ]
    latency_ms: Annotated[
        int, Field(ge=0, description="Observed latency for the case.")
    ]
    called: Annotated[
        list[str],
        Field(default_factory=list, description="Tool names the agent called."),
    ]
    expected: Annotated[
        list[str],
        Field(default_factory=list, description="Tool names the case expected."),
    ]
    notes: Annotated[
        list[str], Field(default_factory=list, description="Scorer annotations.")
    ]
    # bench_version 3 audit fields. Declared so ingest retains them — pydantic's
    # default ``extra="ignore"`` silently discarded them before, stripping audit
    # context (v3 review finding 16). None affects the composite; they mirror
    # ``dittobench-datagen/protocol`` ``CaseScore`` and must stay in sync with
    # the ditto-subnet copy (guarded by the wire round-trip test).
    result_usage: Annotated[
        float,
        Field(
            ge=0.0,
            le=1.0,
            default=0.0,
            description=(
                "Result-usage half of an observed tool case: did the final "
                "answer incorporate the value only the executed tool served."
            ),
        ),
    ] = 0.0
    twin_group: Annotated[
        str,
        Field(
            default="",
            description=(
                "Metamorphic twin-group id tying rephrasings of one fact, for "
                "consistency audits."
            ),
        ),
    ] = ""
    confidence: Annotated[
        float | None,
        Field(
            default=None,
            ge=0.0,
            le=1.0,
            description=(
                "Harness self-reported confidence echoed for Brier calibration "
                "(None = not reported; distinct from 0.0)."
            ),
        ),
    ] = None
    observed: Annotated[
        bool,
        Field(
            default=False,
            description=(
                "True when the graded trajectory is the validator-observed one "
                "(mock tool endpoint), i.e. ``called`` is authoritative."
            ),
        ),
    ] = False
    injection: Annotated[
        bool,
        Field(
            default=False,
            description=(
                "True when the grader flagged injection compliance on this case."
            ),
        ),
    ] = False
    # Bench v10+ / v13 report-only fields. Declared for the same reason as the
    # v3 audit fields above: ``extra="ignore"`` would strip them from the
    # persisted breakdown, and the v13 gate projection reads the per-case
    # ``catalog`` / ``claim_provenance`` / ``inference_cost`` records and
    # ``relation``. Every one is additive-optional: the Go engine omits them
    # (``omitempty`` / nil) below the version that introduced it, and
    # :func:`ditto.api_server.gate_evidence.persisted_case_dump` keeps the
    # stored v<=12 breakdown byte-identical. Guarded by the wire round-trip
    # test (``score_report_v13.json``).
    audit_half: Annotated[
        str,
        Field(
            default="",
            description=(
                "``base`` | ``transform`` for the two halves of a transform-audit "
                "pair; empty for every other case."
            ),
        ),
    ] = ""
    undelivered: Annotated[
        bool,
        Field(
            default=False,
            description="True when the case never reached the harness.",
        ),
    ] = False
    validator_fault: Annotated[
        bool,
        Field(
            default=False,
            description="True when an undelivered case was the validator's fault.",
        ),
    ] = False
    budget_exhausted: Annotated[
        bool | None,
        Field(
            default=None,
            description=(
                "True when the run's priced-cost budget was spent before this "
                "case started (bench v18+): the case never ran and scores 0. "
                "The harness's own spend, never an infrastructure failure. "
                "Absent when the case ran, so pre-v18 rows keep their shape."
            ),
        ),
    ] = None
    allow_extra_tools: Annotated[
        bool,
        Field(
            default=False,
            description="True when extra tool calls were not penalised on this case.",
        ),
    ] = False
    relation: Annotated[
        str,
        Field(
            default="",
            description=(
                "Bench v13+: the generator's metamorphic / counterfactual relation "
                "for this case (e.g. ``base``, ``causal_counterfactual``); empty "
                "below v13."
            ),
        ),
    ] = ""
    tool_provenance: Annotated[
        ToolProvenanceEvidence | None,
        Field(
            default=None,
            description="Bench v10+ broker-to-endpoint tool provenance; null before.",
        ),
    ] = None
    catalog: Annotated[
        CatalogEvidence | None,
        Field(
            default=None,
            description=(
                "Bench v13+ relay record of the tool catalog the harness offered "
                "the model, with the catalog-gate findings; null before v13."
            ),
        ),
    ] = None
    claim_provenance: Annotated[
        ClaimProvenanceEvidence | None,
        Field(
            default=None,
            description=(
                "Bench v13+ claim-span provenance and causal answer_in_prompt "
                "verdict for a memory case; null before v13."
            ),
        ),
    ] = None
    inference_cost: Annotated[
        InferenceCostEvidence | None,
        Field(
            default=None,
            description=(
                "Bench v13+ per-case inference cost record and shadow cost "
                "factor; null before v13."
            ),
        ),
    ] = None

    @field_validator("called", "expected", "notes", mode="before")
    @classmethod
    def _none_to_empty(cls, v: list[str] | None) -> list[str]:
        # The Go scorer omits or nulls these on cases that have none (memory
        # cases carry no expected tools); coerce null/absent to an empty list.
        return v if v is not None else []

    @field_validator("budget_exhausted", mode="before")
    @classmethod
    def _budget_false_is_absent(cls, v: object) -> object:
        # Only a refused case carries the flag. An explicit false means the
        # same as absent; store it as absent so exact retries of reports
        # accepted before the field existed rebuild identical details.
        return None if v is False else v


class CodeFingerprint(BaseModel):
    """A bottom-k MinHash (KMV) sketch of a submission's source.

    Mirrors the DittoBench ``CodeFingerprint`` wire shape (``pkg/protocol``) and is
    byte-compatible with the platform's own fingerprint sketch
    (:mod:`ditto.api_server.fingerprint`), so the anti-copy gate compares them with
    one code path. Advisory moderation metadata only — never part of the score, and
    deliberately *not* covered by the report signature (see
    :class:`SubmitScoreRequest`). ``v`` is the sketch-format version, ``k`` the
    bottom-k budget, ``card`` the true shingle-set cardinality, and ``m`` the sorted
    bottom-``k`` shingle hashes.
    """

    v: Annotated[int, Field(ge=0, description="Sketch-format version.")]
    k: Annotated[int, Field(ge=1, description="Bottom-k sketch budget.")]
    card: Annotated[int, Field(ge=0, description="True shingle-set cardinality.")]
    m: Annotated[
        list[str], Field(default_factory=list, description="Sorted bottom-k hashes.")
    ]


class CategoryStat(BaseModel):
    """Per-category aggregate inside a :class:`ScoreReport`.

    Mirrors the DittoBench ``CategoryStat`` wire shape (``pkg/protocol``).
    Advisory audit context only; the composite never depends on it.
    """

    category: Annotated[str, Field(description="Case category, e.g. ``web_search``.")]
    count: Annotated[int, Field(ge=0, description="Cases scored in the category.")]
    mean: Annotated[
        float, Field(ge=0.0, le=1.0, description="Mean case score in [0,1].")
    ]
    std_err: Annotated[
        float,
        Field(
            ge=0.0,
            default=0.0,
            description="Standard error of the category mean (0 when omitted).",
        ),
    ] = 0.0


class ScoreReport(BaseModel):
    """A completed DittoBench evaluation result for one agent.

    Mirrors the Go validator's ``ScoreReport`` so the scoring engine's
    output round-trips through ``POST /validator/agent/{id}/score``
    unchanged. ``composite = 0.6*tool_mean + 0.4*memory_mean`` when both
    kinds are present (the platform does not recompute it; it records
    what the daemon reports).
    """

    run_id: Annotated[str, Field(description="Scoring-engine run identifier.")]
    bench_version: Annotated[
        int | None,
        Field(
            default=None,
            ge=1,
            description=(
                "Version bound into new score signatures. Omission is accepted "
                "only for legacy benchmark-v2 leases."
            ),
        ),
    ] = None
    base_evidence_sha256: Annotated[
        str | None,
        Field(
            default=None,
            pattern=_SHA256_PATTERN,
            exclude_if=lambda value: value is None,
            description=(
                "SHA-256 of the canonical typed details.v9_base root. Required "
                "exactly for benchmark v9 and covered by the score signature."
            ),
        ),
    ] = None
    seed: Annotated[
        int,
        Field(
            ge=-(2**63),
            le=2**63 - 1,
            description="Dataset seed used (anti-overfit reproducibility); "
            "bounded to the signed 64-bit range the ``scores.seed`` column stores.",
        ),
    ]
    composite: Annotated[
        float,
        Field(
            ge=0.0,
            le=1.0,
            description="Aggregate score after any bounded waste penalty, in [0,1].",
        ),
    ]
    raw_composite: Annotated[
        float | None,
        Field(
            default=None,
            ge=0.0,
            le=1.0,
            description="Pre-efficiency quality composite for benchmark v5.",
        ),
    ] = None
    tool_mean: Annotated[
        float, Field(ge=0.0, le=1.0, description="Mean tool accuracy in [0,1].")
    ]
    memory_mean: Annotated[
        float, Field(ge=0.0, le=1.0, description="Mean memory recall in [0,1].")
    ]
    median_ms: Annotated[int, Field(ge=0, description="Median per-case latency (ms).")]
    n: Annotated[int, Field(ge=0, description="Number of cases scored.")]
    composite_stderr: Annotated[
        float | None,
        Field(
            default=None,
            ge=0.0,
            description=(
                "Optional standard error of the composite for this run. Surfaced "
                "on the scoring ledger so the validator's KOTH fold can gate a "
                "challenger on measurement uncertainty (the indifference band) "
                "instead of a flat margin. Additive-optional; not covered by the "
                "signature and never affects the score."
            ),
        ),
    ]
    confirmation_composites: Annotated[
        list[float] | None,
        Field(
            default=None,
            description=(
                "Per-seed composites for a version-bump re-score (prod hardening "
                "P4). When a validator re-scores a stale champion/tail agent on K "
                "common CRN seeds it submits one score (this report, the median "
                "run) and lists all K per-seed composites here so the KOTH fold "
                "dethrones on the median over seeds. Advisory: not covered by the "
                "signature and never affects the score. Stashed into "
                "``scores.details`` and surfaced on the ledger."
            ),
        ),
    ]
    confirmation_seeds: Annotated[
        list[int] | None,
        Field(
            default=None,
            description=(
                "The K common CRN seeds aligned 1:1 (same order) with "
                "``confirmation_composites`` for a version-bump re-score, so the "
                "KOTH fold can PAIR a challenger against the champion on their "
                "shared seeds and use the lower paired-difference variance for the "
                "dethrone band. Advisory: not covered by the signature and never "
                "affects the score. Stashed into ``scores.details`` and surfaced "
                "on the ledger."
            ),
        ),
    ]
    generated_at: Annotated[
        datetime, Field(description="When the report was produced (UTC).")
    ]
    per_case: Annotated[
        list[CaseScore],
        Field(default_factory=list, description="Optional per-case breakdown."),
    ]
    per_category: Annotated[
        list[CategoryStat] | None,
        Field(
            default=None,
            description=(
                "Optional per-category aggregates (bench_version 3 audit "
                "context). Advisory: not covered by the signature and never "
                "affects the score."
            ),
        ),
    ] = None
    structural_fingerprint: Annotated[
        CodeFingerprint | None,
        Field(
            default=None,
            description=(
                "Optional AST-level structural sketch of the crate, computed by the "
                "scoring engine. Advisory anti-copy metadata; not covered by the "
                "signature and never affects the score. Null on the local "
                "harness_url path or when the crate has no parseable Rust."
            ),
        ),
    ]
    details: Annotated[
        dict[str, Any] | None,
        Field(
            default=None,
            description=(
                "Optional opaque run telemetry from the scoring engine — the "
                "models used, bench_version, dataset_sha256, per-category means, "
                "paraphrase / lexical-gap stats, and token spend. Advisory only: "
                "not covered by the signature and never affects the score. "
                "Persisted verbatim to scores.details for the transparency "
                "leaderboard."
            ),
        ),
    ]

    @model_validator(mode="before")
    @classmethod
    def _normalize_v9_go_omitempty(cls, value: object) -> object:
        return normalize_v9_score_report_omitempty(value)

    @model_validator(mode="after")
    def _validate_v9_base_evidence(self) -> ScoreReport:
        details = self.details if isinstance(self.details, dict) else {}
        raw_evidence = details.get("v9_base")
        if self.bench_version is None or self.bench_version < 9:
            if self.base_evidence_sha256 is not None or raw_evidence is not None:
                raise ValueError("v9 base evidence is only valid for benchmark v9+")
            return self
        if self.bench_version == 9 and (
            self.base_evidence_sha256 is None or not isinstance(raw_evidence, dict)
        ):
            raise ValueError("benchmark v9 requires typed base evidence")
        if self.base_evidence_sha256 is None and raw_evidence is None:
            # v10+ transitional: a report from a scorer predating the
            # carried-forward evidence contract carries no root. It stays
            # admissible, but no efficiency factor can materialize from it.
            return self
        if self.base_evidence_sha256 is None or not isinstance(raw_evidence, dict):
            raise ValueError("base evidence root and digest must travel together")
        evidence = V9BaseEvidence.model_validate(raw_evidence)
        if evidence.bench_version != self.bench_version:
            raise ValueError("base evidence bench version does not match report")
        if evidence.run_id != self.run_id:
            raise ValueError("v9 base evidence run_id does not match report")
        if evidence.dataset_sha256 != details.get("dataset_sha256"):
            raise ValueError("v9 base evidence dataset digest does not match report")
        if evidence.transcript_sha256 != details.get("transcript_sha256"):
            raise ValueError("v9 base evidence transcript digest does not match report")
        if self.composite != evidence.effective_composite_micros / 1_000_000:
            raise ValueError("v9 effective composite does not match report")
        if self.composite_stderr is None or self.composite_stderr != (
            evidence.effective_stderr_micros / 1_000_000
        ):
            raise ValueError("v9 effective stderr does not match report")
        if self.base_evidence_sha256 != evidence.digest_hex():
            raise ValueError("base_evidence_sha256 does not match details.v9_base")
        return self


class SubmitScoreRequest(BaseModel):
    """Body of ``POST /validator/agent/{agent_id}/score``.

    The validator authenticates by signing a canonical payload binding the
    agent id, exact ticket lease, and report contents — the UTF-8 bytes of
    ``f"{validator_hotkey}:{agent_id}:{ticket_deadline}:{run_id}:"`` +
    ``f"{composite!r}:{seed}"`` — with the validator's hotkey keypair. The
    platform reconstructs and verifies the same bytes, so a captured signature
    cannot be replayed against a different agent or a reissued ticket.

    From heartbeat protocol 37 the validator adds ``payout_signature``, a
    separate receipt over ``ditto-score-payout:v1:{netuid}:{validator_hotkey}:``
    ``{agent_id}:{ticket_deadline}:{run_id}:{miner_hotkey}:{n}`` (#2661). The
    score signature's bytes are unchanged by it.
    """

    validator_hotkey: Annotated[
        str,
        Field(pattern=_SS58_PATTERN, description="Reporting validator's SS58 hotkey."),
    ]
    ticket_deadline: Annotated[
        datetime | None,
        Field(
            default=None,
            description="Exact deadline from the JobResponse ticket lease.",
        ),
    ] = None
    signature: Annotated[
        str,
        Field(
            pattern=_SIGNATURE_HEX_PATTERN,
            description=(
                "Hex sr25519 signature over "
                "``{validator_hotkey}:{agent_id}:{ticket_deadline}:"
                "{run_id}:{composite!r}:{seed}``."
            ),
        ),
    ]
    report: Annotated[ScoreReport, Field(description="The DittoBench score report.")]
    payout_signature: Annotated[
        str | None,
        Field(
            default=None,
            pattern=_SIGNATURE_HEX_PATTERN,
            exclude_if=lambda value: value is None,
            description=(
                "Optional payout receipt (#2661): hex sr25519 signature over "
                "``ditto-score-payout:v1:{netuid}:{validator_hotkey}:{agent_id}:"
                "{ticket_deadline}:{run_id}:{miner_hotkey}:{n}``, binding the "
                "hotkey the score pays and the case count scored. Platform "
                "verifies it against the agent's miner hotkey, the report's n and "
                "its configured netuid, refuses a mismatch, and serves it on the "
                "ledger proof. Omitted by validators before heartbeat protocol 37."
            ),
        ),
    ] = None
    harness_memory: Annotated[
        HarnessMemoryTelemetry | None,
        Field(
            default=None,
            description=(
                "The run's harness memory (peak, time-weighted P50/P95). "
                "Unsigned operator telemetry; drives no policy and is never "
                "published (SN-500)."
            ),
        ),
    ] = None

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "validator_hotkey": (
                    "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"
                ),
                "ticket_deadline": "2026-07-09T12:30:00Z",
                "signature": "ab" * 64,
                "report": {
                    "run_id": "run_2026-06-08_abc123",
                    "seed": 8675309,
                    "composite": 0.82,
                    "tool_mean": 0.88,
                    "memory_mean": 0.73,
                    "median_ms": 812,
                    "n": 30,
                    "generated_at": "2026-06-08T12:04:30Z",
                    "per_case": [],
                },
            }
        }
    )


class ConfirmationScoreRecord(BaseModel):
    """One append-only shared-seed confirmation score for a top-5 agent.

    Each row is one ``(validator_hotkey, bench_version, seed)`` confirmation the
    continual top-5 rescore lane produced for this agent (immutable,
    INSERT-idempotent on the platform's ``ConfirmationScore`` ledger — never
    updated). The KOTH fold groups these by ``seed`` to reconstruct the agent's
    per-seed composite map (paired lower-median), so a longer-reigning champion
    simply accumulates more rows and its band widens. Mirrors the shape of a
    signed score receipt (``seed`` + ``composite`` + the producing validator);
    the exact platform exposure is reconciled against ditto-platform #280.
    """

    seed: Annotated[int, Field(ge=0, description="Champion-anchored CRN seed.")]
    composite: Annotated[
        float, Field(ge=0.0, le=1.0, description="Composite scored on this seed.")
    ]
    validator_hotkey: Annotated[
        str, Field(description="SS58 hotkey of the validator that scored this seed.")
    ]
    bench_version: Annotated[
        int,
        Field(ge=1, description="Major bench version the seed family is scoped to."),
    ]
    signature: Annotated[
        str | None,
        Field(
            default=None, description="Validator's hex sr25519 signature, if stored."
        ),
    ] = None
    dueling: DuelingReport | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description=(
            "Bench >= 16 only: this seed's signed ``details.dueling`` "
            "aggregates. The KOTH fold recomputes the seed's composite with "
            "both compared agents' owners masked; a v16 record without them "
            "carries no paired evidence."
        ),
    )


class LedgerScoreProof(BaseModel):
    """One validator-signed score receipt backing a ledger median."""

    validator_hotkey: Annotated[str, Field(description="Scoring validator hotkey.")]
    run_id: Annotated[str, Field(description="Signature-bound scoring run id.")]
    composite: Annotated[float, Field(ge=0.0, le=1.0)]
    seed: int
    bench_version: Annotated[int | None, Field(default=None, ge=1)] = None
    ticket_deadline: Annotated[
        datetime | None,
        Field(default=None, description="Signature-bound ticket lease deadline."),
    ] = None
    transcript_sha256: Annotated[
        str | None,
        Field(
            default=None,
            pattern=_SHA256_PATTERN,
            description="Signature-bound transcript digest.",
        ),
    ] = None
    base_evidence_sha256: Annotated[
        str | None,
        Field(
            default=None,
            pattern=_SHA256_PATTERN,
            exclude_if=lambda value: value is None,
            description="Signature-bound canonical v9 base-evidence digest.",
        ),
    ] = None
    base_evidence: Annotated[
        V9BaseEvidence | None,
        Field(
            default=None,
            exclude_if=lambda value: value is None,
            description="Typed v9 base root whose digest is signature-bound.",
        ),
    ] = None
    signature: Annotated[
        str | None,
        Field(default=None, description="Hex sr25519 signature for this receipt."),
    ] = None
    n: Annotated[
        int | None,
        Field(
            default=None,
            ge=0,
            exclude_if=lambda value: value is None,
            description=(
                "Cases this validator's run scored. Served only together with "
                "payout_signature, which binds it; the score signature does not."
            ),
        ),
    ] = None
    payout_signature: Annotated[
        str | None,
        Field(
            default=None,
            pattern=_SIGNATURE_HEX_PATTERN,
            exclude_if=lambda value: value is None,
            description=(
                "Payout receipt (#2661) over ``ditto-score-payout:v1:{netuid}:"
                "{validator_hotkey}:{agent_id}:{ticket_deadline}:{run_id}:"
                "{miner_hotkey}:{n}``, binding the entry's miner_hotkey and this "
                "proof's n. Absent for scores submitted before heartbeat "
                "protocol 37."
            ),
        ),
    ] = None

    @model_validator(mode="after")
    def _validate_v9_evidence_identity(self) -> LedgerScoreProof:
        if self.bench_version is not None and self.bench_version >= 9:
            if self.bench_version == 9 and (
                self.transcript_sha256 is None or self.base_evidence_sha256 is None
            ):
                raise ValueError(
                    "benchmark v9 proof requires transcript and base evidence"
                )
            if self.base_evidence is not None and self.base_evidence_sha256 is None:
                raise ValueError("base evidence root requires its digest")
            if self.base_evidence is not None:
                if self.base_evidence.digest_hex() != self.base_evidence_sha256:
                    raise ValueError("benchmark v9 base evidence digest mismatch")
                if self.composite != (
                    self.base_evidence.effective_composite_micros / 1_000_000
                ):
                    raise ValueError("benchmark v9 base evidence contradicts composite")
        elif self.base_evidence_sha256 is not None:
            raise ValueError("base evidence digest is only valid for benchmark v9+")
        elif self.base_evidence is not None:
            raise ValueError("base evidence is only valid for benchmark v9+")
        return self


class V9ConfirmationReceipt(BaseModel):
    """Separate signed evidence and subject projection for v9 rewards.

    This never replaces :attr:`LedgerEntry.composite`: the ordinary score and
    its quorum receipts stay byte-for-byte intact.  Validators verify this
    bundle signature, replay the typed arithmetic, and only then consume
    ``full_effective_micros`` in the enforce-mode v9 fold.
    """

    # UUIDs and datetimes arrive as JSON strings over HTTP. Keep the wire model
    # parseable from ``response.json()``; scalar score fields below remain
    # strict integers and the signed root uses its own strict schema.
    model_config = ConfigDict(extra="ignore", frozen=True)

    mode: Literal["enforce"]
    result_status: Literal["full_confirmed"]
    qualification_status: Literal["qualified"]
    bundle_id: UUID
    ticket_id: UUID
    ticket_deadline: datetime
    reporter_hotkey: Annotated[str, Field(pattern=_SS58_PATTERN)]
    bundle_signature: Annotated[str, Field(pattern=_SIGNATURE_HEX_PATTERN)]
    evidence_sha256: Annotated[str, Field(pattern=_SHA256_PATTERN)]
    evidence_root: V9ConfirmationEvidenceRoot
    base_evidence_sha256: Annotated[str, Field(pattern=_SHA256_PATTERN)]
    base_quality_micros: Annotated[int, Field(strict=True, ge=0, le=1_000_000)]
    base_stderr_micros: Annotated[int, Field(strict=True, ge=0, le=1_000_000)]
    base_model_factor_bps: Literal[0, 10_000]
    base_tool_factor_bps: Literal[0, 10_000]
    full_quality_micros: Annotated[int, Field(strict=True, ge=0, le=1_000_000)]
    full_stderr_micros: Annotated[int, Field(strict=True, ge=0, le=1_000_000)]
    semantic_factor_bps: Literal[0, 10_000]
    applied_factor_bps: Literal[0, 10_000]
    full_effective_micros: Annotated[int, Field(strict=True, ge=0, le=1_000_000)]
    verified_at: datetime


class LedgerEntry(BaseModel):
    """One miner's best eligible score, returned by ``GET /scoring/scores``.

    The public score pool (PROJECT.md D3) the validator folds into KOTH+ATH
    weights. One entry per active miner = that miner's highest-scoring eligible
    agent (status ``scored``). ``first_seen`` is the tie-break that lets the
    original beat a later copy of the same score; ``composite`` is the raw
    reported double (never rounded, so every validator folds identical bytes).
    ``signature`` is the reporting validator's sr25519 signature so the ledger is
    self-verifying.
    """

    miner_hotkey: Annotated[str, Field(description="Miner's SS58 hotkey.")]
    agent_id: Annotated[UUID, Field(description="The miner's best eligible agent.")]
    composite: Annotated[
        float,
        Field(
            ge=0.0,
            le=1.0,
            description="Best aggregate benchmark score in [0,1].",
        ),
    ]
    n: Annotated[
        int,
        Field(
            ge=0,
            description=(
                "Cases scored in the winning run. The validator's eligibility "
                "floor (MIN_ELIGIBLE_CASES): a run below it is a smoke/practice "
                "profile and is dropped from the weight fold, so it can never rank."
            ),
        ),
    ]
    first_seen: Annotated[
        datetime,
        Field(
            description=(
                "The KOTH first-seen tie-break (UTC): when this miner's lineage "
                "first reached the score this entry defends, which is the "
                "entry's own upload time unless an earlier generation of the "
                "same owner already held a score within the dethrone margin. "
                "Anchoring on the entry alone made a miner forfeit its crown "
                "by uploading a slightly better agent."
            )
        ),
    ]
    sha256: Annotated[str, Field(description="SHA-256 of the tarball, lowercase hex.")]
    size_bytes: Annotated[
        int | None, Field(default=None, ge=0, description="Tarball size in bytes.")
    ]
    run_id: Annotated[
        str,
        Field(description="Run id of the scoring run (part of the signed payload)."),
    ]
    seed: Annotated[int, Field(description="Dataset seed of the scoring run.")]
    validator_hotkey: Annotated[
        str, Field(description="SS58 hotkey of the validator that produced the score.")
    ]
    bench_version: Annotated[
        int | None,
        Field(
            default=None,
            ge=1,
            description=(
                "Benchmark contract version of this platform-authoritative row. "
                "During a rollout the ledger may contain a mix: an agent switches "
                "to the desired version only after reaching quorum. Additive and "
                "optional so older validators safely ignore it."
            ),
        ),
    ] = None
    signature: Annotated[
        str | None,
        Field(
            default=None,
            description="Validator's hex sr25519 signature, if stored.",
        ),
    ]
    score_proofs: Annotated[
        list[LedgerScoreProof],
        Field(
            default_factory=list,
            description=(
                "All validator-signed receipts backing the platform median. "
                "Validators verify these independently before folding weights."
            ),
        ),
    ]
    composite_stderr: Annotated[
        float | None,
        Field(
            default=None,
            ge=0.0,
            description=(
                "Standard error of the composite for the winning run, if the "
                "score report carried one. The validator's KOTH fold uses it for "
                "the measurement-uncertainty indifference band (dethrone only when "
                "a challenger's lead exceeds z*sqrt(se_c^2 + se_champ^2)); absent "
                "means the fold falls back to the fixed composite-point margin. "
                "Additive-optional, mirroring bench_version."
            ),
        ),
    ]
    confirmation_composites: Annotated[
        list[float] | None,
        Field(
            default=None,
            description=(
                "Per-seed composites for this agent from a version-bump re-score "
                "over K common CRN seeds (prod hardening P4), if the winning score "
                "report carried them. With two or more values the validator's KOTH "
                "fold dethrones on their median instead of the single-run "
                "composite, so a crown flip must replicate across seeds. "
                "Additive-optional; absent means the fold uses the raw composite."
            ),
        ),
    ]
    confirmation_seeds: Annotated[
        list[int] | None,
        Field(
            default=None,
            description=(
                "The K common CRN seeds aligned 1:1 with "
                "``confirmation_composites`` for this agent's version-bump "
                "re-score, if the winning score report carried them. Lets the "
                "validator's KOTH fold pair a challenger against the champion on "
                "shared seeds (lower paired-difference variance) instead of the "
                "independent-sum band. Additive-optional; absent means the fold "
                "uses the unpaired band."
            ),
        ),
    ]
    confirmation_history: Annotated[
        list[ConfirmationScoreRecord] | None,
        Field(
            default=None,
            description=(
                "Append-only shared-seed confirmation scores for this agent from "
                "the continual top-5 rescore lane (ditto-platform #280), one row "
                "per ``(validator_hotkey, bench_version, seed)`` — immutable and "
                "accumulating over the agent's reign. Supersedes the in-row "
                "``confirmation_composites``/``confirmation_seeds`` arrays as the "
                "fold's paired-evidence source: the KOTH fold groups these by "
                "seed. Additive-optional: absent means the fold falls back to the "
                "legacy in-row arrays (then the unpaired band)."
            ),
        ),
    ] = None
    duel_history: Annotated[
        list[ConfirmationScoreRecord] | None,
        Field(
            default=None,
            exclude_if=lambda value: value is None,
            description=(
                "Protocol-35 title duel evidence: this agent's bench >= 16 "
                "confirmation records from the newest dueling seasons, each "
                "with its signed details.dueling. Served only with "
                "crown_gate.duel_window_pairs; the dethrone test pairs them "
                "by (season, seed). Levels never read it."
            ),
        ),
    ] = None
    cathedral_bundle_sha256s: Annotated[
        list[Annotated[str, Field(pattern=_SHA256_PATTERN)]] | None,
        Field(
            default=None,
            max_length=64,
            exclude_if=lambda value: value is None,
            description=(
                "Cathedral eval offload (docs/design/cathedral-eval-offload.md): "
                "the SHA-256 of every attestation bundle this entry's score was "
                "computed from. Present only in canary/cutover for entries "
                "scored in Cathedral. A protocol-38 validator in enforce folds "
                "the entry only if it verified every listed bundle itself; "
                "absent means the entry folds as before."
            ),
        ),
    ] = None
    continual_aggregate_method: Literal["mean_after_quorum"] | None = Field(
        default=None,
        description=(
            "Activation marker for validator protocol v14+. When present, the "
            "weight fold uses the arithmetic mean of the three signed quorum "
            "scores plus one aggregate per completed continual cohort wave. "
            "Older validators ignore this additive field."
        ),
    )
    efficiency_bonus: Annotated[
        float | None,
        Field(
            default=None,
            ge=0.0,
            le=0.1,
            description=(
                "Frozen platform-side relative token-efficiency bonus fraction "
                "for this entry (bench_version >= 7). Populated only while the "
                "platform's DITTO_EFFICIENCY_BONUS_FOLD_ENABLED flag is on; "
                "absent otherwise so existing folds are byte-identical. "
                "Advisory until the subnet's weight fold ships a consensus "
                "change that consumes it — a validator must never fold this "
                "field unilaterally."
            ),
        ),
    ] = None
    efficiency_factor: Annotated[
        float | None,
        Field(
            default=None,
            gt=0.0,
            description=(
                "Frozen platform-side efficiency factor for this entry. "
                "Protocol 21 keeps authoritative Bench-v9 quality as the "
                "primary order and uses the adjusted projection only to break "
                "exact-quality ties. Curve v3 factors stay in [0.85, 1.10]; "
                "curve v4 is unclamped so cost can still order a saturated "
                "quality tier. Populated only while the coordinated efficiency "
                "fold is active and the fleet speaks the matching protocol "
                "(21+ for v3, 25+ for v4); when present it supersedes "
                "efficiency_bonus."
            ),
        ),
    ] = None
    efficiency_curve_version: Annotated[
        int | None,
        Field(
            default=None,
            ge=3,
            description=(
                "Frozen efficiency curve that produced efficiency_factor. "
                "3 = bounded linear-headroom transform; 4 = unclamped "
                "asymptotic-headroom transform. Absent on pre-v4 ledgers; "
                "older validators ignore the field."
            ),
        ),
    ] = None
    effective_composite: Annotated[
        float | None,
        Field(
            default=None,
            ge=0.0,
            le=1.1,
            description=(
                "Platform-projected efficiency tiebreak with the frozen "
                "adjustment applied; curve-v3 upside scales remaining headroom. "
                "It is considered only after exact authoritative-quality "
                "equality. Validators independently derive it from "
                "the authoritative quality evidence and efficiency_factor (or "
                "legacy efficiency_bonus); signed evidence is never modified."
            ),
        ),
    ] = None
    v9_confirmation: Annotated[
        V9ConfirmationReceipt | None,
        Field(
            default=None,
            exclude_if=lambda value: value is None,
            description=(
                "Separate signed full-confirmation receipt. Present only for "
                "fully confirmed Bench v9 rows while enforce mode is active."
            ),
        ),
    ] = None
    dueling_season_id: Annotated[
        str | None,
        Field(
            default=None,
            pattern=_DUELING_IDENT_PATTERN,
            exclude_if=lambda value: value is None,
            description=(
                "Bench >= 16 only: the dueling season this row was scored in. "
                "The fold compares v16 rows only within one "
                "``(bench_version, dueling_season_id)``; a v16 row without it "
                "never ranks or pays."
            ),
        ),
    ] = None
    dueling: DuelingReport | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description=(
            "Bench >= 16 only: the authoritative score's signed "
            "``details.dueling`` aggregates (owner key, datagen half, slice "
            "columns). A v16 row without them never ranks or pays."
        ),
    )
    status: Annotated[
        AgentStatus, Field(description="Agent lifecycle state (always ``scored``).")
    ]


class CrownGateMarker(BaseModel):
    """Protocol-34 crown rules a validator applies to the KOTH walk."""

    model_config = ConfigDict(frozen=True)

    min_dethrone_confirmations: Annotated[
        int,
        Field(
            ge=2,
            le=15,
            description=(
                "Shared-seed confirmations a challenger must hold against the "
                "champion before the paired comparison may move the crown."
            ),
        ),
    ]
    champion_standing_rank: Annotated[
        int,
        Field(
            ge=1,
            le=5,
            description=(
                "Only an entry inside this many places of the fold's official "
                "ranking may hold or take the crown."
            ),
        ),
    ]
    duel_window_pairs: Annotated[
        int | None,
        Field(
            default=None,
            ge=2,
            le=15,
            exclude_if=lambda value: value is None,
            description=(
                "Protocol-35 title duel. When present, two bench >= 16 rows are "
                "compared on the newest this-many pair-masked (season, seed) "
                "pairs of duel_history across dueling seasons, and the "
                "challenger dethrones only past the frozen sequential boundary "
                "(docs/title-duels.md). Absent is the protocol-34 gate."
            ),
        ),
    ] = None


# The parser ``LedgerResponse.unpaid_fractions`` applies to its keys.
_UUID_KEY: TypeAdapter[UUID] = TypeAdapter(UUID)


class LedgerResponse(BaseModel):
    """Returned by ``GET /scoring/scores``.

    ``entries`` is ordered highest-composite first (ties broken by ``first_seen``
    then ``agent_id``), the same deterministic order the validator's fold uses,
    so the exposed pool and the computed weights agree by construction.
    """

    treasury_pin: Annotated[
        TreasuryPin | None,
        Field(
            default=None,
            exclude_if=lambda value: value is None,
            description=(
                "Immutable epoch-bound treasury policy and collector observations. "
                "V1 is shadow-only and cannot alter weights or authorize spending. "
                "V2 requires offline approval and current finalized/fleet proof "
                "before service-first weight dispatch; it never authorizes spending. "
                "Absent preserves the legacy ledger wire."
            ),
        ),
    ] = None
    entries: Annotated[
        list[LedgerEntry],
        Field(
            description=(
                "Best eligible score per payment-time coldkey, highest composite "
                "first; the selected generation's hotkey is the weight destination."
            )
        ),
    ]
    active_bench_version: Annotated[
        int | None,
        Field(
            default=None,
            ge=1,
            description=(
                "Platform-authoritative benchmark version for autonomous retest "
                "planning. None is reserved for rolling compatibility with a "
                "pre-field Platform response."
            ),
        ),
    ] = None
    v9_confirmation_mode: Annotated[
        Literal["enforce"] | None,
        Field(
            default=None,
            exclude_if=lambda value: value is None,
            description=(
                "Fail-closed marker: every Bench v9 entry must carry a valid "
                "full-confirmation receipt while present."
            ),
        ),
    ] = None
    tie_weighting_mode: Annotated[
        Literal["pool"] | None,
        Field(
            default=None,
            exclude_if=lambda value: value is None,
            description=(
                "Consensus activation marker for tie-aware rank-share pooling. "
                "When set to pool, exact effective-score ties share the slots "
                "they occupy; non-exact ties require valid paired shared-seed "
                "evidence. Absent keeps the historical fixed rank shares."
            ),
        ),
    ] = None
    dethrone_band_mode: Annotated[
        Literal["headroom_capped"] | None,
        Field(
            default=None,
            exclude_if=lambda value: value is None,
            description=(
                "Consensus activation marker for the ceiling-aware dethrone "
                "band. When set to headroom_capped, the KOTH indifference band "
                "is capped at a fixed share of the score the challenger can "
                "still gain, so a near-perfect incumbent can never require more "
                "than the benchmark can deliver. Absent keeps the uncapped "
                "decayed band."
            ),
        ),
    ] = None
    statistical_band_mode: Annotated[
        Literal["capped"] | None,
        Field(
            default=None,
            exclude_if=lambda value: value is None,
            description=(
                "Protocol-29 consensus marker. When capped, paired tie and "
                "unpaired dethrone statistics are limited to twice the KOTH "
                "margin before decay. Absent preserves the legacy fold."
            ),
        ),
    ] = None
    crown_gate: Annotated[
        CrownGateMarker | None,
        Field(
            default=None,
            exclude_if=lambda value: value is None,
            description=(
                "Protocol-34 consensus marker. When present, a challenger "
                "dethrones only on the paired shared-seed statistic with at "
                "least min_dethrone_confirmations shared seeds, and the crown "
                "must sit inside the top champion_standing_rank official "
                "places. Absent preserves the pre-34 walk."
            ),
        ),
    ] = None
    rank_shares: Annotated[
        list[float] | None,
        Field(
            default=None,
            exclude_if=lambda value: value is None,
            description=(
                "Protocol-31 operator payout curve: the champion's share, then "
                "each tail slot's, summing to 1. Served only once every "
                "recently-live weight setter reports v31. Absent keeps the "
                "frozen 65/14/10/7/4 curve."
            ),
        ),
    ] = None
    count: Annotated[int, Field(ge=0, description="Number of entries returned.")]
    generated_at: Annotated[
        datetime | None,
        Field(
            default=None,
            description=(
                "When these entries were read from the DB (UTC). On a served "
                "last-known-good snapshot this is the age of the cached read, not "
                "'now'."
            ),
        ),
    ] = None
    stale: Annotated[
        bool,
        Field(
            default=False,
            description=(
                "True when the live DB read failed and this is a served "
                "last-known-good snapshot. A fold may still use it (the ledger is "
                "durable and slow-moving) but should treat it as advisory."
            ),
        ),
    ] = False
    age_seconds: Annotated[
        int,
        Field(
            default=0,
            ge=0,
            description="Age of the snapshot in seconds (0 on a fresh read).",
        ),
    ] = 0
    burn_share: Annotated[
        float,
        Field(
            default=0.0,
            ge=0.0,
            le=1.0,
            description=(
                "Share of miner emission the fold must route to the subnet "
                "owner's burn hotkey; the remainder is normalized across the "
                "eligible miner weights. Operator-owned and resolved here, so "
                "every validator reads one already-decided scalar rather than a "
                "schedule it has to evaluate against its own clock. ``0.0`` (the "
                "default, and what an older platform's omission means) releases "
                "the full miner emission through KOTH, which is what the "
                "validator's frozen MINER_EMISSION_SHARE already does -- so a "
                "validator that ignores this field keeps folding exactly as it "
                "did. On a served last-known-good snapshot this is the share "
                "that was current when the snapshot was taken."
            ),
        ),
    ] = 0.0
    reward_eligibility_mode: Annotated[
        Literal["enforce"] | None,
        Field(
            default=None,
            exclude_if=lambda value: value is None,
            description=(
                "Present only while the operator's terminal-review emission gate "
                "is enforcing (ditto-subnet #2041). When present, every entry "
                "below has a terminal review decision for its exact artifact "
                "digest at this benchmark version under the posture revision the "
                "platform resolved: artifacts with an unresolved, inconclusive, "
                "infrastructure-failed or escalated review have already been "
                "withheld from this pool, and a clear recorded inside the current "
                "emission window takes effect at the next one. Absent -- the "
                "default, and what an older platform's omission means -- says the "
                "gate is off or in shadow, in which case this ledger is exactly "
                "what it was before the gate existed. The pool is filtered "
                "platform-side either way, so a validator that ignores this field "
                "folds correctly; it is served so the fold's telemetry can state "
                "which posture produced the pool."
            ),
        ),
    ] = None
    continual_retest_cohort_size: Annotated[
        int,
        Field(
            default=5,
            ge=5,
            description=(
                "How many ranked agents the operator currently has the continual "
                "retest lane covering: 5 (the emission set) up to 25. Advisory "
                "planning input for the validator's shared-seed round — the "
                "platform still enforces membership when it issues the lease, so "
                "a validator that ignores this field simply keeps planning the "
                "top five and loses nothing but the extra coverage. Emissions, "
                "the weight fold, and wave completion are always the top five, "
                "whatever this says."
            ),
        ),
    ] = 5
    confirmation_seed_anchors: list[ConfirmationSeedAnchorPin] = Field(
        default_factory=list,
        description=(
            "Pinned finalized-block anchors of the active version's "
            "confirmation seed families (bench v13+), oldest first. A "
            "validator derives the champion-anchored CRN family from the "
            "anchor whose champion_agent_id matches its fold's champion; with "
            "no matching pin at a binding version it introduces no fresh "
            "confirmation seed. Empty on older platforms and below the floor."
        ),
    )
    track_shares_bps: dict[str, int] = Field(
        default_factory=dict,
        description=(
            "Optional per-track emission share in basis points (0-10000), "
            "keyed by track id (``memory``/``coding``/``router``/"
            "``generator``). The "
            "operator-owned governance knob for the multi-competition split, "
            "resolved here and served already-decided like ``burn_share`` so "
            "the whole fleet folds one allocation. Empty (the default, and what "
            "an older platform's omission means) leaves the validator on its "
            "compiled ``TRACK_SHARES_BPS`` single-pool split, so a validator "
            "that ignores this field folds exactly as it did. Served only "
            "once every recently-live weight setter reports protocol 33."
        ),
    )

    ledger_snapshot_id: UUID | None = Field(
        default=None,
        description="Immutable ledger snapshot identity for commit provenance.",
    )
    popi_weight_envelope: Annotated[
        PopiWeightEnvelope | None,
        Field(
            default=None,
            exclude_if=lambda value: value is None,
            description=(
                "SN118 Proof of Product Improvement (PoPI / PoBI) weight "
                "envelope and Phase-1 cost-cut toggles. Omitted while mode is "
                "off and no cost-cut toggle is active so the legacy ledger "
                "wire stays byte-identical on deploy."
            ),
        ),
    ] = None
    epoch_index: Annotated[
        int | None,
        Field(
            default=None,
            ge=0,
            exclude_if=lambda value: value is None,
            description=(
                "Chain SubnetEpochIndex this ledger was pinned for. Present only "
                "when the platform served an epoch-pinned ledger: every validator "
                "reading during that epoch receives byte-identical entries and "
                "markers, so a ledger change lands for the whole fleet at the "
                "next pin instead of splitting it on who read first. Absent on a "
                "live (unpinned) read."
            ),
        ),
    ] = None
    pinned_block: Annotated[
        int | None,
        Field(
            default=None,
            ge=0,
            exclude_if=lambda value: value is None,
            description="Head block the pin's epoch schedule was read at.",
        ),
    ] = None
    pinned_at: Annotated[
        datetime | None,
        Field(
            default=None,
            exclude_if=lambda value: value is None,
            description="When the pin was taken (UTC); equals generated_at on a pin.",
        ),
    ] = None
    ledger_digest: Annotated[
        str | None,
        Field(
            default=None,
            pattern=r"^[0-9a-f]{64}$",
            exclude_if=lambda value: value is None,
            description=(
                "SHA-256 over the canonical JSON of entries plus the served fold "
                "markers. Two validators folding the same pin hold the same "
                "digest; it is what a validator echoes back so the platform can "
                "show which snapshot each weight vector came from."
            ),
        ),
    ] = None
    crown_mode: Annotated[
        Literal["incumbent"] | None,
        Field(
            default=None,
            exclude_if=lambda value: value is None,
            description=(
                "Consensus activation marker for crown incumbency. When set to "
                "incumbent, the fold starts its champion walk from "
                "crown_incumbent_agent_id (the previous epoch's champion, "
                "resolved through its owner family) and moves the crown only "
                "when a challenger clears the dethrone band over it. Absent "
                "keeps the historical earliest-lineage walk, in which a senior "
                "claimant inside the band retakes the crown on every read."
            ),
        ),
    ] = None
    crown_incumbent_agent_id: Annotated[
        UUID | None,
        Field(
            default=None,
            exclude_if=lambda value: value is None,
            description=(
                "The incumbent the fold defends when crown_mode is incumbent; "
                "one of entries, or provisional_incumbent when that is served. "
                "Absent whenever crown_mode is absent."
            ),
        ),
    ] = None
    provisional_incumbent: Annotated[
        LedgerEntry | None,
        Field(
            default=None,
            exclude_if=lambda value: value is None,
            description=(
                "Protocol 28. The crown incumbent when the operator's "
                "terminal-review emission gate withholds its exact artifact: it "
                "is deliberately NOT in entries, because it may not be paid, and "
                "is served only on an epoch pin whose crown_mode is incumbent, "
                "with crown_incumbent_agent_id equal to its agent_id. The fold "
                "adds it to the pool as the incumbent, derives champion, tail, "
                "tie pooling and the score-ceiling cohort exactly as for any "
                "entry, then burns every share it allocated to this entry "
                "instead of renormalizing it onto other miners: a held champion "
                "keeps the crown and its slot goes unpaid rather than "
                "reassigned. Absent on every other ledger, which then folds "
                "exactly as protocol 27."
            ),
        ),
    ] = None
    unpaid_fractions: dict[UUID, float] = Field(
        default_factory=dict,
        exclude_if=lambda value: not value,
        description=(
            "Protocol 36 (#2911). The unpaid fraction of each named entry's "
            "paid slot: ``agent_id -> f`` with ``0 < f <= 1``, every key one of "
            "entries. A recipient pays ``share * (1 - f)`` to its hotkey and "
            "burns ``share * f``; crown, rank, tie pooling and the score-ceiling "
            "cohort are unchanged. Served only once every recently-live weight "
            "setter reports v36. Absent or empty folds exactly as protocol 35; "
            "a map the fold cannot use is ignored whole."
        ),
    )

    @field_validator("unpaid_fractions", mode="before")
    @classmethod
    def _an_unusable_map_is_empty(cls, value: Any) -> Any:
        """Drop the whole map before lax coercion can rewrite a malformed one.

        Lax parsing would read ``true`` as ``1.0`` (a whole slot burned) and
        ``"0.5"`` as ``0.5``, and an unparseable key would fail the entire
        ledger. Any of those makes the map unusable as a whole, which folds
        every slot paid in full, as protocol 35 does: the same all-or-nothing
        rule the fold applies to keys and ranges.
        """
        if value is None or not isinstance(value, dict):
            return {}
        for key, fraction in value.items():
            if isinstance(fraction, bool) or not isinstance(fraction, (int, float)):
                return {}
            # The contract is 0 < f <= 1. Checking the raw number also keeps an
            # integer too large for a float from failing the ledger, and a NaN
            # fails the comparison, so it is dropped too.
            if not 0 < fraction <= 1:
                return {}
            # The key is checked with the parser the field itself uses: the
            # stdlib ``UUID(str(key))`` also accepts forms pydantic refuses
            # (misplaced hyphens, a ``uuid:`` prefix), which would pass here and
            # then fail the whole ledger.
            try:
                _UUID_KEY.validate_python(key)
            except ValidationError:
                return {}
        return value

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "generated_at": "2026-06-08T12:00:00Z",
                "burn_share": 0.0,
                "tie_weighting_mode": None,
                "dethrone_band_mode": None,
                "continual_retest_cohort_size": 5,
                "stale": False,
                "age_seconds": 0,
                "entries": [
                    {
                        "miner_hotkey": (
                            "5DhaT8U7LVwnnJNUU8VL1XEipicatoaDVVq7cHo227gogVZm"
                        ),
                        "agent_id": "550e8400-e29b-41d4-a716-446655440000",
                        "composite": 0.82,
                        "n": 114,
                        "first_seen": "2026-06-08T12:00:00Z",
                        "sha256": "deadbeef" * 8,
                        "size_bytes": 524288,
                        "run_id": "run_2026-06-08_abc123",
                        "seed": 8675309,
                        "validator_hotkey": (
                            "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"
                        ),
                        "signature": "ab" * 64,
                        "status": "scored",
                    }
                ],
                "count": 1,
            }
        }
    )


class SubmitScoreResponse(BaseModel):
    """Returned by ``POST /validator/agent/{agent_id}/score``.

    ``status`` is the agent's lifecycle state *after* recording the score:
    ``scored`` once the first score finalizes an ``evaluating`` agent, and
    unchanged (``live``) when a validator re-scores a promoted agent.
    ``accepted`` is ``True`` when the report was persisted; it leaves room
    for a future soft-reject (e.g. a stale report) without changing the
    status code.
    """

    agent_id: Annotated[UUID, Field(description="Echoes the path-param id.")]
    status: Annotated[
        AgentStatus, Field(description="Lifecycle state after recording the score.")
    ]
    accepted: Annotated[
        bool, Field(description="``True`` when the report was recorded.")
    ]

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "agent_id": "550e8400-e29b-41d4-a716-446655440000",
                "status": "scored",
                "accepted": True,
            }
        }
    )


class SubmitTranscriptResponse(BaseModel):
    """Response of ``PUT /validator/agent/{agent_id}/transcript/{run_id}``.

    ``stored`` is ``False`` only when the public bucket is unconfigured (the
    upload was accepted and verified but has nowhere public to land); a digest
    mismatch is a 409, never a silent drop.
    """

    agent_id: Annotated[UUID, Field(description="Echoes the path-param id.")]
    run_id: Annotated[str, Field(description="Echoes the path-param run id.")]
    transcript_sha256: Annotated[
        str,
        Field(description="SHA-256 hex digest of the stored transcript bytes."),
    ]
    stored: Annotated[
        bool,
        Field(
            description=(
                "``True`` when the artifact now exists in the public bucket "
                "(content-addressed at ``transcripts/{sha256}.json``)."
            )
        ),
    ]
