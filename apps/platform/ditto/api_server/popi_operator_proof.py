"""Operator proof policy for PoPI admin writes: check, alert, and maybe refuse.

``DITTO_POPI_OPERATOR_PROOF_MODE`` decides whether an unverified write is refused.
Either way it tries to leave a watcher event, so a forged request and a broken or
rotated secret are both noticed. The server log records every one, also when the event
cannot be stored or the daily cap is reached.
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Final
from uuid import uuid4

from fastapi import HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_server.operator_proof import OperatorIdentity, observe_operator_proof
from ditto.api_server.route_template import matched_route_template
from ditto.db.models import WatcherEvent
from ditto.db.queries.watcher_events import (
    count_actor_watcher_events_since,
    insert_watcher_event,
)

logger = logging.getLogger(__name__)

ALERT_RUN_ID: Final = "platform:popi-operator-proof"
_ALERT_ACTOR: Final = "platform:operator-proof"
# Bounds the table if something retries in a loop. The server log has the rest.
_MAX_ALERTS_PER_DAY: Final = 200


async def popi_write_operator(request: Request) -> OperatorIdentity:
    """Identify the operator behind a PoPI write. Use after the admin check."""
    operator = await observe_operator_proof(request)
    if operator.outcome == "verified":
        return operator
    refuse = request.app.state.config.popi_operator_proof_mode == "require"
    await _raise_alert(request, operator, refused=refuse)
    if refuse:
        raise HTTPException(
            503 if operator.outcome == "unavailable" else 403,
            "PoPI writes need a verified Backroom operator proof "
            f"(this one is {operator.outcome}); nothing was changed",
        )
    return operator


async def _raise_alert(
    request: Request, operator: OperatorIdentity, *, refused: bool
) -> None:
    """Append one watcher event. Names no operator: this one is not verified."""
    route = matched_route_template(request)
    details = {
        "method": request.method,
        "route": route,
        "outcome": operator.outcome,
        "refused": refused,
    }
    encoded = json.dumps(details, sort_keys=True, separators=(",", ":"))
    now = datetime.now(UTC)
    try:
        # Its own transaction, so the alert survives a refused or failed write.
        async with request.app.state.session_maker() as session, session.begin():
            recent = await count_actor_watcher_events_since(
                session, _ALERT_ACTOR, since=now - timedelta(days=1)
            )
            if recent >= _MAX_ALERTS_PER_DAY:
                return
            await insert_watcher_event(
                session,
                {
                    "event_id": uuid4(),
                    "run_id": ALERT_RUN_ID,
                    "kind": "error",
                    "summary": (
                        f"PoPI write {request.method} {route} had no verified operator "
                        f"proof ({operator.outcome}). "
                        + ("It was refused." if refused else "It was not refused.")
                    ),
                    "dedupe_key": f"{ALERT_RUN_ID}:{operator.outcome}:{route}",
                    "details": details,
                    "actor": _ALERT_ACTOR,
                    "payload_sha256": hashlib.sha256(encoded.encode()).hexdigest(),
                    "occurred_at": now,
                },
            )
    except Exception:
        logger.exception("could not record an operator proof alert")


async def count_recent_alerts(session: AsyncSession, *, days: int) -> dict[str, int]:
    """Unverified PoPI writes in the last ``days`` days, by proof outcome."""
    outcome = WatcherEvent.details["outcome"].as_string()
    rows = await session.execute(
        select(outcome, func.count())
        .where(
            WatcherEvent.run_id == ALERT_RUN_ID,
            WatcherEvent.actor == _ALERT_ACTOR,
            WatcherEvent.recorded_at >= datetime.now(UTC) - timedelta(days=days),
            WatcherEvent.redacted_at.is_(None),
        )
        .group_by(outcome)
    )
    counts = {"missing": 0, "invalid": 0, "unavailable": 0}
    counts.update({name: count for name, count in rows.tuples() if name})
    return counts
