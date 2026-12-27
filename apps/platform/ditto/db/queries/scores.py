"""Mutations + reads against the ``scores`` table.

A score is upserted per ``(agent_id, validator_hotkey)``: a validator
re-scoring an agent overwrites its prior row rather than appending. The
upsert is a read-then-write inside the caller's transaction (portable
across the Postgres runtime and the SQLite unit-test fallback) rather than
a dialect-specific ``ON CONFLICT``. Under the k=3 quorum several validators
score the same agent, so the ``(agent_id, validator_hotkey)`` PK is what holds
each validator to one row; finalization takes the median across the rows
(:func:`list_eligible_ledger`).
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from statistics import median
from typing import TYPE_CHECKING, Any, Literal, cast
from uuid import UUID

from sqlalchemy import (
    ColumnElement,
    Float,
    Text,
    and_,
    case,
    column,
    func,
    literal,
    literal_column,
    null,
    or_,
    select,
    true,
    tuple_,
    type_coerce,
    union,
)
from sqlalchemy import cast as sql_cast
from sqlalchemy.dialects.postgresql import JSONB, JSONPATH, aggregate_order_by
from sqlalchemy.exc import IntegrityError as SAIntegrityError
from sqlalchemy.orm import defer
from sqlalchemy.orm.attributes import set_committed_value
from sqlalchemy.orm.util import AliasedClass

from ditto.api_models.agent_status import AgentStatus
from ditto.api_models.confirmation_bundles import (
    ConfirmationBundleMode,
    ConfirmationBundleSettings,
    confirmation_capable,
    supports_confirmation,
)
from ditto.db.builtin_oracle import is_submission
from ditto.db.errors import IntegrityError as DbIntegrityError
from ditto.db.models import (
    Agent,
    AgentKingship,
    ConfirmationBundle,
    ConfirmationBundleSettingsRevision,
    ConfirmationBundleSubject,
    ConfirmationBundleTicket,
    ConfirmationScore,
    EvaluationPayment,
    OwnerAttestation,
    Score,
)
from ditto.db.queries.agents import get_agent_by_id
from ditto.db.queries.confirmation_scores import not_voided
from ditto.db.queries.inference import LeaseModelUsage
from ditto.score_order import (
    owner_family_order_terms,
    score_order_key,
    score_order_terms,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from sqlalchemy.ext.asyncio import AsyncSession
    from sqlalchemy.sql.selectable import LateralFromClause


# A run must administer the *full* benchmark to be ranked on the leaderboard and
# to earn emissions. The dittobench-api run-size profiles are small = 6 tool + 6
# memory = 12 cases, medium ~= 42, full = 60 tool + 50 memory + 4 isolation ~=
# 114 (dittobench-api internal/gen/gen.go Profiles). A smaller profile omits the
# hard anti-overfit memory categories (injection-resistance, aggregation-count,
# assistant-recall) entirely — its 6-case memory suite is trivially aced (a
# "100% memory" is a small-sample artifact), so the composite is neither
# comparable across miners nor discriminative. This floor cleanly separates full
# (~114) from the smoke/practice profiles (small 12, medium ~42); runs below it
# are surfaced as "provisional" (eligible=False) but never ranked or folded into
# weights. Keep in sync with the validator's MIN_ELIGIBLE_CASES
# (ditto-subnet ditto/validator/weights.py).
MIN_ELIGIBLE_CASES = 100

# The validator pool size: a submission is scored by this many independent
# validators (the k=3 model), and its canonical score is the MEDIAN of their
# composites, so a single generous or harsh validator cannot move it. The
# platform issues at most this many tickets per agent (``validator_tickets``)
# and finalizes an agent (``evaluating -> scored``) once it has this many
# scores. Keep in sync with the ticket-issue cap and the validator quorum.
SCORING_QUORUM = 3

# 1.7976931348623157e308 — the float8 maximum, as PostgreSQL renders its 309-digit
# plain decimal (str(float8 max) rounds to 1.7976931348623157e+308, but JSONB
# normalizes stored JSON numbers to the full digit string, so the range guard
# compares text against this exact boundary). Anything at or below it casts
# finite; the next integer up overflows.
_FLOAT8_MAX_TEXT = (
    "1797693134862315708145274237317043567980705675258449965989174768031"
    "572607800285387605895586327668781715404589535143824642343213268894"
    "641827684675467035375169860499105765512820762454900903893289440758"
    "685084551339423045832369032229481658085593321233482747978262041447"
    "23168738177180919299881250404026184124858368"
)
assert len(_FLOAT8_MAX_TEXT) == 309


def _is_ranked() -> ColumnElement[bool]:
    """SQL predicate for a *ranked* run: it administered the full benchmark AND
    scored a positive composite. Both gates mirror the validator's weight fold:
    ``filter_eligible`` drops sub-floor runs and ``compute_weights`` then drops
    ``composite <= 0`` (a failed/zero run earns nothing). Without the second gate
    a full run that scored 0.000 is crowned #1 over a higher provisional run,
    which is exactly what the fold refuses to pay. Keep the two in lockstep.
    """
    return and_(Score.n >= MIN_ELIGIBLE_CASES, Score.composite > 0.0)


# How far an ancestor's score may sit from the score a generation now defends
# and still hand it the lineage's arrival time. The two directions are different
# questions and use different numbers.
#
# The ceiling (this constant, decayed) asks "did the owner fall out of a reign?"
# Tight, because a regression should lose seniority at once. Sharing the
# dethrone band here is what let an ancestor that never led confer a later
# match: on 2026-08-13 an ancestor scoring 0.996348 — measurably behind a rival
# sitting at 0.997012 since two days earlier — was inside the decayed 0.003164
# band and backdated a generation that had merely *matched* that rival.
#
# The floor (:func:`_crown_anchor_floor`) asks the opposite: "did iterating
# cost a sitting miner its incumbency?" That floor is the undecayed dethrone
# margin, not one benchmark step. A one-step floor still forfeited a legitimate
# reign: on 2026-08-22 goal v10 at official 0.889 shipped v11 at 0.893 — a
# 0.004 gain, inside ``KOTH_MARGIN`` — and the reset clock handed champion to
# a rival that arrived in between with a *lower* official score. A challenger
# needs 0.007 to take the crown; charging seniority for a smaller improvement
# is a pure penalty for uploading a better agent.
#
# The band cannot be zero: an owner that resubmits at a plateau must keep its
# reign, which is the entire reason the anchor is a lineage value and not the
# winning tarball's upload time. A jump larger than the dethrone margin still
# resets, so a planted low score cannot backdate a massive improvement.
CROWN_ANCHOR_MARGIN = 0.0005
# Bench v9 scores 251 memory cases in half-point steps and averages against a
# tool mean, so the smallest composite change a miner can possibly produce is
# 0.25/251 = 0.000996. Kept as a floor under the improvement test so a future
# tighter ``KOTH_MARGIN`` cannot shrink below one real move of the benchmark.
# Not decayed: quantization does not shrink as scores bunch.
MIN_RESOLVABLE_COMPOSITE_STEP = 0.001


def _crown_band(
    defended_score: ColumnElement[Any], bench_version: ColumnElement[Any]
) -> ColumnElement[Any]:
    """How far *above* the defended score an ancestor may sit, in SQL.

    The band's ceiling. :func:`_crown_anchor_floor` is the other side, and it is
    deliberately looser: an owner that regressed out of a reign should lose it
    immediately, while an owner that improved past an ancestor should not lose
    anything at all.

    :data:`CROWN_ANCHOR_MARGIN` scaled by the same versioned high-score decay
    the fold uses (:func:`ditto.api_server.koth._dethrone_band_scale`), so a
    saturated board tightens the seniority test exactly where scores bunch and
    an unearned inheritance is worth the most. It is deliberately *not* the
    dethrone band's flat term, and never the statistical half: standard errors
    move under every retest and would make a lineage's provenance wobble with
    measurement noise rather than with what it actually achieved.

    ``defended_score`` is the score of the generation the anchor is being
    resolved *for*, not the family's best. Measuring from the family's best
    makes the best row admit itself unconditionally, so an early high-water
    generation kept conferring its arrival time to later, worse ones however
    tight this band became — the defect #748 aimed at and could not reach.

    Platform-side and consensus-safe by construction. ``/scoring/scores`` serves
    the resolved anchor as ``LedgerEntry.first_seen``, and the validator folds
    the ledger exactly as served, so this band reaches every validator on its
    next read at any protocol version — there is no second copy to keep aligned
    and no version gate to stage.
    """
    from ditto.api_server.koth import (
        KOTH_BAND_DECAY_MIN_BENCH_VERSION,
        KOTH_BAND_DECAY_RATE,
        KOTH_BAND_DECAY_START_COMPOSITE,
    )

    bounded = func.least(
        func.greatest(defended_score, KOTH_BAND_DECAY_START_COMPOSITE), 1.0
    )
    return case(
        (
            bench_version >= KOTH_BAND_DECAY_MIN_BENCH_VERSION,
            CROWN_ANCHOR_MARGIN
            * func.exp(
                -KOTH_BAND_DECAY_RATE * (bounded - KOTH_BAND_DECAY_START_COMPOSITE)
            ),
        ),
        else_=CROWN_ANCHOR_MARGIN,
    )


def _crown_anchor_floor(
    defended_score: ColumnElement[Any], bench_version: ColumnElement[Any]
) -> ColumnElement[Any]:
    """How far *below* the defended score an ancestor may sit, in SQL.

    The ceiling (:func:`_crown_band`) with the undecayed dethrone margin
    (:data:`~ditto.api_server.koth.KOTH_MARGIN`) as a floor beneath it, so
    iterating inside the hysteresis gate cannot forfeit seniority.

    The two directions answer different questions, which is why they are
    different numbers. Above the defended score: "is this a reign the owner has
    fallen out of?" — tight, because regressing out of a score should cost the
    seniority for it at once. Below it: "did uploading a better agent cost the
    owner its incumbency?" — and a gain smaller than the amount a challenger
    needs to take the crown cannot earn a new one, so treating it as a
    different score is a pure penalty for improving.
    :data:`MIN_RESOLVABLE_COMPOSITE_STEP` stays in the ``greatest`` so a
    future tighter margin cannot shrink below one real move of the benchmark.
    """
    from ditto.api_server.koth import KOTH_MARGIN

    return func.greatest(
        _crown_band(defended_score, bench_version),
        KOTH_MARGIN,
        MIN_RESOLVABLE_COMPOSITE_STEP,
    )


@dataclass(frozen=True)
class LedgerFamilyMember:
    """Minimal identity and score needed to render one grouped board child."""

    agent_id: UUID
    agent_name: str
    agent_version: int | None
    canonical_composite: float
    official_composite: float | None = None
    """Continual / ranking composite for this generation, when known.

    The compact board must show this, not ``canonical_composite``. The
    three-validator median is a different estimator; pairing it with a
    retest-seed chip made later uploads look like they outranked the
    representative.
    """
    submitted_at: datetime | None = None
    """When this generation arrived, for readers explaining the crown anchor.

    Optional because the grouped ledger read projects only the columns its own
    SQL selects; the leaderboard path rebuilds these members from
    :func:`list_submission_family_members`, which carries the timestamp. A
    reader that has it can point at the exact generation supplying
    :attr:`LedgerRow.crown_first_seen` instead of asking the viewer to infer it.
    """
    miner_hotkey: str | None = None
    """The generation's own hotkey, which need not be the winner's.

    An owner family is resolved across attested payment roots, so seniority can
    legitimately be inherited from a sibling on a *different* hotkey. Publishing
    it is the point: that inheritance is invisible otherwise, and reads as a bug
    to anyone comparing the board's hotkeys against the champion.
    """


@dataclass(frozen=True)
class LedgerScoreProofRow:
    """Narrow score projection used to build validator ledger receipts.

    A full :class:`Score` carries the per-case audit blob in ``details``.  The
    validator ledger needs only four small evidence keys from that blob, so
    selecting whole ORM rows for every quorum shipped the entire score corpus
    to the API process on every validator poll.
    """

    agent_id: UUID
    validator_hotkey: str
    run_id: str
    composite: float
    seed: int
    bench_version: int
    signature: str | None
    details: dict | None
    n: int | None = None
    payout_signature: str | None = None


@dataclass(frozen=True)
class LedgerRow:
    """One entry of the best-eligible-score-per-payment-coldkey ledger.

    The immutable value object :func:`list_eligible_ledger` returns and the
    ``GET /scoring/scores`` endpoint maps onto the ``LedgerEntry`` wire model.
    ``first_seen`` is *this agent's* upload time: the anti-copy comparison, the
    scoring gate and the public board all need the literal fact of when this
    tarball arrived. :attr:`crown_first_seen` is the lineage-level answer to the
    same question and is what the KOTH fold orders on — see
    :attr:`fold_first_seen`.
    """

    miner_hotkey: str
    agent_id: UUID
    composite: float
    tool_mean: float
    memory_mean: float
    first_seen: datetime
    sha256: str
    size_bytes: int | None
    run_id: str
    seed: int
    validator_hotkey: str
    signature: str | None
    status: AgentStatus
    miner_coldkey: str | None = None
    """Payment-time owner identity used to enforce one emission position.

    This is moderation-only metadata and is not exposed on the public scoring
    wire model. ``None`` is retained for legacy rows that predate payments.
    """
    emission_owner_root: str | None = None
    """Canonical payment/attestation owner component used for one-position
    ranking. Internal only; never exposed on public or validator wire models."""
    bench_version: int = 1
    content_fingerprint: dict | None = None
    """Shingle MinHash sketch of the tarball source (see
    :mod:`ditto.api_server.fingerprint`); the gate's content-level anti-copy
    signal. ``None`` for rows uploaded before fingerprinting or with an
    unreadable tarball. Defaulted so it need not be threaded through the
    validator ledger *wire* model — it is moderation-only, never exposed."""
    structural_fingerprint: dict | None = None
    """AST-level structural sketch of the crate (computed by dittobench, written at
    score time); the gate's rename-resistant anti-copy signal. Same ``{v,k,card,m}``
    shape as ``content_fingerprint``. ``None`` before this landed / no parseable
    Rust. Moderation-only, never exposed on the wire."""
    normalized_source_hash: str | None = None
    """exact-repack hash of the canonicalized source (see
    :func:`ditto.api_server.fingerprint.compute_normalized_source_hash`); the gate's
    equality anti-copy signal, held unconditionally on a match like exact
    ``sha256``. ``None`` before this landed or for an unreadable tarball.
    Moderation-only, never exposed on the wire."""
    prompt_fingerprint: dict | None = None
    """Prompt-surface sketch (see
    :func:`ditto.api_server.fingerprint.compute_prompt_fingerprint`). Shadow signal:
    surfaced so the gate can note a corroborating prompt overlap in a hold's audit
    reason, but not a hold trigger on its own (honest agents share harness
    scaffolding prompts). ``None`` before this landed / no prompt-length literal.
    Moderation-only, never exposed on the wire."""
    code_embedding: list | None = None
    """Code-embedding vector (see :mod:`ditto.api_server.embedding`). Shadow
    signal: surfaced so the gate can cosine-compare it against a candidate (only
    when ``code_embed_model`` matches — a cross-model cosine is meaningless), but not
    yet a hold trigger. ``None`` before this landed / embedder disabled / embed
    failed. Moderation-only, never exposed on the wire."""
    code_embed_model: str | None = None
    """``model@revision`` provenance tag of :attr:`code_embedding`. Gates cosine
    comparisons to same-model vectors and drives re-embed sweeps on a model bump."""
    median_ms: int = 0
    """Median per-case latency (ms) of the winning run — public benchmark telemetry."""
    n: int = 0
    """Number of cases scored in the winning run — public benchmark telemetry."""
    eligible: bool = False
    """Whether this run is *ranked*: it administered the full benchmark
    (``n >= MIN_ELIGIBLE_CASES``) **and** scored a positive composite
    (:func:`_is_ranked`). ``False`` marks either a smoke/practice run (small/medium
    profile) or a full run that scored 0.000; both are surfaced for transparency
    but never ranked or folded into weights, matching the validator's two-gate
    fold — see :data:`MIN_ELIGIBLE_CASES`."""
    shadow: bool = False
    """Whether the owner submitted this in *shadow mode* (``agents.shadow``).

    A shadow submission is graded and screened normally and keeps its composite,
    but is forced ``eligible = False`` regardless of how it scores, so the
    submitter still sees real feedback while the run never ranks, never earns
    weight, and never counts toward a bench-version quorum. This lets a caller
    tell ``eligible = False`` because *shadow* apart from ``eligible = False``
    because sub-floor (a partial profile or a 0.000 composite). The validator
    ledger drops these rows whole, because its wire entry has no ``eligible``."""
    details: dict | None = None
    """The winning run's opaque telemetry blob (``scores.details``): models used,
    bench_version, dataset_sha256, per-category means, token spend, and the
    per-case breakdown. The public leaderboard exposes a **safe subset** (never
    ``per_case``, which carries the answer key); validator-gated endpoints may
    read it whole. ``None`` for rows scored before details were persisted."""
    official_composite: float | None = None
    """Continual-retest score used to choose the owner's representative.

    Computed in PostgreSQL before owner-family reduction. Historical reads and
    eras where continual aggregation is inactive carry the canonical median.
    This scalar is safe for list/ranking consumers; it never requires loading
    the score ``details`` JSON.
    """
    stored_composite_stderr: float | None = None
    """Small ranking scalar projected from score details after winner selection.

    Populated from the fetched details blob, from the ``composite_stderr`` key
    when a ``details_keys`` projection is requested (include it in the key set
    or this field reads None), or from a standalone scalar extraction when no
    details are shipped at all.
    """
    family_members: tuple[LedgerFamilyMember, ...] = ()
    """Compact owner-family rows, populated only for leaderboard list reads."""
    crown_first_seen: datetime | None = None
    """When this owner's lineage *first arrived* at the score it now defends.

    The KOTH fold makes the earliest entry the provisional champion and requires
    every later one to clear an indifference band (:func:`ditto.api_server.koth
    ._dethrone_decision`), so whatever it orders on decides who holds a tie. Left
    on :attr:`first_seen` that anchor is the *winning submission's* upload time,
    which a miner forfeits every time its representative row changes — and the
    representative changes on any resubmission the continual mean prefers, not
    only on an improvement. The consequence was backwards: two agents tied at the
    top, and the one that kept iterating handed the crown to the one that stood
    still.

    So the anchor is the lineage's, not the submission's: the earliest
    :attr:`first_seen` among this owner's ``scored`` agents that are at *this
    row's* ``bench_version`` and within the asymmetric crown-anchor window of
    *this row's* own official score. Below the defended score the window is the
    dethrone margin, so a sub-hysteresis improvement keeps the earlier clock;
    above it the window is the tight :data:`CROWN_ANCHOR_MARGIN`, so a
    regression loses seniority at once. An early low-scoring submission
    confers nothing; the version match keeps the comparison on one scale;
    ``scored`` excludes banned and rejected generations. This row always
    satisfies its own filter, so the anchor can only ever move *earlier* —
    never later than :attr:`first_seen`.

    The comparison is against this row and not the family's best, and that is
    load-bearing. A family-relative band lets the best row admit itself, so an
    early high-water generation kept conferring its arrival time to later,
    *worse* siblings — the owner defended a score its own lineage had already
    beaten and lost. Tightening the band cannot fix that, because the ancestor
    doing the damage is the reference the band is measured from.

    ``None`` on rows built outside the owner-family query (provisional
    ``evaluating`` rows, moderation fixtures); :attr:`fold_first_seen` falls back
    to :attr:`first_seen` there, which is exactly the pre-anchor behaviour.
    Factor-aware consumers replace this derived value after resolving final
    scores, because SQL cannot know the frozen Platform factor while selecting
    the raw owner family.
    """
    v9_confirmation: dict[str, Any] | None = None
    """Signed full-confirmation receipt for an enforce-mode Bench v9 row.

    ``None`` for every pre-v9 row and whenever the global confirmation policy
    is off or shadow.  The ordinary signed score fields above are never
    rewritten; consumers independently validate this separate receipt before
    using its derived full composite.
    """

    @property
    def fold_first_seen(self) -> datetime:
        """The anchor the KOTH champion fold and the canonical rank order on.

        Every consumer that reproduces or serves the fold, the public ``rank``,
        or a queue floor reads this. Consumers that mean "when did this tarball
        arrive" — anti-copy priority, the scoring gate, the public board's
        displayed upload timestamp — keep reading :attr:`first_seen`. Splitting
        them is the point: those two questions had one answer, and ranking was
        charging a miner its seniority for iterating.
        """
        return self.crown_first_seen or self.first_seen

    dueling_season_id: UUID | None = None
    """Bench v16+: the season of the representative score (the evidence the
    fold reads). A v16 row without it never ranks or pays."""
    dueling: dict | None = None
    """Bench v16+: the representative score's signed ``details.dueling``."""
    superseded_rerun: bool = False
    """A newer finalized run of this exact artifact exists in the same owner family.

    ``--allow-identical-rescore`` buys another seeded evaluation of the same
    tarball as a separate ``agent_id``. If every such run competed on score, the
    owner would be represented by the luckiest draw, and paying to re-roll would
    be a lottery (SN-485). Instead the newest finalized run of one
    ``(owner root, sha256)`` represents that content, and the older runs are
    demoted behind every current row of the family
    (:func:`~ditto.score_order.owner_family_key`). Distinct versions still
    compete on score as before. Only a ranked run supersedes a ranked run: a
    0.000, partial-profile or shadow rerun is a failed run, not a new draw.
    Internal only. It never appears on a wire model.
    """


