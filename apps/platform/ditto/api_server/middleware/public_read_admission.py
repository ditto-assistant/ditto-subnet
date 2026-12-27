"""Bound how much of the API anonymous public reads may occupy at once.

The Platform API is one uvicorn process with one database pool. Every request
holds a pooled connection for its whole handler. Validators, screeners,
Backroom and ``/health`` share that pool with the public dashboard read API.

SN-531 (2026-12-10): a headless crawler walked every
``/generators?agent=…&generator=…&round=…`` permutation. It took about 42% of
all request-seconds through ``/api/v1/public/agent/{id}/pipeline``,
``…/summary``, and the ``/api/v1/generator/*`` reads. Each permutation names
a distinct id, so the TTL cache could not absorb it. Handlers slowed, held
their connections longer, and the pool hit ``QueuePool limit of size 5
overflow 25 reached``. From then on every route waited 30 seconds for a
connection: admin reads timed out, ``/health`` answered 503, and validator
polls stalled.

This gate caps concurrent in-flight anonymous reads below the pool size. A
read that cannot be admitted within a short wait gets ``503`` with
``Retry-After``, so public overload degrades only public reads. It never
reaches the authenticated control plane.

Scope is deliberately narrow:

- Only ``GET``/``HEAD`` under ``/api/v1/public/`` and ``/api/v1/generator/``.
  Every route there is anonymous and read-only. ``/api/v1/generator-scorer/``
  is a different (authenticated) prefix, and the trailing slash keeps it out.
- The gate sits inside :class:`PublicCacheMiddleware`. Cache hits and
  single-flight followers never take a slot; only real handler work does.
- Waiting requests have not entered a handler, so they hold no connection.
- Control-plane callers keep their capacity. Backroom calls several public
  routes server-side with the admin bearer, which is compared in constant
  time and skips the gate. The screener capacity controller polls two
  tokenless public reads, listed in :data:`CONTROL_PLANE_PATHS`. They cannot
  be authenticated by URL, so they get their own small lane
  (:func:`control_plane_read_limit`). A crawler on the public routes can never
  shed them, and an anonymous caller hammering them is still bounded.
  Validators use no public route.

The limit is process-local, like the pool it protects. Its live state is on
``app.state.public_read_admission`` for the Backroom saturation read.
"""

from __future__ import annotations

import asyncio
import secrets
from collections.abc import Callable
from dataclasses import dataclass

from starlette.types import ASGIApp, Receive, Scope, Send

from ditto.api_server.middleware.error_envelope import (
    ERROR_CODE_OVERLOADED,
    envelope_response,
)
from ditto.metrics import PUBLIC_READ_IN_FLIGHT, PUBLIC_READ_SHED

GATED_PREFIXES = ("/api/v1/public/", "/api/v1/generator/")
_GATED_METHODS = frozenset({"GET", "HEAD"})
RETRY_AFTER_SECONDS = 5
# Tokenless public reads that drive the control plane: the screener capacity
# controller's demand poll and its post-update health check. Shedding them
# behind crawler load would mis-scale the screener fleet, so they admit
# through their own small lane, apart from the public one. URL identity is
# not authentication, so the lane is still bounded.
CONTROL_PLANE_PATHS = frozenset(
    {"/api/v1/public/activity", "/api/v1/public/screener-capacity-watchdog"}
)
# The controller polls one demand read per tick; two in flight is ample.
CONTROL_PLANE_MAX_IN_FLIGHT = 2
CONTROL_PLANE_QUEUE_SECONDS = 5.0


