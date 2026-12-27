"""The bounty report over recorded public responses, and each check it makes.

The input is the dashboard's recorded lifecycle (test_bounty_board_fixtures.py
pins it to the live API). The database already refuses every broken invariant,
so each check is shown to catch its own violation on an edited copy.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from ditto.api_models.bounty import (
    BountyClaimView,
    BountyDetail,
    BountyEvaluationEntryView,
    BountyEvaluationView,
)
from ditto.api_server.bounty_report import bounty_report

FIXTURES = Path(__file__).resolve().parents[3] / "dashboard" / "fixtures"
DETAIL = json.loads((FIXTURES / "bounty-detail.json").read_text(encoding="utf-8"))
CLAIMS = json.loads((FIXTURES / "bounty-claims.json").read_text(encoding="utf-8"))
FEE = 2_000_000_000


def by_login(claims: dict[str, Any], login: str) -> dict[str, Any]:
    return next(c for c in claims.values() if c["github_login"] == login)


NONE = BountyEvaluationView(entries=[], decisions=[])


def report(
    detail: dict[str, Any],
    claims: dict[str, Any],
    evaluation: BountyEvaluationView = NONE,
):
    return bounty_report(
        detail=BountyDetail.model_validate(detail),
        claims=[BountyClaimView.model_validate(c) for c in claims.values()],
        appeals=[],
        audit=[],
        evaluation=evaluation,
    )


def test_only_confirmed_transfers_are_receipts():
    claims = copy.deepcopy(CLAIMS)
    refund = alice_refund({"claims": claims})
    confirmed = refund["transfers"][0]
    refund["transfers"] = [
        {**confirmed, "round": 1, "state": "failed", "receipt": None},
        {**confirmed, "round": 2},
    ]
    refund["round"] = 2
    delivered = next(c for c in report(DETAIL, claims).claims if c.accepted)
    assert delivered.accepted is not None
    assert [r.round for r in delivered.accepted.receipts] == [2]


State = dict[str, dict[str, Any]]


def alice_refund(state: State) -> dict[str, Any]:
    return next(
        o
        for o in by_login(state["claims"], "alice-dev")["obligations"]
        if o["kind"] == "fee_refund"
    )


def _award_over_pool(state: State) -> None:
    # The pool alice's claim signed, not only the one the summary shows.
    state["detail"]["revisions"][0]["terms"]["reward_pool_alpha_rao"] = 1


def _award_on_rejected_work(state: State) -> None:
    by_login(state["claims"], "alice-dev")["slot_status"] = "rejected"


def _two_dispositions(state: State) -> None:
    dave = by_login(state["claims"], "dave-dev")
    dave["obligations"].append(copy.deepcopy(dave["obligations"][0]))


def _accepted_without_refund(state: State) -> None:
    alice = by_login(state["claims"], "alice-dev")
    alice["obligations"] = [
        o for o in alice["obligations"] if o["kind"] != "fee_refund"
    ]


def _two_live_transfers(state: State) -> None:
    refund = alice_refund(state)
    refund["transfers"].append(copy.deepcopy(refund["transfers"][0]))


def _confirmed_without_receipt(state: State) -> None:
    alice_refund(state)["transfers"][0]["receipt"] = None


def _live_money_in_rehearsal(state: State) -> None:
    by_login(state["claims"], "dave-dev")["obligations"][0]["simulated"] = False


@pytest.mark.parametrize(
    ("edit", "check"),
    [
        (_award_over_pool, "awards_within_pool"),
        (_award_on_rejected_work, "awards_on_accepted_work"),
        (_two_dispositions, "one_disposition_per_paid_fee"),
        (_accepted_without_refund, "accepted_fees_refunded"),
        (_two_live_transfers, "one_live_transfer_per_obligation"),
        (_confirmed_without_receipt, "confirmed_transfers_have_receipts"),
        (_live_money_in_rehearsal, "funding_mode_matches"),
    ],
)
def test_each_check_catches_its_own_violation(
    edit: Callable[[State], None], check: str
):
    state = {"detail": copy.deepcopy(DETAIL), "claims": copy.deepcopy(CLAIMS)}
    edit(state)
    made = report(state["detail"], state["claims"])
    assert {c.name for c in made.checks if not c.ok} == {check}


AT = datetime.fromisoformat("2026-10-20T00:00:00+00:00")


def entry(entry_id: int, kind: str, metric: str, value: float):
    return BountyEvaluationEntryView(
        entry_id=entry_id,
        kind=kind,
        metric=metric,
        value=value,
        note=f"private note {entry_id}",
        reason=f"private reason {entry_id}",
        actor=f"operator-{entry_id}@example.com",
        recorded_at=AT + timedelta(hours=entry_id),
    )
