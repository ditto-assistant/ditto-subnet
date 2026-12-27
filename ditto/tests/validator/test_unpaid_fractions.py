"""Protocol 36 (#2911): an unattested paid slot pays only part of its share.

Platform serves ``unpaid_fractions`` (``agent_id -> f``) for ledger entries
whose agent took a paid slot without passing operator board review inside its
grace window. The fold picks champion, tail, tie pools and the score-ceiling
cohort exactly as without it; a named recipient then pays ``share * (1 - f)``
and the rest burns, after the service bucket, like the protocol-28 provisional
incumbent's whole slot. An empty map must fold byte-identically to protocol 35.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from ditto.api_models.validator import LedgerEntry, LedgerResponse
from ditto.tests.validator.test_provisional_incumbent import (
    _KOTH,
    _held_and_runner_up,
    _ledger,
)
from ditto.tests.validator.test_worker import _T0, _entry
from ditto.validator.weights import (
    compute_weights,
    owner_burn_destination_required,
    split_unpaid_share,
)
from ditto.validator.worker import _ledger_unpaid_fractions

_SHARES = _KOTH["rank_shares"]


def _five() -> list[LedgerEntry]:
    """Five recipients and one tail-less sixth, distinct hotkeys, one version."""
    return [
        _entry(
            f"5R{index}" + "x" * 44,
            score,
            first_seen=_T0 + timedelta(minutes=index),
            bench_version=12,
        )
        for index, score in enumerate((0.90, 0.85, 0.80, 0.75, 0.70, 0.60))
    ]


def _fold(entries: list[LedgerEntry], **kwargs: Any) -> dict[str, float]:
    return compute_weights(entries, **_KOTH, **kwargs)


class TestTreasury:
    def test_the_burn_destination_is_required_whenever_a_fraction_burns(self) -> None:
        entries = _five()
        payable, paid = split_unpaid_share(
            _fold(entries, unpaid_fractions={entries[4].agent_id: 0.1})
        )
        assert owner_burn_destination_required(
            payable, miner_share=1.0, paid_miner_fraction=paid
        )
        unchanged, full = split_unpaid_share(_fold(entries))
        assert not owner_burn_destination_required(
            unchanged, miner_share=1.0, paid_miner_fraction=full
        )


class TestLedgerResolver:
    def test_the_provisional_incumbent_is_not_a_payable_key(self) -> None:
        held, runner_up = _held_and_runner_up()
        ledger = _ledger([runner_up], held, unpaid_fractions={held.agent_id: 0.5})
        assert _ledger_unpaid_fractions(ledger) == {}

    @pytest.mark.parametrize(
        "served",
        [
            {"VALID": True},
            {"VALID": "0.5"},
            {"VALID": None},
            {"VALID": [0.5]},
            {"VALID": 10**400},
            {"VALID": -(10**400)},
            {"VALID": 2.5},
            {"VALID": 0},
            {"VALID": 0.0},
            {"VALID": -0.5},
            {"VALID": float("nan")},
            {"VALID": float("inf")},
            {"not-a-uuid": 0.5},
            # The stdlib ``UUID()`` accepts these; pydantic's key parser does
            # not, so they must drop the map rather than fail the ledger.
            {"1234-5678123456781234567812345678": 0.5},
            {"uuid:12345678123456781234567812345678": 0.5},
            [0.5],
        ],
    )
    def test_a_coercible_malformed_map_is_dropped_whole(self, served: Any) -> None:
        """``true`` must never parse as ``1.0`` and burn a whole slot."""
        entries = _five()
        if isinstance(served, dict) and "VALID" in served:
            served = {str(entries[0].agent_id): served["VALID"]}
        raw = LedgerResponse(entries=entries, count=6).model_dump(mode="json")
        raw["unpaid_fractions"] = served
        ledger = LedgerResponse.model_validate(raw)
        assert ledger.unpaid_fractions == {}
        assert _ledger_unpaid_fractions(ledger) == {}
        # The rest of the ledger still parses and folds in full.
        assert len(ledger.entries) == len(entries)

    def test_a_well_formed_wire_map_still_parses(self) -> None:
        entries = _five()
        raw = LedgerResponse(entries=entries, count=6).model_dump(mode="json")
        raw["unpaid_fractions"] = {str(entries[0].agent_id): 0.5}
        ledger = LedgerResponse.model_validate(raw)
        assert _ledger_unpaid_fractions(ledger) == {entries[0].agent_id: 0.5}
