"""Which dueling seasons' scores count, at bench v16+.

Scores from different generator sets are not comparable, so from
``DUELING_MIN_BENCH_VERSION`` the season is part of a score's identity
(``research/dittobench-datagen/docs/dueling-bench.md`` section 3, "Churn and
comparability"):

* the **current** season of a bench version is its open season, or (between a
  close and the next open) the most recently opened one;
* the **previous** season is the one opened before it. Its scores stay visible
  as *provisional* for one season;
* every older season has **expired**: its scores leave the authoritative
  ledger, the queue floors and rollout completion. They stay in the database
  for audit and Backroom.

The window is deliberate cost control: rotations never pay to re-score the
whole board. Expired rows are not re-admitted anywhere the window is read;
the public board only labels them (``PublicSeasonExpiry``, read from
:mod:`ditto.db.queries.dueling_season_expiry`) instead of dropping them.

The two-season window is what ranking, the validator ledger, queue order and
rollout completion read. Seed *planning* reads the current season alone, so a
rotation starts a fresh confirmation family on its own reign anchor instead of
catching up on the last season's seeds.

Every helper is inert below the dueling floor: it returns ``None`` (no
filter), so v2-v15 reads are byte-identical.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID

from sqlalchemy import and_, false, or_, select, true

from ditto.db.models import DuelingSeason
from ditto_screening_protocol.dueling import (
    DUELING_MIN_BENCH_VERSION,
    is_dueling_bench_version,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession
    from sqlalchemy.sql.elements import ColumnElement


@dataclass(frozen=True)
class DuelingSeasonWindow:
    """The seasons whose scores count for one dueling bench version."""

    bench_version: int
    current: UUID | None
    previous: UUID | None

    @property
    def comparable(self) -> frozenset[UUID]:
        """Current plus provisional: what ranking and completion read."""
        return frozenset(s for s in (self.current, self.previous) if s is not None)

    @property
    def planning(self) -> frozenset[UUID]:
        """The current season only: what seed planning reads."""
        return frozenset(() if self.current is None else (self.current,))


async def dueling_season_window(
    session: AsyncSession, bench_version: int | None
) -> DuelingSeasonWindow | None:
    """The window for ``bench_version``, or ``None`` below the floor.

    Shadow and authoritative seasons of one version form one sequence: a
    rollout's last shadow season is the provisional season of the first
    authoritative one after activation. A dueling version that has never
    opened a season has an empty window, so none of its rows count.
    """
    if bench_version is None or not is_dueling_bench_version(bench_version):
        return None
    rows = list(
        await session.scalars(
            select(DuelingSeason.id)
            .where(
                DuelingSeason.bench_version == bench_version,
                # Only an open season closes, so these are exactly the
                # seasons that ever opened.
                DuelingSeason.status.in_(("open", "closed", "revealed")),
            )
            .order_by(DuelingSeason.season_index.desc())
            .limit(2)
        )
    )
    return DuelingSeasonWindow(
        bench_version=int(bench_version),
        current=rows[0] if rows else None,
        previous=rows[1] if len(rows) > 1 else None,
    )


async def dueling_season_windows(
    session: AsyncSession, bench_versions: Iterable[int | None]
) -> dict[int, DuelingSeasonWindow]:
    """One window per dueling version in ``bench_versions`` (others skipped)."""
    out: dict[int, DuelingSeasonWindow] = {}
    for version in sorted({v for v in bench_versions if v is not None}):
        window = await dueling_season_window(session, version)
        if window is not None:
            out[version] = window
    return out


def season_scoped(
    version_column: ColumnElement[Any] | Any,
    season_column: ColumnElement[Any] | Any,
    windows: Mapping[int, DuelingSeasonWindow],
    *,
    planning: bool = False,
) -> ColumnElement[bool]:
    """SQL: a row below the floor, or a dueling row inside its version's window.

    ``windows`` must name every dueling version the query can return; a
    dueling row of a version missing from it is excluded (fail closed), never
    admitted unscoped.
    """
    clauses: list[ColumnElement[bool]] = [version_column < DUELING_MIN_BENCH_VERSION]
    for version, window in sorted(windows.items()):
        ids = window.planning if planning else window.comparable
        clauses.append(
            and_(version_column == version, season_column.in_(sorted(ids)))
            if ids
            else false()
        )
    return or_(*clauses) if len(clauses) > 1 else clauses[0]


async def season_scope_predicate(
    session: AsyncSession,
    *,
    version_column: ColumnElement[Any] | Any,
    season_column: ColumnElement[Any] | Any,
    bench_versions: Iterable[int | None],
    planning: bool = False,
) -> ColumnElement[bool]:
    """:func:`season_scoped` for ``bench_versions``; ``true()`` below the floor."""
    versions = [v for v in bench_versions if v is not None]
    if not any(is_dueling_bench_version(v) for v in versions):
        return true()
    windows = await dueling_season_windows(session, versions)
    return season_scoped(version_column, season_column, windows, planning=planning)


async def dueling_slice_states_for_agents(
    session: AsyncSession,
    *,
    bench_version: int,
    validator_hotkey: str,
    agent_ids: Iterable[UUID],
) -> tuple[set[UUID], set[UUID]]:
    """Return ``(ready_agent_ids, pending_agent_ids)`` for this validator's open season.

    Below the dueling floor, or when no season is open for ``bench_version``,
    both sets are empty so dispatch order is completely unchanged.
    """
    if not is_dueling_bench_version(bench_version):
        return set(), set()
    unique_ids = list(dict.fromkeys(agent_ids))
    if not unique_ids:
        return set(), set()
    from ditto.api_server.onchain_seed import derive_validator_seed
    from ditto.db.models import Agent, BenchmarkDataset, DuelingSlicePreparation

    season_id = await session.scalar(
        select(DuelingSeason.id).where(
            DuelingSeason.bench_version == bench_version,
            DuelingSeason.status == "open",
            DuelingSeason.season_seed.is_not(None),
        )
    )
    if season_id is None:
        return set(), set()
    seed_rows = (
        await session.execute(
            select(
                Agent.agent_id,
                BenchmarkDataset.seed_block_hash,
                Agent.dataset_seed_block_hash,
            )
            .outerjoin(
                BenchmarkDataset,
                (BenchmarkDataset.agent_id == Agent.agent_id)
                & (BenchmarkDataset.bench_version == bench_version),
            )
            .where(Agent.agent_id.in_(unique_ids))
        )
    ).all()
    agents_by_seed: dict[int, list[UUID]] = {}
    for agent_id, ds_block_hash, agent_block_hash in seed_rows:
        block_hash = ds_block_hash or agent_block_hash
        if not block_hash:
            continue
        run_seed = derive_validator_seed(block_hash, agent_id, validator_hotkey)
        agents_by_seed.setdefault(run_seed, []).append(agent_id)
    if not agents_by_seed:
        return set(), set()
    slice_rows = (
        await session.execute(
            select(
                DuelingSlicePreparation.run_seed,
                DuelingSlicePreparation.status,
                or_(
                    DuelingSlicePreparation.slice_bytes.is_not(None),
                    DuelingSlicePreparation.archive_key.is_not(None),
                ),
            ).where(
                DuelingSlicePreparation.season_id == season_id,
                DuelingSlicePreparation.run_seed.in_(agents_by_seed.keys()),
            )
        )
    ).all()
    ready_agent_ids: set[UUID] = set()
    pending_agent_ids: set[UUID] = set()
    for run_seed, status, has_bytes in slice_rows:
        for agent_id in agents_by_seed.get(run_seed, ()):
            if status == "ready" and has_bytes:
                ready_agent_ids.add(agent_id)
            elif status in ("pending", "leased"):
                pending_agent_ids.add(agent_id)
    return ready_agent_ids, pending_agent_ids


_LEASE_OR_HIGHER_PRIORITIES = frozenset({"lease", "lease_priority", "season_duel"})


@dataclass(frozen=True)
class DeferredDuelingSlice:
    """Skipped head-of-line dueling slice to enqueue/promote after lease commit."""

    bench_version: int
    run_seed: int
    priority: bool = False


@dataclass(frozen=True)
class DuelingHeadSliceStatus:
    """Open-season dueling-slice disposition for one head-of-line candidate."""

    state: Literal["ready", "pending", "unreserved", "failed", "unavailable"]
    run_seed: int | None = None
    needs_lease_promotion: bool = False


async def dueling_head_slice_status(
    session: AsyncSession,
    *,
    bench_version: int,
    validator_hotkey: str,
    agent_id: UUID,
) -> DuelingHeadSliceStatus:
    """Inspect one candidate's open-season dueling slice on its unique key.

    Called only when the bounded queue probe already found at least one ready
    slice for this validator and the canonical head is not in that ready set,
    so we can distinguish:
    - ``unreserved`` / ``pending`` (including ``prewarm`` needing promotion to
      ``lease``) -> safe to enqueue/promote and fall through to a ready slice;
    - ``failed`` / pruned bytes -> fail fast with ``Retry-After: 300`` for
      operator review;
    - ``ready`` -> became ready since the probe, dispatch immediately;
    - ``unavailable`` -> no open season, no verifiable seed block hash, or
      the ticket already pins a historical slice (resolve directly).
    """
    if not is_dueling_bench_version(bench_version):
        return DuelingHeadSliceStatus(state="unavailable")
    from ditto.api_server.onchain_seed import derive_validator_seed
    from ditto.db.models import (
        Agent,
        BenchmarkDataset,
        DuelingSlicePreparation,
        ValidatorTicket,
    )

    pinned_ticket = (
        await session.execute(
            select(
                ValidatorTicket.dueling_season_id,
                ValidatorTicket.slice_sha256,
            ).where(
                ValidatorTicket.agent_id == agent_id,
                ValidatorTicket.bench_version == bench_version,
                ValidatorTicket.validator_hotkey == validator_hotkey,
            )
        )
    ).one_or_none()
    if (
        pinned_ticket is not None
        and pinned_ticket[0] is not None
        and pinned_ticket[1] is not None
    ):
        return DuelingHeadSliceStatus(state="unavailable")

    season_id = await session.scalar(
        select(DuelingSeason.id).where(
            DuelingSeason.bench_version == bench_version,
            DuelingSeason.status == "open",
            DuelingSeason.season_seed.is_not(None),
        )
    )
    if season_id is None:
        return DuelingHeadSliceStatus(state="unavailable")
    seed_row = (
        await session.execute(
            select(
                BenchmarkDataset.seed_block_hash,
                Agent.dataset_seed_block_hash,
            )
            .outerjoin(
                BenchmarkDataset,
                (BenchmarkDataset.agent_id == Agent.agent_id)
                & (BenchmarkDataset.bench_version == bench_version),
            )
            .where(Agent.agent_id == agent_id)
        )
    ).one_or_none()
    if seed_row is None:
        return DuelingHeadSliceStatus(state="unavailable")
    block_hash = seed_row[0] or seed_row[1]
    if not block_hash:
        return DuelingHeadSliceStatus(state="unavailable")
    run_seed = derive_validator_seed(block_hash, agent_id, validator_hotkey)
    prep_row = (
        await session.execute(
            select(
                DuelingSlicePreparation.status,
                DuelingSlicePreparation.requested_by,
                or_(
                    DuelingSlicePreparation.slice_bytes.is_not(None),
                    DuelingSlicePreparation.archive_key.is_not(None),
                ),
            ).where(
                DuelingSlicePreparation.season_id == season_id,
                DuelingSlicePreparation.run_seed == run_seed,
            )
        )
    ).one_or_none()
    if prep_row is None:
        return DuelingHeadSliceStatus(
            state="unreserved",
            run_seed=run_seed,
            needs_lease_promotion=True,
        )
    status, requested_by, has_bytes = prep_row
    if status == "ready":
        if has_bytes:
            return DuelingHeadSliceStatus(state="ready", run_seed=run_seed)
        return DuelingHeadSliceStatus(state="failed", run_seed=run_seed)
    if status == "failed":
        return DuelingHeadSliceStatus(state="failed", run_seed=run_seed)
    if status == "leased":
        return DuelingHeadSliceStatus(
            state="pending", run_seed=run_seed, needs_lease_promotion=False
        )
    return DuelingHeadSliceStatus(
        state="pending",
        run_seed=run_seed,
        needs_lease_promotion=requested_by not in _LEASE_OR_HIGHER_PRIORITIES,
    )
