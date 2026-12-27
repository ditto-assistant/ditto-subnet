"""Wire models for generator-competition rounds (the agent x generator matrix).

A round is keyed on the chain's epoch counter: it opens at a subnet epoch
and spans ``epochs_per_round`` epochs, and round indexes continue from the
latest round across a cadence change. Platform commits each
round's secret one round ahead (``commitment``; elected validators publish
it on-chain),
derives the seed from the secret and the block the round opened at, and
freezes the round's generator columns and agent panel. The trusted scorer
generates the round dataset and later scores the matrix; validators run every
panel agent on the dataset (``generator_round_validator``). Derivations and
scoring mirror ``research/dittobench-datagen/challenge/round.go``.

Public views never include the secret, seed, dataset, or case content until a
round is revealed (``privacy_window_rounds`` after it opens).
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ditto.api_models.generator import (
    GeneratorBuildResult,
    GeneratorSeedOutput,
    GeneratorSubmissionSummary,
    PanelCaseResult,
    SubmissionStatus,
)
from ditto.api_models.generator_ledger import (
    GeneratorLedgerEntry,
    GeneratorLedgerResponse,
)
from ditto.api_models.generator_round_validator import round_commitment_payload
from ditto.api_models.name_claim import PublicNameHandle

RoundStatus = Literal[
    "committed", "generating", "running", "scoring", "scored", "skipped", "void"
]
CommitmentPublication = Literal["pending", "published", "failed", "disabled"]
CommitmentPublicationStatus = Literal["claimed", "confirmed", "failed", "expired"]
RoundCaseStatus = Literal[
    "discriminating", "trivial", "unsolved", "duplicate", "insufficient_panel"
]
ChallengerQueueStatus = Literal[
    "challenger", "counted", "in_flight", "owner_has_column", "waiting"
]

REGISTER_DEFAULT_GENERATOR_CONFIRMATION = "REGISTER DEFAULT GENERATOR"
# A starter-kit archive with its vendored datagen is a few hundred KiB, too
# large to inline through an MCP tool argument, so an operator can PUT it to a
# five-minute presigned URL under their own prefix of the private trace bucket
# and register it by key.
DEFAULT_GENERATOR_UPLOAD_PREFIX = "generator-default/v1/"
DEFAULT_GENERATOR_UPLOAD_TTL_SECONDS = 300
DEFAULT_GENERATOR_UPLOAD_CONTENT_TYPE: Literal["application/gzip"] = "application/gzip"
REPUBLISH_COMMITMENT_CONFIRMATION = "REPUBLISH GENERATOR ROUND COMMITMENT"
RELEASE_ROUND_LEASE_CONFIRMATION = "RELEASE GENERATOR ROUND LEASE"

_SHA256 = r"^[0-9a-f]{64}$"
_SS58 = r"^[1-9A-HJ-NP-Za-km-z]{47,48}$"


def void_round_confirmation(round_index: int) -> str:
    return f"VOID GENERATOR ROUND {round_index}"


def onchain_commitment_payload(round_index: int, commitment: str) -> bytes:
    """The bytes an elected validator writes with ``Commitments.set_commitment``."""
    return round_commitment_payload(round_index, commitment).encode("ascii")


class RoundModel(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


# --- public -----------------------------------------------------------------


class GeneratorRoundSchedule(RoundModel):
    """Where the chain is relative to rounds, as last observed by Platform."""

    mode: str
    epochs_per_round: int
    subnet_epoch_index: int | None = None
    current_round: int | None = None
    next_round_epoch: int | None = None
    tempo: int | None = None
    block: int | None = None
    next_epoch_block: int | None = None
    """First block after ``block`` at which the chain steps the epoch."""
    observed_at: datetime | None = None
    last_error: str | None = None


class GeneratorRoundColumnView(RoundModel):
    column_id: str
    submission_id: UUID
    miner_hotkey: str | None
    """``None`` for the public default generator."""
    counted: bool
    public_default: bool
    generated: bool | None = None
    score: float | None = None
    discriminating: int | None = None
    trivial: int | None = None
    unsolved: int | None = None
    duplicate: int | None = None
    frontier: int | None = None
    """Cases no two panel owners solved that the frontier oracle answered and
    no failed audit voided; they earn credit instead of the unsolved penalty
    once the round's frontier lane settles."""
    frontier_state: str | None = None
    """The round's frontier lane (``oracle_pending``, ``audit_pending``,
    ``settled``), or ``None`` when it has none."""
    name: str | None = None
    """The generator's public display name (``None`` when unnamed)."""
    name_handle: PublicNameHandle | None = None
    avatar_url: str | None = None
    version: int | None = None
    grading_bench_version: int | None = None
    """The pack grading policy this column's pack declared (13 for a pack
    that declared none); ``None`` until the column is generated."""


class GeneratorRoundStandingView(RoundModel):
    agent_id: UUID
    rank: int
    pairwise_score: float
    wins: int
    ties: int
    losses: int
    opponents: int
    common_mean: float
    common_cases: int
    reference: bool = False
    agent_name: str | None = None
    agent_version: int | None = None
    miner_hotkey: str | None = None
    avatar_url: str | None = None


