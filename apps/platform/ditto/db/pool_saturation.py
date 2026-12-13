"""Process-local record of database-pool checkout timeouts (SN-531).

A request that cannot get a pooled connection within the pool timeout raises
``sqlalchemy.exc.TimeoutError`` ("QueuePool limit … reached"). Before this
record existed, the only trace was a traceback in the multi-GB pm2 log, and
Backroom showed nothing once the stall had passed.

Each engine built by :func:`ditto.db.factory.create_db_engine` gets its own
pool class from :func:`observed_pool_class`, carrying its own record. The pool
records every checkout timeout where it is raised, so every path is counted
exactly once, including route handlers and background loops that catch
``SQLAlchemyError`` and degrade. Because each engine has its own record, a
timeout on a side engine (such as the private-preparation pool) never reads
as saturation of the main pool. The Backroom saturation read reports the main
engine's record. The ``ditto_db_pool_checkout_timeouts_total`` counter is
labelled by pool name.

Observational only. A deploy resets it, like the other process-local monitors.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, ClassVar

from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.pool import AsyncAdaptedQueuePool

from ditto.metrics import DB_POOL_CHECKOUT_TIMEOUTS


@dataclass(frozen=True)
class PoolTimeoutSnapshot:
    pool: str
    tracking_since: datetime
    total: int
    first_at: datetime | None
    last_at: datetime | None


class PoolTimeoutRecord:
    def __init__(
        self, pool: str, *, clock: Callable[[], datetime] | None = None
    ) -> None:
        self._pool = pool
        self._clock = clock or (lambda: datetime.now(UTC))
        self._since = self._clock()
        self._total = 0
        self._first_at: datetime | None = None
        self._last_at: datetime | None = None

    def record(self) -> None:
        now = self._clock()
        self._total += 1
        self._first_at = self._first_at or now
        self._last_at = now
        DB_POOL_CHECKOUT_TIMEOUTS.labels(pool=self._pool).inc()

    def snapshot(self) -> PoolTimeoutSnapshot:
        return PoolTimeoutSnapshot(
            pool=self._pool,
            tracking_since=self._since,
            total=self._total,
            first_at=self._first_at,
            last_at=self._last_at,
        )


class ObservedQueuePool(AsyncAdaptedQueuePool):
    """The asyncpg engine's default pool, recording each checkout timeout.

    ``timeouts`` is a class attribute so SQLAlchemy's ``recreate()``, which
    builds a new pool from ``self.__class__``, keeps the same record.
    """

    timeouts: ClassVar[PoolTimeoutRecord | None] = None

    def _do_get(self) -> Any:
        try:
            return super()._do_get()
        except PoolTimeoutError:
            if self.timeouts is not None:
                self.timeouts.record()
            raise


def observed_pool_class(pool: str) -> type[ObservedQueuePool]:
    """A pool class with its own timeout record, for one engine."""
    return type(
        "ObservedQueuePool",
        (ObservedQueuePool,),
        {"timeouts": PoolTimeoutRecord(pool)},
    )


def pool_timeouts(pool: object) -> PoolTimeoutRecord | None:
    """The record behind an engine's ``.pool``, or None for any other pool."""
    record = getattr(type(pool), "timeouts", None)
    return record if isinstance(record, PoolTimeoutRecord) else None


__all__ = [
    "ObservedQueuePool",
    "PoolTimeoutRecord",
    "PoolTimeoutSnapshot",
    "observed_pool_class",
    "pool_timeouts",
]
