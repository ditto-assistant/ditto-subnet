"""Canary: the test database is real, migrated, isolated, and drift-free.

Every assertion here protects a property the rest of the suite silently
assumes. If one of these fails, other failures elsewhere are probably
symptoms rather than causes.
"""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from ditto.tests import pgharness
from ditto.tests.pgharness import truncate_test_tables

_CANARY_SCHEMA = "models_canary"

_CONSTRAINT_DEFS = (
    "SELECT c.relname, pg_get_constraintdef(con.oid) AS def "
    "FROM pg_constraint con "
    "JOIN pg_class c ON c.oid = con.conrelid "
    "JOIN pg_namespace n ON n.oid = c.relnamespace "
    "WHERE con.contype = 'c' AND n.nspname = :schema"
)


async def _check_predicates(session: AsyncSession, schema: str) -> dict[str, list[str]]:
    """Every CHECK predicate in ``schema``, grouped by table.

    Keyed on the *predicate*, never the constraint name. Names legitimately
    differ between the two sides: SQLAlchemy's ``ck_%(table_name)s_%(...)s``
    naming convention prefixes what ``create_all`` emits, while migrations
    that wrote raw DDL, or that let Postgres auto-name an inline column
    CHECK, did not. Comparing names would drown the real drift in ~44
    cosmetic mismatches.

    ``NOT VALID`` is stripped for the same reason, and only for that reason. It
    is not part of the predicate: it says whether Postgres re-examined the rows
    that were already in the table when the constraint was added, and a
    constraint carrying it is enforced on every INSERT and UPDATE exactly like
    one that does not. The retired-era floor is declared that way on purpose --
    the historical v2-v6 rows must survive -- and ``CheckConstraint`` has no way
    to say so, so ``create_all`` can only ever emit the bare predicate. Comparing
    the raw strings would report the floor as permanent, unfixable drift and
    train the next reader to ignore this test.
    """
    rows = (await session.execute(text(_CONSTRAINT_DEFS), {"schema": schema})).all()
    grouped: dict[str, list[str]] = {}
    for table, definition in rows:
        grouped.setdefault(table, []).append(definition.removesuffix(" NOT VALID"))
    return {table: sorted(defs) for table, defs in grouped.items()}


# Tables whose indexes must match between models.py and the migrations.
# A ratchet: tables predating this guard are not yet audited; add a prefix
# once its tables agree.
_INDEX_PARITY_PREFIXES = ("model_context_",)

_INDEX_DEFS = text(
    "SELECT c.relname, i.relname, pg_get_indexdef(i.oid) "
    "FROM pg_index x "
    "JOIN pg_class i ON i.oid = x.indexrelid "
    "JOIN pg_class c ON c.oid = x.indrelid "
    "JOIN pg_namespace n ON n.oid = c.relnamespace "
    "WHERE n.nspname = :schema "
    # Primary-key and unique-constraint indexes are the constraint guard's.
    "AND NOT EXISTS (SELECT 1 FROM pg_constraint k WHERE k.conindid = x.indexrelid)"
)


async def _index_defs(session: AsyncSession, schema: str) -> dict[str, str]:
    """``{index name: definition}`` for the audited tables in ``schema``."""
    rows = (await session.execute(_INDEX_DEFS, {"schema": schema})).all()
    return {
        name: definition.replace(f"{schema}.", "")
        for table, name, definition in rows
        if table.startswith(_INDEX_PARITY_PREFIXES)
    }


async def test_truncate_lock_timeout_holds_on_an_autocommit_connection(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pgharness, "TRUNCATE_LOCK_TIMEOUT_MS", 200)
    async with engine.connect() as holder, holder.begin():
        await holder.execute(text("LOCK TABLE agents IN ACCESS SHARE MODE"))
        autocommit = await engine.connect()
        try:
            await autocommit.execution_options(isolation_level="AUTOCOMMIT")
            # A SET LOCAL before the truncate would be lost here and the
            # truncate would wait on the holder indefinitely.
            with pytest.raises(DBAPIError, match="lock timeout"):
                await asyncio.wait_for(
                    truncate_test_tables(autocommit, "agents"), timeout=10
                )
        finally:
            await autocommit.close()