class GeneratorRoundSummary(RoundModel):
    round_index: int
    status: RoundStatus
    epochs_per_round: int
    commitment: str
    commitment_publication: CommitmentPublication
    commitment_confirmations: int = 0
    """Validators that confirmed the commitment on chain (see
    ``AdminGeneratorRoundDetail.commitment_publications``)."""
    committed_at: datetime
    open_epoch_index: int | None = None
    open_block: int | None = None
    open_block_hash: str | None = None
    opened_at: datetime | None = None
    column_count: int = 0
    panel_size: int = 0
    """Agents frozen on the panel, including any dropped later."""
    panel_dropped: int = 0
    """Panel agents dropped while the round ran (banned, held, or otherwise
    no longer runnable); they are never leased or scored in the round."""
    results: int = 0
    answered_results: int = 0
    """Results from seated panel agents that answered at least one case. A
    round closes void (``insufficient_answered_results``) with fewer than
    ``min_panel``: a run that faulted every case counts as not reported."""
    closed_at: datetime | None = None
    scored_at: datetime | None = None
    void_reason: str | None = None
    skip_reason: str | None = None
    """``skipped_unchanged`` for a ``skipped`` round: its columns, panel, bench
    version, column size and score params matched the last scored round, so
    it ran no generation or panel inference."""
    carried_from_round: int | None = None
    """The scored round a ``skipped`` round carries forward: the ledger keeps
    paying that round's column scores and dates them from this skip."""
    revealed_at: datetime | None = None
    secret_hex: str | None = None
    """Revealed secret; ``RoundCommitment(round, secret)`` must equal
    ``commitment`` and ``RoundSeed(round, secret, open_block_hash)`` the seed."""
    seed: str | None = None
    dataset_sha256: str | None = None


class GeneratorRoundDetail(RoundModel):
    summary: GeneratorRoundSummary
    columns: list[GeneratorRoundColumnView]
    standings: list[GeneratorRoundStandingView]


class GeneratorRoundListResponse(RoundModel):
    schedule: GeneratorRoundSchedule
    rounds: list[GeneratorRoundSummary]


# --- public board and submission detail ----------------------------------------


class GeneratorRoundPoint(RoundModel):
    """One scored round column a hotkey's generator held."""

    round_index: int
    submission_id: UUID
    score: float
    rank: int
    """Position among the round's scored columns (1 = best score)."""
    columns: int
    scored_at: datetime | None = None


class PublicGeneratorBoardEntry(GeneratorLedgerEntry):
    """A ledger entry with the public identity and recent form the dashboard
    shows. Validators read the plain ledger (``/scoring/generator-ledger``)."""

    name: str | None = None
    name_handle: PublicNameHandle | None = None
    avatar_url: str | None = None
    version: int | None = None
    status: SubmissionStatus | None = None
    qualified_at: datetime | None = None
    rounds_in_window: int = 0
    """Scored rounds in the freshness window where this hotkey held a column."""
    recent: list[GeneratorRoundPoint] = Field(default_factory=list)
    """The hotkey's latest scored columns in the window, oldest first (at
    most ``PUBLIC_BOARD_RECENT_ROUNDS``)."""


class PublicGeneratorBoardResponse(GeneratorLedgerResponse):
    entries: list[PublicGeneratorBoardEntry] = Field(  # type: ignore[assignment]
        default_factory=list
    )


class GeneratorSubmissionRoundView(RoundModel):
    """One scored round a generator held a column in."""

    round_index: int
    scored_at: datetime | None
    column_id: str
    counted: bool
    score: float
    rank: int
    columns: int
    discriminating: int
    trivial: int
    unsolved: int
    duplicate: int
    panel_size: int
    grading_bench_version: int | None = None
    """The pack grading policy the column's pack declared (13 when none)."""
    frontier: int = 0
    """Oracle-attested cases scored as frontier (after the round settled)."""


class PublicGeneratorSubmissionDetail(RoundModel):
    """Everything public about one generator: identity, lifecycle, the
    hotkey's other versions, and its round-by-round results. Never source,
    seeds, or case content."""

    submission: GeneratorSubmissionSummary
    versions: list[GeneratorSubmissionSummary]
    """The hotkey's generators, newest first (this one included)."""
    rounds: list[GeneratorSubmissionRoundView]
    """Scored rounds with a column for this generator, newest first."""


class PublicGeneratorChallengerQueueEntry(RoundModel):
    """Public view of one never-scored qualified generator in the challenger queue."""

    queue_position: int | None
    """1-based pick order; ``None`` while its column in an earlier round is in
    flight (that round is already measuring it)."""
    submission_id: UUID
    miner_hotkey: str
    name: str | None = None
    name_handle: PublicNameHandle | None = None
    avatar_url: str | None = None
    version: int | None = None
    qualified_at: datetime | None = None
    family_position: int
    """Measured family members plus the family's members ahead of this one."""
    age_steps: int = 0
    """Wait-time aging steps earned (one per ``aging_interval_hours`` behind
    the newest waiting submission); ``0`` while in flight."""
    effective_position: int | None = None
    """``family_position - age_steps`` while waiting; ``None`` while in flight."""
    status: ChallengerQueueStatus
    """What a round opened now would do with it: ``challenger`` or ``counted``,
    ``in_flight`` (see ``in_flight_round``), ``owner_has_column``, or ``waiting``."""
    in_flight_round: int | None = None
    estimated_wait_rounds: int | None = None
    """Estimated rounds after the next opening before this submission is seated
    (``0`` when already seated as ``counted`` or ``challenger`` in the next
    round; ``None`` when ``in_flight``, ``owner_has_column``, no challenger
    slots are available, or rounds are paused, see ``rounds_paused_reason``)."""
    estimated_wait_hours: float | None = None
    """Estimated wall-clock hours corresponding to ``estimated_wait_rounds``
    under the current round cadence."""