@dataclass(frozen=True)
class SubmissionFamilyMemberRow:
    """One finalized full-benchmark generation in an owner's ranking family."""

    owner: str
    agent_id: UUID
    agent_name: str
    agent_version: int | None
    miner_hotkey: str
    canonical_composite: float
    submitted_at: datetime


async def list_submission_family_members(
    session: AsyncSession,
    *,
    bench_version: int,
) -> dict[str, list[SubmissionFamilyMemberRow]]:
    """Return every finalized ranked generation grouped by emission owner.

    The leaderboard intentionally publishes one representative per canonical
    owner root. Payment-time coldkeys and active signed owner attestations are
    both edges in that root, so this companion read must use the same grouping
    as rank suppression. Otherwise an attested sibling disappears completely:
    it receives no rank but is also absent from the representative's family.
    """
    rows = (
        await session.execute(
            select(
                Agent.agent_id,
                Agent.name,
                Agent.version,
                Agent.miner_hotkey,
                Agent.created_at,
                EvaluationPayment.miner_coldkey,
                Score.validator_hotkey,
                Score.composite,
            )
            .join(Score, Score.agent_id == Agent.agent_id)
            .outerjoin(EvaluationPayment, EvaluationPayment.agent_id == Agent.agent_id)
            .where(
                Agent.status.in_((AgentStatus.SCORED, AgentStatus.LIVE)),
                Score.bench_version == bench_version,
                Score.n >= MIN_ELIGIBLE_CASES,
            )
            .order_by(Agent.created_at, Agent.agent_id, Score.validator_hotkey)
        )
    ).all()

    by_agent: dict[UUID, list[Any]] = defaultdict(list)
    for row in rows:
        by_agent[row.agent_id].append(row)

    loaded_members: list[SubmissionFamilyMemberRow] = []
    for agent_id, score_rows in by_agent.items():
        if len({row.validator_hotkey for row in score_rows}) < SCORING_QUORUM:
            continue
        first = score_rows[0]
        owner = emission_owner(
            miner_hotkey=first.miner_hotkey,
            miner_coldkey=first.miner_coldkey,
        )
        loaded_members.append(
            SubmissionFamilyMemberRow(
                owner=owner,
                agent_id=agent_id,
                agent_name=first.name,
                agent_version=first.version,
                miner_hotkey=first.miner_hotkey,
                canonical_composite=float(median(row.composite for row in score_rows)),
                submitted_at=first.created_at,
            )
        )

    roots = await attested_emission_owner_roots(
        session,
        [(member.miner_hotkey, member.owner) for member in loaded_members],
    )
    families: dict[str, list[SubmissionFamilyMemberRow]] = defaultdict(list)
    for root, member in zip(roots, loaded_members, strict=True):
        families[root].append(
            SubmissionFamilyMemberRow(
                owner=root,
                agent_id=member.agent_id,
                agent_name=member.agent_name,
                agent_version=member.agent_version,
                miner_hotkey=member.miner_hotkey,
                canonical_composite=member.canonical_composite,
                submitted_at=member.submitted_at,
            )
        )

    for members in families.values():
        members.sort(
            key=lambda member: (
                -member.canonical_composite,
                member.submitted_at,
                str(member.agent_id),
            )
        )
    return dict(families)


@dataclass(frozen=True)
class MemoryLeaderTimelinePoint:
    """One new all-time-high finalized memory score inside a benchmark era."""

    recorded_at: datetime
    bench_version: int
    agent_id: UUID
    agent_name: str
    miner_hotkey: str
    memory_mean: float
    composite: float
    score_count: int


async def list_memory_leader_timeline(
    session: AsyncSession,
    *,
    bench_versions: Sequence[int],
    not_before_by_version: Mapping[int, datetime] | None = None,
) -> list[MemoryLeaderTimelinePoint]:
    """Return the running best finalized miner memory score for each version.

    The score table stores one row per validator, so this read first rebuilds the
    canonical quorum median for every full-size finalized submission. It then
    emits only records that improve the best memory median seen so far within
    that immutable benchmark version. Optional per-version cutoffs are applied
    before the running-high reduction so pre-release rows cannot suppress a
    legitimate record. Third-party reference runs are not stored here and
    cannot enter this result.

    Reduction stays in Python for identical SQLite/Postgres semantics and to
    avoid dialect-specific percentile functions. The covering timeline index
    keeps the source read cheap as historical score eras grow, and the caller
    passes a bounded window of versions rather than the whole ledger.
    """

    versions = tuple(sorted({int(version) for version in bench_versions}))
    if not versions:
        return []

    rows = (
        await session.execute(
            select(
                Score.bench_version,
                Score.agent_id,
                Score.validator_hotkey,
                Score.memory_mean,
                Score.composite,
                Score.updated_at,
                Agent.name,
                Agent.miner_hotkey,
            )
            .join(Agent, Agent.agent_id == Score.agent_id)
            .where(
                Score.bench_version.in_(versions),
                Score.n >= MIN_ELIGIBLE_CASES,
                Agent.status.in_((AgentStatus.SCORED, AgentStatus.LIVE)),
            )
            .order_by(
                Score.bench_version,
                Score.agent_id,
                Score.updated_at,
                Score.validator_hotkey,
            )
        )
    ).all()

    grouped: dict[tuple[int, UUID], list[Any]] = defaultdict(list)
    for row in rows:
        grouped[(int(row.bench_version), row.agent_id)].append(row)

    finalized: list[MemoryLeaderTimelinePoint] = []
    for (bench_version, agent_id), score_rows in grouped.items():
        if len({row.validator_hotkey for row in score_rows}) < SCORING_QUORUM:
            continue
        memory_mean = float(median(row.memory_mean for row in score_rows))
        composite = float(median(row.composite for row in score_rows))
        if composite <= 0.0:
            continue
        finalized.append(
            MemoryLeaderTimelinePoint(
                # A validator may replace its row with a new run. Plot the
                # platform-controlled acceptance time of the current canonical
                # value, not the row's original insert time.
                recorded_at=max(_as_utc(row.updated_at) for row in score_rows),
                bench_version=bench_version,
                agent_id=agent_id,
                agent_name=str(score_rows[0].name),
                miner_hotkey=str(score_rows[0].miner_hotkey),
                memory_mean=memory_mean,
                composite=composite,
                score_count=len(score_rows),
            )
        )

    if not_before_by_version:
        finalized = [
            point
            for point in finalized
            if point.bench_version not in not_before_by_version
            or point.recorded_at >= _as_utc(not_before_by_version[point.bench_version])
        ]

    finalized.sort(
        key=lambda point: (point.recorded_at, point.bench_version, str(point.agent_id))
    )
    best_by_version: dict[int, float] = {}
    timeline: list[MemoryLeaderTimelinePoint] = []
    for point in finalized:
        if point.memory_mean <= best_by_version.get(point.bench_version, -1.0):
            continue
        best_by_version[point.bench_version] = point.memory_mean
        timeline.append(point)
    return timeline


def emission_owner_key(
    *,
    agent: type[Agent] | AliasedClass[Agent] = Agent,
    payment: type[EvaluationPayment] | AliasedClass[EvaluationPayment] = (
        EvaluationPayment
    ),
) -> ColumnElement[str]:
    """Stable owner key for one-slot-per-owner selection.

    New uploads always carry an immutable payment-time coldkey. The hotkey
    fallback preserves legacy/test rows without accidentally collapsing every
    missing-payment row into one owner.

    The single authority for this expression. It is public and takes optional
    aliases because previous-generation carryover dedupes on the same notion of
    "who a miner is" and needs to compare two aliased agents inside one
    statement; a hand-rolled fourth copy of the case expression is exactly how
    the queue-rank preview came to disagree with the allocator about owners.
    Callers must join/outerjoin ``payment`` to ``agent`` themselves.
    """
    return func.coalesce(
        literal("coldkey:") + payment.miner_coldkey,
        literal("hotkey:") + agent.miner_hotkey,
    )


# Module-private alias kept so the two existing emission call sites below read
# unchanged.
_emission_owner_key = emission_owner_key


def emission_owner(*, miner_hotkey: str, miner_coldkey: str | None) -> str:
    """In-Python counterpart of :func:`emission_owner_key`.

    Preview and overlay code that groups already-loaded rows must produce the
    same owner key the allocator's SQL does, or it reports a queue the
    validators will not honour. ``is None`` (not falsiness) mirrors the SQL
    ``IS NOT NULL`` exactly.
    """
    if miner_coldkey is not None:
        return f"coldkey:{miner_coldkey}"
    return f"hotkey:{miner_hotkey}"


async def attested_emission_owner_roots(
    session: AsyncSession,
    identities: Sequence[tuple[str, str]],
) -> list[str]:
    """Canonical owner roots for already-loaded ``(hotkey, raw owner)`` rows.

    Payment-time coldkeys and active, mutually signed owner attestations are
    both ownership edges.  Folding them together here preserves the existing
    one-coldkey/one-slot rule while ensuring a miner cannot occupy another
    emission slot merely by rotating both hotkey and coldkey after proving the
    two hotkeys have the same operator.

    The graph is intentionally evaluated at read time: revoking an attestation
    stops affecting future leaderboard/weight reads without rewriting any
    submission, score, payment, or historical audit row.
    """
    if not identities:
        return []

    from ditto.api_server.attestation import expected_netuid

    parent: dict[str, str] = {}

    def find(node: str) -> str:
        parent.setdefault(node, node)
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    def union(left: str, right: str) -> None:
        left_root = find(left)
        right_root = find(right)
        if left_root == right_root:
            return
        lo, hi = sorted((left_root, right_root))
        parent[hi] = lo

    for hotkey, raw_owner in identities:
        union(f"hotkey:{hotkey}", raw_owner)

    links = list(
        (
            await session.execute(
                select(OwnerAttestation.hotkey_lo, OwnerAttestation.hotkey_hi).where(
                    OwnerAttestation.netuid == expected_netuid(),
                    OwnerAttestation.revoked_at.is_(None),
                )
            )
        ).tuples()
    )
    for hotkey_lo, hotkey_hi in links:
        union(f"hotkey:{hotkey_lo}", f"hotkey:{hotkey_hi}")

    # A canonical root must not depend on which member of an attested family a
    # caller happened to load. Include the payment-owner edge for every linked
    # hotkey, even when that hotkey's submission was already suppressed from
    # the caller's ranked row set. Without this closure, a one-row leaderboard
    # and a two-row family read chose different roots for the same component.
    linked_hotkeys = {hotkey for pair in links for hotkey in pair}
    if linked_hotkeys:
        payment_owners = await session.execute(
            select(
                EvaluationPayment.miner_hotkey,
                EvaluationPayment.miner_coldkey,
            ).where(
                EvaluationPayment.miner_hotkey.in_(linked_hotkeys),
                EvaluationPayment.miner_coldkey.is_not(None),
            )
        )
        for hotkey, coldkey in payment_owners:
            union(f"hotkey:{hotkey}", f"coldkey:{coldkey}")

    return [find(f"hotkey:{hotkey}") for hotkey, _raw_owner in identities]


@dataclass(frozen=True)
class HealthRollup:
    """Aggregate subnet-health counters for the public dashboard.

    Everything here is derived from what the platform *actually* records —
    submissions and the scores validators report back. Run started/failed counts
    and set-weights latency are validator-side telemetry (wandb), not stored
    here, so this rollup deliberately omits a "success rate": the platform only
    ever sees a *successful* score, so it cannot honestly report failures.
    """

    miners: int
    """Distinct miners who have ever submitted an agent."""
    scored_miners: int
    """Distinct miners with a ``scored`` agent that has a score row (==
    leaderboard size — a stray scored-status row with no score is excluded)."""
    scored_agents: int
    """``scored`` agents that actually carry a score row (eligible submissions)."""
    last_scored_at: datetime | None
    """Newest platform score-write time — when a validator last scored anything."""
    total_scores: int
    """All validator score records currently stored by the platform."""
    scores_24h: int
    """Scores generated in the last 24h — scoring throughput."""
    avg_latency_ms: int | None
    """Mean of the per-score median case latency (ms), across all scores."""


_HEALTH_WINDOW = timedelta(hours=24)


def _as_utc(dt: datetime) -> datetime:
    """Coerce a possibly-naive DB timestamp to aware UTC.

    ``TIMESTAMP(timezone=True)`` round-trips as aware on Postgres but can come
    back naive on the SQLite unit-test fallback; treat naive as UTC so the 24h
    window comparison is dialect-independent.
    """
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


async def get_public_health(session: AsyncSession, *, now: datetime) -> HealthRollup:
    """Compute the public subnet-health rollup as of ``now`` (aware UTC).

    Two cheap reads: a conditional-aggregate over ``agents`` for the miner/agent
    counts, and a scan of ``(updated_at, median_ms)`` over ``scores`` reduced in
    Python. Public activity uses the platform-controlled write timestamp rather
    than the validator-supplied report ``generated_at`` provenance field. The
    Python reduction (rather than a SQL time filter + window) keeps the 24h
    cutoff and the naive/aware timestamp handling identical across Postgres and
    the SQLite test fallback; the ``scores`` table is small at subnet scale (one
    row per agent per validator).
    """
    total_miners = (
        await session.execute(
            select(func.count(func.distinct(Agent.miner_hotkey))).where(is_submission())
        )
    ).scalar_one()

    # Scored counts require an actual ``scores`` row (INNER JOIN), so they can
    # never contradict the leaderboard: a stray ``scored``-status agent with no
    # score row is not "scored" for public purposes. Distinct-count both because
    # the join fans out one row per validator that scored the agent.
    scored = (
        await session.execute(
            select(
                func.count(func.distinct(Agent.miner_hotkey)),
                func.count(func.distinct(Agent.agent_id)),
            )
            .select_from(Agent)
            .join(Score, Score.agent_id == Agent.agent_id)
            .where(Agent.status == AgentStatus.SCORED)
        )
    ).one()

    rows = (await session.execute(select(Score.updated_at, Score.median_ms))).all()
    cutoff = now - _HEALTH_WINDOW
    generated = [_as_utc(r[0]) for r in rows]
    return HealthRollup(
        miners=int(total_miners),
        scored_miners=int(scored[0]),
        scored_agents=int(scored[1]),
        last_scored_at=max(generated) if generated else None,
        total_scores=len(rows),
        scores_24h=sum(1 for g in generated if g >= cutoff),
        avg_latency_ms=(round(sum(r[1] for r in rows) / len(rows)) if rows else None),
    )


