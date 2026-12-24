"""Wire models for the DittoBench generator competition.

Generator miners upload the Go source of a CPU-only **generator**: a program
that reads a ``GenerateRequest`` (a secret seed, the miner hotkey, a case
count) on stdin and writes a challenge pack (a memory haystack plus cases with
deterministic gold answers) to stdout. The contract, sandbox, validation
rules, and scoring formula live in ``research/dittobench-datagen`` (see
``docs/generator-competition.md``). Platform stores source privately and has a
trusted scorer **qualify** each upload (build, valid packs on fresh secret
seeds, determinism, probe copy check). Qualified generators then compete in
chain-epoch **rounds** (:mod:`ditto.api_models.generator_rounds`): the top
generators' cases are run by validators against the top agents, and the
weight-zero ledger publishes each generator's latest round score.

Settings ``mode`` is ``off``, ``shadow`` or ``enforce``. In ``shadow`` every
ledger entry is ``weight_eligible=False``. In ``enforce`` the ledger marks
qualified miner generators eligible, which still pays nothing until the
operator also serves a generator track share through track-share governance
(:mod:`ditto.api_models.track_share_settings`). Every other behavior of the
lane is identical in ``shadow`` and ``enforce``.
"""

from __future__ import annotations

import unicodedata
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ditto.api_models.admin_quarantine import (
    AdminOpaqueBlobEntry,
    AdminSourceFileEntry,
    AdminSourceLine,
    AdminSourceSearchMatch,
)
from ditto.api_models.generator_round_validator import MAX_ROUND_COLUMNS
from ditto.api_models.name_claim import PublicNameHandle

GENERATOR_SETTINGS_SCOPE = "*"
GENERATOR_CONTRACT_V1 = "dittobench-generator/v1"
MAX_SOURCE_ARCHIVE_BYTES = 4 << 20
MIN_PACK_CASES = 8
# The pack contract's challenge.MaxCases. 80 lets a round reach ~70 cases per
# column, so five counted columns give about the 350 memory cases of a bench
# v13 run. A validator runs a round only when its scorer advertises at least
# the round's column size (see ``generator_round_validator``).
MAX_CASES_PER_SEED = 80
# The shortest safe dueling season, in subnet epochs (dueling-bench.md
# section 3): with an epoch-pinned ledger, a one-epoch season would put every
# fold mid-rotation.
MIN_DUELING_SEASON_EPOCHS = 2
SOURCE_SIGNATURE_DOMAIN = "ditto-generator-v1"

GeneratorMode = Literal["off", "shadow", "enforce"]
GeneratorUnreleasedCopyMode = Literal["off", "shadow", "enforce"]
SubmissionStatus = Literal["active", "superseded", "rejected"]
RunStatus = Literal[
    "leased",
    "scored",
    "qualified",
    "invalid",
    "insufficient_panel",
    "copy",
    "abandoned",
]
CaseStatus = Literal["discriminating", "trivial", "unsolved", "duplicate"]

_SHA256 = r"^[0-9a-f]{64}$"
_SS58 = r"^[1-9A-HJ-NP-Za-km-z]{47,48}$"
_BLOCK_HASH = r"^0x[0-9a-fA-F]{64}$"
# The agent-name cap (``agents.name``): long enough for a real name, short
# enough that no name can flood a table cell or a log line.
MAX_GENERATOR_NAME_LENGTH = 64
# Control, format, surrogate, private-use and unassigned code points, plus
# line and paragraph separators: none can be part of a name a reader sees.
_FORBIDDEN_NAME_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"})


def normalize_generator_name(value: str) -> str:
    """The stored form of a miner-chosen generator name, or ``ValueError``.

    Surrounding whitespace is dropped; the rest must be 1-64 characters with
    no control or invisible formatting characters.
    """
    name = unicodedata.normalize("NFC", value).strip()
    if not 1 <= len(name) <= MAX_GENERATOR_NAME_LENGTH:
        raise ValueError(
            f"generator name must be 1-{MAX_GENERATOR_NAME_LENGTH} characters"
        )
    if any(unicodedata.category(char) in _FORBIDDEN_NAME_CATEGORIES for char in name):
        raise ValueError("generator name contains a control or invisible character")
    return name


def generator_settings_confirmation(mode: str) -> str:
    """The phrase a settings write must carry, naming the mode it applies."""
    return f"APPLY GENERATOR COMPETITION {mode.upper()}"


PROBE_ROTATION_CONFIRMATION = "ROTATE GENERATOR PROBE SEED"
REJECT_SUBMISSION_CONFIRMATION = "REJECT GENERATOR SUBMISSION"
REINSTATE_SUBMISSION_CONFIRMATION = "REINSTATE GENERATOR SUBMISSION"
CLEAR_COPY_HOLD_CONFIRMATION = "CLEAR GENERATOR COPY HOLD"


def source_signature_payload(
    *, hotkey: str, source_sha256: str, timestamp: int, nonce: UUID
) -> bytes:
    """The domain-separated bytes a miner signs to upload generator source.

    Distinct from ``ditto-upload-v2`` so an agent-upload signature can never be
    replayed as a generator upload or vice versa.
    """
    return (
        f"{SOURCE_SIGNATURE_DOMAIN}:{hotkey}:{source_sha256}:{timestamp}:{nonce}"
    ).encode("ascii")