class PublicGeneratorChallengerQueueResponse(RoundModel):
    """Public challenger queue order and round cadence for never-scored generators."""

    schedule: GeneratorRoundSchedule
    challenger_columns: int
    """Minimum challenger columns seated per round when waiting generators exist."""
    aging_interval_hours: int
    """Hours behind the newest waiting submission required to earn one aging step."""
    waiting_count: int
    """Total never-scored qualified generators currently waiting in the queue."""
    in_flight_count: int
    """Total never-scored qualified generators currently being measured in a round."""
    awaiting_qualification: int
    """Active generator submissions still waiting to qualify."""
    incumbent_upgrade_count: int = 0
    """Pending direct single-hop replacements of recently scored top-N
    incumbents competing for challenger slots."""
    estimated_rounds_per_day: float = 0.0
    """Expected rounds per 24 hours from ``epochs_per_round``, subnet tempo,
    and 12-second block time. ``0`` while rounds are paused."""
    rounds_paused_reason: str | None = None
    """Set while no new round will open (e.g.
    ``single_pass_generator_gate_active`` or ``mode_off``). The queue order is
    kept, but there is no next round to estimate a wait against."""
    entries: list[PublicGeneratorChallengerQueueEntry] = Field(default_factory=list)
    generated_at: datetime


# --- admin ------------------------------------------------------------------


class GeneratorRoundAttemptView(RoundModel):
    agent_id: UUID
    validator_hotkey: str
    ticket_deadline: datetime
    slot_id: str
    status: Literal["leased", "completed", "failed"]
    detail: str | None
    issued_at: datetime
    finished_at: datetime | None
    column_id: str | None = None
    """Set on a single pass's frontier oracle run: the column it answers."""


class GeneratorRoundResultView(RoundModel):
    agent_id: UUID
    validator_hotkey: str
    run_id: str
    answered: int
    faulted: int
    mean_score: float | None
    recorded_at: datetime
    excluded_reason: str | None = None
    """Why this result does not count toward the round: its agent was
    dropped from the panel, or it faulted every case."""


class GeneratorRoundCommitmentPublicationView(RoundModel):
    """One elected validator's on-chain publication of a round commitment.

    ``expired`` is a claim whose validator never reported before
    ``claim_expires_at``; it no longer holds an election place.
    """

    validator_hotkey: str
    status: CommitmentPublicationStatus
    claimed_at: datetime
    claim_expires_at: datetime
    reported_at: datetime | None = None
    block_number: int | None = None
    extrinsic_hash: str | None = None
    detail: str | None = None


class GeneratorRoundPanelSlot(RoundModel):
    agent_id: UUID
    owner_key: str
    miner_hotkey: str | None = None
    champion: bool = False
    reference: bool = False
    dropped_reason: str | None = None
    """Set when the agent became ineligible while the round ran. The panel
    stays frozen (nobody takes the seat); the agent is no longer leased and
    its result, if any, is excluded from scoring."""
    dropped_at: datetime | None = None
    replacement: bool = False
    """Took a dropped agent's seat mid-batch. Single passes only: a round
    never refills a seat."""


class GeneratorRoundSkippedAgent(RoundModel):
    """A ranked owner passed over when the panel froze: its agent could not
    run, so the next eligible owner took the seat."""

    agent_id: UUID
    owner_key: str
    miner_hotkey: str | None = None
    reason: str


class GeneratorRoundColumnSlot(RoundModel):
    column_id: str
    submission_id: UUID
    miner_hotkey: str
    owner_key: str
    source_sha256: str
    counted: bool
    public_default: bool = False


class AdminGeneratorRoundDetail(RoundModel):
    """Operator view of a round. The seed is shown once the round closed."""

    summary: GeneratorRoundSummary
    settings_revision: int | None
    cases_per_column: int | None
    bench_version: int | None = None
    """The bench contract the round runs at, frozen when it opened (null before
    it opened, or for a round voided at opening). Rounds opened before rounds
    recorded a version ran at 13; the column is backfilled for them."""
    seed: str | None
    columns: list[GeneratorRoundColumnSlot]
    panel: list[GeneratorRoundPanelSlot]
    generation: dict | None
    column_case_counts: dict[str, int]
    dataset_bytes: int | None
    lease_id: UUID | None
    lease_expires_at: datetime | None
    lease_attempts: int
    commitment_published_at: datetime | None
    commitment_error: str | None
    commitment_publishers_target: int = 0
    """Confirmed validator publications a round collects before it stops asking."""
    commitment_publications: list[GeneratorRoundCommitmentPublicationView] = Field(
        default_factory=list
    )
    """Every validator claim and report, in the round's publisher order."""
    commitment_elected: list[str] = Field(default_factory=list)
    """Validators elected to publish right now (a pending, committed round)."""
    attempts: list[GeneratorRoundAttemptView]
    results: list[GeneratorRoundResultView]
    pending_agents: list[UUID]
    skipped_panel_agents: list[GeneratorRoundSkippedAgent] = Field(default_factory=list)
    """Ranked owners skipped as ineligible when the panel froze."""
    score: dict | None
    scorer_version: str | None
    standings: list[GeneratorRoundStandingView]
    columns_scored: list[GeneratorRoundColumnView]
    frontier: GeneratorFrontierView | None = None
    """The scored round's frontier lane (oracle, audits, applied credit), or
    null when it had no frontier candidates."""


class AdminGeneratorRoundListResponse(RoundModel):
    schedule: GeneratorRoundSchedule
    rounds: list[GeneratorRoundSummary]
    counts_by_status: dict[str, int]


class AdminGeneratorRoundActionRequest(BaseModel):
    """An audited operator action on one round, guarded by its status."""

    model_config = ConfigDict(extra="ignore", strict=True)

    expected_status: RoundStatus
    reason: Annotated[str, Field(min_length=8)]
    actor: Annotated[str, Field(min_length=1, max_length=120)] = "admin_api"
    confirmation: str


