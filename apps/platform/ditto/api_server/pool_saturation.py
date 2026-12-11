"""Process-local record of database-pool checkout timeouts (SN-531).

A request that cannot get a pooled connection within the pool timeout raises
``sqlalchemy.exc.TimeoutError`` ("QueuePool limit … reached"). Before this
record existed, the only trace was a traceback in the multi-GB pm2 log, and
Backroom showed nothing once the stall had passed. The unhandled-exception
handler and the health probe record each one here. The Backroom saturation
read and the ``ditto_db_pool_checkout_timeouts_total`` counter report it.

Observational only. A deploy resets it, like the other process-local monitors.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy.exc import TimeoutError as PoolTimeoutError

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

    def observe(self, exc: BaseException) -> bool:
        """Record ``exc`` if it, or anything it wraps, is a pool checkout timeout."""
        seen: set[int] = set()
        current: BaseException | None = exc
        while current is not None and id(current) not in seen:
            if isinstance(current, PoolTimeoutError):
                now = self._clock()
                self._total += 1
                self._first_at = self._first_at or now
                self._last_at = now
                DB_POOL_CHECKOUT_TIMEOUTS.inc()
                return True
            seen.add(id(current))
            current = current.__cause__ or current.__context__
        return False

    def snapshot(self) -> PoolTimeoutSnapshot:
        return PoolTimeoutSnapshot(
            tracking_since=self._since,
            total=self._total,
            first_at=self._first_at,
            last_at=self._last_at,
        )


POOL_TIMEOUTS = PoolTimeoutRecord()

__all__ = ["POOL_TIMEOUTS", "PoolTimeoutRecord", "PoolTimeoutSnapshot"]