async def upsert_score(
    session: AsyncSession,
    *,
    agent_id: UUID,
    validator_hotkey: str,
    # No default. This writes the score ledger, and a defaulted era is exactly
    # the bug the floor exists to make impossible: a caller that forgot the
    # kwarg used to silently write v2, and would now take a CheckViolation from
    # ``scores_bench_version_floor`` at runtime instead. Required means the
    # mistake is a TypeError at the call site.
    bench_version: int,
    run_id: str,
    seed: int,
    composite: float,
    tool_mean: float,
    memory_mean: float,
    median_ms: int,
    n: int,
    generated_at: datetime,
    signature: str | None = None,
    payout_signature: str | None = None,
    details: dict | None = None,
    model_usage: LeaseModelUsage | None = None,
    gate_evidence: dict | None = None,
    dueling_season_id: UUID | None = None,
    dueling: dict | None = None,
) -> None:
    """Insert or update the score for ``(agent_id, validator_hotkey)``.

    Runs inside the caller-owned transaction (``async with
    session.begin():``) so the score write and the agent status transition
    commit atomically. Re-reporting the same ``run_id`` is idempotent; a new
    ``run_id`` overwrites the validator's prior score for this agent.

    ``model_usage`` is the lease's measured language-model spend. When it is
    ``None`` the three ``model_*`` columns are left untouched rather than
    written as ``NULL``: an unmeasured re-report must not erase a measurement
    an earlier report already made.

    ``gate_evidence`` is the typed bench v13+ gate projection
    (:func:`ditto.api_server.gate_evidence.build_gate_evidence`). Unlike the
    model columns it is overwritten on every report, ``None`` included: it
    describes *this* run, and a re-score that carries no evidence must not
    keep showing the previous run's verdict.

    ``dueling_season_id`` and ``dueling`` (bench v16+) are the season and the
    signed ``details.dueling`` aggregates of *this* run, overwritten on every
    report like ``gate_evidence``.

    ``payout_signature`` is *this* run's payout receipt (#2661), overwritten on
    every report, ``None`` included: it binds the run's ``run_id`` and ``n``, so
    a re-score without one must not keep serving the previous run's receipt.

    Raises:
        DbIntegrityError: Any constraint violation on ``scores`` (the FK to
            ``agents`` when ``agent_id`` is unknown, or a CHECK on a value
            outside its declared range). These indicate a caller bug — the
            handler validates ranges + agent existence first — so the
            envelope catch-all maps them to HTTP 500.
    """
    existing = await session.get(Score, (agent_id, bench_version, validator_hotkey))
    if existing is None:
        session.add(
            Score(
                agent_id=agent_id,
                validator_hotkey=validator_hotkey,
                bench_version=bench_version,
                run_id=run_id,
                seed=seed,
                composite=composite,
                tool_mean=tool_mean,
                memory_mean=memory_mean,
                median_ms=median_ms,
                n=n,
                generated_at=generated_at,
                signature=signature,
                payout_signature=payout_signature,
                details=details,
                gate_evidence=gate_evidence,
                dueling_season_id=dueling_season_id,
                dueling=dueling,
                model_calls=None if model_usage is None else model_usage.chat_calls,
                model_prompt_tokens=(
                    None if model_usage is None else model_usage.prompt_tokens
                ),
                model_completion_tokens=(
                    None if model_usage is None else model_usage.completion_tokens
                ),
            )
        )
    else:
        existing.run_id = run_id
        existing.seed = seed
        existing.composite = composite
        existing.tool_mean = tool_mean
        existing.memory_mean = memory_mean
        existing.median_ms = median_ms
        existing.n = n
        existing.generated_at = generated_at
        existing.signature = signature
        existing.payout_signature = payout_signature
        existing.details = details
        existing.gate_evidence = gate_evidence
        existing.dueling_season_id = dueling_season_id
        existing.dueling = dueling
        if model_usage is not None:
            existing.model_calls = model_usage.chat_calls
            existing.model_prompt_tokens = model_usage.prompt_tokens
            existing.model_completion_tokens = model_usage.completion_tokens
    try:
        await session.flush()
    except SAIntegrityError as e:
        raise DbIntegrityError(f"scores upsert violated constraint: {e.orig}") from e


async def list_scores_for_agent(
    session: AsyncSession,
    *,
    agent_id: UUID,
    bench_version: int | None = None,
) -> list[Score]:
    """Return every validator's score for ``agent_id`` (unordered).

    Used by weight computation / leaderboard reads that aggregate across
    the validator set. Returns an empty list when no validator has scored
    the agent yet.
    """
    if bench_version is None:
        from ditto.db.queries.benchmark_rollout import active_bench_version

        bench_version = await active_bench_version(session)
    stmt = select(Score).where(
        Score.agent_id == agent_id, Score.bench_version == bench_version
    )
    result = await session.execute(stmt)
    return list(result.scalars().all())


async def get_score_for_validator(
    session: AsyncSession,
    *,
    agent_id: UUID,
    validator_hotkey: str,
    run_id: str | None = None,
) -> Score | None:
    """One validator's recorded score row for an agent, or ``None``.

    Backs the transcript upload path: the declared ``transcript_sha256`` in
    this row's details is what an uploaded artifact's bytes must hash to.
    When an agent has been scored across multiple benchmark eras by the same
    validator (e.g. a rollout cohort member scored on both v18 and v19),
    ``run_id`` selects the exact score row whose transcript is being uploaded.
    """
    stmt = select(Score).where(
        Score.agent_id == agent_id,
        Score.validator_hotkey == validator_hotkey,
    )
    if run_id is not None:
        stmt = (
            stmt.where(Score.run_id == run_id)
            .order_by(Score.bench_version.desc())
            .limit(1)
        )
    result = await session.execute(stmt)
    return result.scalar_one_or_none()


# Agents whose scoring has settled into a public, non-provisional state. A held
# copy (``ath_pending_review``) is deliberately excluded — its score is not yet
# public and surfacing "under review" before resolution would be premature.
_PUBLIC_SUBMISSION_STATUSES = (AgentStatus.SCORED, AgentStatus.LIVE)


@dataclass(frozen=True)
class SubmissionRow:
    """One finalized submission plus every validator's score for it.

    The value object behind the public per-submission transparency surface: the
    agent's dataset pin (``dataset_seed`` / ``dataset_sha256`` / ``run_size``)
    and the full set of per-validator :class:`Score` rows the median finalized
    on. ``last_scored_at`` is the most recent score time (the recency key the
    index sorts by).
    """

    agent_id: UUID
    miner_hotkey: str
    status: AgentStatus
    dataset_seed: int | None
    dataset_sha256: str | None
    dataset_run_size: str | None
    dataset_seed_block: int | None
    dataset_seed_block_hash: str | None
    last_scored_at: datetime | None
    scores: list[Score]


@dataclass(frozen=True)
class V9ConfirmationPublicProjection:
    """Current public contract state for one v9 subject."""

    result_status: Literal["base_only", "provisional", "full_confirmed"]
    full_confirmed_composite: float | None = None
    shadow_quality_composite: float | None = None
    longmem_mean_composite: float | None = None
    evidence_sha256: str | None = None
    receipt: dict[str, Any] | None = None


def _shadow_display_scores(
    subject: ConfirmationBundleSubject,
    bundle: ConfirmationBundle | None,
) -> tuple[float | None, float | None]:
    """Return display-only shadow mix and raw LongMem means.

    These never become reward authority. Enforce ranks through
    ``full_confirmed_composite`` and the signed receipt only.

    LongMem mean is read from completed shadow evidence even when ablations
    did not finish, so a measured ``0.000`` is visible instead of looking
    like the job never ran. Mix stays the stored full-quality value and is
    omitted when Platform did not compute it.
    """
    if (
        bundle is None
        or bundle.completion_mode != "shadow"
        or bundle.state != "completed"
    ):
        return None, None
    longmem: float | None = None
    root = bundle.evidence_root
    if isinstance(root, dict):
        envelope = root.get("longmemeval") or {}
        if envelope.get("status") == "completed":
            score = (envelope.get("evidence") or {}).get("score") or {}
            mean = score.get("longmem_mean_micros")
            if (
                isinstance(mean, int)
                and not isinstance(mean, bool)
                and 0 <= mean <= 1_000_000
            ):
                longmem = mean / 1_000_000
    mix = (
        subject.full_quality_micros / 1_000_000
        if subject.full_quality_micros is not None
        else None
    )
    return mix, longmem


async def v9_confirmation_public_projections(
    session: AsyncSession, *, agent_ids: Sequence[UUID]
) -> dict[UUID, V9ConfirmationPublicProjection]:
    """Project current mode without rewriting immutable bundle evidence."""

    ids = tuple(dict.fromkeys(agent_ids))
    if not ids:
        return {}
    enforcement_settings = await _v9_confirmation_enforcement_settings(session)
    rows = (
        await session.execute(
            select(
                ConfirmationBundleSubject,
                ConfirmationBundle,
                ConfirmationBundleTicket.deadline.label("ticket_deadline"),
            )
            .outerjoin(
                ConfirmationBundle,
                ConfirmationBundle.bundle_id == ConfirmationBundleSubject.bundle_id,
            )
            .outerjoin(
                ConfirmationBundleTicket,
                ConfirmationBundleTicket.ticket_id
                == ConfirmationBundle.completion_ticket_id,
            )
            .where(
                ConfirmationBundleSubject.agent_id.in_(ids),
                confirmation_capable(ConfirmationBundleSubject.bench_version),
            )
        )
    ).all()
    projections: dict[UUID, V9ConfirmationPublicProjection] = {}
    for subject, bundle, ticket_deadline in rows:
        completion_is_authoritative = bool(
            bundle is not None
            and (
                bundle.completion_mode == "enforce"
                or (
                    bundle.completion_mode == "shadow"
                    and enforcement_settings is not None
                    and bundle.profile_revision == enforcement_settings.profile_revision
                    and bundle.profile_checksum == enforcement_settings.profile_checksum
                )
            )
        )
        completed = bool(
            enforcement_settings is not None
            and bundle is not None
            and subject.result_status == "full_confirmed"
            and subject.full_effective_micros is not None
            and bundle.state == "completed"
            and bundle.qualification_status == "qualified"
            and completion_is_authoritative
            and bundle.completion_ticket_id is not None
            and ticket_deadline is not None
        )
        if completed:
            assert bundle is not None
            receipt = {
                "mode": "enforce",
                "result_status": "full_confirmed",
                "qualification_status": "qualified",
                "bundle_id": bundle.bundle_id,
                "ticket_id": bundle.completion_ticket_id,
                "ticket_deadline": ticket_deadline,
                "reporter_hotkey": bundle.reporter_hotkey,
                "bundle_signature": bundle.bundle_signature,
                "evidence_sha256": bundle.evidence_sha256,
                "evidence_root": bundle.evidence_root,
                "base_evidence_sha256": subject.base_evidence_sha256,
                "base_quality_micros": subject.base_quality_micros,
                "base_stderr_micros": subject.base_stderr_micros,
                "base_model_factor_bps": subject.base_model_factor_bps,
                "base_tool_factor_bps": subject.base_tool_factor_bps,
                "full_quality_micros": subject.full_quality_micros,
                "full_stderr_micros": subject.full_stderr_micros,
                "semantic_factor_bps": subject.semantic_factor_bps,
                "applied_factor_bps": subject.applied_factor_bps,
                "full_effective_micros": subject.full_effective_micros,
                "verified_at": bundle.verified_at,
            }
            mix, longmem = _shadow_display_scores(subject, bundle)
            projections[subject.agent_id] = V9ConfirmationPublicProjection(
                result_status="full_confirmed",
                full_confirmed_composite=subject.full_effective_micros / 1_000_000,
                shadow_quality_composite=mix,
                longmem_mean_composite=longmem,
                evidence_sha256=bundle.evidence_sha256,
                receipt=receipt,
            )
        else:
            mix, longmem = _shadow_display_scores(subject, bundle)
            projections[subject.agent_id] = V9ConfirmationPublicProjection(
                result_status=(
                    "provisional" if subject.bundle_id is not None else "base_only"
                ),
                shadow_quality_composite=mix,
                longmem_mean_composite=longmem,
                evidence_sha256=(
                    bundle.evidence_sha256
                    if bundle is not None and bundle.state == "completed"
                    else None
                ),
            )
    return projections


async def get_submission_scores(
    session: AsyncSession, *, agent_id: UUID
) -> SubmissionRow | None:
    """The full k=3 scoring record for one finalized agent, or ``None``.

    ``None`` when the agent does not exist or has not settled into a public
    status (still evaluating, or held for copy review) — callers map that to 404
    so a provisional agent's partial scores are never exposed.
    """
    agent = await get_agent_by_id(session, agent_id=agent_id)
    if agent is None or agent.status not in _PUBLIC_SUBMISSION_STATUSES:
        return None
    # Every version's rows, not just the active bench version: the public record
    # covers older + current runs (each row is version-labeled downstream), and
    # the submissions index batch-fetch is unfiltered the same way.
    scores = await list_public_agent_scores(session, agent_id=agent_id)
    last_scored_at = _as_utc(max(s.generated_at for s in scores)) if scores else None
    return SubmissionRow(
        agent_id=agent.agent_id,
        miner_hotkey=agent.miner_hotkey,
        status=agent.status,
        dataset_seed=agent.dataset_seed,
        dataset_sha256=agent.dataset_sha256,
        dataset_run_size=agent.dataset_run_size,
        dataset_seed_block=agent.dataset_seed_block,
        dataset_seed_block_hash=agent.dataset_seed_block_hash,
        last_scored_at=last_scored_at,
        scores=sorted(scores, key=lambda s: s.validator_hotkey),
    )


PUBLIC_CASE_RESULT_KEYS: tuple[str, ...] = (
    "category",
    "kind",
    "score",
    "correct",
    "latency_ms",
    "notes",
)
"""The ``details.per_case`` keys the public case view reads.

Keep this aligned with ``endpoints.public._safe_case_results``: it is the
whitelist that function publishes, and the public score projection below keeps
only these keys of each case."""


def public_score_details_projection() -> tuple[LateralFromClause, ColumnElement[Any]]:
    """``scores.details`` with each ``per_case`` entry cut to the public keys.

    Returns a LATERAL source to join onto ``scores`` and the projected column.

    ``per_case`` is almost all of a score's telemetry: on bench v15-v17 it is
    about 1.8 MB of JSON per row, most of it each case's tool ``catalog``, while
    the public pages publish six small fields per case. Decoding the whole blob
    in the API process for every public score read is what saturated it, so
    PostgreSQL builds the reduced document instead. Every other top-level key is
    returned unchanged, so the public projections that read them see the same
    values. Non-object cases and non-array or absent ``per_case`` values pass
    through as they are; case order is preserved.

    Each reference to a TOASTed column decompresses it again, so the document
    is read once in the LATERAL (``#> '{}'`` returns any JSON value unchanged;
    ``OFFSET 0`` stops the planner from inlining it back into each reference).
    Measured on prod for six v17 rows: 336 ms with four references, 51-66 ms
    this way, the same as serializing the full blob for the client.
    """
    document = (
        select(
            Score.details.op("#>", return_type=JSONB)(
                literal_column("'{}'::text[]")
            ).label("doc")
        )
        .correlate(Score)
        .offset(0)
        .lateral("public_details_source")
    )
    doc = document.c.doc
    cases = (
        func.jsonb_array_elements(doc.op("->", return_type=JSONB)(literal("per_case")))
        .table_valued("value", with_ordinality="ordinality")
        .alias("public_case")
    )
    reduced_case = case(
        (
            func.jsonb_typeof(cases.c.value) == literal("object"),
            func.jsonb_build_object(
                *(
                    part
                    for key in PUBLIC_CASE_RESULT_KEYS
                    for part in (literal(key), cases.c.value.op("->")(literal(key)))
                )
            ),
        ),
        else_=cases.c.value,
    )
    reduced_cases = (
        select(
            func.coalesce(
                func.jsonb_agg(aggregate_order_by(reduced_case, cases.c.ordinality)),
                func.jsonb_build_array(),
            )
        )
        .select_from(cases)
        .scalar_subquery()
    )
    has_case_array = and_(
        func.jsonb_typeof(doc) == literal("object"),
        func.jsonb_typeof(doc.op("->", return_type=JSONB)(literal("per_case")))
        == literal("array"),
    )
    projected = type_coerce(
        case(
            (
                has_case_array,
                doc.op("-", return_type=JSONB)(literal("per_case")).op(
                    "||", return_type=JSONB
                )(func.jsonb_build_object(literal("per_case"), reduced_cases)),
            ),
            else_=doc,
        ),
        JSONB,
    )
    return document, projected


async def list_public_agent_scores(
    session: AsyncSession, *, agent_id: UUID
) -> list[Score]:
    """One agent's score rows for a public page, oldest first.

    ``details`` holds :func:`public_score_details_projection`, set as the loaded
    value (not a pending change, so nothing is written back). Use these rows for
    public responses only: the per-case answer-key fields are not present.
    """
    document, public_details = public_score_details_projection()
    result = await session.execute(
        select(Score, public_details.label("public_details"))
        .join(document, true())
        .where(Score.agent_id == agent_id)
        .order_by(Score.created_at, Score.validator_hotkey)
        .options(defer(Score.details, raiseload=True))
    )
    scores: list[Score] = []
    for score, details in result:
        set_committed_value(score, "details", details)
        scores.append(score)
    return scores