class AdminGeneratorRoundLeaseReleaseRequest(BaseModel):
    """Release one stuck round panel lease so another validator can take it."""

    model_config = ConfigDict(extra="ignore")

    agent_id: UUID
    validator_hotkey: Annotated[str, Field(pattern=_SS58)]
    reason: Annotated[str, Field(min_length=8)]
    actor: Annotated[str, Field(min_length=1, max_length=120)] = "admin_api"
    confirmation: str


class AdminDefaultGeneratorRequest(BaseModel):
    """Register (or replace) the public default generator's source."""

    model_config = ConfigDict(extra="ignore", strict=True)

    miner_hotkey: Annotated[str, Field(pattern=_SS58)]
    """The hotkey the default generator's packs echo; any operator hotkey."""
    source_sha256: Annotated[str, Field(pattern=_SHA256)]
    source_base64: Annotated[str, Field(min_length=4, max_length=5_600_000)] | None = (
        None
    )
    upload_key: Annotated[str, Field(min_length=1, max_length=512)] | None = None
    """A key from ``POST /default-generator/upload-url``, instead of inline bytes."""
    reason: Annotated[str, Field(min_length=8)]
    actor: Annotated[str, Field(min_length=1, max_length=120)] = "admin_api"
    confirmation: str

    @model_validator(mode="after")
    def _one_source(self) -> AdminDefaultGeneratorRequest:
        if (self.source_base64 is None) == (self.upload_key is None):
            raise ValueError("provide exactly one of source_base64 or upload_key")
        return self


class AdminDefaultGeneratorUploadResponse(RoundModel):
    """A presigned PUT for one default-generator source archive."""

    bucket: str
    key: str
    url: str
    method: Literal["PUT"] = "PUT"
    content_type: str
    expires_in: int
    max_bytes: int


class AdminDefaultGeneratorResponse(RoundModel):
    submission_id: UUID
    source_sha256: str
    tree_sha256: str
    status: SubmissionStatus
    superseded: list[UUID] = Field(default_factory=list)


class GeneratorRoundBenchContractPreview(RoundModel):
    """The bench contract a round opened now would freeze, and why."""

    active_version: int
    bench_version: int | None
    """``None`` when no validator can run any round contract (void)."""
    reason: str | None = None
    round_contracts: list[int]
    """``GENERATOR_ROUND_BENCH_VERSIONS``: the pack grading policies."""
    capable_validators: dict[str, int]
    """Validators that could run a round of this column size, per contract."""
    previous_version: int | None = None
    """The version the newest opened round froze. Rounds switch to a newer
    version only with ``min_round_validators`` capable validators."""
    min_round_validators: int | None = None
    scorer_grading_versions: list[int] | None = None
    """The pack grading policies the live generator scorer grades (its
    advertised list, or v13 only when it advertised none)."""


class GeneratorChallengerQueueEntry(RoundModel):
    """One never-scored qualified miner generator in the challenger queue.

    The public default generator is never in the queue: it only fills counted
    columns no miner generator can fill.
    """

    queue_position: int | None
    """1-based pick order; ``None`` while its column in an earlier round is in
    flight (that round is already measuring it)."""
    submission_id: UUID
    miner_hotkey: str
    owner_key: str
    module: str
    file_count: int
    size_bytes: int
    qualified_at: datetime | None
    family: str
    """The template family (one owner key, plus builds of one template under
    other owners): the submission id of its earliest-qualified member."""
    family_size: int
    family_measured: int
    """Family members already scored or holding a column in a round in
    flight."""
    family_position: int
    """Measured family members plus the family's members ahead of this one;
    the queue orders by this first."""
    novelty: float | None = None
    """Share of its probe cases (case fingerprints on the epoch's shared probe
    seed) that no measured generator and no generator ahead of it emitted;
    within a family position the queue orders by this after the pre-screen
    result. ``None`` while it is in flight."""
    prescreen_index: int | None = None
    """Its latest pre-screen batch, if any (``list_generator_prescreens``)."""
    prescreen_score: float | None = None
    """Its column score there once the batch scored. Within a family position
    a positive score goes first (best first), then the unscreened, then a
    zero."""
    status: ChallengerQueueStatus
    """What a round opened now would do with it: a ``challenger`` or
    ``counted`` column, skip it while ``in_flight``, skip it because its owner
    already holds a column (``owner_has_column``), or leave it ``waiting``."""
    column_id: str | None = None
    in_flight_round: int | None = None


class AdminGeneratorRoundPreview(RoundModel):
    """What a round opened now would freeze, and anything blocking it."""

    schedule: GeneratorRoundSchedule
    columns: list[GeneratorRoundColumnSlot]
    panel: list[GeneratorRoundPanelSlot]
    qualified_generators: int
    awaiting_qualification: int
    blockers: list[str]
    skipped_panel_agents: list[GeneratorRoundSkippedAgent] = Field(default_factory=list)
    bench_contract: GeneratorRoundBenchContractPreview | None = None
    challenger_queue: list[GeneratorChallengerQueueEntry] = Field(default_factory=list)
    """Every never-scored qualified miner generator in pick order, with what
    a round opened now would do with it."""


PrescreenKind = Literal["prescreen", "single_pass"]
PrescreenStatus = Literal["generating", "running", "scoring", "scored", "void"]


class GeneratorPrescreenView(RoundModel):
    """One pre-screen batch (``ditto.api_server.generator_prescreens``): a few
    never-scored generators on a small panel, never paid, only ordering the
    challenger queue."""

    prescreen_index: int
    """At or above ``PRESCREEN_INDEX_BASE`` (2**40), apart from round indexes."""
    kind: PrescreenKind = "prescreen"
    """``single_pass`` for a batch that writes first scores
    (``get_generator_single_pass``)."""
    status: PrescreenStatus
    opened_at: datetime
    expires_at: datetime
    """A batch not scored by then is void and its generators re-queued."""
    closed_at: datetime | None = None
    settings_revision: int
    cases_per_column: int
    bench_version: int
    columns: list[GeneratorRoundColumnSlot]
    panel: list[GeneratorRoundPanelSlot]
    dataset_sha256: str | None = None
    lease_attempts: int = 0
    void_reason: str | None = None