class GeneratorModel(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


# The models the frontier oracle may answer on instead of the bench contract's
# harness model: exactly the routes the scorer pins (dittobench-api
# ``llm.FrontierOracleModel``). One today.
FRONTIER_ORACLE_MODEL = "z-ai/glm-5.3-flash"
FrontierOracleModel = Literal["z-ai/glm-5.3-flash"]
# Below this bench version the scorer pins no oracle route, so a round keeps
# the contract model whatever ``frontier_oracle_model`` says. Generator rounds
# run at v13 and later today; this keeps the setting's signature and its
# effect on one gate all the same.
FRONTIER_ORACLE_MIN_BENCH_VERSION = 9


class GeneratorCompetitionSettings(BaseModel):
    """The complete generator competition policy (one revision = whole object).

    Scoring fields mirror ``challenge.ScoreParams`` in the Go contract and are
    bounded identically; ``cases_per_seed`` is both the exact case count every
    pack (qualification seed or round column) must contain and the score's
    ``target_cases``.
    """

    model_config = ConfigDict(extra="ignore", frozen=True, strict=True)

    mode: GeneratorMode = "off"
    """``off`` refuses uploads, leases nothing, opens no rounds, and stops
    dueling seasons and their slices. Every bench v16+ agent run needs a
    slice, so while such a bench is active ``off`` also stops agent scoring; a
    write that would do that is refused without ``override_dueling_stop``. To
    close uploads only, set ``uploads_paused``. ``shadow``
    runs the lane with every ledger entry ``weight_eligible=False``;
    ``enforce`` runs it identically but marks qualified miner generators
    ``weight_eligible``. Validators pay those entries only from a governed
    generator track share, so ``enforce`` alone moves no emission."""
    panel_size: Annotated[int, Field(ge=3, le=16)] = 5
    """Top-ranked agent owners (one agent each) every round runs."""
    min_panel: Annotated[int, Field(ge=2, le=32)] = 3
    min_solver_owners: Annotated[int, Field(ge=1, le=32)] = 2
    solve_threshold: Annotated[float, Field(gt=0.0, le=1.0)] = 0.5
    champion_bonus: Annotated[float, Field(ge=0.0, le=2.0)] = 0.5
    seeds_per_run: Annotated[int, Field(ge=1, le=4)] = 2
    """Fresh secret seeds per qualification run; every one must be valid."""
    cases_per_seed: Annotated[int, Field(ge=MIN_PACK_CASES, le=MAX_CASES_PER_SEED)] = 16
    window_days: Annotated[int, Field(ge=1, le=30)] = 7
    """A hotkey's ledger score is its latest round column score within this
    window."""
    epochs_per_round: Annotated[int, Field(ge=1, le=48)] = 4
    """Chain epochs (``SubnetEpochIndex``) per round. A change applies to
    rounds committed after it; round indexes keep increasing from the latest
    round (``generator_rounds.round_clock``)."""
    counted_columns: Annotated[int, Field(ge=1, le=6)] = 5
    """Generator columns every agent is compared on: the best qualified
    generators by latest round score, filled by the public default generator
    while too few qualify."""
    challenger_columns: Annotated[int, Field(ge=0, le=MAX_ROUND_COLUMNS - 1)] = 1
    """Extra columns for qualified generators that have never held a column.
    They are scored as generators but never move an agent. Bounded by the
    round's column capacity: counted plus challenger columns hold at most
    ``MAX_ROUND_COLUMNS`` (8), so five counted columns leave room for three.
    This is the minimum a round seats: above zero, every template family with
    a never-scored generator waiting gets one challenger column, up to that
    capacity. Spare challenger columns go on down the challenger queue, then
    re-measure scored generators. Zero turns challenger columns off."""
    reference_agent_ids: Annotated[
        list[Annotated[UUID, Field(strict=False)]], Field(max_length=3)
    ] = Field(default_factory=list)
    """Subnet-run baseline agents added to every round panel. Each counts as
    its own independent solver owner."""
    privacy_window_rounds: Annotated[int, Field(ge=1, le=180)] = 6
    """Subnet epochs (one-epoch round lengths, about 72 minutes each) after a
    round opens before its secret, seed, and dataset are revealed publicly,
    once the round is scored or void. Counted in epochs, not in rounds of the
    current ``epochs_per_round``, so the window keeps its wall-clock length
    across a cadence change."""
    onchain_commitment: bool = True
    """Also publish each round's seed commitment on-chain: Platform elects up
    to three fresh validators per round to write ``dgr1:{round}:{commitment}``
    with the Commitments pallet ``set_commitment`` from their own Pylon
    identities. Best effort; a round opens either way."""
    validator_rounds_enabled: bool = False
    """Issue round panel runs to validators. Off, rounds generate and wait
    without consuming validator capacity."""
    min_round_validators: Annotated[int, Field(ge=1, le=32)] = 3
    """Validators that must be able to run a round at a newer bench version
    before rounds switch to it; below it rounds stay on the previous round's
    version (``preview_generator_round`` says why). Mirrors the agent rollout,
    where a version takes authority only once its priority cohort holds a
    ``SCORING_QUORUM`` (3) of desired-version scores from distinct validators.
    A revision written before this field existed reads as 3."""
    copy_overlap_threshold: Annotated[float, Field(ge=0.2, le=1.0)] = 0.5
    """Share of a new submission's probe fingerprints that may match an earlier
    submission from another owner before it is rejected as a copy."""
    upload_cooldown_seconds: Annotated[int, Field(ge=60, le=86_400)] = 3_600
    lease_ttl_seconds: Annotated[int, Field(ge=600, le=21_600)] = 7_200
    max_attempts: Annotated[int, Field(ge=1, le=20)] = 6
    """Consecutive unfinished leases before a run backs off."""
    retry_backoff_seconds: Annotated[int, Field(ge=60, le=86_400)] = 3_600
    upload_fee_required: bool = False
    """Require a finalized TAO payment proof on every miner upload. The
    amount is the generator competition's fee in the submission settings
    (``competition_fees.generator.fee_amount_rao``, inheriting the default
    agent-upload fee while unset), paid to the submission deposit address; a
    proof funds exactly one upload across the agent and generator lanes. A
    ``competition_fees.generator.fee_required`` override, when set, decides
    instead of this switch. Off by default, and a revision written before
    this field existed reads as off."""

    uploads_paused: bool = False
    """Refuse new miner uploads and charge no fee, and nothing else: seasons,
    slices, qualification, rounds, pre-screens and the ledger keep running on
    the generators already uploaded, and the public default generator can
    still be registered. A revision written before this field existed reads
    as False."""

    dueling_enabled: bool = False
    """Open dueling seasons (bench v16+, ``dueling-bench.md``): freeze up to
    five eligible generators per season and serve their slices to every
    bench v16+ agent run. Seasons open only while this is set and a v16+
    contract is active or is the desired version of an open rollout (a shadow
    season). The source release policy does not gate them. Off by default, and
    a revision written before this field existed reads as off."""
    rounds_per_season: Annotated[int, Field(ge=1, le=48)] = 1
    """Generator rounds per dueling season (one 4-epoch round, about 4.8 h,
    by default). A season is at least 2 epochs: a write that enables dueling
    with ``rounds_per_season x epochs_per_round < 2`` is refused. A revision
    written before this field existed reads as 1."""

    dueling_shadow_bench_version: Annotated[int, Field(ge=16)] | None = None
    """A bench version (16+) to run non-authoritative shadow dueling seasons
    at while no dueling version is active or rolling out, so
    ``issue_benchmark_canary`` at that version can lease a slice before
    ``start_benchmark_rollout``. Ignored while a dueling version is active or
    rolling out. Seasons opened for it are ``shadow`` and never
    authoritative. Must name a shipped bench contract. Null by default, and a
    revision written before this field existed reads as null."""

    skip_unchanged_rounds: bool = True
    """Spend no inference on a round that cannot change anything. A round
    whose frozen columns (generator submissions and their source digests)
    and panel agents, bench version, case count and score parameters all
    match the last scored round is ``skipped`` at opening, with no
    generation or panel runs. The ledger keeps paying that scored round's
    column scores, and the skip keeps it inside ``window_days``. On by
    default, and a revision written before this field existed reads as on."""

    season_catchup_enabled: bool = True
    """At a season boundary, re-score once on the new set every paid or
    public top-five agent with no score in the season that just closed
    (:func:`ditto.api_server.dueling_seasons.queue_catchup_retests`), then,
    within ``season_catchup_budget_usd``, board agents past the cap and
    scored off-board agents whose window scores expire. Without it, an agent
    that scored after a season's opening cohort was picked expires one season
    later, with no re-score. The kill switch: off queues none (an ATH clear
    still re-scores its agent). On by default, and a revision written before
    this field existed reads as on."""
    season_catchup_max_agents: Annotated[int, Field(ge=0, le=10)] = 5
    """At most this many board catch-up agents per season (each re-scored by
    every validator that scored it), in board order, always queued. Board
    agents past it are overflow, bounded by ``season_catchup_budget_usd``."""
    season_catchup_budget_usd: Annotated[float, Field(ge=0.0, le=200.0)] = 10.0
    """Estimated USD ceiling per season boundary for catch-up re-tests beyond
    the first ``season_catchup_max_agents`` board agents: board agents past
    the cap, then scored agents off the board whose last in-window scores
    expire at this boundary (best last median first; one off-board catch-up
    per agent per bench version). Estimated as runs x the metered rotation
    cost per run of the last 24 hours (``season_catchup_run_cost_usd`` when
    nothing was metered). Agents it cannot fit are recorded as capped, with
    the reason, on the season and on the public expiry label. Zero queues
    no overflow. A revision written before this field existed reads as 10."""
    season_catchup_run_cost_usd: Annotated[float, Field(gt=0.0, le=20.0)] = 0.5
    """Fallback cost of one re-test run, in USD, for the catch-up budget
    estimate when no rotation re-test was metered in the last 24 hours."""

    frontier_weight: Annotated[float, Field(ge=0.0, le=1.0)] = 1.0
    """Share of full credit a frontier case earns: a case no two independent
    panel owners solved that the frontier oracle answered and no failed audit
    voided. Zero turns frontier scoring off. Takes effect only with
    ``frontier_oracle_agent_id`` set. A revision written before this field
    existed reads as 1.0."""
    frontier_oracle_agent_id: Annotated[UUID | None, Field(strict=False)] = None
    """The subnet-run reference agent that runs as the frontier oracle on a
    scored round's unsolved cases, seeded with the column's whole memory
    exactly as the panel was (oracle contract v2, ``challenge.OraclePack``).
    Unset (the default) runs no oracle, so no
    case is ever attested and frontier scoring stays inert."""
    frontier_audit_cases: Annotated[int, Field(ge=0, le=16)] = 3
    """Oracle-attested cases per column an operator audits, drawn with
    ``challenge.FrontierAuditSample`` from the secret round seed. One invalid
    case voids the column's frontier credit for the round. Zero applies
    attestations without an audit."""
    frontier_audit_grace_hours: Annotated[int, Field(ge=1, le=336)] = 24
    """Hours an audit may stay unruled before the round's attestations are
    applied anyway: operator silence never withholds frontier credit."""
    frontier_oracle_timeout_hours: Annotated[int, Field(ge=1, le=168)] = 12
    """Hours a scored round waits for its oracle run before holding the
    frontier lane for operator action (``frontier_hold_reason``) rather than
    auto-settling to zero credit; in the escalation phase, reaching this
    timeout still falls back to opening audits on the oracle's own
    attestations."""
    frontier_oracle_model: FrontierOracleModel | None = None
    """The model the frontier oracle (and the escalation agent) answers on,
    instead of the bench contract's harness model. A witness no stronger than
    the panel attests little, and gpt-oss-20b's 131072-token window
    overflowed on whole rounds (SN-496). Unset (the default, and the reading
    of a revision that predates the field) keeps the contract model. Set, an
    oracle job is leased only to a validator whose scorer advertises the
    model (``generator_frontier_oracle_models``), and Platform's inference
    config must allow it."""
    frontier_escalation_agent_id: Annotated[UUID | None, Field(strict=False)] = None
    """A second, stronger subnet-run reference agent that re-checks the cases
    the frontier oracle failed (:mod:`ditto.api_server.generator_frontier`,
    "Escalation"). It runs only on a capped, secret-seed sample of the
    oracle-failed candidates, on the same bounded oracle contexts, and a case
    it passes is attested exactly like an oracle pass (same audit, same
    frontier credit). Unset (the default) runs no escalation, so frontier
    scoring and spend are unchanged. Must differ from the frontier oracle and
    from every reference agent, and takes effect only while frontier scoring
    runs."""
    frontier_escalation_solve_threshold: Annotated[float, Field(gt=0.0, le=1.0)] = 1.0
    """Score the escalation agent needs on a case to attest it. 1.0, the
    default, requires a full answer (every list item), never a partial."""
    frontier_escalation_max_cases: Annotated[int, Field(ge=1, le=64)] = 8
    """At most this many oracle-failed cases per round go to the escalation
    agent, across all columns: the round's spend ceiling."""
    frontier_escalation_max_cases_per_column: Annotated[int, Field(ge=1, le=16)] = 4
    """At most this many oracle-failed cases per column go to the escalation
    agent."""
    frontier_escalation_max_failed_fraction: Annotated[float, Field(gt=0.0, le=1.0)] = (
        0.25
    )
    """A column whose oracle-failed cases exceed this share of its scored
    (non-duplicate) cases is not escalated at all: a column that mostly
    beats the oracle looks broken, not hard, and flooding a pack with
    unsolvable cases must not buy escalation."""

    prescreen_enabled: bool = False
    """Pre-screen never-scored generators before they take a challenger
    column (:mod:`ditto.api_server.generator_prescreens`): a batch of up to
    ``prescreen_columns`` generators from the head of the challenger queue,
    ``prescreen_cases`` cases each on a fresh secret seed, run by the top
    ``prescreen_panel_size`` runnable ledger owners while no round needs the
    panel. Inference spend that is never paid out: a pre-screen score only
    orders the challenger queue. Ships off, and a revision written before
    this field existed reads as off."""
    prescreen_cases: Annotated[int, Field(ge=MIN_PACK_CASES, le=MAX_CASES_PER_SEED)] = (
        16
    )
    """Cases per pre-screen column (the original ``cases_per_seed`` default)."""
    prescreen_panel_size: Annotated[int, Field(ge=1, le=16)] = 3
    """Top runnable ledger owners on a pre-screen panel."""
    prescreen_columns: Annotated[int, Field(ge=1, le=8)] = 4
    """Never-scored generators per pre-screen batch, one per owner."""

    single_pass_mode: GeneratorMode = "off"
    """Score each never-scored generator once, on one round-sized panel run,
    while ``popi_settings.single_pass_generator_gate`` pauses rounds
    (:mod:`ditto.api_server.generator_single_pass`). ``shadow`` records the
    scores apart; ``enforce`` also writes them, and those shadow recorded, to
    ``round_score``, which the PoPI council gates on. It needs
    ``validator_rounds_enabled`` and does not read ``mode``: this field is its
    only switch. Do not set ``mode=off`` for it, which also stops dueling
    seasons and with them agent scoring. Spends inference. Ships off, and a
    revision written before this field existed reads as off."""
    single_pass_columns: Annotated[int, Field(ge=1, le=8)] = 3
    """Generators per single-pass batch, one per owner. A panel agent runs a
    whole batch on one lease, so more columns make each run longer and lose
    more when it fails; the cost per generator is the same. The scorer host
    builds and runs four generators at a time, dueling slices included, so
    the default leaves one place free: a slice an agent run waits on never
    queues behind a batch."""
    single_pass_max_attempts: Annotated[int, Field(ge=1, le=10)] = 3
    """Batches that may fail to measure a generator, through no fault of its
    own, before it waits for an operator. Raising it returns those generators
    to the queue."""
    single_pass_close_margin: Annotated[float, Field(ge=0.0, le=0.15)] = 0.05
    """A first pass this close to the council's floor, on either side, is
    measured once more on a fresh seed, and the generator's score is the mean
    of the two. Never more than two. Zero scores every generator once. A
    revision written before this field existed reads as 0.05."""
    single_pass_oracle_max_cases: Annotated[int, Field(ge=0, le=MAX_CASES_PER_SEED)] = (
        MAX_CASES_PER_SEED
    )
    """Unsolved cases of one pass the frontier oracle (``frontier_oracle_*``)
    may answer, and only when they decide whether the generator reaches the
    floor. The default covers a whole pack. A lower cap never fails a
    generator: one it leaves undecided waits, and raising the cap goes on from
    the cases already answered. Zero runs no oracle."""
    single_pass_oracle_max_attempts: Annotated[int, Field(ge=1, le=10)] = 4
    """Oracle runs leased for one pass, failed ones included, before it waits
    for an operator. Raising it resumes."""

    unreleased_copy_mode: GeneratorUnreleasedCopyMode = "off"
    """Generator unreleased-copy signal at qualification (SN-520 / SN-479):
    ``off`` skips evaluation (shipped default); ``shadow`` evaluates and
    records signals without holding; ``enforce`` places an operator review hold
    (never an auto-reject) on flagged cross-owner copies of earlier unreleased
    generators. A revision written before this field existed reads as off."""
    unreleased_copy_threshold: Annotated[float, Field(gt=0.0, le=100_000.0)] = 40.0
    """Weighted shared-feature threshold for the generator unreleased-copy
    signal (default 40.0). A revision written before this field existed reads
    as 40.0."""
    one_paid_entry_per_operator: bool = False
    """Policy flag (SN-487 / SN-443): enforce at most one paid board entry /
    column per operator or shared codebase. Ships OFF by default; mechanism
    only until operator policy is finalized. A revision written before this
    field existed reads as off, with no behavior change while off."""

    realizer_posture: Literal["off", "shadow", "enforce"] = "off"
    """Bench v20 scorer-side seeded realization and semantic-decoy posture:
    ``off`` skips realization (shipped default); ``shadow`` runs realization
    for telemetry without replacing the scored slice; ``enforce`` scores on
    realized cases with timeline-placed semantic decoys. A revision written
    before this field existed reads as off."""
    rx_solved_weight: Annotated[float, Field(ge=0.0, le=1.0)] = 0.25
    """Per-case weight applied on bench v20+ to any case solved by the
    public-source red-team baseline (default 0.25, matching
    ``protocol.DuelingRxSolvedWeight``). A revision written before this field
    existed reads as 0.25."""
    realizer_decoys_per_case: Annotated[int, Field(ge=0, le=8)] = 2
    """Semantic decoy records injected per case by the v20 realizer (default
    2). A revision written before this field existed reads as 2."""
    realizer_equivalence_audit_rate: Annotated[float, Field(ge=0.0, le=1.0)] = 0.05
    """Fraction of realized (original, realized) pairs audited for semantic
    equivalence (default 0.05). A revision written before this field existed
    reads as 0.05."""
    realizer_max_disagreement: Annotated[float, Field(ge=0.0, le=1.0)] = 0.02
    """Maximum equivalence-audit disagreement rate before realization falls
    back (default 0.02). A revision written before this field existed reads
    as 0.02."""
    realizer_model: str | None = None
    """Optional pinned model identifier for the v20 scorer-side paraphrase
    realizer. Unset uses the scorer's deterministic template/entity realizer."""

    @model_validator(mode="after")
    def _coherent(self) -> GeneratorCompetitionSettings:
        if self.min_solver_owners > self.min_panel:
            raise ValueError("min_solver_owners must not exceed min_panel")
        if self.min_panel > self.panel_size + len(self.reference_agent_ids):
            raise ValueError("min_panel must not exceed the round panel size")
        if len(set(self.reference_agent_ids)) != len(self.reference_agent_ids):
            raise ValueError("reference_agent_ids must be unique")
        if self.counted_columns + self.challenger_columns > MAX_ROUND_COLUMNS:
            raise ValueError(f"a round holds at most {MAX_ROUND_COLUMNS} columns")
        escalation = self.frontier_escalation_agent_id
        if escalation is not None:
            if escalation == self.frontier_oracle_agent_id:
                raise ValueError(
                    "frontier_escalation_agent_id must differ from "
                    "frontier_oracle_agent_id"
                )
            if escalation in self.reference_agent_ids:
                # A panel agent already failed these cases on the panel; it
                # must not re-roll its own attempt into an attestation.
                raise ValueError(
                    "frontier_escalation_agent_id must not be a reference agent"
                )
        return self

    @property
    def accepts_uploads(self) -> bool:
        """Miners may upload: the lane is on and uploads are not paused."""
        return self.mode != "off" and not self.uploads_paused

    @property
    def uploads_closed_reason(self) -> str | None:
        """What a miner is told while uploads are closed, or None when open."""
        if self.mode == "off":
            return "the generator competition is not accepting submissions"
        if self.uploads_paused:
            return (
                "new generator uploads are paused; do not send a fee. "
                "Generators already uploaded keep running"
            )
        return None

    def dueling_season_refusal(self) -> str | None:
        """Why this policy cannot run dueling seasons, or None.

        Checked on write, not on read, so a stored revision never turns
        invalid (and closes the lane) because of it."""
        if self.dueling_shadow_bench_version is not None and not self.dueling_enabled:
            return "dueling_shadow_bench_version needs dueling_enabled"
        epochs = self.rounds_per_season * self.epochs_per_round
        if self.dueling_enabled and epochs < MIN_DUELING_SEASON_EPOCHS:
            return (
                f"a dueling season must span at least {MIN_DUELING_SEASON_EPOCHS} "
                f"epochs: rounds_per_season ({self.rounds_per_season}) x "
                f"epochs_per_round ({self.epochs_per_round}) = {epochs}"
            )
        return None

    def score_params(self) -> dict[str, float | int]:
        """The ``challenge.ScoreParams`` view of this policy."""
        return {
            "min_panel": self.min_panel,
            "min_solver_owners": self.min_solver_owners,
            "solve_threshold": self.solve_threshold,
            "champion_bonus": self.champion_bonus,
            "target_cases": self.cases_per_seed,
        }

    @property
    def frontier_enabled(self) -> bool:
        """Frontier scoring runs: a positive weight and an oracle agent."""
        return self.frontier_weight > 0 and self.frontier_oracle_agent_id is not None

    @property
    def frontier_escalation_enabled(self) -> bool:
        """Oracle-failed cases are re-checked by the escalation agent."""
        return self.frontier_enabled and self.frontier_escalation_agent_id is not None

    def measurement_params(
        self, *, bench_version: int | None = None
    ) -> dict[str, float | int | str]:
        """Everything this policy changes about what a round measures: the
        score params, plus the frontier policy while frontier scoring runs.
        With frontier off this is exactly ``score_params()``, so a policy
        that predates frontier scoring keeps its unchanged-round signature.

        ``bench_version`` is the round's. The oracle model counts only where
        it takes effect (``FRONTIER_ORACLE_MIN_BENCH_VERSION`` and later,
        the same gate ``generator_frontier.oracle_run_model`` applies), so
        setting it never changes the signature of a round it cannot change."""
        params: dict[str, float | int | str] = dict(self.score_params())
        if self.frontier_enabled:
            params["frontier_weight"] = self.frontier_weight
            params["frontier_oracle_agent_id"] = str(self.frontier_oracle_agent_id)
            params["frontier_audit_cases"] = self.frontier_audit_cases
            params["frontier_audit_grace_hours"] = self.frontier_audit_grace_hours
            params["frontier_oracle_timeout_hours"] = self.frontier_oracle_timeout_hours
            if self.frontier_oracle_model is not None and (
                bench_version is None
                or bench_version >= FRONTIER_ORACLE_MIN_BENCH_VERSION
            ):
                # Only while set and in effect, so a policy without it keeps
                # its unchanged-round signature.
                params["frontier_oracle_model"] = self.frontier_oracle_model
        if self.frontier_escalation_enabled:
            # Only while escalation runs, so a policy without it keeps its
            # unchanged-round signature.
            params["frontier_escalation_agent_id"] = str(
                self.frontier_escalation_agent_id
            )
            params["frontier_escalation_solve_threshold"] = (
                self.frontier_escalation_solve_threshold
            )
            params["frontier_escalation_max_cases"] = self.frontier_escalation_max_cases
            params["frontier_escalation_max_cases_per_column"] = (
                self.frontier_escalation_max_cases_per_column
            )
            params["frontier_escalation_max_failed_fraction"] = (
                self.frontier_escalation_max_failed_fraction
            )
        if self.realizer_posture != "off" and (
            bench_version is None or bench_version >= 20
        ):
            params["realizer_posture"] = self.realizer_posture
            params["rx_solved_weight"] = self.rx_solved_weight
            params["realizer_decoys_per_case"] = self.realizer_decoys_per_case
            params["realizer_equivalence_audit_rate"] = (
                self.realizer_equivalence_audit_rate
            )
            params["realizer_max_disagreement"] = self.realizer_max_disagreement
            if self.realizer_model is not None:
                params["realizer_model"] = self.realizer_model
        return params


class GeneratorSettingsRevision(GeneratorModel):
    revision: int
    parent_revision: int
    scope: str
    settings: GeneratorCompetitionSettings
    reason: str
    actor: str
    created_at: datetime
    checksum: str
    settings_valid: bool = True


class EffectiveGeneratorSettings(GeneratorModel):
    revision: int
    settings: GeneratorCompetitionSettings
    checksum: str
    source: Literal["revision", "default"]
    settings_valid: bool = True


class AdminGeneratorSettingsRequest(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True)

    scope: str = GENERATOR_SETTINGS_SCOPE
    expected_revision: Annotated[int, Field(ge=0)]
    settings: GeneratorCompetitionSettings
    reason: Annotated[str, Field(min_length=8)]
    actor: Annotated[str, Field(min_length=1, max_length=120)] = "admin_api"
    confirmation: str
    override_scorer_capability: bool = False
    """Apply a ``cases_per_seed`` the live generator scorer refuses (for
    example ahead of a scorer redeploy). Refused without it."""
    override_dueling_stop: bool = False
    """Apply a policy that stops the dueling slices a live bench v16+ contract
    needs (``mode=off`` or ``dueling_enabled=false``), which stops agent
    scoring. Refused without it."""

    @model_validator(mode="after")
    def _require_complete_policy(self) -> AdminGeneratorSettingsRequest:
        missing = sorted(
            set(GeneratorCompetitionSettings.model_fields)
            - self.settings.model_fields_set
        )
        if missing:
            raise ValueError(
                "a generator competition revision stores the WHOLE policy, so "
                f"every field must be sent explicitly; missing {missing}. Read "
                "GET /admin/generator-competition/settings and send back the "
                "complete object."
            )
        return self


class AdminGeneratorSettingsResponse(GeneratorModel):
    current: list[GeneratorSettingsRevision]
    history: list[GeneratorSettingsRevision]
    default: GeneratorCompetitionSettings
    effective: EffectiveGeneratorSettings


class GeneratorScorerHeartbeatView(GeneratorModel):
    """The latest capability one generator scorer advertised on a work poll."""

    scorer_id: str
    scorer_version: str
    min_cases: int | None
    max_cases: int | None
    sandbox: str | None
    build_revision: str | None
    last_poll: str
    first_seen_at: datetime
    last_seen_at: datetime
    live: bool
    grading_bench_versions: list[int] | None = None
    """The pack grading policies it advertised; ``None`` predates the list."""
    effective_grading_bench_versions: list[int]
    """What Platform matches rounds and qualifications against: the advertised
    list, or v13 only when none was advertised."""
    dueling_work_kinds: list[str] | None = None
    """Dueling work kinds (``slice``, ``battery``) the scorer advertised on its
    ``dueling-work`` poll; None when it never polled for dueling work."""


class AdminGeneratorScorerStatus(GeneratorModel):
    """Every scorer that has polled, the live one, and whether it can run the
    governing ``cases_per_seed``."""

    scorers: list[GeneratorScorerHeartbeatView]
    live_scorer_id: str | None
    capability_ttl_seconds: int
    cases_per_seed: int
    supports_cases_per_seed: bool | None
    """``None`` when no live scorer advertised its case bounds."""
    refusal: str | None
    round_contract: int | None = None
    """The round contract qualifications and rounds target under the active
    bench version (before scorer and validator matching)."""
    supports_round_contract: bool | None = None
    """Whether the live scorer grades ``round_contract``; ``None`` with no
    live scorer."""


# --- miner upload --------------------------------------------------------


class GeneratorSubmissionUploadRequest(BaseModel):
    """A signed generator source upload (a gzip-compressed tar)."""

    model_config = ConfigDict(extra="ignore")

    hotkey: Annotated[str, Field(pattern=_SS58)]
    source_sha256: Annotated[str, Field(pattern=_SHA256)]
    source_base64: Annotated[
        str, Field(min_length=4, max_length=(MAX_SOURCE_ARCHIVE_BYTES + 2) // 3 * 4)
    ]
    signature: Annotated[str, Field(pattern=r"^(0x)?[0-9a-fA-F]{128}$")]
    signature_timestamp: Annotated[int, Field(ge=1)]
    signature_nonce: UUID
    payment_block_hash: Annotated[str | None, Field(pattern=_BLOCK_HASH)] = None
    payment_block_number: Annotated[int | None, Field(ge=1)] = None
    payment_extrinsic_index: Annotated[int | None, Field(ge=0)] = None
    """The finalized ``Balances.transfer_keep_alive`` that pays the upload
    fee, required only while the generator fee is required (see
    ``GeneratorUploadTerms``). All three or none."""
    name: Annotated[str | None, Field(max_length=256)] = None
    """Optional display name for this generator (1-64 characters after
    trimming). A name another miner family holds a reserved handle on is
    refused, as for agent uploads. Older clients omit it."""

    @field_validator("name")
    @classmethod
    def _normalize_name(cls, value: str | None) -> str | None:
        return None if value is None else normalize_generator_name(value)

    @model_validator(mode="after")
    def _payment_all_or_none(self) -> GeneratorSubmissionUploadRequest:
        supplied = {
            self.payment_block_hash is not None,
            self.payment_block_number is not None,
            self.payment_extrinsic_index is not None,
        }
        if len(supplied) != 1:
            raise ValueError(
                "payment_block_hash, payment_block_number and "
                "payment_extrinsic_index are required together"
            )
        return self

    @property
    def has_payment(self) -> bool:
        return self.payment_block_hash is not None


class GeneratorUploadTerms(GeneratorModel):
    """What an upload must satisfy right now, read before paying anything.

    ``blockers`` lists every refusal Platform can decide without the archive
    (lane closed, banned hotkey, upload cooldown, an archive already
    uploaded); a client must not pay while it is non-empty. Registration,
    archive structure and duplicate source trees are only checked on upload,
    and an unspent fee stays reusable for 24 hours after a refused upload.
    """

    accepting: bool
    competition: Literal["generator"] = "generator"
    """The competition these terms price. A client checks it before paying,
    so a quote for another lane can never be paid as a generator fee."""
    payment_required: bool
    payment_amount_rao: int | None = None
    """The generator competition's own price, exact: an upload whose proof
    pays any other amount (less or more) is refused, and the transfer does
    not become a credit."""
    payment_send_address: str | None = None
    payment_amount_source: Literal["default", "override"] | None = None
    """``override`` when the generator competition has its own price,
    ``default`` when it inherits the agent-upload fee; null when no payment
    is required."""
    upload_cooldown_seconds: int
    retry_at: datetime | None = None
    blockers: list[str] = Field(default_factory=list)


class GeneratorSubmissionUploadResponse(GeneratorModel):
    submission_id: UUID
    source_sha256: str
    tree_sha256: str
    status: SubmissionStatus
    superseded: list[UUID] = Field(default_factory=list)
    name: str | None = None


class GeneratorCaseStatusCounts(GeneratorModel):
    discriminating: int = 0
    trivial: int = 0
    unsolved: int = 0
    duplicate: int = 0


class GeneratorRunSummary(GeneratorModel):
    """Public-safe view of one run: lifecycle and aggregate outcome.

    Never includes seeds, case content, case ids, or panel agent identities.
    """

    run_id: UUID
    attempt: int
    status: RunStatus
    outcome: str | None
    score: float | None
    case_counts: GeneratorCaseStatusCounts | None
    leased_at: datetime
    finished_at: datetime | None


class GeneratorSubmissionSummary(GeneratorModel):
    """Public-safe view of one submission. Never includes source."""

    submission_id: UUID
    miner_hotkey: str
    source_sha256: str
    tree_sha256: str
    module: str
    go_version: str
    file_count: int
    size_bytes: int
    status: SubmissionStatus
    status_reason: str | None
    next_run_at: datetime | None
    submitted_at: datetime
    latest_run: GeneratorRunSummary | None
    qualified_at: datetime | None = None
    public_default: bool = False
    round_score: float | None = None
    round_scored_index: int | None = None
    """The round that scored it; null with a ``round_score`` means a single
    pass did."""
    name: str | None = None
    """Public display name: the miner's chosen name, struck when another
    family holds an upheld handle claim on it; ``None`` when unnamed."""
    name_handle: PublicNameHandle | None = None
    avatar_url: str | None = None
    """Same-origin path of the miner's profile picture, when they set one."""
    version: int | None = None
    """This generator's position among the hotkey's uploads (1 = first)."""
    copy_held: bool = False
    """True while an active submission is held for operator copy review."""
    copy_held_at: datetime | None = None
    """When the active copy hold was placed, if any."""


class GeneratorSubmissionListResponse(GeneratorModel):
    submissions: list[GeneratorSubmissionSummary]


# --- scorer ----------------------------------------------------------------


class GeneratorPanelSlot(GeneratorModel):
    agent_id: str
    owner_key: str
    champion: bool = False


class GeneratorWorkItem(GeneratorModel):
    lease_id: UUID
    run_id: UUID
    submission_id: UUID
    miner_hotkey: str
    source_sha256: str
    source_base64: str
    seeds: list[str]
    probe_seed: str
    cases_per_seed: int
    lease_expires_at: datetime
    # The generator-round contract rounds open at now: the requests accept
    # every pack grading policy through it, so a generator qualifies on the
    # policy it will emit in rounds. A scorer that predates it ignores it and
    # sends the original v13 request.
    bench_version: int | None = None


class GeneratorWorkResponse(GeneratorModel):
    work: GeneratorWorkItem | None = None


class ValidationIssue(GeneratorModel):
    case_id: str | None = None
    rule: str
    message: str


class ValidationCaseRef(GeneratorModel):
    case_id: Annotated[str, Field(min_length=1, max_length=64)]
    fingerprint: Annotated[str, Field(pattern=_SHA256)]


class ValidationReport(GeneratorModel):
    """Mirror of ``challenge.Report``."""

    valid: bool = False
    pack_sha256: str | None = None
    case_count: int = 0
    pair_count: int = 0
    cases: list[ValidationCaseRef] | None = None
    issues: list[ValidationIssue] | None = None


class PanelCaseResult(GeneratorModel):
    case_id: str
    score: Annotated[float, Field(ge=0.0, le=1.0, allow_inf_nan=False)] = 0.0
    fault: bool = False


class PanelMemberResult(GeneratorModel):
    agent_id: str
    owner_key: str = ""
    champion: bool = False
    results: list[PanelCaseResult] | None = None


class GeneratorBuildResult(GeneratorModel):
    """Mirror of ``genrun.BuildOutput``."""

    ok: bool = False
    binary_sha256: str | None = None
    error: Annotated[str | None, Field(max_length=8192)] = None
    duration_ms: int = 0


class GeneratorSeedOutput(GeneratorModel):
    """Mirror of ``genrun.SeedOutput`` (the probe and each scored seed)."""

    seed: Annotated[str, Field(pattern=_SHA256)]
    pack_sha256: str | None = None
    validation: ValidationReport = Field(default_factory=ValidationReport)
    error: Annotated[str | None, Field(max_length=8192)] = None
    duration_ms: int = 0
    # The pack grading policy the pack declares. Set only when the request
    # accepted more than the baseline (v13); absent means v13.
    grading_bench_version: int | None = None
    # Why the newer-policy request failed when this output is the retry on the
    # baseline request.
    legacy_retry: Annotated[str | None, Field(max_length=2000)] = None

    @property
    def valid(self) -> bool:
        return not self.error and self.validation.valid


class GeneratorResultRequest(GeneratorModel):
    lease_id: UUID
    run_id: UUID
    submission_id: UUID
    source_sha256: Annotated[str, Field(pattern=_SHA256)]
    scorer_version: Annotated[str, Field(min_length=1, max_length=64)]
    sandbox: Annotated[str, Field(max_length=32)] = ""
    build: GeneratorBuildResult
    deterministic: bool | None = None
    seeds: list[GeneratorSeedOutput] | None = None
    probe: GeneratorSeedOutput | None = None


ScorerFaultKind = Literal["unsupported_request", "sandbox"]


class GeneratorScorerFault(GeneratorModel):
    """The scorer could not do a leased work item, and it is not the generator's fault.

    ``unsupported_request``: the lease asks for something this scorer build's
    pack contract refuses (for example a case count above its
    ``challenge.MaxCases``), detected before any generator ran.
    ``sandbox``: the sandbox itself failed (docker, image, host I/O).
    Neither ever rejects a submission: a qualification backs off and a round
    is voided (unsupported request) or re-leased (sandbox).
    """

    work: Literal["qualification", "round", "dueling"]
    lease_id: UUID
    run_id: UUID | None = None
    submission_id: UUID | None = None
    round_index: int | None = None
    season_id: UUID | None = None
    """``work: "dueling"``: the season of the faulted lease, if any."""
    preparation_id: UUID | None = None
    """``work: "dueling"``: the slice preparation of the faulted lease."""
    error_kind: ScorerFaultKind
    detail: Annotated[str, Field(max_length=4000)] = ""
    scorer_version: Annotated[str, Field(min_length=1, max_length=64)]


class GeneratorScorerFaultAck(GeneratorModel):
    work: Literal["qualification", "round", "dueling"]
    action: Literal["backed_off", "voided", "released"]
    submission_status: SubmissionStatus | None = None
    round_status: str | None = None


class GeneratorResultResponse(GeneratorModel):
    run_id: UUID
    status: RunStatus
    outcome: str
    score: float | None = None
    submission_status: SubmissionStatus


# --- admin -------------------------------------------------------------


class GeneratorCaseVerdictView(GeneratorModel):
    seed_index: int
    case_id: str
    position: int
    fingerprint: str
    status: CaseStatus
    panel_size: int
    solvers: int
    solver_owners: int
    mean_score: float
    champion_failed: bool
    credit: float


class AdminGeneratorRunDetail(GeneratorModel):
    """Operator view of one run. Seeds are revealed once the run finished."""

    summary: GeneratorRunSummary
    submission_id: UUID
    miner_hotkey: str
    seeds: list[str] | None
    probe_epoch: int
    cases_per_seed: int
    settings_revision: int
    scorer_version: str | None
    panel: list[GeneratorPanelSlot]
    evaluation: dict | None
    score_summary: dict | None
    verdicts: list[GeneratorCaseVerdictView]


class AdminGeneratorSubmissionDetail(GeneratorModel):
    """Operator view of one submission and its runs (never the source)."""

    summary: GeneratorSubmissionSummary
    owner_key: str
    attempts: int
    lease_run_id: UUID | None
    lease_expires_at: datetime | None
    runs: list[GeneratorRunSummary]
    operator_ruling: bool = False
    """The rejection was an operator ruling (``reject_generator_submission``),
    not a qualification or round verdict."""
    reinstate_blockers: list[str] = Field(default_factory=list)
    """Why ``reinstate`` would refuse right now without
    ``override_operator_ruling`` (empty when it would proceed). Only computed
    for a rejected submission; the write re-checks the same predicate."""
    copy_hold_reason: str | None = None
    """Miner-visible hold reason while held for operator copy review."""
    copy_hold_matched_submission_id: UUID | None = None
    """Operator-only top matched earlier unreleased submission for a copy hold."""
    copy_hold_cleared_at: datetime | None = None
    """When an operator cleared a copy hold on this submission."""
    copy_hold_cleared_by: str | None = None
    """Operator actor who cleared the copy hold."""


class AdminGeneratorSubmissionListResponse(GeneratorModel):
    submissions: list[GeneratorSubmissionSummary]
    counts_by_status: dict[str, int]


class AdminGeneratorSourceListing(GeneratorModel):
    """Bounded file inventory of one generator's stored source archive."""

    submission_id: UUID
    source_sha256: str
    file_count: int
    files: list[AdminSourceFileEntry]
    opaque_blobs: list[AdminOpaqueBlobEntry]
    opaque_total: int
    """Total unreadable members found; ``opaque_blobs`` shows at most 128."""

    truncated: bool


class AdminGeneratorSourceExcerpt(GeneratorModel):
    """A bounded line range from one file of a generator's source archive."""

    submission_id: UUID
    source_sha256: str
    path: str
    total_lines: int
    start_line: int
    end_line: int
    lines: list[AdminSourceLine]


class AdminGeneratorSourceSearchResult(GeneratorModel):
    """Regex/literal hits across one generator's readable source files."""

    submission_id: UUID
    source_sha256: str
    pattern: str
    mode: Literal["regex", "literal"]
    path_glob: str | None = None
    matches: list[AdminSourceSearchMatch]
    match_count: int
    """Matches the scan found. A lower bound when ``truncated``."""

    returned: int
    limit: int
    offset: int
    has_more: bool
    files_searched: int
    files_matched: int
    opaque_skipped: int
    """Members never searched because they are binary or oversized."""

    truncated: bool


class GeneratorProbeEpochView(GeneratorModel):
    """A probe epoch's public facts; the seed itself is never served."""

    epoch: int
    reason: str
    actor: str
    created_at: datetime
    retired_at: datetime | None
    probed_submissions: int


class AdminGeneratorProbeResponse(GeneratorModel):
    current: GeneratorProbeEpochView | None
    history: list[GeneratorProbeEpochView]


class AdminGeneratorProbeRotateRequest(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True)

    reason: Annotated[str, Field(min_length=8)]
    actor: Annotated[str, Field(min_length=1, max_length=120)] = "admin_api"
    confirmation: str


class AdminGeneratorSubmissionActionRequest(BaseModel):
    """An audited operator action on one submission.

    ``expected_status`` guards against acting on a submission whose state moved
    since the operator read it.
    """

    model_config = ConfigDict(extra="ignore", strict=True)

    expected_status: SubmissionStatus
    reason: Annotated[str, Field(min_length=8)]
    actor: Annotated[str, Field(min_length=1, max_length=120)] = "admin_api"
    confirmation: str | None = None


class AdminGeneratorReinstateRequest(BaseModel):
    """Return one rejected generator to ``active`` for a fresh qualification.

    ``expected_status_reason`` must equal the stored status_reason exactly, so
    the operator reinstates the rejection they read, not a newer one.
    ``override_operator_ruling`` is required to undo an operator ruling.
    """

    model_config = ConfigDict(extra="ignore", strict=True)

    expected_status: Literal["rejected"]
    expected_status_reason: str | None
    reason: Annotated[str, Field(min_length=8)]
    actor: Annotated[str, Field(min_length=1, max_length=120)] = "admin_api"
    confirmation: str
    override_operator_ruling: bool = False


class GeneratorPromotionCandidate(GeneratorModel):
    """A discriminating case from a scored round."""

    round_index: int
    column_id: str
    submission_id: UUID
    miner_hotkey: str
    case_id: str
    fingerprint: str
    mean_score: float
    solver_owners: int
    champion_failed: bool
    credit: float
    scored_at: datetime


class AdminGeneratorPromotionCandidatesResponse(GeneratorModel):
    candidates: list[GeneratorPromotionCandidate]


# --- generator unreleased-copy signals (operator-only) --------------------


class GeneratorUnreleasedCopyItem(GeneratorModel):
    kind: str
    preview: str
    candidate: str
    matched: str


class GeneratorUnreleasedCopyMatch(GeneratorModel):
    submission_id: UUID
    miner_hotkey: str
    owner_key: str
    name: str | None = None
    status: str
    submitted_at: datetime
    released_at: datetime | None = None
    release_state: Literal["unreleased", "released_after_upload"]
    score: float
    shared_count: int
    shared_by_kind: dict[str, int]
    items: list[GeneratorUnreleasedCopyItem]


class GeneratorUnreleasedCopyEnforcement(GeneratorModel):
    outcome: str
    mode: str
    at: datetime


class GeneratorUnreleasedCopyEvaluation(GeneratorModel):
    signal_version: str
    items_version: str
    threshold: float
    flagged: bool
    top_score: float
    candidate_item_count: int
    compared_submission_count: int
    excluded: dict[str, int]
    evidence_status: Literal["attached", "not_needed", "unavailable"]
    matches: list[GeneratorUnreleasedCopyMatch]
    enforcement: GeneratorUnreleasedCopyEnforcement | None = None


class AdminGeneratorUnreleasedCopyIndex(GeneratorModel):
    items_version: str
    item_count: int
    error: str | None = None
    indexed_at: datetime


class AdminGeneratorUnreleasedCopySignal(GeneratorModel):
    submission_id: UUID
    miner_hotkey: str
    owner_key: str
    name: str | None = None
    status: str
    copy_held: bool = False
    copy_held_at: datetime | None = None
    copy_hold_cleared_at: datetime | None = None
    submitted_at: datetime
    index: AdminGeneratorUnreleasedCopyIndex | None = None
    mode: str | None = None
    computed_at: datetime | None = None
    recorded: GeneratorUnreleasedCopyEvaluation | None = None
    live: GeneratorUnreleasedCopyEvaluation | None = None
    live_unavailable_reason: str | None = None
    effective_mode: GeneratorUnreleasedCopyMode = "off"
    effective_threshold: float = 40.0


class AdminGeneratorUnreleasedCopySummary(GeneratorModel):
    submission_id: UUID
    miner_hotkey: str
    owner_key: str
    name: str | None = None
    status: str
    copy_held: bool = False
    submitted_at: datetime
    mode: str
    flagged: bool
    top_score: float
    top_matched_submission_id: UUID | None = None
    top_matched_hotkey: str | None = None
    top_matched_name: str | None = None
    computed_at: datetime
    enforcement_outcome: str | None = None
    excluded: dict[str, int] | None = None
    candidate_item_count: int | None = None
    compared_submission_count: int | None = None


class AdminGeneratorUnreleasedCopyCoverage(GeneratorModel):
    submissions: int
    indexed: int
    unreadable: int
    evaluated: int
    flagged: int
    held: int


class AdminGeneratorUnreleasedCopySignalList(GeneratorModel):
    items: list[AdminGeneratorUnreleasedCopySummary]
    total: int
    limit: int
    offset: int
    coverage: AdminGeneratorUnreleasedCopyCoverage
    effective_mode: GeneratorUnreleasedCopyMode = "off"
    effective_threshold: float = 40.0