async def list_public_submissions(
    session: AsyncSession, *, limit: int = 50
) -> list[SubmissionRow]:
    """Recent finalized submissions, most recently scored first.

    Two queries: pick the finalized agents by latest-score recency (capped to
    ``limit``), then batch-fetch their score rows and group in Python. The
    ``scores`` table is small at subnet scale, so this stays cheap.
    """
    recency = (
        select(
            Score.agent_id.label("agent_id"),
            func.max(Score.generated_at).label("last_scored"),
        )
        .group_by(Score.agent_id)
        .subquery()
    )
    stmt = (
        select(Agent, recency.c.last_scored)
        .join(recency, recency.c.agent_id == Agent.agent_id)
        .where(Agent.status.in_(_PUBLIC_SUBMISSION_STATUSES))
        .order_by(recency.c.last_scored.desc())
        .limit(limit)
    )
    rows = (await session.execute(stmt)).all()
    if not rows:
        return []
    agent_ids = [agent.agent_id for agent, _ in rows]
    # The index publishes counts, versions and median composites only, so the
    # score telemetry (up to ~2 MB of JSON per row) is never loaded. A future
    # read of it fails loudly instead of lazily reloading it.
    score_rows = (
        (
            await session.execute(
                select(Score)
                .where(Score.agent_id.in_(agent_ids))
                .options(
                    defer(Score.details, raiseload=True),
                    defer(Score.gate_evidence, raiseload=True),
                )
            )
        )
        .scalars()
        .all()
    )
    by_agent: dict[UUID, list[Score]] = {}
    for s in score_rows:
        by_agent.setdefault(s.agent_id, []).append(s)
    return [
        SubmissionRow(
            agent_id=agent.agent_id,
            miner_hotkey=agent.miner_hotkey,
            status=agent.status,
            dataset_seed=agent.dataset_seed,
            dataset_sha256=agent.dataset_sha256,
            dataset_run_size=agent.dataset_run_size,
            dataset_seed_block=agent.dataset_seed_block,
            dataset_seed_block_hash=agent.dataset_seed_block_hash,
            last_scored_at=_as_utc(last_scored) if last_scored else None,
            scores=sorted(
                by_agent.get(agent.agent_id, []), key=lambda s: s.validator_hotkey
            ),
        )
        for agent, last_scored in rows
    ]


async def list_scores_for_bench_version(
    session: AsyncSession, *, version: int, limit: int = 100, offset: int = 0
) -> tuple[list[tuple[Score, str]], int]:
    """Score rows scored under ``bench_version == version``, plus the total count.

    Returns ``([(score, miner_hotkey), ...], total)``, ordered deterministically
    (generated_at, agent_id, validator_hotkey) and paginated. Powers the retired-
    version corpus release, which serves the FULL unredacted per-case answer keys
    stored in ``scores.details`` — the caller must gate this to retired versions.
    Filters on the first-class version column bound to the ticket and signature;
    the JSON detail is advisory compatibility telemetry only.
    """
    base = (
        select(Score, Agent.miner_hotkey)
        .join(Agent, Agent.agent_id == Score.agent_id)
        .where(Score.bench_version == version)
    )
    total = (
        await session.execute(select(func.count()).select_from(base.subquery()))
    ).scalar_one()
    rows = (
        await session.execute(
            base.order_by(
                Score.generated_at.asc(),
                Score.agent_id.asc(),
                Score.validator_hotkey.asc(),
            )
            .limit(limit)
            .offset(offset)
        )
    ).all()
    return [(score, miner) for score, miner in rows], int(total)


async def list_miner_composite_history(
    session: AsyncSession,
    hotkeys: list[str],
    *,
    limit_per: int = 12,
    bench_versions: dict[str, int] | None = None,
) -> dict[str, list[float]]:
    """Per-miner composite trajectory (oldest→newest) for the trend sparkline.

    Returns ``{miner_hotkey: [composite, ...]}`` — every score row for the
    miner's agents, chronological, capped to the most recent ``limit_per``. This
    is the miner's score *over time* (across submissions + re-scores), which is
    aggregate-only (a composite series — no seeds, no per-case content). Empty
    dict for no hotkeys; a miner with a single score simply gets a length-1 list.

    One join + one pass; the ``scores`` table is small at subnet scale.
    """
    if not hotkeys:
        return {}
    stmt = (
        select(
            Agent.miner_hotkey,
            Score.composite,
            Score.generated_at,
            Score.bench_version,
        )
        .select_from(Score)
        .join(Agent, Agent.agent_id == Score.agent_id)
        .where(Agent.miner_hotkey.in_(hotkeys))
        .order_by(Agent.miner_hotkey, Score.generated_at.asc())
    )
    rows = (await session.execute(stmt)).all()
    out: dict[str, list[float]] = {}
    for hotkey, composite, _generated_at, score_version in rows:
        if bench_versions is None or bench_versions.get(hotkey) == score_version:
            out.setdefault(hotkey, []).append(float(composite))
    return {hotkey: series[-limit_per:] for hotkey, series in out.items()}


async def ranked_quorum_agent_ids(
    session: AsyncSession,
    *,
    bench_version: int,
    agent_ids: set[UUID] | None = None,
    require_v9_semantic_pass: bool = False,
) -> set[UUID]:
    """Eligible agent IDs holding a complete, RANKED quorum at ``bench_version``.

    Unlike :func:`count_ranked_quorum_agents`, this deliberately does not fold
    linked emission-owner families. Rollout activation uses it to prove that
    every frozen member completed a rankable full benchmark even when a legacy
    snapshot contains two members from one family.
    """
    ranked_score = _is_ranked()
    if require_v9_semantic_pass:
        if bench_version != 9:
            raise ValueError("v9 semantic evidence can only gate Bench v9")
        # Score ingestion has already verified the signature-bound v9 evidence
        # root and every derived field. Activation must additionally select a
        # median row whose frozen semantic gates passed. Without this predicate,
        # the rollout could promote shadow rows that explicitly report
        # zero-inference or incomplete case attribution merely because their
        # ordinary composite is positive.
        ranked_score = and_(
            ranked_score,
            Score.details["v9_base"]["semantic_gate_factor_bps"].as_integer() == 10_000,
        )
    score_scope = select(
        Score.agent_id.label("agent_id"),
        ranked_score.label("eligible"),
        func.count(Score.agent_id).over(partition_by=Score.agent_id).label("cnt"),
        func.row_number()
        .over(
            partition_by=Score.agent_id,
            order_by=(Score.composite.asc(), Score.validator_hotkey.asc()),
        )
        .label("srn"),
    ).where(
        Score.bench_version == bench_version,
        # Bench v16+: only the season window's rows make a quorum.
        await _score_season_scope(session, (bench_version,)),
    )
    if agent_ids is not None:
        if not agent_ids:
            return set()
        score_scope = score_scope.where(Score.agent_id.in_(agent_ids))
    per_version = score_scope.subquery()
    qualifying = (
        select(per_version.c.agent_id)
        .join(Agent, Agent.agent_id == per_version.c.agent_id)
        .where(
            Agent.status == AgentStatus.SCORED,
            # Shadow submissions are graded but never authoritative: they must
            # not count toward a bench-version quorum any more than they rank or
            # earn weight. Excluding them here keeps the authority switch and the
            # ledger's eligibility in agreement.
            Agent.shadow.is_(False),
            per_version.c.cnt >= SCORING_QUORUM,
            per_version.c.eligible,
            or_(
                per_version.c.srn * 2 == per_version.c.cnt,
                per_version.c.srn * 2 == per_version.c.cnt + 1,
            ),
        )
    )
    ranked = set(await session.scalars(qualifying))
    if not supports_confirmation(bench_version):
        return ranked
    enforcement_settings = await _v9_confirmation_enforcement_settings(session)
    if enforcement_settings is None:
        return ranked
    if not ranked:
        return set()
    confirmed = set(
        await session.scalars(
            select(ConfirmationBundleSubject.agent_id)
            .join(
                ConfirmationBundle,
                ConfirmationBundle.bundle_id == ConfirmationBundleSubject.bundle_id,
            )
            .where(
                ConfirmationBundleSubject.agent_id.in_(ranked),
                ConfirmationBundleSubject.bench_version == bench_version,
                ConfirmationBundleSubject.result_status == "full_confirmed",
                ConfirmationBundleSubject.full_effective_micros > 0,
                ConfirmationBundle.state == "completed",
                ConfirmationBundle.qualification_status == "qualified",
                _v9_confirmation_completion_is_authoritative(enforcement_settings),
            )
        )
    )
    return ranked & confirmed


async def _score_season_scope(
    session: AsyncSession, bench_versions: Iterable[int | None]
) -> ColumnElement[bool]:
    """Bench v16+: only ``scores`` rows of each version's dueling season
    window (current plus the provisional previous season); ``true()`` below
    the floor, so every pre-16 read is unchanged."""
    from ditto.db.queries.dueling_season_window import season_scope_predicate

    return await season_scope_predicate(
        session,
        version_column=Score.bench_version,
        season_column=Score.dueling_season_id,
        bench_versions=bench_versions,
    )


async def count_ranked_quorum_agents(
    session: AsyncSession,
    *,
    bench_version: int,
    agent_ids: set[UUID] | None = None,
    require_v9_semantic_pass: bool = False,
) -> int:
    """How many owner families hold a complete, RANKED quorum at ``bench_version``.

    One definition, two consumers — they must agree or the guarantee they
    implement has a hole:

    * :func:`list_eligible_ledger` gates the whole-pool authority switch on this
      count (:data:`~ditto.db.queries.benchmark_rollout.MIN_DESIRED_AUTHORITY_AGENTS`).
    * :func:`~ditto.db.queries.benchmark_rollout.maybe_activate_rollout` gates
      activation on it.

    "Eligible" and "ranked" mean exactly what they mean on the ledger: the agent
    is in ``scored`` (so a ``banned`` / ``ath_pending_review`` agent never
    counts), it has at least :data:`SCORING_QUORUM` score rows at this version,
    and its **median** row at this version passes :func:`_is_ranked` — the full
    benchmark (``n >= MIN_ELIGIBLE_CASES``) with a positive composite. A raw
    ``count(scores)`` is NOT a substitute: three smoke-profile rows are a quorum
    by row count but can never rank or earn emissions.

    Deterministic and derived only from committed rows, because it feeds a
    consensus-critical decision: the same DB state must give every reader the
    same answer.
    """
    ranked_ids = await ranked_quorum_agent_ids(
        session,
        bench_version=bench_version,
        agent_ids=agent_ids,
        require_v9_semantic_pass=require_v9_semantic_pass,
    )
    if not ranked_ids:
        return 0
    qualifying = (
        select(
            Agent.miner_hotkey.label("miner_hotkey"),
            _emission_owner_key().label("emission_owner"),
        )
        .outerjoin(
            EvaluationPayment,
            EvaluationPayment.agent_id == Agent.agent_id,
        )
        .where(Agent.agent_id.in_(ranked_ids))
    )
    identities = [
        (row.miner_hotkey, row.emission_owner)
        for row in (await session.execute(qualifying)).all()
    ]
    return len(set(await attested_emission_owner_roots(session, identities)))


async def _v9_confirmation_policy_settings(
    session: AsyncSession,
) -> ConfirmationBundleSettings | None:
    """Return the latest valid configured policy, otherwise fail closed."""

    row = await session.scalar(
        select(ConfirmationBundleSettingsRevision)
        .where(ConfirmationBundleSettingsRevision.scope == "*")
        .order_by(ConfirmationBundleSettingsRevision.revision.desc())
        .limit(1)
    )
    if row is None:
        return None
    try:
        settings = ConfirmationBundleSettings.model_validate(row.settings)
    except ValueError:
        return None
    if settings.mode == ConfirmationBundleMode.OFF:
        return None
    return settings


async def v9_confirmation_policy_mode(
    session: AsyncSession,
) -> Literal["shadow", "enforce"] | None:
    """Public policy state without implying that shadow changes authority."""

    settings = await _v9_confirmation_policy_settings(session)
    if settings is None:
        return None
    if settings.mode == ConfirmationBundleMode.SHADOW:
        return "shadow"
    if settings.mode == ConfirmationBundleMode.ENFORCE:
        return "enforce"
    return None


async def _v9_confirmation_enforcement_settings(
    session: AsyncSession,
) -> ConfirmationBundleSettings | None:
    """Return the latest valid enforce policy, otherwise fail closed.

    The profile identity is load-bearing when qualified evidence was completed
    in shadow mode: immutable shadow evidence becomes authoritative only while
    the current enforce policy names that exact frozen profile.  This mirrors
    the database subject-authority trigger.
    """

    settings = await _v9_confirmation_policy_settings(session)
    if settings is None or settings.mode != ConfirmationBundleMode.ENFORCE:
        return None
    return settings


def _v9_confirmation_completion_is_authoritative(
    settings: ConfirmationBundleSettings,
) -> ColumnElement[bool]:
    """SQL predicate matching the subject-authority trigger's mode clause."""

    assert settings.profile_revision is not None
    assert settings.profile_checksum is not None
    return or_(
        ConfirmationBundle.completion_mode == "enforce",
        and_(
            ConfirmationBundle.completion_mode == "shadow",
            ConfirmationBundle.profile_revision == settings.profile_revision,
            ConfirmationBundle.profile_checksum == settings.profile_checksum,
        ),
    )


async def v9_confirmation_enforcement_active(session: AsyncSession) -> bool:
    """Whether the latest valid immutable policy enables v9 rewards."""

    return await _v9_confirmation_enforcement_settings(session) is not None


OWNER_LINEAGE_HISTORY_STATUSES: tuple[AgentStatus, ...] = (
    AgentStatus.SCREENING_PASSED,
    AgentStatus.EVALUATING,
    AgentStatus.SCORED,
    AgentStatus.LIVE,
)
"""Statuses admissible as an owner's own prior-lineage alibi.

Excludes rejected, banned, quarantined, unscreened, and unresolved-hold
submissions so disputed or refused artifacts never serve as a copy alibi,
while retaining earlier-era scored generations, live champions, and earlier
in-flight uploads that have passed screening.
"""


@dataclass(frozen=True)
class OwnerHistoryRow:
    """Moderation-only metadata for one earlier same-owner submission.

    Unlike :class:`LedgerRow`, this carries no score or ranking fields because
    an owner's earlier generation may belong to a previous benchmark era, hold
    ``live`` status, or still be evaluating on the current era. All identity
    and anti-copy fingerprint columns are computed at upload time on
    ``agents``, independent of ``scores`` and ``bench_version``.
    """

    agent_id: UUID
    miner_hotkey: str
    first_seen: datetime
    sha256: str
    size_bytes: int | None
    status: AgentStatus
    miner_coldkey: str | None = None
    normalized_source_hash: str | None = None
    content_fingerprint: dict | None = None
    structural_fingerprint: dict | None = None
    composite: float | None = None


async def list_owner_anti_copy_history(
    session: AsyncSession,
    *,
    miner_hotkey: str,
    before: datetime,
    miner_coldkey: str | None = None,
    linked_owner_hotkeys: frozenset[str] = frozenset(),
    exclude_agent_id: UUID | None = None,
    statuses: tuple[AgentStatus, ...] = OWNER_LINEAGE_HISTORY_STATUSES,
) -> list[OwnerHistoryRow]:
    """Every earlier clean submission by this owner across eras and statuses.

    :func:`list_anti_copy_history` is intentionally scoped to ``scored`` rows
    with scores on the finalizing ticket's ``bench_version``. That hides a
    miner's continuous lineage whenever prior generations were scored on an
    earlier bench version, are currently ``live``, or were uploaded earlier
    (before a matched third-party agent) and have not yet finished quorum on
    the current era.

    This query loads only the finalizing owner's own prior submissions (same
    hotkey, same payment-time coldkey, or cryptographically linked hotkeys —
    matching ``_same_owner`` in :mod:`ditto.api_server.scoring_gate`), with no
    ``scores`` join and no ``bench_version`` filter. Consumers use these rows
    strictly as a same-owner alibi: they never trigger holds and never accuse
    another owner.
    """
    owner_hotkeys = sorted({miner_hotkey, *linked_owner_hotkeys})
    owner_clauses: list[ColumnElement[bool]] = [
        Agent.miner_hotkey.in_(owner_hotkeys),
    ]
    if miner_coldkey is not None:
        owner_clauses.append(EvaluationPayment.miner_coldkey == miner_coldkey)
    filters: list[ColumnElement[bool]] = [
        or_(*owner_clauses),
        Agent.status.in_(statuses),
        Agent.created_at <= before,
    ]
    if exclude_agent_id is not None:
        filters.append(Agent.agent_id != exclude_agent_id)
    rows = (
        await session.execute(
            select(
                Agent.agent_id,
                Agent.miner_hotkey,
                Agent.created_at,
                Agent.status,
                Agent.sha256,
                Agent.size_bytes,
                Agent.normalized_source_hash,
                Agent.content_fingerprint,
                Agent.structural_fingerprint,
                EvaluationPayment.miner_coldkey,
            )
            .outerjoin(EvaluationPayment, EvaluationPayment.agent_id == Agent.agent_id)
            .where(*filters)
            .order_by(Agent.created_at.asc(), Agent.agent_id.asc())
        )
    ).all()
    return [
        OwnerHistoryRow(
            agent_id=row.agent_id,
            miner_hotkey=row.miner_hotkey,
            first_seen=row.created_at,
            sha256=row.sha256,
            size_bytes=row.size_bytes,
            status=AgentStatus(row.status),
            miner_coldkey=row.miner_coldkey,
            normalized_source_hash=row.normalized_source_hash,
            content_fingerprint=row.content_fingerprint,
            structural_fingerprint=row.structural_fingerprint,
        )
        for row in rows
    ]