class AdminGeneratorPrescreenListResponse(RoundModel):
    prescreens: list[GeneratorPrescreenView]
    counts_by_status: dict[str, int]


class GeneratorSinglePassWaiting(RoundModel):
    """One generator waiting for its single pass, in scoring order."""

    submission_id: UUID
    miner_hotkey: str
    owner_key: str
    paid: bool
    submitted_at: datetime
    attempts: int
    """Batches that failed to measure it through no fault of its own."""
    retry_at: datetime | None
    exhausted: bool
    """Out of attempts: raise ``single_pass_max_attempts`` to requeue it."""
    second_pass: bool = False
    """Its first pass was a close call, and this is its second and last."""
    panel_owner: bool = False
    """Its owner holds a panel seat, so it runs alone on a panel without them.
    That needs one more ranked agent that can run than ``panel_size``."""


class GeneratorSinglePassMeasured(RoundModel):
    """One pass behind a generator's score, and its oracle check."""

    batch_index: int
    column_id: str
    independent_agents: int
    """Panel agents of other owners that measured it."""
    panel_score: float
    """Before any oracle answer."""
    score: float
    """With the oracle's attested cases credited."""
    ceiling: float
    """If every unanswered case were attested too, and every answer that is not
    believed yet."""
    unsolved: int
    attested: int
    unanswered: int
    oracle: str | None
    """The oracle behind ``attested`` and ``failed``: ``builtin-v<n>``. Null
    before its first run."""
    failed: int
    """Unsolved cases the oracle answered wrongly."""
    oracle_unbelieved: bool
    """The oracle answered many cases and solved none, so its answers fail
    nothing until an operator rules on them (``oracle-ruling``)."""
    retired_oracles: list[str]
    """Oracles whose stored answers no longer count, and were or will be asked
    again."""
    oracle_runs: int
    oracle_running: bool
    oracle_retry_at: datetime | None
    oracle_held: str | None
    """Why its oracle check waits for an operator; it is never a fail."""


class GeneratorSinglePassCheck(RoundModel):
    """A recorded score that is not a ``round_score``, and what it needs."""

    submission_id: UUID
    miner_hotkey: str
    step: Literal["rerun", "oracle", "second_pass", "final"]
    """``rerun``: fewer than a full panel of other owners measured it.
    ``oracle``: its unsolved cases decide it. ``second_pass``: a close call.
    ``final``: nothing; ``enforce`` applies it."""
    score: float
    ceiling: float
    passes: list[GeneratorSinglePassMeasured]


class AdminGeneratorSinglePassStatus(RoundModel):
    """The single-pass scorer: its switches, queue and batches
    (``ditto.api_server.generator_single_pass``)."""

    mode: Literal["off", "shadow", "enforce"]
    single_pass_generator_gate: bool
    blockers: list[str]
    """Why no batch can open now. Empty with a queue means the next tick
    opens one."""
    frontier_oracle: Literal["off", "builtin"]
    oracle_validators: int
    """Online validators whose scorer has the oracle Platform counts. At zero
    an ``oracle`` check waits."""
    cases_per_generator: int
    panel_size: int
    generators_per_batch: int
    waiting: list[GeneratorSinglePassWaiting]
    floor: float
    """``generator_gate_discrimination_floor``, which every check compares to."""
    checks: list[GeneratorSinglePassCheck] = Field(default_factory=list)
    """Every recorded score not applied yet. Only ``final`` ones ever are."""
    recorded: int
    """Generators a pass has scored. One waiting for a second pass is in
    ``waiting`` instead."""
    unapplied: int
    """Of those, how many still have no ``round_score``: all of them in
    ``shadow``, and in ``enforce`` only held, superseded or rejected ones."""
    failed_in_shadow: list[UUID] = Field(default_factory=list)
    """Active generators whose own build or pack failed in a batch that did not
    reject them. They have no score and are not in ``waiting``. ``enforce``
    runs each once more on a fresh seed; failing again rejects it."""
    batches: list[GeneratorPrescreenView]


class GeneratorSinglePassFamily(RoundModel):
    """One case family a generator emitted on its pass seed.

    ``family`` is the generator's own ``question_type`` label. Its presence
    proves the code behind it ran; its wording is the miner's claim."""

    family: str
    cases: int
    credit: float
    """Its share of the pack's raw credit."""
    discriminating: int
    trivial: int
    unsolved: int
    duplicate: int
    insufficient_panel: int


class GeneratorSinglePassColumn(RoundModel):
    column_id: str
    submission_id: UUID
    miner_hotkey: str
    source_sha256: str
    generated: bool | None
    """Whether its pack was valid; null until the scorer reports."""
    generation_error: str | None
    status: str | None
    """``scored``, ``insufficient_panel`` for a pack left unmeasured, or
    ``generation_failed``; only ``scored`` has a score."""
    independent_agents: int
    """Seated panel agents of other owners. The generator owner's own agent
    never counts."""
    score: float | None
    """This pass alone, with the oracle's attested cases credited."""
    frontier_ceiling: float | None
    """The score if every unsolved case the oracle has not answered were
    attested. Only a score below the floor with a ceiling at or above it needs
    the oracle."""
    round_score: float | None
    """The generator's live first score now."""
    families: list[GeneratorSinglePassFamily]


