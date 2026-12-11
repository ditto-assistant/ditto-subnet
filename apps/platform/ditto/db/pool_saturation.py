"""Process-local record of database-pool checkout timeouts (SN-531).

A request that cannot get a pooled connection within the pool timeout raises
``sqlalchemy.exc.TimeoutError`` ("QueuePool limit … reached"). Before this
record existed, the only trace was a traceback in the multi-GB pm2 log, and
Backroom showed nothing once the stall had passed.

The engine's pool class, :class:`ObservedQueuePool`, records every checkout
timeout where it is raised. Every path is counted exactly once, including
route handlers and background loops that catch ``SQLAlchemyError`` and
degrade. The Backroom saturation read and the
``ditto_db_pool_checkout_timeouts_total`` counter report it.

Observational only. A deploy resets it, like the other process-local monitors.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.pool import AsyncAdaptedQueuePool

from ditto.metrics import DB_POOL_CHECKOUT_TIMEOUTS


@dataclass(frozen=True)
class PoolTimeoutSnapshot:
    tracking_since: datetime
    total: int
    first_at: datetime | None
    last_at: datetime | None


class PoolTimeoutRecord:
    def __init__(self, *, clock: Callable[[], datetime] | None = None) -> None:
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
        DB_POOL_CHECKOUT_TIMEOUTS.inc()

    def snapshot(self) -> PoolTimeoutSnapshot:
        return PoolTimeoutSnapshot(
            tracking_since=self._since,
            total=self._total,
            first_at=self._first_at,
            last_at=self._last_at,
        )


POOL_TIMEOUTS = PoolTimeoutRecord()


class ObservedQueuePool(AsyncAdaptedQueuePool):
    """The asyncpg engine's default pool, recording each checkout timeout."""

    def _do_get(self) -> Any:
        try:
            return super()._do_get()
        except PoolTimeoutError:
            POOL_TIMEOUTS.record()
            raise


__all__ = [
    "POOL_TIMEOUTS",
    "ObservedQueuePool",
    "PoolTimeoutRecord",
    "PoolTimeoutSnapshot",
]