async def list_anti_copy_history(
    session: AsyncSession,
    *,
    bench_version: int,
    before: datetime,
    statuses: tuple[AgentStatus, ...] = (AgentStatus.SCORED,),
    kings_only: bool = False,
) -> list[LedgerRow]:
    """Every finalized generation uploaded before ``before``, not owner-reduced.

    :func:`list_eligible_ledger` keeps one representative row per attested
    payment owner, which is right for ranking and weights and wrong for copy
    attribution. Owner reduction discards exactly the rows that answer "who had
    this code first": an owner's earlier generations, and the originator's early
    submissions when a later recipient outscores them. Reading the ledger alone,
    the anti-copy gate held red-dragon v18 as a duplicate of an owner whose
    entire history was two submissions, because red-dragon's own v17 — which had
    carried the shared module set for two days — was not in the view.

    So this returns the same per-agent median row on the same ``scored``
    population, with **no** owner reduction and no ranking. The gate consumes it
    as ``eligible_history``, purely to attribute a hold and to admit an owner's
    own history as an alibi; no copy rule triggers on it (see
    :func:`ditto.api_server.scoring_gate.evaluate_duplicate_signals`), so a wider
    row set here can only ever withdraw or re-point a hold, never create one.

    Deliberately narrow, because this runs on the score-finalization path:

    * ``before`` bounds the read to rows the candidate could possibly have
      copied. Every consumer of this data compares against upload chronology, so
      later rows are dead weight.
    * only moderation columns are selected. The score ``details`` blob and the
      code-embedding vector are the large ones and neither is read here; loading
      them per generation rather than per owner is what would make this
      expensive.
    * ``eligible`` / ``official_composite`` / ``crown_first_seen`` /
      ``family_members`` are left at their defaults. They are ranking concepts,
      and nothing about ranking belongs in a copy-attribution answer.

    Unlike the ledger this takes an explicit ``bench_version`` and never resolves
    rollout authority: the caller is finalizing one ticket at one version and
    must compare within that era.

    ``statuses`` / ``kings_only`` exist for one second caller: the anti-copy
    gate's public-release alibi. Source release covers ``scored``, ``live`` and
    ``banned`` kings (``SOURCE_RELEASE_STATUSES``), but the default read omits a
    published king that is now ``live``, was banned after publication, or holds
    scores only from an earlier bench version. Its content is still public.
    ``kings_only=True`` restricts the read to agents that ever held the crown
    (only kings are released) and drops the ``bench_version`` filter, so a king
    released in an earlier era is still found; ``statuses`` picks which of the
    release statuses to read.
    """
    agent_best = (
        select(
            Score.agent_id.label("agent_id"),
            Score.composite.label("composite"),
            Score.tool_mean.label("tool_mean"),
            Score.memory_mean.label("memory_mean"),
            Score.run_id.label("run_id"),
            Score.seed.label("seed"),
            Score.validator_hotkey.label("validator_hotkey"),
            Score.signature.label("signature"),
            Score.bench_version.label("bench_version"),
            Score.median_ms.label("median_ms"),
            Score.n.label("n"),
            func.count(Score.agent_id).over(partition_by=Score.agent_id).label("cnt"),
            func.row_number()
            .over(
                partition_by=Score.agent_id,
                order_by=(Score.composite.asc(), Score.validator_hotkey.asc()),
            )
            .label("srn"),
        )
        # The public-release alibi is era-independent: a king released while it
        # held the crown on an earlier bench version is still public, and the
        # fingerprints it is compared on do not depend on the bench. So the
        # kings-only read takes every era's scores; one median row per agent
        # survives either way, and its composite is not read on that path.
        # The king restriction sits inside the window too, so dropping the era
        # filter never widens the scan past the (small) set of crowned agents.
        .where(
            *(
                [Score.agent_id.in_(select(AgentKingship.agent_id))]
                if kings_only
                else [Score.bench_version == bench_version]
            )
        )
        .subquery()
    )
    rows = (
        await session.execute(
            select(
                Agent.agent_id,
                Agent.miner_hotkey,
                Agent.created_at,
                Agent.status,
                Agent.sha256,
                Agent.size_bytes,
                Agent.normalized_source_hash,
                Agent.content_fingerprint,
                Agent.structural_fingerprint,
                Agent.prompt_fingerprint,
                EvaluationPayment.miner_coldkey,
                agent_best.c.composite,
                agent_best.c.tool_mean,
                agent_best.c.memory_mean,
                agent_best.c.run_id,
                agent_best.c.seed,
                agent_best.c.validator_hotkey,
                agent_best.c.signature,
                agent_best.c.bench_version,
                agent_best.c.median_ms,
                agent_best.c.n,
            )
            .join(agent_best, agent_best.c.agent_id == Agent.agent_id)
            .outerjoin(EvaluationPayment, EvaluationPayment.agent_id == Agent.agent_id)
            .where(
                Agent.status.in_(statuses),
                Agent.created_at <= before,
                *(
                    [Agent.agent_id.in_(select(AgentKingship.agent_id))]
                    if kings_only
                    else []
                ),
                # Same integer-arithmetic median as the ledger: exact, and
                # portable across Postgres and the SQLite unit-test path.
                or_(
                    agent_best.c.srn * 2 == agent_best.c.cnt,
                    agent_best.c.srn * 2 == agent_best.c.cnt + 1,
                ),
            )
            .order_by(Agent.created_at.asc(), Agent.agent_id.asc())
        )
    ).all()
    return [
        LedgerRow(
            miner_hotkey=row.miner_hotkey,
            agent_id=row.agent_id,
            composite=row.composite,
            tool_mean=row.tool_mean,
            memory_mean=row.memory_mean,
            first_seen=row.created_at,
            sha256=row.sha256,
            size_bytes=row.size_bytes,
            run_id=row.run_id,
            seed=row.seed,
            validator_hotkey=row.validator_hotkey,
            signature=row.signature,
            status=AgentStatus(row.status),
            miner_coldkey=row.miner_coldkey,
            bench_version=row.bench_version,
            content_fingerprint=row.content_fingerprint,
            structural_fingerprint=row.structural_fingerprint,
            normalized_source_hash=row.normalized_source_hash,
            prompt_fingerprint=row.prompt_fingerprint,
            median_ms=row.median_ms,
            n=row.n,
        )
        for row in rows
    ]