class AdminGeneratorSinglePassDetail(RoundModel):
    """The evidence behind one batch's scores."""

    batch: GeneratorPrescreenView
    seed: str | None
    """Shown once the batch is closed; it is never used again."""
    score_params: dict[str, float | int]
    columns: list[GeneratorSinglePassColumn]
    attempts: list[GeneratorRoundAttemptView]
    results: list[GeneratorRoundResultView]
    panel_cost_usd: float
    """Metered inference of every panel run so far, failed ones included."""
    oracle_cost_usd: float = 0.0
    """The same for the oracle runs on this batch's unsolved cases."""


class GeneratorRoundSkipView(RoundModel):
    """One round skipped because it would only repeat the last scored round."""

    round_index: int
    reason: str
    """Always ``skipped_unchanged``."""
    carried_from_round: int | None
    """The scored round whose column scores the ledger keeps paying."""
    skipped_at: datetime | None


class GeneratorRoundLoopStatus(RoundModel):
    """The round driver's last tick, for diagnosing a stalled lane."""

    last_tick_at: datetime | None
    last_success_at: datetime | None
    last_error: str | None
    last_actions: list[str]
    ticks: int
    last_skip_reason: str | None = None
    """Why the last tick skipped opening/committing new legacy rounds, if any
    (e.g. ``mode_off`` or ``single_pass_generator_gate_active``)."""


# --- scorer -----------------------------------------------------------------


class RoundSourceColumn(RoundModel):
    column_id: str
    submission_id: UUID
    miner_hotkey: str
    source_sha256: str
    source_base64: str


class RoundCaseRef(RoundModel):
    case_id: str
    fingerprint: str


class RoundMatrixColumn(RoundModel):
    column_id: str
    owner_key: str
    counted: bool
    cases: list[RoundCaseRef]


class RoundMatrixAgent(RoundModel):
    agent_id: str
    owner_key: str
    reference: bool = False
    champion: bool = False
    results: list[PanelCaseResult]


class RoundMatrix(RoundModel):
    """Mirror of ``challenge.RoundInput``."""

    columns: list[RoundMatrixColumn]
    agents: list[RoundMatrixAgent]
    claimed_fingerprints: list[str] = Field(default_factory=list)


class GeneratorRoundWork(RoundModel):
    kind: Literal["generate", "score"]
    lease_id: UUID
    round_index: int
    lease_expires_at: datetime
    seed: str | None = None
    cases_per_column: int | None = None
    columns: list[RoundSourceColumn] | None = None
    # The round's frozen bench contract: each column's request accepts every
    # pack grading policy through it.
    bench_version: int | None = None
    params: dict | None = None
    matrix: RoundMatrix | None = None


class GeneratorRoundWorkResponse(RoundModel):
    work: GeneratorRoundWork | None = None


class RoundColumnResult(RoundModel):
    column_id: str
    submission_id: UUID
    ok: bool = False
    build: GeneratorBuildResult = Field(default_factory=GeneratorBuildResult)
    seed: GeneratorSeedOutput | None = None
    error: Annotated[str | None, Field(max_length=8192)] = None


class GeneratorRoundGenerateResult(RoundModel):
    lease_id: UUID
    round_index: int
    scorer_version: Annotated[str, Field(min_length=1, max_length=64)]
    sandbox: Annotated[str, Field(max_length=32)] = ""
    columns: list[RoundColumnResult]
    dataset_sha256: Annotated[str, Field(pattern=_SHA256)] | None = None
    dataset_base64: Annotated[str | None, Field(max_length=45_000_000)] = None


class RoundCaseVerdict(RoundModel):
    """Mirror of ``challenge.CaseVerdict``."""

    case_id: str
    fingerprint: str
    status: RoundCaseStatus
    panel_size: int
    solvers: int
    solver_owners: int
    mean_score: float
    champion_failed: bool
    credit: float


class RoundPackScore(RoundModel):
    """Mirror of ``challenge.PackScore``."""

    status: str
    score: float
    raw_credit: float
    discriminating: int
    trivial: int
    unsolved: int
    duplicate: int
    unsolved_rate: float
    cases: list[RoundCaseVerdict]


class RoundColumnScore(RoundModel):
    column_id: str
    pack: RoundPackScore


class RoundAgentStanding(RoundModel):
    """Mirror of ``challenge.AgentStanding``."""

    agent_id: str
    rank: int
    pairwise_score: float
    wins: int
    ties: int
    losses: int
    opponents: int
    common_mean: float
    common_cases: int


class RoundScore(RoundModel):
    columns: list[RoundColumnScore]
    agents: list[RoundAgentStanding]


class GeneratorRoundScoreResult(RoundModel):
    lease_id: UUID
    round_index: int
    scorer_version: Annotated[str, Field(min_length=1, max_length=64)]
    score: RoundScore


class GeneratorRoundAck(RoundModel):
    round_index: int
    status: RoundStatus


# --- frontier cases (generator_frontier) -------------------------------------

FrontierState = Literal["oracle_pending", "audit_pending", "settled"]
FrontierAuditStatus = Literal["pending", "passed", "failed"]


def frontier_audit_confirmation(round_index: int, column_id: str, valid: bool) -> str:
    """The exact confirmation an operator types to rule one frontier audit."""
    verdict = "VALID" if valid else "INVALID"
    return f"RULE FRONTIER AUDIT {round_index} {column_id} {verdict}"


def oracle_ruling_confirmation(batch_index: int, column_id: str, ruling: str) -> str:
    """The exact confirmation an operator types to rule on a single pass's
    oracle answers."""
    return f"RULE ORACLE {batch_index} {column_id} {ruling.upper()}"