def effective_public_read_limit(configured: int, pool_max_size: int) -> int:
    """The in-flight cap actually applied: never more than half the pool.

    ``configured`` is the operator's ``DITTO_PUBLIC_READ_MAX_IN_FLIGHT``. ``0``
    disables the gate. A small pool, such as the standby process at 8, still
    keeps half its connections for authenticated traffic. The configured value
    does not have to be retuned per process.
    """
    if configured <= 0 or pool_max_size < 2:
        # A pool under two connections cannot reserve any of itself, so there
        # is no share to bound; the gate stays off.
        return 0
    return min(configured, pool_max_size // 2)


def control_plane_read_limit(pool_max_size: int) -> int:
    """The control-plane lane's cap: two, and at most an eighth of the pool.

    With the public lane at half the pool, the two lanes together leave at
    least three-eighths of the pool to authenticated traffic.
    """
    return max(1, min(CONTROL_PLANE_MAX_IN_FLIGHT, pool_max_size // 8))


def is_gated(method: str, path: str) -> bool:
    """True for every anonymous read this middleware admits, in either lane."""
    return method in _GATED_METHODS and path.startswith(GATED_PREFIXES)


def is_control_plane(path: str) -> bool:
    return path in CONTROL_PLANE_PATHS


@dataclass(frozen=True)
class PublicReadAdmissionSnapshot:
    """Process-local gate state since this API process started."""

    limit: int
    queue_timeout_seconds: float
    in_flight: int
    waiting: int
    admitted_total: int
    shed_total: int


class PublicReadAdmission:
    """The slot pool the middleware admits against, with its counters."""

    def __init__(
        self,
        *,
        max_in_flight: int,
        queue_timeout_seconds: float,
        lane: str = "public",
    ) -> None:
        if max_in_flight < 1:
            raise ValueError("max_in_flight must be positive")
        if queue_timeout_seconds < 0:
            raise ValueError("queue_timeout_seconds must be non-negative")
        self._lane = lane
        self._limit = max_in_flight
        self._queue_timeout = queue_timeout_seconds
        self._slots = asyncio.Semaphore(max_in_flight)
        self._in_flight = 0
        self._waiting = 0
        self._admitted_total = 0
        self._shed_total = 0

    def snapshot(self) -> PublicReadAdmissionSnapshot:
        return PublicReadAdmissionSnapshot(
            limit=self._limit,
            queue_timeout_seconds=self._queue_timeout,
            in_flight=self._in_flight,
            waiting=self._waiting,
            admitted_total=self._admitted_total,
            shed_total=self._shed_total,
        )

    async def acquire(self) -> bool:
        """Take a slot, waiting at most the queue timeout; ``False`` means shed."""
        # Fast path: a free slot is taken without yielding to the event loop.
        if not self._slots.locked():
            await self._slots.acquire()
        elif self._queue_timeout == 0:
            return self._shed()
        else:
            self._waiting += 1
            try:
                await asyncio.wait_for(self._slots.acquire(), self._queue_timeout)
            except TimeoutError:
                return self._shed()
            finally:
                self._waiting -= 1
        self._in_flight += 1
        self._admitted_total += 1
        PUBLIC_READ_IN_FLIGHT.labels(lane=self._lane).inc()
        return True

    def release(self) -> None:
        self._in_flight -= 1
        PUBLIC_READ_IN_FLIGHT.labels(lane=self._lane).dec()
        self._slots.release()

    def _shed(self) -> bool:
        self._shed_total += 1
        PUBLIC_READ_SHED.labels(lane=self._lane).inc()
        return False


class PublicReadAdmissionMiddleware:
    """Admit gated reads through ``admission``; shed the rest with 503."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        admission: PublicReadAdmission,
        control_plane: PublicReadAdmission,
        admin_token: str | None = None,
        admin_authorizer: Callable[[str | None], bool] | None = None,
    ) -> None:
        self.app = app
        self.admission = admission
        self.control_plane = control_plane
        self._admin_authorization = (
            f"Bearer {admin_token}".encode() if admin_token else None
        )
        self._admin_authorizer = admin_authorizer

    def _is_admin(self, scope: Scope) -> bool:
        if self._admin_authorizer is None and self._admin_authorization is None:
            return False
        for name, value in scope.get("headers") or ():
            if name == b"authorization":
                if self._admin_authorizer is not None:
                    try:
                        header_str = value.decode("ascii")
                    except UnicodeDecodeError:
                        return False
                    return self._admin_authorizer(header_str)
                assert self._admin_authorization is not None
                return secrets.compare_digest(value, self._admin_authorization)
        return False

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or not is_gated(scope["method"], scope["path"])
            or self._is_admin(scope)
        ):
            await self.app(scope, receive, send)
            return
        lane = self.control_plane if is_control_plane(scope["path"]) else self.admission
        if not await lane.acquire():
            response = envelope_response(
                503,
                ERROR_CODE_OVERLOADED,
                "public reads are at capacity; retry shortly",
                headers={"Retry-After": str(RETRY_AFTER_SECONDS)},
            )
            await response(scope, receive, send)
            return
        try:
            await self.app(scope, receive, send)
        finally:
            lane.release()


__all__ = [
    "CONTROL_PLANE_MAX_IN_FLIGHT",
    "CONTROL_PLANE_PATHS",
    "GATED_PREFIXES",
    "PublicReadAdmission",
    "PublicReadAdmissionMiddleware",
    "PublicReadAdmissionSnapshot",
    "control_plane_read_limit",
    "effective_public_read_limit",
    "is_control_plane",
    "is_gated",
]