async def list_eligible_ledger(
    session: AsyncSession,
    *,
    include_fingerprints: bool = True,
    include_details: bool = True,
    details_keys: tuple[str, ...] | None = None,
    include_family_members: bool = False,
    bench_version: int | None = None,
    owner_score: Literal["official", "canonical"] = "official",
    apply_v9_confirmation_policy: bool = True,
    dedupe_owners: bool = True,
    active_version: int | None = None,
    diagnostic_scored_agent_ids: frozenset[UUID] = frozenset(),
    diagnostic_excluded_agent_ids: frozenset[UUID] = frozenset(),
    include_expired_seasons: bool = False,
) -> list[LedgerRow]:
    """Return the best eligible score per payment-time coldkey.

    "Best" is across *distinct* artifacts. Identical-content reruns of one
    artifact are represented by the newest finalized run, never the highest
    (:attr:`LedgerRow.superseded_rerun`).

    ``diagnostic_*`` membership overrides are for the read-only ATH court
    projection only. They change no stored status. Authority callers leave
    both empty; the canonical quorum, shadow and confirmation gates still
    apply to every hypothetical member.

    "Best" breaks an exact tie toward the *newest* generation
    (:func:`~ditto.score_order.owner_family_order_terms`), because a saturated
    benchmark reports a miner's real improvements as equal composites and the
    owner would otherwise stay represented by an agent it had already moved
    past. A strictly better score still wins outright, so a worse submission
    never costs an owner its standing, and the lineage's arrival time survives
    the swap in :attr:`LedgerRow.crown_first_seen`.

    ``owner_score="official"`` (the default) chooses each owner's representative
    with the same continual score used for current ranks and validator weights.
    ``"canonical"`` is reserved for historical snapshots, where the original
    three-validator median is the score that era published.  Keeping this
    choice inside the shared ledger prevents the board, retest scheduler and
    validator fold from selecting different generations for one owner.

    ``include_fingerprints=False`` selects NULL for the anti-copy sketch
    columns (fingerprints + code embedding, several hundred KB per row) —
    the right call for every consumer except the scoring gate, which is the
    only reader that compares them. The public leaderboard, validator ledger
    read, and ticket-eligibility paths were paying that serialization cost on
    every poll for data they never used. ``normalized_source_hash`` is one short
    string, so every row carries it whatever this flag says.

    ``details_keys=(...)`` is the middle setting between the two: the row still
    carries a ``details`` dict, but Postgres builds it from only those keys, so
    a consumer that reads three fields out of a 22KB audit blob stops paying to
    detoast, ship and JSON-decode the other 22KB. Production measured 41% of the
    API worker's CPU inside asyncpg's JSONB decoder with the whole blob selected.

    ``include_details=False`` likewise replaces the large score telemetry JSON
    with NULL. Queue-floor, cleanup, and efficiency-cohort consumers need only
    scalar ranking fields; avoiding the per-case blob keeps those frequently
    polled reads from detoasting and transferring audit payloads they discard.

    ``include_expired_seasons=True`` keeps bench v16+ rows whose scores have left
    the dueling season window. That window is a *ranking* rule (scores of
    different generator sets do not compare). Copy moderation compares source,
    which does not expire, so the score-finalization gate is the one caller that
    must see every season; no board, weight or queue read may pass it.

    ``include_family_members=True`` reuses the already-computed recursive owner
    roots to attach only each member's id, display name/version, and canonical
    score. It deliberately does not load score details, fingerprints, payment
    metadata, artifacts, or histories; the public board uses it solely for its
    compact expandable grouping rows.

    The persistent ledger the validator folds into KOTH+ATH weights (via
    ``GET /scoring/scores``). "Eligible" = agents in ``scored`` — this excludes
    ``ath_pending_review`` holds (suspected copies) and ``banned`` agents, and
    (because scoring flips ``evaluating -> scored``) is served by the partial
    index ``agents_status_scored_idx``.

    Three levels, all deterministic:

    1. ``agent_best`` takes each agent's **median** score row: it orders the
       agent's ``scores`` rows by composite and keeps the middle one (position
       ``(count+1)/2``), so the k=3 pool's canonical score is the median of its
       validators' composites and a single generous or harsh validator cannot
       move it. It keeps the whole **row** (not a per-column ``MEDIAN``), so
       ``composite`` / ``seed`` / ``run_id`` / ``validator_hotkey`` /
       ``signature`` all come from the same physical row and the exposed
       signature still verifies against the exposed composite. Authority
       reads serve only rows backed by a full :data:`SCORING_QUORUM`, because
       the validator rejects the whole ledger when any row lacks one; an
       explicit ``bench_version`` view still returns a pre-quorum median.
    2. join to ``agents`` filtered to ``scored``.
    3. after the canonical rows are materialized, rank them by the requested
       owner score and keep each attested payment owner root's first agent.
       This also dedupes one owner across linked hotkeys and names. Repeated
       runs of one artifact (same owner root and ``sha256``) do not compete on
       score: the newest finalized run represents that content and the older
       runs are flagged :attr:`LedgerRow.superseded_rerun` and ranked behind
       every current row (SN-485), so re-rolling is never a max over draws.
    4. before the losing generations are discarded, read the lineage's earliest
       band-equivalent arrival off them into the surviving row's
       :attr:`LedgerRow.crown_first_seen`. The owner family is the only place
       that fact exists, and step 3 is about to throw it away — see the
       attribute for why the KOTH fold needs it.

    Two senses of "eligible" apply. *Pool* eligibility = ``status == scored``
    (excludes ``ath_pending_review`` holds and ``banned`` agents). *Ranking*
    eligibility = the run administered the full benchmark AND scored a positive
    composite (:func:`_is_ranked`), exposed per-row as ``LedgerRow.eligible``: a
    smoke/practice run *or* a full run that scored 0.000 stays in the pool
    (surfaced as *provisional* / unranked) but is ordered **below** every ranked
    run and dropped by the validator's weight fold, so it can never rank or earn
    emissions. Both the per-agent and per-owner selections prefer a ranked
    row/agent, so neither an inflated small run nor a zero-scoring full run
    shadows a miner's real ranked run.

    Ordering (``eligible DESC, composite DESC, crown_first_seen ASC, agent_id ASC``)
    matches the validator fold's eligibility gate + champion/tail tie-breaks.
    During an open rollout the whole ledger sits on ONE benchmark version,
    chosen by the threshold rule below
    (:data:`~ditto.db.queries.benchmark_rollout.MIN_DESIRED_AUTHORITY_AGENTS`);
    a single read never returns a mix of authoritative versions.

    The per-agent selection is median-of-quorum (:data:`SCORING_QUORUM`); the
    per-agent ``n`` is uniform across the pool because all validators score the
    same platform-generated dataset, so the median row's ``eligible`` flag
    represents the agent.
    """
    from ditto.db.queries.benchmark_rollout import (
        SCORING_QUORUM,
        active_bench_version,
        open_rollout,
    )

    canonical_version = (
        active_version
        if active_version is not None
        else await active_bench_version(session)
    )
    rollout = None if bench_version is not None else await open_rollout(session)
    desired_version = rollout.desired_version if rollout is not None else None
    candidate_versions = (
        (bench_version,)
        if bench_version is not None
        else tuple({canonical_version, desired_version} - {None})
    )
    enforcement_settings = (
        await _v9_confirmation_enforcement_settings(session)
        if apply_v9_confirmation_policy
        else None
    )
    v9_enforce = enforcement_settings is not None
    confirmed_v9 = and_(
        ConfirmationBundleSubject.result_status == "full_confirmed",
        ConfirmationBundleSubject.full_effective_micros.is_not(None),
        ConfirmationBundle.state == "completed",
        ConfirmationBundle.qualification_status == "qualified",
        _v9_confirmation_completion_is_authoritative(enforcement_settings)
        if enforcement_settings is not None
        else literal(False),
    )
    ranking_composite = cast(ColumnElement[Any], Score.composite)
    ranked_predicate: ColumnElement[bool] = _is_ranked()
    if v9_enforce:
        ranking_composite = case(
            (
                confirmation_capable(Score.bench_version),
                ConfirmationBundleSubject.full_effective_micros / 1_000_000.0,
            ),
            else_=Score.composite,
        )
        ranked_predicate = and_(
            Score.n >= MIN_ELIGIBLE_CASES,
            ranking_composite > 0.0,
            or_(~confirmation_capable(Score.bench_version), confirmed_v9),
        )
    # Keep the ranking relation scalar-only. Large score JSON and moderation
    # fingerprints are joined only after PostgreSQL has selected one winner per
    # attested owner component.
    agent_best_stmt = select(
        Score.agent_id.label("agent_id"),
        Score.bench_version.label("bench_version"),
        Score.composite.label("composite"),
        ranking_composite.label("ranking_composite"),
        Score.n.label("n"),
        ranked_predicate.label("eligible"),
        Score.validator_hotkey.label("validator_hotkey"),
        # Row count in the agent's pool, so the median position is (cnt+1)/2.
        func.count(Score.agent_id)
        .over(partition_by=(Score.agent_id, Score.bench_version))
        .label("cnt"),
        # Ascending composite so the middle row (by srn) is the median; the
        # validator_hotkey tie-break keeps the pick deterministic.
        func.row_number()
        .over(
            partition_by=(Score.agent_id, Score.bench_version),
            order_by=(
                Score.composite.asc(),
                Score.validator_hotkey.asc(),
            ),
        )
        .label("srn"),
    ).where(
        Score.bench_version.in_(candidate_versions),
        # Bench v16+: a score expires from the authoritative ledger one season
        # after the season it was scored in (dueling_season_window).
        true()
        if include_expired_seasons
        else await _score_season_scope(session, candidate_versions),
    )
    if v9_enforce:
        agent_best_stmt = (
            agent_best_stmt.outerjoin(
                ConfirmationBundleSubject,
                and_(
                    ConfirmationBundleSubject.agent_id == Score.agent_id,
                    ConfirmationBundleSubject.bench_version == Score.bench_version,
                ),
            )
            .outerjoin(
                ConfirmationBundle,
                ConfirmationBundle.bundle_id == ConfirmationBundleSubject.bundle_id,
            )
            # In enforce mode a base-only or unqualified confirmation-capable
            # row is not merely ordered low: it is absent from the
            # authoritative ledger entirely.
            .where(or_(~confirmation_capable(Score.bench_version), confirmed_v9))
        )
    agent_best = agent_best_stmt.subquery()
    per_agent = (
        select(
            Agent.agent_id.label("agent_id"),
            Agent.miner_hotkey.label("miner_hotkey"),
            EvaluationPayment.miner_coldkey.label("miner_coldkey"),
            _emission_owner_key().label("emission_owner"),
            Agent.created_at.label("first_seen"),
            Agent.sha256.label("artifact_sha256"),
            case(
                (Agent.agent_id.in_(diagnostic_scored_agent_ids), AgentStatus.SCORED),
                else_=Agent.status,
            ).label("status")
            if diagnostic_scored_agent_ids
            else Agent.status.label("status"),
            agent_best.c.composite,
            agent_best.c.ranking_composite,
            agent_best.c.n,
            # A shadow submission is graded and keeps its composite, but is
            # forced ineligible: score_order sorts ``eligible`` first, so this
            # demotes it below every ranked peer and drops it from the weight
            # fold and the crown lineage without discarding its feedback.
            and_(agent_best.c.eligible, Agent.shadow.is_(False)).label("eligible"),
            agent_best.c.validator_hotkey,
            agent_best.c.bench_version,
            agent_best.c.cnt,
        )
        .join(agent_best, agent_best.c.agent_id == Agent.agent_id)
        .outerjoin(
            EvaluationPayment,
            EvaluationPayment.agent_id == Agent.agent_id,
        )
        # The median row: the middle by ascending composite. Expressed as
        # integer arithmetic (no division, so it is exact + portable across
        # Postgres and the SQLite test path): the lower-middle index m has
        # 2m == cnt (even) or 2m == cnt+1 (odd). A lone score picks itself; a
        # quorum of 3 picks the 2nd (true median).
        .where(
            (
                or_(
                    Agent.status == AgentStatus.SCORED,
                    Agent.agent_id.in_(diagnostic_scored_agent_ids),
                )
                if diagnostic_scored_agent_ids
                else Agent.status == AgentStatus.SCORED
            ),
            (
                Agent.agent_id.not_in(diagnostic_excluded_agent_ids)
                if diagnostic_excluded_agent_ids
                else literal(True)
            ),
            # Spelled as a range, not two equalities: PostgreSQL has no statistics
            # on a window output and guesses one match in 200 for ``=``. Stacked
            # with ``version_rn`` that estimated this relation at one row, so
            # every join above it became a nested loop over the whole pool.
            agent_best.c.srn * 2 >= agent_best.c.cnt,
            agent_best.c.srn * 2 <= agent_best.c.cnt + 1,
        )
        .subquery()
    )
    # During a collecting rollout the ledger is on exactly ONE benchmark version
    # at a time. ``active_bench_version`` is the single authority decision:
    # first flip requires a finished priority prefix (skipping permanently
    # ineligible members) plus MIN_DESIRED_AUTHORITY_AGENTS ranked desired
    # families; after that flip is earned, a later reject cannot yank the pool
    # back to the previous version. Desired-only submissions stay rollout
    # progress until that decision names the desired era.
    #
    # Deliberately NOT a per-agent switch. Ranking a v_next composite against a
    # v_active composite inside one KOTH fold compares incomparable scales — a
    # newer benchmark applies gates the older one does not, so an already-
    # migrated agent would be systematically penalised against a not-yet-migrated
    # peer. Keeping the whole ledger on one version avoids that entirely.
    #
    # Either way partial desired-version samples never affect ranks or weights,
    # and an explicit ``bench_version`` request stays a historical single-version
    # view (``desired_version`` is None for those, so this whole block is skipped).
    authority_filter: ColumnElement[bool] | None = None
    # Every authority row must carry a full quorum of signed receipts at the
    # version it is served on. The validator verifies each served row
    # (``ditto.validator.signing.verify_ledger_entry`` needs SCORING_QUORUM
    # distinct proofs) and rejects the WHOLE ledger on one failure, so a single
    # sub-quorum row freezes every validator's weights. An activation closes
    # the rollout and drops leftover cohort rescoring, which can strand a
    # ``scored`` agent with fewer than SCORING_QUORUM desired-version scores;
    # the collecting ledger already excluded it (``desired_at_quorum``) and the
    # settled ledger must keep doing so. An explicit ``bench_version`` request
    # stays a historical view and is not filtered.
    authority_quorum = per_agent.c.cnt >= SCORING_QUORUM
    if desired_version is None:
        version_priority: ColumnElement[Any] = per_agent.c.bench_version
        if bench_version is None:
            authority_filter = authority_quorum
    else:
        assert rollout is not None
        # Quorum SIZE only. Never add an eligibility or ``composite > 0`` term
        # here: a proven zero-inference run finalizes at exactly 0.00 (the
        # model-use gate reads ``zero_inference`` and the enforce multiplier
        # zeroes the composite), and filtering it out would leave that agent
        # with no desired-version quorum -- which puts it straight back on its
        # previous-version composite by carry-forward. With v10 saturated at the
        # 0.997012 ceiling, that is precisely how a template-fitter kept a
        # near-perfect score the anti-template-fitting bench never measured.
        # The row is still ranked ineligible downstream (``ranking_composite >
        # 0.0``), so it earns nothing; it just has to EXIST to displace the old
        # version. Pinned by
        # ``test_zero_composite_desired_quorum_ends_the_carry_forward``.
        desired_at_quorum = and_(
            per_agent.c.bench_version == desired_version,
            per_agent.c.cnt >= SCORING_QUORUM,
        )
        on_canonical = per_agent.c.bench_version == canonical_version
        authority_version = await active_bench_version(session, open_transition=rollout)
        if authority_version == desired_version:
            # Whole-pool flip: drop every row that is not a desired-version
            # quorum, so the read cannot return a mix of versions.
            authority_filter = desired_at_quorum
            version_priority = per_agent.c.bench_version
        else:
            # Before desired authority is earned, desired-only submissions are
            # rollout progress, not leaderboard authority. Excluding them
            # prevents a mixed v8/v9 ledger while the public rollout still
            # says v8 is active.
            authority_filter = and_(on_canonical, authority_quorum)
            version_priority = per_agent.c.bench_version
    selected_version_stmt = select(
        per_agent,
        func.row_number()
        .over(
            partition_by=per_agent.c.agent_id,
            order_by=(version_priority, per_agent.c.bench_version.desc()),
        )
        .label("version_rn"),
    )
    if authority_filter is not None:
        # WHERE is applied before the window function, so the surviving rows are
        # exactly the desired-version medians.
        selected_version_stmt = selected_version_stmt.where(authority_filter)
    selected_version = selected_version_stmt.subquery()
    # PostgreSQL otherwise inlines this relation separately into the quorum and
    # confirmation aggregates. Production EXPLAIN showed that multiplying the
    # median/version window by every candidate (1.29M buffer hits for 322
    # agents). This is the small scalar boundary both aggregates share.
    authoritative = (
        select(selected_version)
        # ``<= 1`` for the same planner reason as the median range above.
        .where(selected_version.c.version_rn <= 1)
        .cte("authoritative")
        .prefix_with("MATERIALIZED")
    )
    selection_score: ColumnElement[Any] = authoritative.c.ranking_composite
    official_joins: tuple[Any, ...] = ()
    if owner_score == "official":
        from ditto.db.queries.score_ranking import continual_mean_is_active

        continual_active = await continual_mean_is_active(
            session,
            bench_version=bench_version,
            active_version=canonical_version,
        )
        if continual_active:
            quorum = (
                select(
                    Score.agent_id.label("agent_id"),
                    Score.bench_version.label("bench_version"),
                    func.count().label("quorum_count"),
                    func.sum(Score.composite).label("quorum_sum"),
                )
                .join(
                    authoritative,
                    and_(
                        authoritative.c.agent_id == Score.agent_id,
                        authoritative.c.bench_version == Score.bench_version,
                    ),
                )
                .group_by(Score.agent_id, Score.bench_version)
                .having(func.count() == SCORING_QUORUM)
                .cte("quorum_aggregates")
                .prefix_with("MATERIALIZED")
            )
            confirmation_ranked = (
                select(
                    ConfirmationScore.agent_id.label("agent_id"),
                    ConfirmationScore.bench_version.label("bench_version"),
                    ConfirmationScore.seed.label("seed"),
                    ConfirmationScore.composite.label("composite"),
                    func.count()
                    .over(
                        partition_by=(
                            ConfirmationScore.agent_id,
                            ConfirmationScore.bench_version,
                            ConfirmationScore.seed,
                        )
                    )
                    .label("sample_count"),
                    func.row_number()
                    .over(
                        partition_by=(
                            ConfirmationScore.agent_id,
                            ConfirmationScore.bench_version,
                            ConfirmationScore.seed,
                        ),
                        order_by=(
                            ConfirmationScore.composite.asc(),
                            ConfirmationScore.validator_hotkey.asc(),
                        ),
                    )
                    .label("sample_rank"),
                )
                .join(
                    authoritative,
                    and_(
                        authoritative.c.agent_id == ConfirmationScore.agent_id,
                        authoritative.c.bench_version
                        == ConfirmationScore.bench_version,
                    ),
                )
                .where(not_voided())
                .subquery()
            )
            # ``statistics.median`` averages the two middle values for an even
            # validator count. Select the one or two middle rows, then AVG.
            confirmation_medians = (
                select(
                    confirmation_ranked.c.agent_id,
                    confirmation_ranked.c.bench_version,
                    confirmation_ranked.c.seed,
                    func.avg(confirmation_ranked.c.composite).label("seed_median"),
                )
                .where(
                    or_(
                        confirmation_ranked.c.sample_rank * 2
                        == confirmation_ranked.c.sample_count,
                        confirmation_ranked.c.sample_rank * 2
                        == confirmation_ranked.c.sample_count + 1,
                        confirmation_ranked.c.sample_rank * 2
                        == confirmation_ranked.c.sample_count + 2,
                    )
                )
                .group_by(
                    confirmation_ranked.c.agent_id,
                    confirmation_ranked.c.bench_version,
                    confirmation_ranked.c.seed,
                )
                .subquery()
            )
            confirmation = (
                select(
                    confirmation_medians.c.agent_id,
                    confirmation_medians.c.bench_version,
                    func.count().label("confirmation_count"),
                    func.sum(confirmation_medians.c.seed_median).label(
                        "confirmation_sum"
                    ),
                )
                .group_by(
                    confirmation_medians.c.agent_id,
                    confirmation_medians.c.bench_version,
                )
                .cte("confirmation_aggregates")
                .prefix_with("MATERIALIZED")
            )
            official_joins = (quorum, confirmation)
            continual_selection = func.coalesce(
                (quorum.c.quorum_sum + confirmation.c.confirmation_sum)
                / (quorum.c.quorum_count + confirmation.c.confirmation_count),
                authoritative.c.composite,
            )
            selection_score = (
                case(
                    (
                        confirmation_capable(authoritative.c.bench_version),
                        authoritative.c.ranking_composite,
                    ),
                    else_=continual_selection,
                )
                if v9_enforce
                else continual_selection
            )

    candidates_stmt = select(
        authoritative,
        (literal("hotkey:") + authoritative.c.miner_hotkey).label("hotkey_node"),
        selection_score.label("official_score"),
    )
    if official_joins:
        quorum, confirmation = official_joins
        candidates_stmt = candidates_stmt.outerjoin(
            quorum,
            and_(
                quorum.c.agent_id == authoritative.c.agent_id,
                quorum.c.bench_version == authoritative.c.bench_version,
            ),
        ).outerjoin(
            confirmation,
            and_(
                confirmation.c.agent_id == authoritative.c.agent_id,
                confirmation.c.bench_version == authoritative.c.bench_version,
            ),
        )
    candidates = candidates_stmt.cte("ledger_candidates")

    # Resolve the exact same ownership graph as
    # ``attested_emission_owner_roots`` inside PostgreSQL. The graph contains
    # candidate hotkey→payment-owner edges, active signed hotkey attestations,
    # and payment-owner closure for every actively linked hotkey.
    from ditto.api_server.attestation import expected_netuid

    linked_hotkeys = union(
        select(OwnerAttestation.hotkey_lo.label("hotkey")).where(
            OwnerAttestation.netuid == expected_netuid(),
            OwnerAttestation.revoked_at.is_(None),
        ),
        select(OwnerAttestation.hotkey_hi.label("hotkey")).where(
            OwnerAttestation.netuid == expected_netuid(),
            OwnerAttestation.revoked_at.is_(None),
        ),
    ).cte("linked_hotkeys")
    payment_edges = (
        select(
            (literal("hotkey:") + EvaluationPayment.miner_hotkey).label("left_node"),
            (literal("coldkey:") + EvaluationPayment.miner_coldkey).label("right_node"),
        )
        .where(
            EvaluationPayment.miner_coldkey.is_not(None),
            EvaluationPayment.miner_hotkey.in_(select(linked_hotkeys.c.hotkey)),
        )
        .subquery()
    )
    attestation_edges = select(
        (literal("hotkey:") + OwnerAttestation.hotkey_lo).label("left_node"),
        (literal("hotkey:") + OwnerAttestation.hotkey_hi).label("right_node"),
    ).where(
        OwnerAttestation.netuid == expected_netuid(),
        OwnerAttestation.revoked_at.is_(None),
    )
    owner_edges = union(
        select(
            candidates.c.hotkey_node.label("left_node"),
            candidates.c.emission_owner.label("right_node"),
        ),
        select(
            candidates.c.emission_owner.label("left_node"),
            candidates.c.hotkey_node.label("right_node"),
        ),
        attestation_edges,
        select(
            (literal("hotkey:") + OwnerAttestation.hotkey_hi).label("left_node"),
            (literal("hotkey:") + OwnerAttestation.hotkey_lo).label("right_node"),
        ).where(
            OwnerAttestation.netuid == expected_netuid(),
            OwnerAttestation.revoked_at.is_(None),
        ),
        select(payment_edges.c.left_node, payment_edges.c.right_node),
        select(
            payment_edges.c.right_node.label("left_node"),
            payment_edges.c.left_node.label("right_node"),
        ),
    ).cte("owner_edges")
    owner_walk = select(
        candidates.c.hotkey_node.label("start_node"),
        candidates.c.hotkey_node.label("node"),
    ).cte("owner_walk", recursive=True)
    owner_walk = owner_walk.union(
        select(owner_walk.c.start_node, owner_edges.c.right_node).join(
            owner_edges, owner_edges.c.left_node == owner_walk.c.node
        )
    )
    owner_roots = (
        select(
            owner_walk.c.start_node,
            func.min(owner_walk.c.node).label("owner_root"),
        )
        .group_by(owner_walk.c.start_node)
        .cte("owner_roots")
    )
    rooted = (
        select(candidates, owner_roots.c.owner_root)
        .join(
            owner_roots,
            owner_roots.c.start_node == candidates.c.hotkey_node,
        )
        .cte("rooted_candidates")
    )
    # SN-485: repeated runs of one artifact are sequential draws of the same
    # content, not competing generations. The newest finalized run of each
    # (owner root, sha256) represents that content; older runs are demoted
    # behind every current row of the family. Without this, the owner-best
    # selection below would take the MAX over identical-content re-rolls.
    #
    # Partitioned by ``eligible`` too. An unranked run (a 0.000 composite, a
    # partial profile, a shadow upload) is a failed run rather than a draw on
    # the score scale, so it never displaces a ranked run of the same bytes.
    # That also keeps every Python consumer that filters to ``eligible`` before
    # reducing the family on the same representative as this SQL selection.
    rerun_marked = select(
        rooted,
        (
            func.row_number().over(
                partition_by=(
                    rooted.c.owner_root,
                    rooted.c.artifact_sha256,
                    rooted.c.eligible,
                ),
                order_by=(rooted.c.first_seen.desc(), rooted.c.agent_id.desc()),
            )
            > 1
        ).label("superseded_rerun"),
    ).cte("rerun_marked_candidates")
    owner_order = owner_family_order_terms(
        eligible=rerun_marked.c.eligible,
        composite=rerun_marked.c.official_score,
        first_seen=rerun_marked.c.first_seen,
        agent_id=rerun_marked.c.agent_id,
        superseded=rerun_marked.c.superseded_rerun,
    )
    # Rank the owner's family once so a deduped read can serve one row per
    # owner. Weight and emission callers must not use this collapse on a pool
    # that still contains deregistered hotkeys: ``dedupe_owner_rows`` applies
    # the registration snapshot first, then picks the representative. Doing
    # it in the other order lets a deregistered best row win the family and
    # the later registration filter zeroes the linked owner.
    owner_ranked = select(
        rerun_marked,
        func.row_number()
        .over(partition_by=rerun_marked.c.owner_root, order_by=owner_order)
        .label("owner_rank"),
    ).cte("owner_ranked")
    # Resolve seniority *per row*, against the score that row defends — not
    # against the family's best.
    #
    # A window partitioned by ``owner_root`` can only measure every generation
    # against one shared reference, and the only available reference was the
    # family maximum. That reference always satisfies its own band, so the
    # earliest high-water generation in a family conferred its arrival time to
    # every later sibling no matter how far the family had since fallen back:
    # on 2026-08-14 a 0.995020 submission held the crown on a 0.996348
    # ancestor's 3.5-hour head start, defending a score its own lineage had
    # already beaten and lost. Narrowing the band cannot reach that case,
    # because the offending ancestor *is* the reference the band is measured
    # from. A minimum taken separately for each surviving row can.
    #
    # Two-sided, and asymmetric. Above the defended score is a reign the owner
    # has regressed out of, and it should stop counting at once. Below it is an
    # ancestor the owner improved past, which must keep counting out to the
    # dethrone margin -- charging an owner for a sub-hysteresis improvement is
    # the failure this anchor exists to prevent.
    #
    # Joined on the owner root and aggregated, not a correlated subquery: a
    # correlated probe of a CTE has no index, so it rescanned the whole pool for
    # every surviving row.
    if dedupe_owners:
        kept = (
            select(owner_ranked).where(owner_ranked.c.owner_rank == 1).cte("owner_kept")
        )
    elif include_family_members:
        raise ValueError(
            "include_family_members cannot be combined with dedupe_owners=False"
        )
    else:
        kept = owner_ranked
    ancestors = rooted.alias("crown_ancestors")
    crown_anchors = (
        select(
            kept.c.agent_id,
            func.min(ancestors.c.first_seen).label("crown_first_seen"),
        )
        .join(
            ancestors,
            and_(
                ancestors.c.owner_root == kept.c.owner_root,
                ancestors.c.bench_version == kept.c.bench_version,
            ),
        )
        .where(
            ancestors.c.eligible,
            ancestors.c.official_score
            >= kept.c.official_score
            - _crown_anchor_floor(kept.c.official_score, kept.c.bench_version),
            ancestors.c.official_score
            <= kept.c.official_score
            + _crown_band(kept.c.official_score, kept.c.bench_version),
        )
        .group_by(kept.c.agent_id)
        .cte("crown_anchors")
    )
    # ``agent_id`` is unique here (one version per agent survives above), and a
    # row with no qualifying ancestor keeps a NULL anchor.
    winners = (
        select(kept, crown_anchors.c.crown_first_seen)
        .outerjoin(crown_anchors, crown_anchors.c.agent_id == kept.c.agent_id)
        .cte("ledger_winners")
    )

    details_evidence = None
    if details_keys is not None:
        # Narrow projection: build an object holding ONLY the requested keys, so
        # Postgres never ships (and asyncpg never decodes) the rest of the blob.
        # A key the row does not have arrives as SQL NULL -> Python None, which
        # every reader of these keys already treats as absent.
        keys = tuple(dict.fromkeys(details_keys))
        cached_keys = {
            "composite_stderr",
            "confirmation_seeds",
            "confirmation_composites",
        }
        cached_details = None
        if keys and set(keys) <= cached_keys:
            # The trigger derives exact JSON from this physical score row.
            # A partial/old projection is not proof of absent fields: fall back
            # during interrupted backfills and rolling application rollback.
            cached_details = case(
                (
                    and_(
                        func.jsonb_typeof(Score.stderr_projection) == "object",
                        *(Score.stderr_projection.bool_op("?")(key) for key in keys),
                    ),
                    Score.stderr_projection,
                ),
                else_=func.jsonb_path_query_first(
                    Score.details,
                    sql_cast(literal('strict $ ? (@.type() == "object")'), JSONPATH),
                ),
            )
        if len(keys) > 1:
            # Each independent key lookup detoasts the whole audit document.
            # A strict root-object filter preserves all-null projections for
            # non-object documents, without detoasting once for a type guard
            # and again for the record. Never unwrap array/object decoys.
            details_evidence = (
                func.jsonb_to_record(
                    cached_details
                    if cached_details is not None
                    else func.jsonb_path_query_first(
                        Score.details,
                        sql_cast(
                            literal('strict $ ? (@.type() == "object")'), JSONPATH
                        ),
                    )
                )
                .table_valued(*(column(key, JSONB) for key in keys))
                .render_derived(with_types=True)
                .lateral("ledger_details")
            )
        pairs: list[ColumnElement[Any]] = []
        for key in keys:
            pairs.append(literal(key))
            pairs.append(
                details_evidence.c[key]
                if details_evidence is not None
                else cached_details[key]
                if cached_details is not None
                else Score.details[key]
            )
        details_column = func.jsonb_build_object(*pairs).label("details")
    elif include_details:
        details_column = Score.details.label("details")
    else:
        # No details blob is shipped, so the composite stderr cannot be read
        # back in Python; extract exactly that one key below, after selecting
        # the physical median row for each winner.
        details_column = null().label("details")
    stderr_evidence = None
    if details_keys is None and not include_details:
        # PostgreSQL otherwise expands every CASE guard reference into another
        # extraction from the large toasted audit blob. Materialize only this
        # scalar, once per winning physical row, before validating it.
        stderr_evidence = (
            select(
                winners.c.agent_id,
                winners.c.bench_version,
                winners.c.validator_hotkey,
                func.coalesce(
                    Score.stderr_projection["composite_stderr"],
                    Score.details["composite_stderr"],
                ).label("value"),
            )
            .select_from(winners)
            .join(
                Score,
                and_(
                    Score.agent_id == winners.c.agent_id,
                    Score.bench_version == winners.c.bench_version,
                    Score.validator_hotkey == winners.c.validator_hotkey,
                ),
            )
            .cte("ledger_winner_stderr")
            .prefix_with("MATERIALIZED")
        )
        # Mirror _stored_stderr's degrade-to-None contract in SQL: a malformed
        # value (boolean, nonnumeric string, or an out-of-float8-range number)
        # must yield NULL rather than abort the whole ledger read at the cast.
        # JSONB normalizes large numbers to plain decimals, so the range guard
        # is textual: plain integers carry their full magnitude (309 digits can
        # still be in range, e.g. 1e308, and only exceed float8 past
        # 1.797...e308 — compared lexicographically against that exact
        # boundary); anything with a decimal point or exponent text is in
        # range up to 310 chars and overflows from 311. Inside CASE arms the
        # cast is lazy and never runs for rows the guard rejects.
        stderr_text = sql_cast(stderr_evidence.c.value, Text())
        is_number = func.jsonb_typeof(stderr_evidence.c.value) == literal("number")
        digits = func.regexp_replace(stderr_text, literal(r"^-"), literal(""))
        is_plain_int = stderr_text.op("~")(literal(r"^-?[0-9]+$"))
        in_float8_range = or_(
            # Decimal/exponent text: 310 chars with sign stays finite and 311
            # overflows — except magnitudes below 1 (leading "0." / "-0."),
            # which JSONB can render arbitrarily long (1e-309 normalizes to a
            # 311-char decimal) and which always cast finite.
            and_(
                ~is_plain_int,
                or_(
                    func.length(stderr_text) <= 310,
                    stderr_text.op("~")(literal(r"^-?0")),
                ),
            ),
            # Plain integers: compare magnitude against the 309-digit float8
            # max (negatives carry one extra sign character).
            and_(
                is_plain_int,
                stderr_text.op("~")(literal(r"^-")),
                func.length(stderr_text) <= 310,
                or_(
                    func.length(digits) < 309,
                    and_(func.length(digits) == 309, digits <= _FLOAT8_MAX_TEXT),
                ),
            ),
            and_(
                is_plain_int,
                stderr_text.op("!~")(literal(r"^-")),
                or_(
                    func.length(stderr_text) < 309,
                    and_(
                        func.length(stderr_text) == 309,
                        stderr_text <= _FLOAT8_MAX_TEXT,
                    ),
                ),
            ),
        )
        stderr_column: ColumnElement[Any] = case(
            (
                and_(is_number, in_float8_range),
                sql_cast(stderr_text, Float()),
            ),
            else_=None,
        ).label("stored_composite_stderr")
    else:
        stderr_column = null().label("stored_composite_stderr")
    sketch_columns: tuple[ColumnElement[Any], ...]
    if include_fingerprints:
        sketch_columns = (
            Agent.content_fingerprint.label("content_fingerprint"),
            Agent.structural_fingerprint.label("structural_fingerprint"),
            Agent.prompt_fingerprint.label("prompt_fingerprint"),
            Agent.code_embedding.label("code_embedding"),
            Agent.code_embed_model.label("code_embed_model"),
        )
    else:
        sketch_columns = (
            null().label("content_fingerprint"),
            null().label("structural_fingerprint"),
            null().label("prompt_fingerprint"),
            null().label("code_embedding"),
            null().label("code_embed_model"),
        )
    family_agent = Agent.__table__.alias("family_agent")
    family_columns: tuple[ColumnElement[Any], ...]
    if include_family_members:
        family_columns = (
            rooted.c.agent_id.label("family_agent_id"),
            family_agent.c.name.label("family_agent_name"),
            family_agent.c.version.label("family_agent_version"),
            rooted.c.composite.label("family_canonical_composite"),
            rooted.c.official_score.label("family_official_composite"),
        )
    else:
        family_columns = (
            null().label("family_agent_id"),
            null().label("family_agent_name"),
            null().label("family_agent_version"),
            null().label("family_canonical_composite"),
            null().label("family_official_composite"),
        )
    if v9_enforce:
        receipt_columns: tuple[ColumnElement[Any], ...] = (
            ConfirmationBundleSubject.result_status.label("v9_result_status"),
            ConfirmationBundleSubject.base_evidence_sha256.label(
                "v9_base_evidence_sha256"
            ),
            ConfirmationBundleSubject.base_quality_micros.label(
                "v9_base_quality_micros"
            ),
            ConfirmationBundleSubject.base_stderr_micros.label("v9_base_stderr_micros"),
            ConfirmationBundleSubject.base_model_factor_bps.label(
                "v9_base_model_factor_bps"
            ),
            ConfirmationBundleSubject.base_tool_factor_bps.label(
                "v9_base_tool_factor_bps"
            ),
            ConfirmationBundleSubject.full_quality_micros.label(
                "v9_full_quality_micros"
            ),
            ConfirmationBundleSubject.full_stderr_micros.label("v9_full_stderr_micros"),
            ConfirmationBundleSubject.semantic_factor_bps.label(
                "v9_semantic_factor_bps"
            ),
            ConfirmationBundleSubject.applied_factor_bps.label("v9_applied_factor_bps"),
            ConfirmationBundleSubject.full_effective_micros.label(
                "v9_full_effective_micros"
            ),
            ConfirmationBundle.bundle_id.label("v9_bundle_id"),
            ConfirmationBundle.qualification_status.label("v9_qualification_status"),
            ConfirmationBundle.completion_mode.label("v9_completion_mode"),
            ConfirmationBundle.evidence_root.label("v9_evidence_root"),
            ConfirmationBundle.evidence_sha256.label("v9_evidence_sha256"),
            ConfirmationBundle.reporter_hotkey.label("v9_reporter_hotkey"),
            ConfirmationBundle.bundle_signature.label("v9_bundle_signature"),
            ConfirmationBundle.verified_at.label("v9_verified_at"),
            ConfirmationBundleTicket.ticket_id.label("v9_ticket_id"),
            ConfirmationBundleTicket.deadline.label("v9_ticket_deadline"),
        )
    else:
        receipt_columns = tuple(
            null().label(name)
            for name in (
                "v9_result_status",
                "v9_base_evidence_sha256",
                "v9_base_quality_micros",
                "v9_base_stderr_micros",
                "v9_base_model_factor_bps",
                "v9_base_tool_factor_bps",
                "v9_full_quality_micros",
                "v9_full_stderr_micros",
                "v9_semantic_factor_bps",
                "v9_applied_factor_bps",
                "v9_full_effective_micros",
                "v9_bundle_id",
                "v9_qualification_status",
                "v9_completion_mode",
                "v9_evidence_root",
                "v9_evidence_sha256",
                "v9_reporter_hotkey",
                "v9_bundle_signature",
                "v9_verified_at",
                "v9_ticket_id",
                "v9_ticket_deadline",
            )
        )
    stmt = (
        select(
            winners.c.owner_root,
            winners.c.official_score,
            Agent.agent_id,
            Agent.miner_hotkey,
            EvaluationPayment.miner_coldkey,
            Agent.sha256,
            Agent.size_bytes,
            Agent.normalized_source_hash.label("normalized_source_hash"),
            *sketch_columns,
            Agent.created_at.label("first_seen"),
            winners.c.status,
            Score.composite,
            Score.tool_mean,
            Score.memory_mean,
            Score.seed,
            Score.run_id,
            Score.median_ms,
            Score.n,
            winners.c.eligible,
            Agent.shadow.label("shadow"),
            details_column,
            stderr_column,
            Score.validator_hotkey,
            Score.signature,
            Score.bench_version,
            Score.dueling_season_id,
            Score.dueling,
            winners.c.crown_first_seen,
            winners.c.superseded_rerun,
            *receipt_columns,
        )
        .select_from(winners)
        .join(Agent, Agent.agent_id == winners.c.agent_id)
        .join(
            Score,
            and_(
                Score.agent_id == winners.c.agent_id,
                Score.bench_version == winners.c.bench_version,
                Score.validator_hotkey == winners.c.validator_hotkey,
            ),
        )
        .outerjoin(EvaluationPayment, EvaluationPayment.agent_id == Agent.agent_id)
    )
    if details_evidence is not None:
        stmt = stmt.join(details_evidence, true())
    if stderr_evidence is not None:
        stmt = stmt.join(
            stderr_evidence,
            and_(
                stderr_evidence.c.agent_id == winners.c.agent_id,
                stderr_evidence.c.bench_version == winners.c.bench_version,
                stderr_evidence.c.validator_hotkey == winners.c.validator_hotkey,
            ),
        )
    if v9_enforce:
        stmt = (
            stmt.outerjoin(
                ConfirmationBundleSubject,
                and_(
                    ConfirmationBundleSubject.agent_id == winners.c.agent_id,
                    ConfirmationBundleSubject.bench_version == winners.c.bench_version,
                ),
            )
            .outerjoin(
                ConfirmationBundle,
                ConfirmationBundle.bundle_id == ConfirmationBundleSubject.bundle_id,
            )
            .outerjoin(
                ConfirmationBundleTicket,
                ConfirmationBundleTicket.ticket_id
                == ConfirmationBundle.completion_ticket_id,
            )
        )
    if include_family_members:
        # Extract the winner's JSON-backed stderr and join its agent/payment
        # metadata exactly once. Joining the family first made PostgreSQL
        # repeat those projections for every child in the owner component.
        winner_projection = stmt.cte("ledger_winner_rows").prefix_with("MATERIALIZED")
        winner_order = score_order_terms(
            eligible=winner_projection.c.eligible,
            composite=winner_projection.c.official_score,
            first_seen=func.coalesce(
                winner_projection.c.crown_first_seen,
                winner_projection.c.first_seen,
            ),
            agent_id=winner_projection.c.agent_id,
        )
        stmt = (
            select(winner_projection, *family_columns)
            .join(rooted, rooted.c.owner_root == winner_projection.c.owner_root)
            .join(family_agent, family_agent.c.agent_id == rooted.c.agent_id)
            .order_by(
                *winner_order,
                rooted.c.composite.desc(),
                rooted.c.first_seen,
                rooted.c.agent_id,
            )
        )
    else:
        stmt = stmt.add_columns(*family_columns).order_by(
            *score_order_terms(
                eligible=winners.c.eligible,
                composite=winners.c.official_score,
                first_seen=func.coalesce(
                    winners.c.crown_first_seen, winners.c.first_seen
                ),
                agent_id=winners.c.agent_id,
            )
        )

    result = list((await session.execute(stmt)).all())
    grouped: dict[UUID, list[Any]] = defaultdict(list)
    winner_ids: list[UUID] = []
    for row in result:
        if row.agent_id not in grouped:
            winner_ids.append(row.agent_id)
        grouped[row.agent_id].append(row)

    # The composite stderr was previously a second ``details`` JSON
    # extraction in SQL beside a shipped details column, forcing PostgreSQL to
    # detoast the per-case audit blob a second time per winner (41-45% of
    # measured database statement time on repeated ledger reads). When the
    # blob itself is fetched (``details_keys``/``include_details``), it is
    # derived here in Python — zero additional detoasting. When the blob is
    # not shipped, the scalar extraction above remains the only SQL read.
    def _stored_stderr(row: Any) -> float | None:
        value = row.stored_composite_stderr
        if value is not None:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return None
            return float(value)
        details = row.details
        if not isinstance(details, dict):
            return None
        raw = details.get("composite_stderr")
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            return None
        return float(raw)

    ledger: list[LedgerRow] = []
    for winner_id in winner_ids:
        group_rows = grouped[winner_id]
        row = group_rows[0]
        family_members = tuple(
            LedgerFamilyMember(
                agent_id=member.family_agent_id,
                agent_name=member.family_agent_name,
                agent_version=member.family_agent_version,
                canonical_composite=float(member.family_canonical_composite),
                official_composite=(
                    float(member.family_official_composite)
                    if member.family_official_composite is not None
                    else None
                ),
            )
            for member in group_rows
            if member.family_agent_id is not None
        )
        v9_confirmation = None
        if supports_confirmation(row.bench_version) and row.v9_bundle_id is not None:
            v9_confirmation = {
                "mode": row.v9_completion_mode,
                "result_status": row.v9_result_status,
                "qualification_status": row.v9_qualification_status,
                "bundle_id": row.v9_bundle_id,
                "ticket_id": row.v9_ticket_id,
                "ticket_deadline": row.v9_ticket_deadline,
                "reporter_hotkey": row.v9_reporter_hotkey,
                "bundle_signature": row.v9_bundle_signature,
                "evidence_sha256": row.v9_evidence_sha256,
                "evidence_root": row.v9_evidence_root,
                "base_evidence_sha256": row.v9_base_evidence_sha256,
                "base_quality_micros": row.v9_base_quality_micros,
                "base_stderr_micros": row.v9_base_stderr_micros,
                "base_model_factor_bps": row.v9_base_model_factor_bps,
                "base_tool_factor_bps": row.v9_base_tool_factor_bps,
                "full_quality_micros": row.v9_full_quality_micros,
                "full_stderr_micros": row.v9_full_stderr_micros,
                "semantic_factor_bps": row.v9_semantic_factor_bps,
                "applied_factor_bps": row.v9_applied_factor_bps,
                "full_effective_micros": row.v9_full_effective_micros,
                "verified_at": row.v9_verified_at,
            }
        ledger.append(
            LedgerRow(
                miner_hotkey=row.miner_hotkey,
                agent_id=row.agent_id,
                composite=row.composite,
                tool_mean=row.tool_mean,
                memory_mean=row.memory_mean,
                first_seen=row.first_seen,
                sha256=row.sha256,
                size_bytes=row.size_bytes,
                run_id=row.run_id,
                seed=row.seed,
                validator_hotkey=row.validator_hotkey,
                signature=row.signature,
                status=AgentStatus(row.status),
                miner_coldkey=row.miner_coldkey,
                emission_owner_root=row.owner_root,
                bench_version=row.bench_version,
                content_fingerprint=row.content_fingerprint,
                structural_fingerprint=row.structural_fingerprint,
                normalized_source_hash=row.normalized_source_hash,
                prompt_fingerprint=row.prompt_fingerprint,
                code_embedding=row.code_embedding,
                code_embed_model=row.code_embed_model,
                median_ms=row.median_ms,
                n=row.n,
                eligible=bool(row.eligible),
                shadow=bool(row.shadow),
                details=row.details,
                official_composite=float(row.official_score),
                stored_composite_stderr=_stored_stderr(row),
                family_members=family_members,
                crown_first_seen=row.crown_first_seen,
                v9_confirmation=v9_confirmation,
                dueling_season_id=row.dueling_season_id,
                dueling=row.dueling,
                superseded_rerun=bool(row.superseded_rerun),
            )
        )
    return ledger