def frontier_settle_confirmation(round_index: int) -> str:
    """The exact confirmation an operator types to settle a round's frontier."""
    return f"SETTLE GENERATOR FRONTIER {round_index}"


def frontier_rerun_confirmation(round_index: int) -> str:
    """The exact confirmation an operator types to re-run a round's frontier oracle."""
    return f"RERUN GENERATOR FRONTIER {round_index}"


def frontier_replace_settled_confirmation(round_index: int) -> str:
    """The exact confirmation an operator types to replace a settled round's
    frontier oracle."""
    return f"REPLACE SETTLED GENERATOR FRONTIER {round_index}"


class GeneratorFrontierOracleView(RoundModel):
    """The oracle run's outcome on a round's frontier candidates."""

    validator_hotkey: str
    run_id: str
    recorded_at: datetime
    passed: int
    """Candidates the oracle answered at or above ``solve_threshold``."""
    failed: int
    faulted: int
    results: list[dict]
    """Per-case ``{case_id, score, fault}`` exactly as the validator signed."""


class GeneratorFrontierAuditView(RoundModel):
    """One column's sampled operator audit of its oracle-attested cases."""

    round_index: int
    column_id: str
    submission_id: UUID | None
    miner_hotkey: str | None
    status: FrontierAuditStatus
    sample: list[str]
    """Round case ids drawn with ``challenge.FrontierAuditSample`` from the
    secret round seed."""
    attested_cases: int
    invalid_case_ids: list[str] = Field(default_factory=list)
    reason: str | None = None
    actor: str | None = None
    ruled_at: datetime | None = None
    audit_deadline: datetime | None = None
    """When the round's attestations apply anyway if still unruled."""


class GeneratorFrontierView(RoundModel):
    """A scored round's frontier lane: candidates, oracle, audits, outcome."""

    round_index: int
    state: FrontierState
    oracle_agent_id: UUID
    oracle_name: str
    """``builtin-v<n>``, or ``uploaded agent <id>`` for a lane from before the
    oracle was built in."""
    oracle_current: bool
    """Platform counts this oracle's answers. False holds an open lane and
    marks a settled one ``retired_oracle``; re-run either."""
    oracle_model: str | None = None
    frontier_weight: float
    audit_cases: int
    candidates: list[str]
    """Round case ids the panel left unsolved on miner columns."""
    oracle_attempts: int
    oracle_deadline: datetime | None
    """When the round stops leasing and holds for operator action if the oracle
    never reports (while ``oracle_pending``)."""
    oracle: GeneratorFrontierOracleView | None
    attested: dict[str, list[str]]
    audits: list[GeneratorFrontierAuditView]
    applied: dict[str, list[str]] | None = None
    """Case ids that became ``frontier`` per column, once settled."""
    column_scores: dict[str, float]
    """Current column scores (frontier credit included once settled)."""
    base_column_scores: dict[str, float] | None = None
    """Column scores before frontier credit, once settled."""
    created_at: datetime
    settled_at: datetime | None = None
    settle_reason: str | None = None
    hold_reason: str | None = None
    """Why auto-settlement is holding this lane for operator action (oracle
    timeout/exhaustion, a retired oracle, zero oracle attestations overall or on
    a column with many cases, or a skipped audit stage)."""


class GeneratorFrontierAuditListResponse(RoundModel):
    audits: list[GeneratorFrontierAuditView]
    count: int
    """Every audit matching the filter (the queue total)."""
    returned: int
    """Audits in this page."""
    limit: int
    offset: int
    has_more: bool
    """Another page exists past ``offset + returned``."""


class GeneratorFrontierMemoryPair(RoundModel):
    pair_id: str
    timestamp: str
    wave: int
    prompt: str
    response: str


class GeneratorFrontierCaseView(RoundModel):
    """One audited case as the generator wrote it, with its evidence, the
    panel's and the oracle's outcomes, and the user's visible memory."""

    case_id: str
    question: str
    expected_answer: str
    answer_kind: str | None = None
    answer_items: list[str] = Field(default_factory=list)
    accept_any: list[str] = Field(default_factory=list)
    distractor_answers: list[str] = Field(default_factory=list)
    forbidden_answer: str | None = None
    dump_guard: list[str] = Field(default_factory=list)
    user_id: str = ""
    run_after_wave: int = 0
    evidence: list[GeneratorFrontierMemoryPair]
    """The pairs the case cites as evidence."""
    visible_pairs: int
    """Pairs the case's user holds at or before ``run_after_wave``."""
    memory_matches: list[GeneratorFrontierMemoryPair]
    """Visible pairs containing the ``q`` search text (or every visible pair,
    capped, when no search is given): check for a contradicting fact."""
    memory_truncated: bool = False
    panel_mean_score: float | None = None
    panel_solvers: int | None = None
    panel_size: int | None = None
    oracle_score: float | None = None
    oracle_fault: bool | None = None


class GeneratorFrontierAuditDetail(RoundModel):
    audit: GeneratorFrontierAuditView
    cases: list[GeneratorFrontierCaseView]


class GeneratorFrontierAuditRuling(BaseModel):
    """An operator's ruling on one frontier audit sample."""

    model_config = ConfigDict(extra="ignore", strict=True)

    valid: bool
    """True: every sampled case is a fair, unambiguous memory question with a
    correct gold answer. False: name the invalid ones."""
    invalid_case_ids: list[str] = Field(default_factory=list)
    reason: Annotated[str, Field(min_length=8)]
    actor: Annotated[str, Field(min_length=1, max_length=120)] = "admin_api"
    confirmation: str
    """``RULE FRONTIER AUDIT {round} {column} VALID|INVALID``."""


