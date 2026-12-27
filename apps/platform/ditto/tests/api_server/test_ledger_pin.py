"""Epoch pin unit tests: digest, draft assembly, replay, and single-flight."""

from __future__ import annotations

import asyncio
import json
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest

from ditto.api_models import LedgerEntry
from ditto.api_models.agent_status import AgentStatus
from ditto.api_server.ledger_pin import (
    LedgerPin,
    LedgerPinMaterializer,
    build_pin_draft,
    canonical_entries,
    ledger_digest,
    pin_expected_shares,
    response_from_pin,
)
from ditto.chain.errors import ChainConnectionError
from ditto.chain.models import EpochSchedule

_NOW = datetime(2026, 9, 10, 0, 0, tzinfo=UTC)
_HOTKEY_A = "5DhaT8U7LVwnnJNUU8VL1XEipicatoaDVVq7cHo227gogVZm"
_HOTKEY_B = "5FHneW46xGXgs5mUiveU4sbTyGBzmstUspZC92UhjJM694ty"
_VALIDATOR = "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"


def _entry(
    hotkey: str, composite: float, *, first_seen: datetime, agent_id: UUID | None = None
) -> LedgerEntry:
    # Built through the wire parser, exactly as a pin is rehydrated from JSON.
    return LedgerEntry.model_validate(
        {
            "miner_hotkey": hotkey,
            "agent_id": str(agent_id or uuid4()),
            "composite": composite,
            "n": 120,
            "first_seen": first_seen.isoformat(),
            "sha256": "ab" * 32,
            "run_id": "run",
            "seed": 1,
            "validator_hotkey": _VALIDATOR,
            "status": AgentStatus.SCORED.value,
            "bench_version": 12,
        }
    )


def _schedule(index: int = 25_028, *, block: int = 9_033_471) -> EpochSchedule:
    return EpochSchedule(
        netuid=118,
        subnet_epoch_index=index,
        last_epoch_block=9_033_469,
        pending_epoch_at=0,
        tempo=360,
        blocks_since_last_step=block - 9_033_469,
        block=block,
        block_hash="0x" + "ab" * 32,
        block_timestamp=1_789_000_000,
        next_epoch_block=9_033_829,
    )