async def quorum_composites(
    session: AsyncSession,
    agent_ids: Sequence[UUID],
    *,
    bench_versions: dict[UUID, int] | None = None,
) -> dict[UUID, list[float]]:
    """Every accepted composite per agent for the given ids.

    Lets the ledger report the between-validator spread — the k=3 quorum's
    standard error — as the composite's ``composite_stderr`` from data already
    collected, no re-score. One flat read (no aggregation): the SEM is computed
    in Python (:func:`ditto.api_server.endpoints.scoring._quorum_stderr`), so this
    stays portable across Postgres and the SQLite test path (no ``stddev``). The
    row set matches :func:`list_eligible_ledger`'s median (all of the agent's
    score rows), so the SE describes the same quorum the composite came from.
    """
    if not agent_ids:
        return {}
    from ditto.db.queries.benchmark_rollout import active_bench_version

    canonical_version = await active_bench_version(session)
    versions = bench_versions or dict.fromkeys(agent_ids, canonical_version)
    result = await session.execute(
        select(Score.agent_id, Score.composite, Score.bench_version).where(
            Score.agent_id.in_(agent_ids),
            Score.bench_version.in_(set(versions.values())),
            await _score_season_scope(session, set(versions.values())),
        )
    )
    out: dict[UUID, list[float]] = {}
    for agent_id, composite, score_version in result:
        if versions.get(agent_id) == score_version:
            out.setdefault(agent_id, []).append(composite)
    return out


