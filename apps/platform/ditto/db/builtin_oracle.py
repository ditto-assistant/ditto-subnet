"""The identity the generator frontier oracle runs under.

The oracle is scorer code, not an upload, but tickets, inference grants,
attempts and heartbeats all name an ``agents`` row, and every lease, spend and
liveness rail reads them through it. So the oracle has one reserved row per
version of itself, created by Platform at its first lease:

* nobody can own it: ``miner_hotkey`` is not an SS58 address, so no wallet can
  sign for it, and the id is never one an upload can be given;
* it can never be scored, ranked, paid, seated on a panel or copy-checked: it
  is ``rejected`` for good, which every one of those paths filters out, and
  ``agents_builtin_oracle_check`` refuses any other status, a screened image or
  another row under the reserved hotkey;
* it is nobody's submission, so the surfaces that list every upload skip it
  with :func:`is_submission`.

Only :func:`ditto.db.queries.tickets.issue_generator_round_ticket` leases it.
The version is in the id, so everything keyed by the agent (attempts, grants,
receipts, stored answers) already says which oracle did it.
"""

from __future__ import annotations

import hashlib
from uuid import UUID, uuid5

from sqlalchemy import ColumnElement
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.agent_status import AgentStatus
from ditto.api_models.generator_round_validator import BUILTIN_ORACLE_VERSION
from ditto.db.models import BUILTIN_ORACLE_HOTKEY, Agent

_NAMESPACE = UUID("6e4f9d0a-7c1b-5b8e-9a53-0d1770b0ac1e")


def _agent_id(version: int) -> UUID:
    return uuid5(_NAMESPACE, f"generator-frontier-oracle:{version}")


BUILTIN_ORACLE_AGENT_ID = _agent_id(BUILTIN_ORACLE_VERSION)
"""The current oracle. An answer from any other agent id never counts."""
BUILTIN_ORACLE_VERSIONS = {
    _agent_id(version): version for version in range(1, BUILTIN_ORACLE_VERSION + 1)
}
"""Every version so far, by its agent id."""
BUILTIN_ORACLE_SHA256 = hashlib.sha256(
    f"generator-frontier-oracle:{BUILTIN_ORACLE_VERSION}".encode()
).hexdigest()
"""Fills ``agents.sha256`` and the job's ``sha256``; there is no artifact."""


def oracle_name(agent_id: UUID | str) -> str:
    """What an operator reads for the oracle ``agent_id``: ``builtin-v1``, or
    the uploaded agent that was the oracle before the built-in one."""
    version = BUILTIN_ORACLE_VERSIONS.get(UUID(str(agent_id)))
    return f"builtin-v{version}" if version else f"uploaded agent {agent_id}"


def is_submission() -> ColumnElement[bool]:
    """SQL: this ``agents`` row is a miner's upload, not the built-in oracle."""
    return Agent.miner_hotkey != BUILTIN_ORACLE_HOTKEY


async def ensure_builtin_oracle(session: AsyncSession) -> None:
    """Create the current oracle's row if it is not there yet."""
    await session.execute(
        insert(Agent)
        .values(
            agent_id=BUILTIN_ORACLE_AGENT_ID,
            miner_hotkey=BUILTIN_ORACLE_HOTKEY,
            name="generator-frontier-oracle",
            version=BUILTIN_ORACLE_VERSION,
            sha256=BUILTIN_ORACLE_SHA256,
            status=AgentStatus.REJECTED,
        )
        .on_conflict_do_nothing()
    )