def _snapshot(entries: list[LedgerEntry], **overrides: Any) -> SimpleNamespace:
    values: dict[str, Any] = {
        "entries": entries,
        "generated_at": _NOW,
        "active_bench_version": 12,
        "burn_share": 0.1,
        "v9_confirmation_mode": None,
        "tie_weighting_mode": None,
        "dethrone_band_mode": "headroom_capped",
        "continual_retest_cohort_size": 5,
        "crown_mode": None,
        "owner_roots": {
            entry.agent_id: f"owner:{entry.miner_hotkey}" for entry in entries
        },
        "fleet_readiness": {"dethrone_band_clamp": True},
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _previous_pin(
    champion: LedgerEntry,
    *,
    entries: tuple[LedgerEntry, ...],
    served: dict[str, Any] | None = None,
) -> LedgerPin:
    """The previous epoch's pin, which crowned ``champion``."""
    return LedgerPin(
        netuid=118,
        epoch_index=25_028,
        last_epoch_block=9_033_109,
        pinned_block=9_033_111,
        pinned_block_hash="0x" + "cd" * 32,
        pinned_at=_NOW - timedelta(hours=1),
        bench_version=12,
        entries=entries,
        context={"served": {"crown_mode": "incumbent", **(served or {})}},
        ledger_digest="0" * 64,
        champion_agent_id=champion.agent_id,
        incumbent_agent_id=champion.agent_id,
    )


class TestDigest:
    def test_pin_with_pre_receipt_proofs_keeps_its_digest(self) -> None:
        """#2661 adds ``n`` and ``payout_signature`` to each score proof.

        A pin stored before them holds proofs without either key. Rehydrated
        through the new model and re-canonicalized, it must reproduce the stored
        JSON and digest byte for byte, or ``treasury_pin_from_context`` would
        refuse every pre-receipt pin as a digest mismatch.
        """
        proof = {
            "validator_hotkey": _VALIDATOR,
            "run_id": "run",
            "composite": 0.8,
            "seed": 1,
            "bench_version": 12,
            "ticket_deadline": "2026-09-09T12:00:00Z",
            "transcript_sha256": "cd" * 32,
            "signature": "ab" * 64,
        }
        stored = canonical_entries([_entry(_HOTKEY_A, 0.8, first_seen=_NOW)])
        stored[0]["score_proofs"] = [proof]
        served = {"burn_share": 0.1}
        digest = ledger_digest(stored, served)

        rehydrated = [LedgerEntry.model_validate(item) for item in stored]
        assert rehydrated[0].score_proofs[0].n is None
        assert rehydrated[0].score_proofs[0].payout_signature is None
        assert canonical_entries(rehydrated) == stored
        assert ledger_digest(canonical_entries(rehydrated), served) == digest

        with_receipt = deepcopy(stored)
        with_receipt[0]["score_proofs"][0] |= {"n": 120, "payout_signature": "ef" * 64}
        reparsed = [LedgerEntry.model_validate(item) for item in with_receipt]
        assert canonical_entries(reparsed) == with_receipt
        assert ledger_digest(with_receipt, served) != digest


class TestBuildPinDraft:
    def test_statistical_cap_is_frozen_only_when_activated(self) -> None:
        entry = _entry(_HOTKEY_A, 0.8, first_seen=_NOW)
        legacy = build_pin_draft(
            _schedule(),
            snapshot=_snapshot([entry]),
            previous_pin=None,
            previous_champion_owner_root=None,
            now=_NOW,
        )
        capped = build_pin_draft(
            _schedule(),
            snapshot=_snapshot([entry], statistical_band_mode="capped"),
            previous_pin=None,
            previous_champion_owner_root=None,
            now=_NOW,
        )

        assert "statistical_band_mode" not in legacy.context["served"]
        assert capped.context["served"]["statistical_band_mode"] == "capped"
        assert capped.ledger_digest != legacy.ledger_digest

    def test_new_generation_inherits_after_the_root_moves(self) -> None:
        """The champion's generation left the ledger and the root moved.

        A same-hotkey generation is the same family whatever the family is
        called now, so it inherits the crown.
        """
        champion = _entry(_HOTKEY_A, 0.80, first_seen=_NOW - timedelta(days=1))
        new_version = _entry(_HOTKEY_A, 0.79, first_seen=_NOW - timedelta(hours=1))
        senior = _entry(_HOTKEY_B, 0.795, first_seen=_NOW - timedelta(days=2))
        draft = build_pin_draft(
            _schedule(25_029),
            snapshot=_snapshot(
                [senior, new_version],
                crown_mode="incumbent",
                owner_roots={
                    new_version.agent_id: "coldkey:5Cnewlinked",
                    senior.agent_id: f"owner:{_HOTKEY_B}",
                },
            ),
            previous_pin=_previous_pin(champion, entries=(champion, senior)),
            previous_champion_owner_root="coldkey:5Gchampold",
            now=_NOW,
        )
        assert draft.incumbent_agent_id == new_version.agent_id

    def test_legacy_pin_without_root_carries_only_the_exact_agent(self) -> None:
        champion = _entry(_HOTKEY_A, 0.80, first_seen=_NOW - timedelta(days=1))
        new_version = _entry(_HOTKEY_A, 0.79, first_seen=_NOW - timedelta(hours=1))
        senior = _entry(_HOTKEY_B, 0.795, first_seen=_NOW - timedelta(days=2))
        previous = _previous_pin(champion, entries=(champion, senior))

        kept = build_pin_draft(
            _schedule(25_029),
            snapshot=_snapshot([senior, champion], crown_mode="incumbent"),
            previous_pin=previous,
            previous_champion_owner_root=None,
            now=_NOW,
        )
        assert kept.incumbent_agent_id == champion.agent_id

        moved_on = build_pin_draft(
            _schedule(25_029),
            snapshot=_snapshot([senior, new_version], crown_mode="incumbent"),
            previous_pin=previous,
            previous_champion_owner_root=None,
            now=_NOW,
        )
        assert moved_on.incumbent_agent_id is None


class TestMaterializer:
    @pytest.mark.asyncio
    async def test_unreadable_schedule_is_not_cached(self) -> None:
        chain = SimpleNamespace(
            read_epoch_schedule=AsyncMock(side_effect=ChainConnectionError("down"))
        )
        app_state = SimpleNamespace(
            chain=chain, config=SimpleNamespace(chain=SimpleNamespace(netuid=118))
        )
        materializer = LedgerPinMaterializer()
        assert (
            await materializer.ensure(app_state, cast(Any, object()), now=_NOW) is None
        )
        assert materializer.newest_known is None
        chain.read_epoch_schedule.side_effect = None
        chain.read_epoch_schedule.return_value = _schedule()
        # The next call reads the chain again rather than remembering the failure.
        build = AsyncMock(return_value=None)
        materializer._load_or_build = build  # type: ignore[method-assign]
        await materializer.ensure(app_state, cast(Any, object()), now=_NOW)
        assert build.await_count == 1

    @pytest.mark.asyncio
    async def test_concurrent_callers_share_one_build_per_epoch(self) -> None:
        app_state = SimpleNamespace(
            chain=SimpleNamespace(
                read_epoch_schedule=AsyncMock(return_value=_schedule())
            ),
            config=SimpleNamespace(chain=SimpleNamespace(netuid=118)),
        )
        materializer = LedgerPinMaterializer()
        entries = (_entry(_HOTKEY_A, 0.8, first_seen=_NOW),)
        pin = LedgerPin(
            netuid=118,
            epoch_index=25_028,
            last_epoch_block=9_033_469,
            pinned_block=9_033_471,
            pinned_block_hash="0x" + "ab" * 32,
            pinned_at=_NOW,
            bench_version=12,
            entries=entries,
            context={"served": {}},
            ledger_digest="cd" * 32,
        )
        builds = 0

        async def _build(*_args: Any, **_kwargs: Any) -> LedgerPin:
            nonlocal builds
            builds += 1
            await asyncio.sleep(0.01)
            return pin

        materializer._load_or_build = _build  # type: ignore[method-assign]
        results = await asyncio.gather(
            *(
                materializer.ensure(app_state, cast(Any, object()), now=_NOW)
                for _ in range(5)
            )
        )
        assert all(result is pin for result in results)
        assert builds == 1
        assert materializer.newest_known is pin
        # A new epoch on chain invalidates the cache and builds again.
        app_state.chain.read_epoch_schedule.return_value = _schedule(25_029)
        await materializer.ensure(app_state, cast(Any, object()), now=_NOW)
        assert builds == 2


class TestPinAgreement:
    def _pin(self, entries: list[LedgerEntry]) -> SimpleNamespace:
        return SimpleNamespace(
            entries=canonical_entries(entries),
            context={"served": {"crown_mode": None}},
            incumbent_agent_id=None,
        )

    def test_expected_shares_follow_the_rank_schedule(self) -> None:
        champion = _entry(_HOTKEY_A, 0.80, first_seen=_NOW - timedelta(days=2))
        tail = _entry(_HOTKEY_B, 0.79, first_seen=_NOW - timedelta(days=1))
        shares = pin_expected_shares(self._pin([champion, tail]))
        assert shares is not None
        assert shares[_HOTKEY_A] == pytest.approx(0.65 / 0.79)
        assert shares[_HOTKEY_B] == pytest.approx(0.14 / 0.79)
        assert pin_expected_shares(self._pin([])) is None


_HOTKEY_C = "5FLSigC9HGRKVhB9FiEo4Y3koPsNmBmLJbpXg2mp1hXcS59Y"


def _legacy_expected_shares(pin: Any) -> dict[str, float] | None:
    """``pin_expected_shares`` exactly as it was before protocol 28."""
    from ditto.api_server.koth import (
        emission_allocation,
        koth_entries_from_ledger,
        project_koth,
    )

    entries = [LedgerEntry.model_validate(item) for item in (pin.entries or [])]
    served = pin.context.get("served", {})
    fold_entries = koth_entries_from_ledger(entries)
    tie_pooling = served.get("tie_weighting_mode") == "pool"
    clamp = served.get("dethrone_band_mode") == "headroom_capped"
    projection = project_koth(
        fold_entries,
        distinct_hotkeys=tie_pooling,
        ceiling_band_clamp=clamp,
        incumbent_agent_id=(
            pin.incumbent_agent_id if served.get("crown_mode") == "incumbent" else None
        ),
    )
    if projection is None:
        return None
    allocation = emission_allocation(
        fold_entries, projection, tie_pooling=tie_pooling, ceiling_band_clamp=clamp
    )
    total = sum(allocation.shares)
    shares: dict[str, float] = {}
    for member, share in zip(allocation.members, allocation.shares, strict=True):
        shares[member.miner_hotkey] = (
            shares.get(member.miner_hotkey, 0.0) + share / total
        )
    return shares


class TestProvisionalIncumbent:
    """Protocol 28: a held incumbent keeps the crown and its slot goes unpaid.

    ``held`` was the previous pin's champion; its owner has no payable
    generation left, only this withheld one. ``runner_up`` is eligible.
    """

    def _pair(self) -> tuple[LedgerEntry, LedgerEntry]:
        held = _entry(_HOTKEY_A, 0.95, first_seen=_NOW - timedelta(days=3))
        runner_up = _entry(_HOTKEY_B, 0.80, first_seen=_NOW - timedelta(days=2))
        return held, runner_up

    def _draft(
        self,
        payable: list[LedgerEntry],
        withheld: list[LedgerEntry],
        *,
        previous_root: str | None = f"owner:{_HOTKEY_A}",
        previous_pin: LedgerPin | None = None,
        **overrides: Any,
    ) -> Any:
        values: dict[str, Any] = {
            "crown_mode": "incumbent",
            "reward_eligibility_mode": "enforce",
            "withheld_entries": withheld,
            "owner_roots": {
                entry.agent_id: f"owner:{entry.miner_hotkey}"
                for entry in (*payable, *withheld)
            },
        }
        values.update(overrides)
        return build_pin_draft(
            _schedule(25_029),
            snapshot=_snapshot(payable, **values),
            previous_pin=previous_pin,
            previous_champion_owner_root=previous_root,
            now=_NOW,
        )

    def _pin(self, draft: Any) -> LedgerPin:
        return LedgerPin(
            netuid=draft.netuid,
            epoch_index=draft.epoch_index,
            last_epoch_block=draft.last_epoch_block,
            pinned_block=draft.pinned_block,
            pinned_block_hash=draft.pinned_block_hash,
            pinned_at=draft.pinned_at,
            bench_version=draft.bench_version,
            entries=tuple(LedgerEntry.model_validate(item) for item in draft.entries),
            context=draft.context,
            ledger_digest=draft.ledger_digest,
            champion_agent_id=draft.champion_agent_id,
            incumbent_agent_id=draft.incumbent_agent_id,
        )

    def test_a_challenger_that_clears_the_band_is_crowned_and_paid(self) -> None:
        held = _entry(_HOTKEY_A, 0.80, first_seen=_NOW - timedelta(days=3))
        challenger = _entry(_HOTKEY_B, 0.95, first_seen=_NOW - timedelta(days=1))
        draft = self._draft([challenger], [held])
        assert draft.incumbent_agent_id == held.agent_id
        assert draft.champion_agent_id == challenger.agent_id
        # The provisional incumbent falls to the tail, and that slot burns.
        shares = pin_expected_shares(self._pin(draft))
        assert shares == {_HOTKEY_B: pytest.approx(0.65 / 0.79, abs=1e-15)}

    def test_only_the_incumbent_owner_can_be_provisional(self) -> None:
        held, runner_up = self._pair()
        other = _entry(_HOTKEY_C, 0.99, first_seen=_NOW - timedelta(days=4))
        # Another owner's withheld row never reaches the fold.
        draft = self._draft([runner_up], [other])
        assert "provisional_incumbent" not in draft.context["served"]
        assert draft.incumbent_agent_id is None
        assert draft.champion_agent_id == runner_up.agent_id

    @pytest.mark.parametrize(
        "overrides",
        [
            {"reward_eligibility_mode": None},
            {"crown_mode": None},
        ],
        ids=["gate-not-enforcing", "incumbency-off"],
    )
    def test_no_provisional_without_enforcement_and_incumbency(
        self, overrides: dict[str, Any]
    ) -> None:
        held, runner_up = self._pair()
        draft = self._draft([runner_up], [held], **overrides)
        assert "provisional_incumbent" not in draft.context["served"]
        assert draft.champion_agent_id == runner_up.agent_id


class TestShadowTreasuryPin:
    def _treasury(self) -> dict:
        fixture = (
            Path(__file__).resolve().parents[5]
            / "packages/ditto-screening-protocol/tests/fixtures"
            / "treasury_ledger_pin_v1.json"
        )
        value = json.loads(fixture.read_text())
        value["identity"]["finalized_block"] = _schedule().block
        return value

    def _draft(self, treasury=None):
        return build_pin_draft(
            _schedule(),
            snapshot=_snapshot([], treasury_pin=treasury),
            previous_pin=None,
            previous_champion_owner_root=None,
            now=_NOW,
        )

    def _pin(self, draft):
        return LedgerPin(
            netuid=draft.netuid,
            epoch_index=draft.epoch_index,
            last_epoch_block=draft.last_epoch_block,
            pinned_block=draft.pinned_block,
            pinned_block_hash=draft.pinned_block_hash,
            pinned_at=draft.pinned_at,
            bench_version=draft.bench_version,
            entries=(),
            context=draft.context,
            ledger_digest=draft.ledger_digest,
        )

    @pytest.mark.parametrize(
        "change",
        [
            "reused_uid",
            "owner",
            "chain",
            "policy",
            "future",
            "stale",
            "hash",
            "enforce",
        ],
    )
    def test_invalid_evidence_cannot_enter_a_new_pin(self, change):
        raw = self._treasury()
        if change == "reused_uid":
            raw["identity"]["uid_hotkey"] = "5" + "E" * 47
        elif change == "owner":
            raw["identity"]["subnet_owner_coldkey"] = raw["policy"]["collector_coldkey"]
        elif change == "chain":
            raw["identity"]["genesis_hash"] = "0x" + "22" * 32
        elif change == "policy":
            raw["policy"]["revision"] += 1
        elif change == "future":
            raw["identity"]["finalized_block"] += 1
        elif change == "stale":
            raw["identity"]["finalized_block"] = _schedule().last_epoch_block - 1
        elif change == "hash":
            raw["identity"]["finalized_block_hash"] = "0x" + "22" * 32
        else:
            raw["mode"] = "enforce"
        with pytest.raises(ValueError):
            self._draft(raw)

    def test_changed_stored_uid_cannot_replay_with_original_digest(self):
        pin = self._pin(self._draft(self._treasury()))
        pin.context["served"]["treasury_pin"]["identity"]["uid"] += 1
        with pytest.raises(ValueError, match="ledger digest mismatch"):
            response_from_pin(pin, stale=False, now=_NOW)


def test_served_rank_shares_accepts_only_a_curve_the_fleet_would_fold() -> None:
    from ditto.api_server.ledger_pin import served_rank_shares

    assert served_rank_shares({}) is None
    assert served_rank_shares({"rank_shares": [0.5, 0.2, 0.13, 0.1, 0.07]}) == [
        0.5,
        0.2,
        0.13,
        0.1,
        0.07,
    ]
    for bad in (
        "0.5,0.2",
        [0.5, 0.5],
        [0.5, 0.2, 0.13, 0.1, 0.0],
        [0.5, 0.2, 0.13, 0.1, 0.08],
        [0.5, 0.2, 0.13, 0.1, "x"],
    ):
        assert served_rank_shares({"rank_shares": bad}) is None


class TestTrackSharesInPins:
    _SPLIT = {"memory": 9000, "generator": 1000}

    def _pin(self, draft: Any) -> LedgerPin:
        return LedgerPin(
            netuid=draft.netuid,
            epoch_index=draft.epoch_index,
            last_epoch_block=draft.last_epoch_block,
            pinned_block=draft.pinned_block,
            pinned_block_hash=draft.pinned_block_hash,
            pinned_at=draft.pinned_at,
            bench_version=draft.bench_version,
            entries=(),
            context=draft.context,
            ledger_digest=draft.ledger_digest,
        )

    def test_a_served_split_is_frozen_in_the_digest_and_replayed(self) -> None:
        legacy = build_pin_draft(
            _schedule(),
            snapshot=_snapshot([]),
            previous_pin=None,
            previous_champion_owner_root=None,
            now=_NOW,
        )
        draft = build_pin_draft(
            _schedule(),
            snapshot=_snapshot([], track_shares_bps=dict(self._SPLIT)),
            previous_pin=None,
            previous_champion_owner_root=None,
            now=_NOW,
        )
        assert draft.context["served"]["track_shares_bps"] == self._SPLIT
        assert draft.ledger_digest != legacy.ledger_digest
        replay = response_from_pin(self._pin(draft), stale=True, now=_NOW)
        assert replay.track_shares_bps == self._SPLIT


def test_served_track_shares_accepts_only_a_map_validators_would_fold() -> None:
    from ditto.api_server.ledger_pin import pin_generator_fraction, served_track_shares

    split = {"memory": 9000, "generator": 1000}
    assert served_track_shares({}) == {}
    assert served_track_shares({"track_shares_bps": split}) == split
    for bad in (
        {"memory": 9000, "generator": 1001.0},
        {"memory": 9500, "generator": 1000},
        {"memory": True},
        {"memory": -1},
        {"generator": 1000},
        [9000, 1000],
    ):
        assert served_track_shares({"track_shares_bps": bad}) == {}
    assert pin_generator_fraction({"track_shares_bps": split}) == pytest.approx(0.1)
    assert pin_generator_fraction({"track_shares_bps": {"memory": 10000}}) == 0.0
    assert pin_generator_fraction({}) == 0.0


class TestClassifyWithGeneratorShare:
    _EXPECTED = {_HOTKEY_A: 0.75, _HOTKEY_B: 0.25}


class TestPopiPinExpectedShares:
    """PoPI weight envelopes (enforce, hybrid, shadow, off) in pin matching."""

    _POPI_1 = "5DAAnrj7VHTznn2AWBemMuyBwZWs6FNFjdyVXUeYum3PTXFy"
    _POPI_2 = "5HGjWAeFDfFCWPsjFQdVV2Msvz2XtMktvgocEZcCj68kUMaw"
    _POPI_3 = "5CiPPseXPECbkjWCa6MnjNokrgYjMqmKndv2rSnekmSK2DjL"
    _BURN = "5GNJqTPyNqANBkUVMN1LPPrxXnFouWXoe2wNSmmEoLctxiZY"

    def _pin(
        self,
        entries: list[LedgerEntry],
        *,
        envelope: dict[str, Any] | None = None,
        extra_served: dict[str, Any] | None = None,
    ) -> SimpleNamespace:
        served: dict[str, Any] = {"crown_mode": None, "burn_share": 0.0}
        if extra_served:
            served.update(extra_served)
        if envelope is not None:
            served["popi_weight_envelope"] = envelope
        return SimpleNamespace(
            entries=canonical_entries(entries),
            context={"served": served},
            incumbent_agent_id=None,
        )

    def _legacy_entries(self) -> list[LedgerEntry]:
        return [
            _entry(_HOTKEY_A, 0.80, first_seen=_NOW - timedelta(days=2)),
            _entry(_HOTKEY_B, 0.79, first_seen=_NOW - timedelta(days=1)),
        ]

    @pytest.mark.parametrize("mode", ["off", "shadow"])
    def test_off_and_shadow_preserve_legacy_koth_shares(self, mode: str) -> None:
        from ditto.api_server.ledger_pin import classify_vector_against_pins

        pin = self._pin(
            self._legacy_entries(),
            envelope={
                "mode": mode,
                "weights": {self._POPI_1: 0.6, self._POPI_2: 0.4},
                "burn_fraction": 0.5,
            },
        )
        shares = pin_expected_shares(pin)
        assert shares is not None
        assert shares[_HOTKEY_A] == pytest.approx(0.65 / 0.79)
        assert shares[_HOTKEY_B] == pytest.approx(0.14 / 0.79)
        assert (
            classify_vector_against_pins(
                {_HOTKEY_A: 42598, _HOTKEY_B: 9175, self._BURN: 13762},
                expected_current=shares,
                expected_previous=None,
                burn_hotkey=self._BURN,
            )
            == "current"
        )
        assert (
            classify_vector_against_pins(
                {self._POPI_1: 65535, self._POPI_2: 43690, self._BURN: 10000},
                expected_current=shares,
                expected_previous=None,
                burn_hotkey=self._BURN,
            )
            == "diverged"
        )

    def test_enforce_uses_popi_envelope_and_suppresses_legacy_generator_split(
        self,
    ) -> None:
        from ditto.api_server.ledger_pin import (
            classify_vector_against_pins,
            pin_expected_burn,
            pin_generator_fraction,
        )

        pin = self._pin(
            self._legacy_entries(),
            envelope={
                "mode": "enforce",
                "weights": {self._POPI_1: 0.48, self._POPI_2: 0.32},
                "burn_fraction": 0.2,
                "effective_burn_bps": 2000,
            },
            extra_served={"track_shares_bps": {"memory": 9000, "generator": 1000}},
        )
        assert pin_generator_fraction(pin.context["served"]) == 0.0
        shares = pin_expected_shares(pin)
        assert shares == {
            self._POPI_1: pytest.approx(0.48),
            self._POPI_2: pytest.approx(0.32),
        }
        assert pin_expected_burn(0.0, shares) == pytest.approx(0.2)
        # U16-quantized PoPI vector (60/40 miners + 20% burn) matches current.
        assert (
            classify_vector_against_pins(
                {self._POPI_1: 65535, self._POPI_2: 43690, self._BURN: 27306},
                expected_current=shares,
                expected_previous=None,
                burn_hotkey=self._BURN,
            )
            == "current"
        )
        # Legacy KOTH vector is flagged as diverged.
        assert (
            classify_vector_against_pins(
                {_HOTKEY_A: 42598, _HOTKEY_B: 9175, self._BURN: 13762},
                expected_current=shares,
                expected_previous=None,
                burn_hotkey=self._BURN,
            )
            == "diverged"
        )

    def test_enforce_filters_deregistered_popi_hotkeys_like_validators(self) -> None:
        from ditto.api_server.ledger_pin import classify_vector_against_pins

        pin = self._pin(
            self._legacy_entries(),
            envelope={
                "mode": "enforce",
                "weights": {
                    self._POPI_1: 0.6,
                    self._POPI_2: 0.2,
                    self._POPI_3: 0.2,
                },
                "burn_fraction": 0.0,
            },
        )
        # Validators drop unregistered _POPI_3 and renormalize 0.6/0.2 -> 0.75/0.25.
        shares = pin_expected_shares(
            pin, registered_hotkeys={self._POPI_1, self._POPI_2, self._BURN}
        )
        assert shares == {
            self._POPI_1: pytest.approx(0.75),
            self._POPI_2: pytest.approx(0.25),
        }
        assert (
            classify_vector_against_pins(
                {self._POPI_1: 65535, self._POPI_2: 21845},
                expected_current=shares,
                expected_previous=None,
                burn_hotkey=self._BURN,
            )
            == "current"
        )

    def test_enforce_full_burn_matches_burn_only_vector_and_rejects_miners(
        self,
    ) -> None:
        from ditto.api_server.ledger_pin import classify_vector_against_pins

        pin = self._pin(
            self._legacy_entries(),
            envelope={
                "mode": "enforce",
                "weights": {},
                "burn_fraction": 1.0,
                "effective_burn_bps": 10_000,
            },
        )
        shares = pin_expected_shares(pin)
        assert shares == {}
        assert (
            classify_vector_against_pins(
                {self._BURN: 65535},
                expected_current=shares,
                expected_previous=None,
                burn_hotkey=self._BURN,
            )
            == "current"
        )
        assert (
            classify_vector_against_pins(
                {self._POPI_1: 65535},
                expected_current=shares,
                expected_previous=None,
                burn_hotkey=self._BURN,
            )
            == "diverged"
        )

    def test_hybrid_blends_legacy_and_popi_with_dynamic_burn(self) -> None:
        from ditto.api_server.ledger_pin import (
            classify_vector_against_pins,
            pin_expected_burn,
        )

        # Single legacy champion (1.0) + 50/50 hybrid with 10% PoPI util
        # (burn_fraction=0.928 -> 0.5 legacy, 0.036 PoPI, 0.464 burn).
        champion_only = [_entry(_HOTKEY_A, 0.80, first_seen=_NOW - timedelta(days=2))]
        pin = self._pin(
            champion_only,
            envelope={
                "mode": "hybrid",
                "hybrid_popi_share_bps": 5000,
                "weights": {self._POPI_1: 0.072},
                "burn_fraction": 0.928,
                "effective_burn_bps": 9280,
            },
        )
        shares = pin_expected_shares(pin)
        assert shares == {
            _HOTKEY_A: pytest.approx(0.5),
            self._POPI_1: pytest.approx(0.036),
        }
        assert pin_expected_burn(0.0, shares) == pytest.approx(0.464)
        # Blended vector (50000:3600:46400) matches current.
        assert (
            classify_vector_against_pins(
                {_HOTKEY_A: 50_000, self._POPI_1: 3_600, self._BURN: 46_400},
                expected_current=shares,
                expected_previous=None,
                burn_hotkey=self._BURN,
            )
            == "current"
        )
        # Pure legacy or pure PoPI is diverged.
        assert (
            classify_vector_against_pins(
                {_HOTKEY_A: 65_535},
                expected_current=shares,
                expected_previous=None,
                burn_hotkey=self._BURN,
            )
            == "diverged"
        )
        assert (
            classify_vector_against_pins(
                {self._POPI_1: 65_535},
                expected_current=shares,
                expected_previous=None,
                burn_hotkey=self._BURN,
            )
            == "diverged"
        )

    def test_enforce_composes_with_enforcing_treasury_pin(self) -> None:
        from ditto.api_server.ledger_pin import (
            pin_expected_treasury_vector,
            treasury_vector_matches_pin,
        )
        from ditto_screening_protocol.treasury_enforcement import EnforcingTreasuryPin

        fixture_path = (
            Path(__file__).resolve().parents[5]
            / "packages/ditto-screening-protocol/tests/fixtures"
            / "treasury_enforcing_pin_v2.json"
        )
        treasury = EnforcingTreasuryPin.model_validate_json(fixture_path.read_text())
        entries = tuple(self._legacy_entries())
        served = {
            "crown_mode": None,
            "burn_share": 0.0,
            "treasury_pin": treasury.model_dump(mode="json"),
            "popi_weight_envelope": {
                "mode": "enforce",
                "weights": {self._POPI_1: 0.3, self._POPI_2: 0.2},
                "burn_fraction": 0.5,
                "effective_burn_bps": 5000,
            },
        }
        pin = LedgerPin(
            netuid=treasury.policy.netuid,
            epoch_index=treasury.epoch_index,
            last_epoch_block=treasury.first_block,
            pinned_block=treasury.pinned_block,
            pinned_block_hash=treasury.pinned_block_hash,
            pinned_at=_NOW,
            bench_version=16,
            entries=entries,
            context={"served": served},
            ledger_digest=ledger_digest(canonical_entries(entries), served),
        )
        service = treasury.service_bps / 10_000
        miner_total = (1.0 - service) * 0.5
        vector = pin_expected_treasury_vector(pin, burn_hotkey=self._BURN)
        collector = treasury.policy.collector_hotkey
        assert vector[collector] == pytest.approx(service)
        assert vector[self._POPI_1] == pytest.approx(miner_total * 0.6)
        assert vector[self._POPI_2] == pytest.approx(miner_total * 0.4)
        assert vector[self._BURN] == pytest.approx(1.0 - service - miner_total)
        assert treasury_vector_matches_pin(vector, pin, burn_hotkey=self._BURN)
        shares = pin_expected_shares(pin, burn_hotkey=self._BURN)
        assert shares is not None
        non_burn = service + miner_total
        assert shares[collector] == pytest.approx(service / non_burn)
        assert shares[self._POPI_1] == pytest.approx((miner_total * 0.6) / non_burn)
        assert shares[self._POPI_2] == pytest.approx((miner_total * 0.4) / non_burn)

    def test_consecutive_popi_epochs_classify_taper_as_current_and_change_as_previous(
        self,
    ) -> None:
        from ditto.api_server.ledger_pin import classify_vector_against_pins

        # Steady-state 72m taper delta (~0.0005) stays within PIN_SHARE_TOLERANCE.
        prev_steady = self._pin(
            self._legacy_entries(),
            envelope={
                "mode": "enforce",
                "weights": {self._POPI_1: 0.4500, self._POPI_2: 0.3500},
                "burn_fraction": 0.2000,
            },
        )
        curr_steady = self._pin(
            self._legacy_entries(),
            envelope={
                "mode": "enforce",
                "weights": {self._POPI_1: 0.4496, self._POPI_2: 0.3500},
                "burn_fraction": 0.2004,
            },
        )
        # Epoch N-1 vector revealed during epoch N still matches current.
        assert (
            classify_vector_against_pins(
                {self._POPI_1: 65_535, self._POPI_2: 50_972, self._BURN: 29_127},
                expected_current=pin_expected_shares(curr_steady),
                expected_previous=pin_expected_shares(prev_steady),
                burn_hotkey=self._BURN,
            )
            == "current"
        )
        # When epoch N adds a new PoPI recipient, epoch N-1 reveals as "previous",
        # while a genuinely stale vector remains "diverged".
        curr_changed = self._pin(
            self._legacy_entries(),
            envelope={
                "mode": "enforce",
                "weights": {
                    self._POPI_1: 0.40,
                    self._POPI_2: 0.30,
                    self._POPI_3: 0.10,
                },
                "burn_fraction": 0.20,
            },
        )
        assert (
            classify_vector_against_pins(
                {self._POPI_1: 65_535, self._POPI_2: 50_972, self._BURN: 29_127},
                expected_current=pin_expected_shares(curr_changed),
                expected_previous=pin_expected_shares(prev_steady),
                burn_hotkey=self._BURN,
            )
            == "previous"
        )
        assert (
            classify_vector_against_pins(
                {_HOTKEY_A: 65_535, _HOTKEY_B: 14_115},
                expected_current=pin_expected_shares(curr_changed),
                expected_previous=pin_expected_shares(prev_steady),
                burn_hotkey=self._BURN,
            )
            == "diverged"
        )

    def test_empty_expected_shares_with_positive_generator_fraction_is_diverged(
        self,
    ) -> None:
        from ditto.api_server.ledger_pin import (
            classify_vector_against_pins,
            pin_generator_fraction,
        )

        # Hybrid PoPI pin that leaves no paid memory pool while track_shares_bps
        # still advertises a positive generator share.
        pin = self._pin(
            [],
            envelope={
                "mode": "hybrid",
                "popi_blend_bps": 10000,
                "weights": {},
                "burn_fraction": 1.0,
            },
            extra_served={"track_shares_bps": {"memory": 7000, "generator": 3000}},
        )
        expected = pin_expected_shares(pin, burn_hotkey=self._BURN)
        generator = pin_generator_fraction(pin.context["served"])
        assert expected == {}
        assert generator == pytest.approx(0.3)
        assert (
            classify_vector_against_pins(
                {self._POPI_1: 65_535, self._BURN: 1000},
                expected_current=expected,
                expected_previous=None,
                burn_hotkey=self._BURN,
                generator_current=generator,
            )
            == "diverged"
        )
        assert (
            classify_vector_against_pins(
                {self._BURN: 65_535},
                expected_current=expected,
                expected_previous=None,
                burn_hotkey=self._BURN,
                generator_current=generator,
            )
            == "current"
        )


class TestPinCrownHeir:
    """#2991 review guards for public crown-heir resolution."""

    def test_malformed_stored_pin_falls_back_to_stored_root(self) -> None:
        from ditto.api_server.endpoints.public import _pin_crown_heir

        heir_id = uuid4()
        pin: Any = SimpleNamespace(
            snapshot_id=uuid4(),
            netuid=118,
            epoch_index=10,
            last_epoch_block=1000,
            pinned_block=1001,
            pinned_block_hash="0xabc",
            pinned_at=_NOW,
            bench_version=14,
            entries=[{"corrupt": "entry"}],
            context={"served": {}},
            ledger_digest="digest",
            champion_agent_id=uuid4(),
            incumbent_agent_id=None,
            champion_owner_root="stored-root",
        )
        rows: Any = [
            SimpleNamespace(
                agent_id=heir_id,
                miner_hotkey=_HOTKEY_B,
                emission_owner_root="stored-root",
            )
        ]

        assert _pin_crown_heir(pin, rows) == heir_id

    def test_pin_champion_hotkey_ignores_malformed_served_context(self) -> None:
        from ditto.api_server.ledger_pin import pin_champion_hotkey

        crowned_id = uuid4()
        entry = _entry(
            agent_id=crowned_id,
            hotkey=_HOTKEY_A,
            composite=0.85,
            first_seen=_NOW,
        )
        for bad_served in (
            "not-a-dict",
            {"crown_mode": "incumbent", "provisional_incumbent": {"corrupt": True}},
        ):
            pin = LedgerPin(
                snapshot_id=uuid4(),
                netuid=118,
                epoch_index=10,
                last_epoch_block=1000,
                pinned_block=1001,
                pinned_block_hash="0xabc",
                pinned_at=_NOW,
                bench_version=14,
                entries=(entry,),
                context={"served": bad_served},
                ledger_digest="digest",
                champion_agent_id=crowned_id,
                incumbent_agent_id=crowned_id,
            )
            assert pin_champion_hotkey(pin) == _HOTKEY_A
