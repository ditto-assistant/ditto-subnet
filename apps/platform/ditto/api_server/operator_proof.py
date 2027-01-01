"""Verify a fixture action originated in an authenticated Backroom session.

The admin bearer authenticates Backroom as a service, not an individual actor.
Fixture registration and independent review require this separate, short-lived
body-bound HMAC; ordinary X-Admin-Actor strings have no fixture authority.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
import time
from dataclasses import dataclass
from typing import Literal

from fastapi import HTTPException, Request

from ditto.api_server.route_template import matched_route_template

logger = logging.getLogger(__name__)

OperatorProofOutcome = Literal["verified", "missing", "invalid", "unavailable"]


def operator_proof_configured() -> bool:
    """Report configuration presence only, never a secret or peer match."""
    return len(os.environ.get("BACKROOM_PLATFORM_OPERATOR_PROOF_SECRET", "")) >= 32


async def require_operator_proof(request: Request) -> str:
    secret = os.environ.get("BACKROOM_PLATFORM_OPERATOR_PROOF_SECRET", "")
    if len(secret) < 32:
        raise HTTPException(503, "fixture operator proof unavailable")
    actor = request.headers.get("X-Admin-Actor", "")
    proof = request.headers.get("X-Backroom-Operator-Proof", "")
    if not actor or actor != actor.strip().lower() or len(actor) > 320:
        raise HTTPException(403, "invalid fixture operator proof")
    match = re.fullmatch(r"([0-9]{10}):([0-9a-f]{64})", proof)
    if match is None or abs(int(match.group(1)) - int(time.time())) > 300:
        raise HTTPException(403, "invalid fixture operator proof")
    body_digest = hashlib.sha256(await request.body()).hexdigest()
    message = "\n".join(
        (match.group(1), actor, request.method, request.url.path, body_digest)
    )
    expected = hmac.new(secret.encode(), message.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, match.group(2)):
        raise HTTPException(403, "invalid fixture operator proof")
    return actor


@dataclass(frozen=True)
class OperatorIdentity:
    """Who a write came from. ``actor`` is set only when the proof was verified."""

    outcome: OperatorProofOutcome
    actor: str | None = None


async def observe_operator_proof(request: Request) -> OperatorIdentity:
    """Check the operator proof and report the result without refusing the write.

    For routes that are moving to :func:`require_operator_proof`. A bad proof
    gives no more authority than a missing one: the caller must not treat a name
    from the request as verified unless ``outcome`` is ``verified``.
    """
    identity = OperatorIdentity("missing")
    if request.headers.get("X-Backroom-Operator-Proof"):
        try:
            identity = OperatorIdentity(
                "verified", await require_operator_proof(request)
            )
        except HTTPException as exc:
            identity = OperatorIdentity(
                "unavailable" if exc.status_code == 503 else "invalid"
            )
    logger.log(
        logging.INFO if identity.outcome == "verified" else logging.WARNING,
        "operator proof %s for %s %s",
        identity.outcome,
        request.method,
        matched_route_template(request),
    )
    return identity
