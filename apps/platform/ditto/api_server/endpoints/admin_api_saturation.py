"""Backroom read of Platform API saturation (SN-531).

During the 2026-12-10 outages every admin read timed out and Backroom showed
nothing about why. The cause was the database pool: every connection was
held, and requests waited 30 seconds for a checkout. That state was visible
only in pm2 tracebacks and ``pg_stat_activity``.

This read takes no session, so it still answers while the pool is exhausted.
It reports the pool's live checkout state, the checkout timeouts since the
process started, and the anonymous public-read admission gate that keeps
public load off the control plane's share of the pool.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request

from ditto.api_models.api_saturation import (
    ApiSaturation,
    DbPoolSaturation,
    PublicReadAdmissionState,
)
from ditto.api_server.endpoints.admin_quarantine import require_admin
from ditto.api_server.middleware.public_read_admission import PublicReadAdmission
from ditto.db.pool_saturation import pool_timeouts

router = APIRouter(tags=["admin"])
AdminDep = Annotated[None, Depends(require_admin)]


def _pool_state(app_state: Any) -> tuple[DbPoolSaturation | None, datetime | None]:
    """The main engine's pool, and when its timeout record started."""
    engine = getattr(app_state, "engine", None)
    if engine is None:
        return None, None
    pool = engine.pool
    # Only the main engine's own record: a timeout on a side engine (the
    # private-preparation pool) is not saturation of this pool.
    record = pool_timeouts(pool)
    timeouts = record.snapshot() if record is not None else None
    return (
        DbPoolSaturation(
            max_connections=app_state.config.postgres.pool_max_size,
            checked_out=max(0, int(pool.checkedout())),
            idle=max(0, int(pool.checkedin())),
            # QueuePool.timeout() is public SQLAlchemy API (2.0: returns the
            # configured pool_timeout).
            checkout_timeout_seconds=float(pool.timeout()),
            checkout_timeouts_total=timeouts.total if timeouts else 0,
            first_checkout_timeout_at=timeouts.first_at if timeouts else None,
            last_checkout_timeout_at=timeouts.last_at if timeouts else None,
        ),
        timeouts.tracking_since if timeouts else None,
    )


def _admission_state(admission: PublicReadAdmission | None) -> PublicReadAdmissionState:
    if admission is None:
        return PublicReadAdmissionState(
            enabled=False,
            limit=0,
            queue_timeout_seconds=0,
            in_flight=0,
            waiting=0,
            admitted_total=0,
            shed_total=0,
        )
    snapshot = admission.snapshot()
    return PublicReadAdmissionState(
        enabled=True,
        limit=snapshot.limit,
        queue_timeout_seconds=snapshot.queue_timeout_seconds,
        in_flight=snapshot.in_flight,
        waiting=snapshot.waiting,
        admitted_total=snapshot.admitted_total,
        shed_total=snapshot.shed_total,
    )


@router.get("/admin/api-saturation", response_model=ApiSaturation)
async def get_api_saturation(request: Request, _admin: AdminDep) -> ApiSaturation:
    """DB pool checkout state, pool timeouts, and the public-read gate."""
    state = request.app.state
    observed_at = datetime.now(UTC)
    db_pool, tracking_since = _pool_state(state)
    return ApiSaturation(
        observed_at=observed_at,
        tracking_since=tracking_since or observed_at,
        db_pool=db_pool,
        public_read_admission=_admission_state(
            getattr(state, "public_read_admission", None)
        ),
    )