@dataclass(frozen=True)
class QuorumScoreRow:
    """The bounded scalar + evidence projection :func:`quorum_score_rows` returns.

    Carries only the fields the downstream consumers read (efficiency's token
    accounting and the confirmation candidate fallback's median selection).
    Replacing a full ``Score`` ORM load keeps the per-case audit blob — the
    dominant TOAST cost in the ledger path — from also dragging every
    unused column of the row across the wire.
    """

    agent_id: UUID
    bench_version: int
    validator_hotkey: str
    composite: float
    n: int
    details: dict[str, Any] | None


async def quorum_score_rows(
    session: AsyncSession,
    agent_ids: Sequence[UUID],
    *,
    bench_versions: dict[UUID, int],
    details_keys: Sequence[str] | None = None,
) -> dict[UUID, list[QuorumScoreRow]]:
    """Return every accepted score row backing each authoritative ledger row.

    Returns the bounded :class:`QuorumScoreRow` projection rather than ORM
    ``Score`` entities: no ``signature``, ``seed``, ``run_id``, timestamps or
    per-column re-hydration, and the ``details`` JSONB is fetched once as the
    only remaining payload column. Pass ``details_keys`` to project the blob
    down to exactly the keys the consumer reads (e.g. the efficiency curves'
    ``token_usage``/``v9_base``/``base_evidence_sha256``); the full blob ships
    only when the consumer genuinely needs every key.
    """
    if not agent_ids:
        return {}
    if details_keys is None:
        details_column = Score.details.label("details")
    else:
        pairs: list[ColumnElement[Any]] = []
        for key in details_keys:
            pairs.append(literal(key))
            pairs.append(Score.details[key])
        # Absent details must stay None. Note Score.details uses _JSON_VARIANT
        # without none_as_null, so upserting Python None stores a JSON null —
        # test for both SQL NULL and JSON null, or jsonb_build_object will
        # materialize them into an object of JSON nulls, breaking the declared
        # dict | None contract the unprojected branch keeps.
        details_is_absent = or_(
            Score.details.is_(None),
            func.jsonb_typeof(Score.details) == literal("null"),
        )
        details_column = case(
            (details_is_absent, null()),
            else_=func.jsonb_build_object(*pairs),
        ).label("details")
    result = await session.execute(
        select(
            Score.agent_id,
            Score.bench_version,
            Score.validator_hotkey,
            Score.composite,
            Score.n,
            details_column,
        )
        .where(
            Score.agent_id.in_(agent_ids),
            Score.bench_version.in_(set(bench_versions.values())),
        )
        .order_by(Score.agent_id, Score.composite, Score.validator_hotkey)
    )
    out: dict[UUID, list[QuorumScoreRow]] = {}
    for (
        agent_id,
        score_version,
        validator_hotkey,
        composite,
        n,
        details,
    ) in result:
        if bench_versions.get(agent_id) == score_version:
            out.setdefault(agent_id, []).append(
                QuorumScoreRow(
                    agent_id=agent_id,
                    bench_version=score_version,
                    validator_hotkey=validator_hotkey,
                    composite=composite,
                    n=n,
                    details=details,
                )
            )
    return out


async def payout_receipt_coverage(
    session: AsyncSession, *, bench_version: int
) -> tuple[int, int]:
    """Count ``(score rows, rows with a payout receipt)`` at one bench version.

    Every ``scores`` row is one validator's canonical-quorum receipt (top-5
    confirmations live in their own tables), and each is served as a ledger
    proof once its agent reaches quorum. A payout receipt (#2661) is stored only
    after it verified at submit, so the second count is the receipts a reader
    would find. Read-only; backs Backroom's rollout console.
    """
    total, with_receipt = (
        await session.execute(
            select(func.count(), func.count(Score.payout_signature)).where(
                Score.bench_version == bench_version
            )
        )
    ).one()
    return int(total), int(with_receipt)


async def quorum_ledger_proof_rows(
    session: AsyncSession,
    agent_ids: Sequence[UUID],
    *,
    bench_versions: dict[UUID, int],
) -> dict[UUID, list[LedgerScoreProofRow]]:
    """Return the bounded score evidence backing authoritative ledger rows.

    Unlike :func:`quorum_score_rows`, this authority-path projection never
    loads the large per-case telemetry document.  Keep its JSON keys aligned
    with ``endpoints.scoring._score_proof``: they are the only non-scalar score
    evidence emitted on the validator ledger wire.
    """
    if not agent_ids:
        return {}
    details_keys = (
        "ticket_deadline",
        "transcript_sha256",
        "base_evidence_sha256",
        "v9_base",
    )
    # Every independent JSONB key lookup detoasts the whole per-case document.
    # Expand the four evidence fields together so authority reads do not pay
    # that cost four times per score. Non-object details retain the previous
    # all-null evidence projection rather than making jsonb_to_record raise.
    evidence = (
        func.jsonb_to_record(
            case(
                (func.jsonb_typeof(Score.details) == "object", Score.details),
                else_=literal({}, type_=JSONB),
            )
        )
        .table_valued(*(column(key, JSONB) for key in details_keys))
        .render_derived(with_types=True)
        .lateral("evidence")
    )
    pairs: list[ColumnElement[Any]] = []
    for key in details_keys:
        pairs.extend((literal(key), evidence.c[key]))
    projected_details = func.jsonb_build_object(*pairs).label("details")
    # Filter exact agent/version pairs before touching the large document;
    # the former cross-product predicate discarded mismatches only in Python.
    requested = [
        (agent_id, bench_versions[agent_id])
        for agent_id in dict.fromkeys(agent_ids)
        if agent_id in bench_versions
    ]
    if not requested:
        return {}
    result = await session.execute(
        select(
            Score.agent_id,
            Score.validator_hotkey,
            Score.run_id,
            Score.composite,
            Score.seed,
            Score.bench_version,
            Score.signature,
            Score.n,
            Score.payout_signature,
            projected_details,
        )
        .select_from(Score)
        .join(evidence, true())
        .where(tuple_(Score.agent_id, Score.bench_version).in_(requested))
        .order_by(Score.agent_id, Score.composite, Score.validator_hotkey)
    )
    out: dict[UUID, list[LedgerScoreProofRow]] = {}
    for row in result:
        if bench_versions.get(row.agent_id) != row.bench_version:
            continue
        out.setdefault(row.agent_id, []).append(
            LedgerScoreProofRow(
                agent_id=row.agent_id,
                validator_hotkey=row.validator_hotkey,
                run_id=row.run_id,
                composite=row.composite,
                seed=row.seed,
                bench_version=row.bench_version,
                signature=row.signature,
                details=row.details,
                n=row.n,
                payout_signature=row.payout_signature,
            )
        )
    return out


class _ProvisionalScoreView:
    """The scalar Score fields :func:`list_provisional_ledger` consumes.

    Stands in for an ORM ``Score`` row so the provisional read can stay a
    scalar projection (the full entity would detoast the per-case audit blob
    only to discard it) while the median/representative selection code keeps
    its attribute access.
    """

    __slots__ = (
        "composite",
        "tool_mean",
        "memory_mean",
        "median_ms",
        "n",
        "run_id",
        "seed",
        "validator_hotkey",
        "signature",
        "bench_version",
    )

    def __init__(self, row: Any) -> None:
        self.composite = row.score_composite
        self.tool_mean = row.score_tool_mean
        self.memory_mean = row.score_memory_mean
        self.median_ms = row.score_median_ms
        self.n = row.score_n
        self.run_id = row.score_run_id
        self.seed = row.score_seed
        self.validator_hotkey = row.score_validator_hotkey
        self.signature = row.score_signature
        self.bench_version = row.score_bench_version


def row_score_view(row: Any) -> _ProvisionalScoreView:
    return _ProvisionalScoreView(row)


async def list_provisional_ledger(
    session: AsyncSession,
    *,
    bench_version: int | None = None,
    active_version: int | None = None,
) -> list[tuple[LedgerRow, int]]:
    """Return each unfinalized owner's best partially scored submission.

    This is a public-feedback read only. It deliberately considers only agents
    still in ``evaluating`` with at least one accepted score; validator weights
    continue to use :func:`list_eligible_ledger` and therefore remain gated on
    the finalized ``scored`` status. Numeric fields are medians of the accepted
    reports available so far. Opaque run details are omitted because, before
    quorum, no single validator row is the canonical result.

    One row per *owner*, matching how :func:`list_eligible_ledger` partitions
    the finalized board: a coldkey funding several hotkeys holds one emission
    position, so its provisional overlay must not preview several either.

    ``active_version`` is the caller's already-resolved live era, so one
    response judges close-out against the same era it reports; when omitted
    it is read here.

    A row the miner projection has closed is not provisional: it will never
    reach quorum. Retired, terminal-failure (``scoring_failed``), withdrawn
    (``not_queued``) and era-refused (``era_changed``) rows keep their stored
    ``evaluating`` status, so they are excluded here, before the per-owner
    dedupe, using the same :func:`closed_submission_statuses` the miner pages
    use (SN-483). A partial composite on such a row would otherwise read as
    the agent's score.
    """
    from ditto.api_server.submission_status import closed_submission_statuses
    from ditto.db.queries.benchmark_rollout import active_bench_version

    canonical_version = bench_version or await active_bench_version(session)
    # Scalar projection, not select(Score): the returned LedgerRow carries
    # details=None (opaque run details are deliberately omitted pre-quorum),
    # so loading full ORM entities would detoast the large per-case audit
    # blob for every accepted score and throw it away.
    rows = (
        await session.execute(
            select(
                Agent,
                Score.composite.label("score_composite"),
                Score.tool_mean.label("score_tool_mean"),
                Score.memory_mean.label("score_memory_mean"),
                Score.median_ms.label("score_median_ms"),
                Score.n.label("score_n"),
                Score.run_id.label("score_run_id"),
                Score.seed.label("score_seed"),
                Score.validator_hotkey.label("score_validator_hotkey"),
                Score.signature.label("score_signature"),
                Score.bench_version.label("score_bench_version"),
                Score.generated_at.label("score_generated_at"),
                EvaluationPayment.miner_coldkey,
            )
            .join(Score, Score.agent_id == Agent.agent_id)
            .outerjoin(
                EvaluationPayment,
                EvaluationPayment.agent_id == Agent.agent_id,
            )
            .where(
                Agent.status == AgentStatus.EVALUATING,
                Score.bench_version == canonical_version,
            )
            .order_by(
                Agent.created_at.asc(),
                Agent.agent_id.asc(),
                Score.generated_at.asc(),
                Score.validator_hotkey.asc(),
            )
        )
    ).all()

    by_agent: dict[UUID, tuple[Agent, str | None, list[Any]]] = {}
    for row in rows:
        agent = row[0]
        if agent.agent_id not in by_agent:
            by_agent[agent.agent_id] = (agent, row.miner_coldkey, [])
        by_agent[agent.agent_id][2].append(row_score_view(row))

    if by_agent:
        # Close-out is what the miner sees, which is always judged against the
        # live active era, also on a historical board's preview.
        closed = await closed_submission_statuses(
            session,
            agents=[agent for agent, _coldkey, _scores in by_agent.values()],
            active_version=(
                active_version
                if active_version is not None
                else canonical_version
                if bench_version is None
                else await active_bench_version(session)
            ),
        )
        for agent_id in closed:
            by_agent.pop(agent_id, None)

    candidates: list[tuple[LedgerRow, int]] = []
    for agent, miner_coldkey, scores in by_agent.values():
        if not scores:
            continue
        representative = sorted(
            scores, key=lambda score: (score.composite, score.validator_hotkey)
        )[(len(scores) - 1) // 2]
        composite = float(median(score.composite for score in scores))
        tool_mean = float(median(score.tool_mean for score in scores))
        memory_mean = float(median(score.memory_mean for score in scores))
        median_ms = int(median(score.median_ms for score in scores))
        n = int(median(score.n for score in scores))
        candidates.append(
            (
                LedgerRow(
                    miner_hotkey=agent.miner_hotkey,
                    agent_id=agent.agent_id,
                    composite=composite,
                    tool_mean=tool_mean,
                    memory_mean=memory_mean,
                    first_seen=agent.created_at,
                    sha256=agent.sha256,
                    size_bytes=agent.size_bytes,
                    run_id=representative.run_id,
                    seed=representative.seed,
                    validator_hotkey=representative.validator_hotkey,
                    signature=representative.signature,
                    status=AgentStatus.EVALUATING,
                    miner_coldkey=miner_coldkey,
                    bench_version=representative.bench_version,
                    median_ms=median_ms,
                    n=n,
                    eligible=(
                        n >= MIN_ELIGIBLE_CASES and composite > 0.0 and not agent.shadow
                    ),
                    shadow=agent.shadow,
                    details=None,
                ),
                len(scores),
            )
        )

    # A provisional row has no continual mean to rank on -- it has not reached
    # quorum -- so the canonical comparator reads its raw composite here.
    candidates.sort(key=lambda candidate: score_order_key(candidate[0]))
    roots = await attested_emission_owner_roots(
        session,
        [
            (
                candidate[0].miner_hotkey,
                emission_owner(
                    miner_hotkey=candidate[0].miner_hotkey,
                    miner_coldkey=candidate[0].miner_coldkey,
                ),
            )
            for candidate in candidates
        ],
    )
    best_by_owner: dict[str, tuple[LedgerRow, int]] = {}
    for root, candidate in zip(roots, candidates, strict=True):
        best_by_owner.setdefault(root, candidate)
    return list(best_by_owner.values())


async def list_scored_bench_versions(session: AsyncSession) -> list[int]:
    """Every benchmark version with at least one accepted score, newest first.

    Backs the dashboard's per-version history pills: a version earns a pill as
    soon as its first score lands and keeps it as a historical view forever.
    ``NULL`` (pre-versioning legacy) rows carry no version to browse by and are
    excluded.
    """
    rows = await session.scalars(
        select(Score.bench_version)
        .where(Score.bench_version.is_not(None))
        .distinct()
        .order_by(Score.bench_version.desc())
    )
    return [int(version) for version in rows]


async def get_score_counts(
    session: AsyncSession,
    agent_ids: list[UUID],
    *,
    bench_versions: dict[UUID, int] | None = None,
) -> dict[UUID, int]:
    """Return accepted validator-score counts for the requested agents."""
    if not agent_ids:
        return {}
    from ditto.db.queries.benchmark_rollout import active_bench_version

    canonical_version = await active_bench_version(session)
    versions = bench_versions or dict.fromkeys(agent_ids, canonical_version)
    rows = (
        await session.execute(
            select(
                Score.agent_id,
                Score.bench_version,
                func.count(Score.validator_hotkey),
            )
            .where(
                Score.agent_id.in_(agent_ids),
                Score.bench_version.in_(set(versions.values())),
            )
            .group_by(Score.agent_id, Score.bench_version)
        )
    ).all()
    return {
        agent_id: int(count)
        for agent_id, score_version, count in rows
        if versions.get(agent_id) == score_version
    }


@dataclass(frozen=True)
class RejectedArtifact:
    """One artifact an operator has already rejected, for resubmission matching.

    Deliberately not a :class:`LedgerRow`: a rejected agent has no ranking
    identity and must never be reachable from anything that builds a board, a
    weight, or a copy *alibi*. This carries only the columns needed to answer
    "is the artifact in front of us the one we already threw out".
    """

    agent_id: UUID
    miner_hotkey: str
    first_seen: datetime
    sha256: str
    normalized_source_hash: str | None
    content_fingerprint: dict | None
    name: str
    version: int | None


async def list_rejected_artifacts(
    session: AsyncSession,
    *,
    before: datetime,
) -> list[RejectedArtifact]:
    """Every artifact rejected by an operator before ``before``.

    :func:`list_anti_copy_history` reads the ``scored`` population only, and its
    contract is that a wider row set there "can only ever withdraw or re-point a
    hold, never create one" — it feeds copy *attribution* and same-owner alibis.
    Rejected artifacts are the exact inverse: they must be able to create a
    hold, and they must do so *especially* for the same owner, because the
    resubmission we care about is a miner re-uploading their own rejected code.
    Mixing the two populations would silently turn a rejected ancestor into an
    alibi, so this is a separate read with a separate consumer.

    ``AgentStatus.BANNED`` is the terminal state
    :func:`ditto.api_server.endpoints.admin_copy_review.resolve_copy_review`
    writes for a ``reject`` resolution, so this is precisely the set of
    artifacts an operator has adjudicated against. Agents merely *held*
    (``ath_pending_review``) are excluded on purpose: a hold is a question, not
    an answer, and holding a resubmission on the strength of an unresolved hold
    would multiply one operator's open question across a miner's whole history.

    ``before`` bounds the read to rejections that already existed when this
    artifact was uploaded. A miner cannot be expected to avoid a decision the
    subnet had not yet made, and this keeps the gate prospective in the same way
    the copy rules compare against strictly earlier uploads.
    """
    rows = (
        await session.execute(
            select(
                Agent.agent_id,
                Agent.miner_hotkey,
                Agent.created_at,
                Agent.sha256,
                Agent.normalized_source_hash,
                Agent.content_fingerprint,
                Agent.name,
                Agent.version,
            )
            .where(
                Agent.status == AgentStatus.BANNED,
                Agent.created_at <= before,
            )
            .order_by(Agent.created_at.asc(), Agent.agent_id.asc())
        )
    ).all()
    return [
        RejectedArtifact(
            agent_id=row.agent_id,
            miner_hotkey=row.miner_hotkey,
            first_seen=(
                row.created_at.replace(tzinfo=UTC)
                if row.created_at.tzinfo is None
                else row.created_at
            ),
            sha256=row.sha256,
            normalized_source_hash=row.normalized_source_hash,
            content_fingerprint=row.content_fingerprint,
            name=row.name,
            version=row.version,
        )
        for row in rows
    ]