class GeneratorSinglePassOracleRuling(BaseModel):
    """An operator's ruling on the oracle's answers for one single pass."""

    model_config = ConfigDict(extra="ignore", strict=True)

    ruling: Literal["accept", "rerun"]
    """``accept`` believes an oracle that solved none of many cases, so its
    answers may fail the generator. ``rerun`` drops every answer and asks
    again."""
    reason: Annotated[str, Field(min_length=8)]
    actor: Annotated[str, Field(min_length=1, max_length=120)] = "admin_api"
    confirmation: str


class GeneratorFrontierSettleRequest(BaseModel):
    """Settle a round's frontier lane now, applying what has survived."""

    model_config = ConfigDict(extra="ignore", strict=True)

    reason: Annotated[str, Field(min_length=8)]
    actor: Annotated[str, Field(min_length=1, max_length=120)] = "admin_api"
    confirmation: str
    """``SETTLE GENERATOR FRONTIER {round}``."""


class GeneratorFrontierRerunRequest(BaseModel):
    """Re-run a held or zero-credit settled round's frontier oracle through the
    normal oracle -> audit -> settle lifecycle, or replace a settled
    nonzero-credit round when ``replace_settled`` is explicitly set."""

    model_config = ConfigDict(extra="ignore", strict=True)

    reason: Annotated[str, Field(min_length=8)]
    actor: Annotated[str, Field(min_length=1, max_length=120)] = "admin_api"
    confirmation: str
    """``RERUN GENERATOR FRONTIER {round}``, or
    ``REPLACE SETTLED GENERATOR FRONTIER {round}`` when ``replace_settled`` is true."""
    replace_settled: bool = False
    """Explicit opt-in to revert a settled nonzero-credit round back to its
    pre-frontier ``base_columns`` snapshot before re-running the oracle."""


FRONTIER_RESELECT_CONFIRMATION = "RESELECT FRONTIER AFFECTED DATASETS"
MAX_FRONTIER_RESELECT_DATASETS = 20
DEFAULT_FRONTIER_RESELECT_DATASETS = 5

FrontierAffectedReason = Literal[
    "frontier_held",
    "zero_credit_settled",
    "retired_oracle",
    "no_frontier_lane",
]
FrontierReselectDisposition = Literal[
    "ready",
    "reselected",
    "capped",
    "stale_guard",
    "in_counted_top_n",
    "already_queued",
    "in_flight",
    "owner_in_counted_top_n",
    "owner_in_flight",
    "owner_has_pending_submission",
    "owner_already_selected",
    "round_not_scored",
    "outside_round_window",
    "no_unsolved_cases",
    "audit_failed",
    "round_frontier_not_broken",
    "not_eligible_submission",
]


class GeneratorFrontierAffectedDatasetView(RoundModel):
    """One non-top-N generator dataset evaluated for broken-oracle recovery."""

    submission_id: UUID
    last_round_index: int | None = None
    column_id: str | None = None
    current_round_score: float | None = None
    unsolved_cases: int = 0
    column_cases: int = 0
    unsolved_rate: float | None = None
    frontier_state: FrontierState | None = None
    frontier_hold_reason: str | None = None
    frontier_settle_reason: str | None = None
    affected_reason: FrontierAffectedReason | None = None
    frontier_rerun_available: bool = False
    disposition: FrontierReselectDisposition
    detail: str | None = None


class GeneratorFrontierAffectedReport(RoundModel):
    """Dry-run or executed report of datasets excluded during a broken-oracle window."""

    dry_run: bool
    counted_columns: int
    challenger_columns: int
    top_n_cutoff_score: float | None = None
    max_datasets: int
    min_round_index: int | None = None
    max_round_index: int | None = None
    include_no_frontier_lane: bool = False
    blockers: list[str] = Field(default_factory=list)
    affected_count: int = 0
    eligible_count: int = 0
    selected_count: int = 0
    capped_count: int = 0
    items: list[GeneratorFrontierAffectedDatasetView] = Field(default_factory=list)


class GeneratorFrontierReselectRequest(BaseModel):
    """Dry-run or bounded re-selection of datasets penalized by a broken oracle.

    ``dry_run`` defaults to ``True``: without an explicit ``false`` and the
    exact confirmation phrase, nothing is modified and only the report is
    returned.
    """

    model_config = ConfigDict(extra="ignore", strict=True)

    dry_run: bool = True
    max_datasets: Annotated[int, Field(ge=1, le=MAX_FRONTIER_RESELECT_DATASETS)] = (
        DEFAULT_FRONTIER_RESELECT_DATASETS
    )
    min_round_index: Annotated[int, Field(ge=0)] | None = None
    max_round_index: Annotated[int, Field(ge=0)] | None = None
    include_no_frontier_lane: bool = False
    submission_ids: (
        Annotated[
            list[Annotated[UUID, Field(strict=False)]],
            Field(min_length=1, max_length=50),
        ]
        | None
    ) = None
    reason: Annotated[str, Field(min_length=8)]
    actor: Annotated[str, Field(min_length=1, max_length=120)] = "admin_api"
    confirmation: str | None = None
    """Must equal ``RESELECT FRONTIER AFFECTED DATASETS`` when ``dry_run`` is false."""

    @model_validator(mode="after")
    def _valid_round_window(self) -> GeneratorFrontierReselectRequest:
        if (
            self.min_round_index is not None
            and self.max_round_index is not None
            and self.min_round_index > self.max_round_index
        ):
            raise ValueError("min_round_index must not exceed max_round_index")
        if (
            self.include_no_frontier_lane
            and self.min_round_index is None
            and self.max_round_index is None
        ):
            raise ValueError(
                "include_no_frontier_lane requires an explicit round window "
                "(min_round_index or max_round_index)"
            )
        return self
