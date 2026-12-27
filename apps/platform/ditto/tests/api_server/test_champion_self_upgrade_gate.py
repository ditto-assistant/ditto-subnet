"""Tests for gating same-owner champion self-upgrades under crown_gate.

Covers the exact SN118 race where a reigning champion's owner uploads a newer
generation (``K'``, e.g. ``quartz-47 v17``) while an earlier-submitted
challenger (``C``, e.g. ``kestrel v1``) is waiting on or completing
confirmation against the reigning champion (``K``, e.g. ``quartz-47 v16``).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import pytest

from ditto.api_server.config import EfficiencyBonusConfig
from ditto.api_server.endpoints.scoring import _ledger_entries
from ditto.api_server.koth import (
    CrownGate,
    DuelingSeedRecord,
    KothEntry,
    should_retain_incumbent_champion,
)
from ditto.api_server.ledger_pin import LedgerPin, build_pin_draft
from ditto.chain.models import EpochSchedule
from ditto.db.queries.confirmation_scores import ConfirmationHistoryRow
from ditto.db.queries.score_ranking import dedupe_owner_rows, retain_owner_member
from ditto.db.queries.scores import LedgerRow
from ditto_screening_protocol.dueling import (
    DuelingColumnAggregate,
    DuelingReport,
    DuelingWeighting,
)

_T0 = datetime(2026, 12, 16, 10, 0, tzinfo=UTC)
_HOTKEY_QUARTZ = "5" + "Q" * 47
_HOTKEY_KESTREL = "5" + "K" * 47
_HOTKEY_LATE = "5" + "L" * 47
_HOTKEY_VAL = "5" + "V" * 47
_GATE = CrownGate(min_shared_seeds=3, standing_rank=5)
_DUEL_GATE = CrownGate(min_shared_seeds=3, standing_rank=5, duel_window=15)


def _koth_entry(
    *,
    hotkey: str,
    composite: float,
    first_seen: datetime,
    seeds: dict[int, float] | None = None,
    bench_version: int = 14,
    agent_id: UUID | None = None,
) -> KothEntry:
    ordered = sorted((seeds or {}).items())
    return KothEntry(
        miner_hotkey=hotkey,
        agent_id=agent_id or uuid4(),
        composite=composite,
        composite_stderr=0.005,
        first_seen=first_seen,
        raw_rank=1,
        bench_version=bench_version,
        confirmation_seeds=tuple(seed for seed, _ in ordered) if ordered else None,
        confirmation_composites=(
            tuple(score for _, score in ordered) if ordered else None
        ),
    )


def _dueling_report(
    *,
    owner_key: str,
    mean: float,
    season_id: str = "s16-1",
    season_index: int = 1,
) -> DuelingReport:
    weighting = DuelingWeighting.for_version(16, mean)
    return DuelingReport(
        season_id=season_id,
        season_index=season_index,
        slice_sha256="ab" * 32,
        owner_key=owner_key,
        datagen_raw=mean,
        datagen_gate=1.0,
        column_weight=weighting.column_weight,
        datagen_qualifier=None,
        columns=[
            DuelingColumnAggregate(
                column_id=f"c{index}",
                owner_key=f"owner:other-{index}",
                n=35,
                sum=mean * 35,
                sum_sq=mean * mean * 35,
            )
            for index in range(5)
        ],
        composite_stderr=0.005,
    )


def _duel_koth_entry(
    *,
    hotkey: str,
    owner_key: str,
    mean: float,
    first_seen: datetime,
    seeds: dict[int, float] | None = None,
    agent_id: UUID | None = None,
) -> KothEntry:
    head = _dueling_report(owner_key=owner_key, mean=mean)
    records = (
        tuple(
            DuelingSeedRecord(
                seed=seed,
                bench_version=16,
                report=_dueling_report(owner_key=owner_key, mean=score),
            )
            for seed, score in sorted((seeds or {}).items())
        )
        or None
    )
    return KothEntry(
        miner_hotkey=hotkey,
        agent_id=agent_id or uuid4(),
        composite=head.self_composite(),
        composite_stderr=0.005,
        first_seen=first_seen,
        raw_rank=1,
        bench_version=16,
        dueling_season_id="s16-1",
        dueling=head,
        duel_records=records,
    )


class TestShouldRetainIncumbentChampion:
    def test_unconfirmed_same_owner_upgrade_is_held(self) -> None:
        v16 = _koth_entry(
            hotkey=_HOTKEY_QUARTZ,
            composite=0.80,
            first_seen=_T0 - timedelta(days=1),
            seeds={1: 0.80, 2: 0.80, 3: 0.80},
        )
        kestrel = _koth_entry(
            hotkey=_HOTKEY_KESTREL,
            composite=0.88,
            first_seen=_T0,
            seeds={1: 0.88, 2: 0.88},
        )
        # v17 uploaded 3h after kestrel with 0, 1, or 2 shared seeds
        for v17_seeds in ({}, {1: 0.91}, {1: 0.91, 2: 0.91}):
            v17 = _koth_entry(
                hotkey=_HOTKEY_QUARTZ,
                composite=0.91,
                first_seen=_T0 + timedelta(hours=3),
                seeds=v17_seeds,
            )
            assert should_retain_incumbent_champion(
                incumbent=v16,
                candidate=v17,
                candidate_first_seen=v17.first_seen,
                other_entries=[kestrel],
                crown_gate=_GATE,
            )

    def test_confirmed_upgrade_waits_for_earlier_pending_challenger(self) -> None:
        v16 = _koth_entry(
            hotkey=_HOTKEY_QUARTZ,
            composite=0.80,
            first_seen=_T0 - timedelta(days=1),
            seeds={1: 0.80, 2: 0.80, 3: 0.80},
        )
        kestrel = _koth_entry(
            hotkey=_HOTKEY_KESTREL,
            composite=0.88,
            first_seen=_T0,
            seeds={1: 0.88, 2: 0.88},  # still waiting on 3rd confirmation
        )
        v17 = _koth_entry(
            hotkey=_HOTKEY_QUARTZ,
            composite=0.91,
            first_seen=_T0 + timedelta(hours=3),
            seeds={1: 0.91, 2: 0.91, 3: 0.91},  # finished 3 seeds first
        )
        assert should_retain_incumbent_champion(
            incumbent=v16,
            candidate=v17,
            candidate_first_seen=v17.first_seen,
            other_entries=[kestrel],
            crown_gate=_GATE,
        )

    def test_confirmed_upgrade_waits_when_earlier_challenger_dethrones_incumbent(
        self,
    ) -> None:
        v16 = _koth_entry(
            hotkey=_HOTKEY_QUARTZ,
            composite=0.80,
            first_seen=_T0 - timedelta(days=1),
            seeds={1: 0.80, 2: 0.80, 3: 0.80},
        )
        kestrel = _koth_entry(
            hotkey=_HOTKEY_KESTREL,
            composite=0.88,
            first_seen=_T0,
            seeds={1: 0.88, 2: 0.88, 3: 0.88},  # beats v16 on 3 shared seeds
        )
        v17 = _koth_entry(
            hotkey=_HOTKEY_QUARTZ,
            composite=0.91,
            first_seen=_T0 + timedelta(hours=3),
            seeds={1: 0.91, 2: 0.91, 3: 0.91},
        )
        assert should_retain_incumbent_champion(
            incumbent=v16,
            candidate=v17,
            candidate_first_seen=v17.first_seen,
            other_entries=[kestrel],
            crown_gate=_GATE,
        )

    def test_confirmed_upgrade_proceeds_after_earlier_challenger_fails_confirmation(
        self,
    ) -> None:
        v16 = _koth_entry(
            hotkey=_HOTKEY_QUARTZ,
            composite=0.80,
            first_seen=_T0 - timedelta(days=1),
            seeds={1: 0.80, 2: 0.80, 3: 0.80},
        )
        kestrel = _koth_entry(
            hotkey=_HOTKEY_KESTREL,
            composite=0.802,
            first_seen=_T0,
            seeds={1: 0.802, 2: 0.801, 3: 0.802},  # 3 seeds, fails dethrone margin
        )
        v17 = _koth_entry(
            hotkey=_HOTKEY_QUARTZ,
            composite=0.91,
            first_seen=_T0 + timedelta(hours=3),
            seeds={1: 0.91, 2: 0.91, 3: 0.91},
        )
        assert not should_retain_incumbent_champion(
            incumbent=v16,
            candidate=v17,
            candidate_first_seen=v17.first_seen,
            other_entries=[kestrel],
            crown_gate=_GATE,
        )

    def test_confirmed_upgrade_is_not_blocked_by_later_challenger(self) -> None:
        v16 = _koth_entry(
            hotkey=_HOTKEY_QUARTZ,
            composite=0.80,
            first_seen=_T0 - timedelta(days=1),
            seeds={1: 0.80, 2: 0.80, 3: 0.80},
        )
        v17 = _koth_entry(
            hotkey=_HOTKEY_QUARTZ,
            composite=0.91,
            first_seen=_T0 + timedelta(hours=3),
            seeds={1: 0.91, 2: 0.91, 3: 0.91},
        )
        late = _koth_entry(
            hotkey=_HOTKEY_LATE,
            composite=0.89,
            first_seen=_T0 + timedelta(hours=4),  # uploaded AFTER v17
            seeds={1: 0.89},
        )
        assert not should_retain_incumbent_champion(
            incumbent=v16,
            candidate=v17,
            candidate_first_seen=v17.first_seen,
            other_entries=[late],
            crown_gate=_GATE,
        )

    def test_backdated_crown_first_seen_cannot_front_run_challenger(self) -> None:
        v16 = _koth_entry(
            hotkey=_HOTKEY_QUARTZ,
            composite=0.80,
            first_seen=_T0 - timedelta(days=1),
            seeds={1: 0.80, 2: 0.80, 3: 0.80},
        )
        kestrel = _koth_entry(
            hotkey=_HOTKEY_KESTREL,
            composite=0.88,
            first_seen=_T0,
            seeds={1: 0.88},
        )
        # v17's KothEntry.first_seen was backdated to v16's lineage clock, but
        # candidate_first_seen carries v17's actual upload timestamp.
        v17 = _koth_entry(
            hotkey=_HOTKEY_QUARTZ,
            composite=0.803,
            first_seen=v16.first_seen,
            seeds={1: 0.803, 2: 0.803, 3: 0.803},
        )
        assert should_retain_incumbent_champion(
            incumbent=v16,
            candidate=v17,
            candidate_first_seen=_T0 + timedelta(hours=3),
            other_entries=[kestrel],
            crown_gate=_GATE,
        )

    def test_bench_v16_title_duel_holds_upgrade_for_earlier_challenger(
        self,
    ) -> None:
        v16 = _duel_koth_entry(
            hotkey=_HOTKEY_QUARTZ,
            owner_key=f"owner:{_HOTKEY_QUARTZ}",
            mean=0.80,
            first_seen=_T0 - timedelta(days=1),
            seeds={1: 0.80, 2: 0.80, 3: 0.80},
        )
        kestrel_pending = _duel_koth_entry(
            hotkey=_HOTKEY_KESTREL,
            owner_key=f"owner:{_HOTKEY_KESTREL}",
            mean=0.88,
            first_seen=_T0,
            seeds={1: 0.88, 2: 0.88},
        )
        v17_unconfirmed = _duel_koth_entry(
            hotkey=_HOTKEY_QUARTZ,
            owner_key=f"owner:{_HOTKEY_QUARTZ}",
            mean=0.91,
            first_seen=_T0 + timedelta(hours=3),
            seeds={},
        )
        assert should_retain_incumbent_champion(
            incumbent=v16,
            candidate=v17_unconfirmed,
            candidate_first_seen=v17_unconfirmed.first_seen,
            other_entries=[kestrel_pending],
            crown_gate=_DUEL_GATE,
        )

        # Even after v17 gets 3 duel seeds, it still waits while kestrel is pending.
        v17_confirmed = _duel_koth_entry(
            hotkey=_HOTKEY_QUARTZ,
            owner_key=f"owner:{_HOTKEY_QUARTZ}",
            mean=0.91,
            first_seen=_T0 + timedelta(hours=3),
            seeds={1: 0.91, 2: 0.91, 3: 0.91},
        )
        assert should_retain_incumbent_champion(
            incumbent=v16,
            candidate=v17_confirmed,
            candidate_first_seen=v17_confirmed.first_seen,
            other_entries=[kestrel_pending],
            crown_gate=_DUEL_GATE,
        )

        # Once kestrel is no longer beating v16 (e.g. failed duel), v17 upgrades.
        kestrel_lost = _duel_koth_entry(
            hotkey=_HOTKEY_KESTREL,
            owner_key=f"owner:{_HOTKEY_KESTREL}",
            mean=0.801,
            first_seen=_T0,
            seeds={1: 0.801, 2: 0.800, 3: 0.801},
        )
        assert not should_retain_incumbent_champion(
            incumbent=v16,
            candidate=v17_confirmed,
            candidate_first_seen=v17_confirmed.first_seen,
            other_entries=[kestrel_lost],
            crown_gate=_DUEL_GATE,
        )


@dataclass(frozen=True)
class _MockRow:
    agent_id: UUID
    miner_hotkey: str
    first_seen: datetime
    composite: float
    bench_version: int = 14
    eligible: bool = True
    emission_owner_root: str | None = None
    crown_first_seen: datetime | None = None

    @property
    def fold_first_seen(self) -> datetime:
        return self.crown_first_seen or self.first_seen


class TestRetainOwnerMember:
    def test_replaces_owner_representative_and_reranks(self) -> None:
        v16 = _MockRow(
            agent_id=uuid4(),
            miner_hotkey=_HOTKEY_QUARTZ,
            first_seen=_T0 - timedelta(days=1),
            composite=0.80,
            emission_owner_root=f"owner:{_HOTKEY_QUARTZ}",
            crown_first_seen=_T0 - timedelta(days=1),
        )
        v17 = _MockRow(
            agent_id=uuid4(),
            miner_hotkey=_HOTKEY_QUARTZ,
            first_seen=_T0 + timedelta(hours=3),
            composite=0.91,
            emission_owner_root=f"owner:{_HOTKEY_QUARTZ}",
            crown_first_seen=_T0 + timedelta(hours=3),
        )
        kestrel = _MockRow(
            agent_id=uuid4(),
            miner_hotkey=_HOTKEY_KESTREL,
            first_seen=_T0,
            composite=0.88,
            emission_owner_root=f"owner:{_HOTKEY_KESTREL}",
            crown_first_seen=_T0,
        )
        scores = {v16.agent_id: 0.80, v17.agent_id: 0.91, kestrel.agent_id: 0.88}
        pool = [v16, v17, kestrel]
        deduped = dedupe_owner_rows(pool, scores=scores)
        assert [row.agent_id for row in deduped] == [v17.agent_id, kestrel.agent_id]

        retained = retain_owner_member(
            deduped, pool=pool, retain_agent_id=v16.agent_id, scores=scores
        )
        assert [row.agent_id for row in retained] == [kestrel.agent_id, v16.agent_id]
        assert retained[1].fold_first_seen == v16.first_seen

        # Missing from pool (e.g. deregistered or withheld) is a clean no-op.
        unchanged = retain_owner_member(
            deduped, pool=[v17, kestrel], retain_agent_id=v16.agent_id, scores=scores
        )
        assert [row.agent_id for row in unchanged] == [v17.agent_id, kestrel.agent_id]


def _ledger_row(
    *,
    agent_id: UUID,
    hotkey: str,
    composite: float,
    first_seen: datetime,
    owner_root: str,
    bench_version: int = 14,
) -> LedgerRow:
    return LedgerRow(
        miner_hotkey=hotkey,
        agent_id=agent_id,
        composite=composite,
        tool_mean=composite,
        memory_mean=composite,
        n=100,
        first_seen=first_seen,
        sha256="ab" * 32,
        size_bytes=1024,
        run_id=f"run-{agent_id}",
        seed=1,
        validator_hotkey=_HOTKEY_VAL,
        bench_version=bench_version,
        signature="00" * 64,
        status="scored",
        details={"composite_stderr": 0.005},
        eligible=True,
        emission_owner_root=owner_root,
        crown_first_seen=first_seen,
    )


def _schedule(epoch: int) -> EpochSchedule:
    return EpochSchedule(
        netuid=118,
        block=9_000_000 + epoch * 360,
        block_hash=f"0x{epoch:064x}",
        block_timestamp=int((_T0 + timedelta(hours=epoch)).timestamp()),
        tempo=360,
        last_epoch_block=9_000_000 + epoch * 360,
        blocks_since_last_step=1,
        next_epoch_block=9_000_000 + (epoch + 1) * 360,
        subnet_epoch_index=epoch,
        pending_epoch_at=9_000_000 + (epoch + 1) * 360,
    )


def _confirmation_rows(
    agent_id: UUID, seeds: dict[int, float]
) -> list[ConfirmationHistoryRow]:
    return [
        ConfirmationHistoryRow(
            agent_id=agent_id,
            seed=seed,
            composite=score,
            validator_hotkey=_HOTKEY_VAL,
            bench_version=14,
            signature="00" * 64,
        )
        for seed, score in sorted(seeds.items())
    ]


class TestMultiEpochChampionSelfUpgradeRace:
    @pytest.mark.asyncio
    async def test_v17_cannot_front_run_kestrel_and_challenges_after_dethrone(
        self,
    ) -> None:
        """Full end-to-end _ledger_entries + build_pin_draft lifecycle:

        Epoch 1: quartz-47 v16 (0.80) is pinned champion.
        Epoch 2: kestrel v1 (0.88, t=10:00, 1 seed) and quartz-47 v17 (0.91,
                 t=13:00, 0 seeds) both score. v16 MUST stay on the ledger and
                 keep the crown; v17 cannot jump ahead with 0 confirmations.
        Epoch 3: kestrel v1 completes its 3rd shared seed against v16 (0.88 vs
                 0.80) in the SAME epoch that v17 completes 3 shared seeds.
                 v16 MUST stay on the ledger for this epoch so kestrel
                 dethrones v16 and becomes the pinned champion.
        Epoch 4: kestrel v1 is now the previous pin's champion. quartz-47 is
                 no longer incumbent, so v17 (0.91) enters the ledger and
                 challenges kestrel fairly on shared seeds.
        """
        v16_id = uuid4()
        v17_id = uuid4()
        kestrel_id = uuid4()
        quartz_root = f"owner:{_HOTKEY_QUARTZ}"
        kestrel_root = f"owner:{_HOTKEY_KESTREL}"

        v16_row = _ledger_row(
            agent_id=v16_id,
            hotkey=_HOTKEY_QUARTZ,
            composite=0.80,
            first_seen=_T0 - timedelta(days=1),
            owner_root=quartz_root,
        )
        kestrel_row = _ledger_row(
            agent_id=kestrel_id,
            hotkey=_HOTKEY_KESTREL,
            composite=0.88,
            first_seen=_T0,
            owner_root=kestrel_root,
        )
        v17_row = _ledger_row(
            agent_id=v17_id,
            hotkey=_HOTKEY_QUARTZ,
            composite=0.91,
            first_seen=_T0 + timedelta(hours=3),
            owner_root=quartz_root,
        )

        async def run_epoch(
            *,
            epoch: int,
            pool: list[LedgerRow],
            confirmations: dict[UUID, dict[int, float]],
            previous_pin: LedgerPin | None,
            previous_root: str | None,
        ) -> tuple[LedgerPin, str | None]:
            quorum_map = {r.agent_id: [r.composite] * 3 for r in pool}
            history_map = {
                aid: _confirmation_rows(aid, seeds)
                for aid, seeds in confirmations.items()
                if seeds
            }
            with (
                patch(
                    "ditto.api_server.endpoints.scoring.quorum_composites",
                    new=AsyncMock(return_value=quorum_map),
                ),
                patch(
                    "ditto.api_server.endpoints.scoring.confirmation_history_by_agent",
                    new=AsyncMock(return_value=history_map),
                ),
                patch(
                    "ditto.api_server.endpoints.scoring.confirmation_composites_by_seed",
                    new=AsyncMock(return_value=confirmations),
                ),
                patch(
                    "ditto.api_server.endpoints.scoring.quorum_ledger_proof_rows",
                    new=AsyncMock(return_value={}),
                ),
                patch(
                    "ditto.api_server.endpoints.scoring.resolve_efficiency_adjustments",
                    new=AsyncMock(return_value=({}, {}, {})),
                ),
                patch(
                    "ditto.api_server.endpoints.scoring.ledger_bundle_refs",
                    new=AsyncMock(return_value={}),
                ),
            ):
                selected_rows, entries = await _ledger_entries(
                    AsyncMock(),
                    pool,
                    canonical_version=14,
                    continual_mean_active=True,
                    efficiency_config=EfficiencyBonusConfig(enabled=False),
                    now=_T0 + timedelta(hours=epoch),
                    requesting_validator_hotkey=None,
                    incumbent_champion_agent_id=(
                        previous_pin.champion_agent_id
                        if previous_pin is not None
                        else None
                    ),
                    crown_gate=_GATE,
                )
            snapshot = SimpleNamespace(
                entries=entries,
                active_bench_version=14,
                burn_share=0.0,
                v9_confirmation_mode=None,
                reward_eligibility_mode=None,
                tie_weighting_mode="pool",
                dethrone_band_mode="headroom_capped",
                statistical_band_mode="capped",
                continual_retest_cohort_size=5,
                crown_mode="incumbent",
                crown_gate=_GATE,
                owner_roots={r.agent_id: r.emission_owner_root for r in selected_rows},
                withheld_entries=[],
            )
            draft = build_pin_draft(
                _schedule(epoch),
                snapshot=snapshot,
                previous_pin=previous_pin,
                previous_champion_owner_root=previous_root,
                now=_T0 + timedelta(hours=epoch),
            )
            pin = LedgerPin(
                netuid=draft.netuid,
                epoch_index=draft.epoch_index,
                last_epoch_block=draft.last_epoch_block,
                pinned_block=draft.pinned_block,
                pinned_block_hash=draft.pinned_block_hash,
                pinned_at=draft.pinned_at,
                bench_version=draft.bench_version,
                entries=tuple(entries),
                context=draft.context,
                ledger_digest=draft.ledger_digest,
                champion_agent_id=draft.champion_agent_id,
                incumbent_agent_id=draft.incumbent_agent_id,
            )
            return pin, draft.champion_owner_root

        # Epoch 1: v16 is pinned champion.
        pin1, root1 = await run_epoch(
            epoch=1,
            pool=[v16_row],
            confirmations={v16_id: {1: 0.80, 2: 0.80, 3: 0.80}},
            previous_pin=None,
            previous_root=None,
        )
        assert pin1.champion_agent_id == v16_id
        assert root1 == quartz_root

        # Epoch 2: kestrel (1 seed) + v17 (0 seeds). v16 MUST stay on ledger & King.
        pin2, root2 = await run_epoch(
            epoch=2,
            pool=[v16_row, kestrel_row, v17_row],
            confirmations={
                v16_id: {1: 0.80, 2: 0.80, 3: 0.80},
                kestrel_id: {1: 0.88},
                v17_id: {},
            },
            previous_pin=pin1,
            previous_root=root1,
        )
        assert {e.agent_id for e in pin2.entries} == {v16_id, kestrel_id}
        assert pin2.incumbent_agent_id == v16_id
        assert pin2.champion_agent_id == v16_id

        # Epoch 3: kestrel AND v17 both complete 3 shared seeds in the same epoch.
        # v16 stays on the ledger so earlier challenger kestrel dethrones v16!
        pin3, root3 = await run_epoch(
            epoch=3,
            pool=[v16_row, kestrel_row, v17_row],
            confirmations={
                v16_id: {1: 0.80, 2: 0.80, 3: 0.80},
                kestrel_id: {1: 0.88, 2: 0.88, 3: 0.88},
                v17_id: {1: 0.91, 2: 0.91, 3: 0.91},
            },
            previous_pin=pin2,
            previous_root=root2,
        )
        assert {e.agent_id for e in pin3.entries} == {v16_id, kestrel_id}
        assert pin3.incumbent_agent_id == v16_id
        assert pin3.champion_agent_id == kestrel_id
        assert root3 == kestrel_root

        # Epoch 4: kestrel is now incumbent. v17 enters the ledger and dethrones
        # kestrel fairly on their 3 shared seeds (0.91 vs 0.88).
        pin4, root4 = await run_epoch(
            epoch=4,
            pool=[v16_row, kestrel_row, v17_row],
            confirmations={
                v16_id: {1: 0.80, 2: 0.80, 3: 0.80},
                kestrel_id: {1: 0.88, 2: 0.88, 3: 0.88},
                v17_id: {1: 0.91, 2: 0.91, 3: 0.91},
            },
            previous_pin=pin3,
            previous_root=root3,
        )
        assert {e.agent_id for e in pin4.entries} == {kestrel_id, v17_id}
        assert pin4.incumbent_agent_id == kestrel_id
        assert pin4.champion_agent_id == v17_id
        assert root4 == quartz_root
