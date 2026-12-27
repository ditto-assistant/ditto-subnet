"""Operator model for Platform API saturation (SN-531).

What the process looks like when reads stall: the DB pool's checkout state,
the pool checkout timeouts since the process started, and the anonymous
public-read admission gate. Read from process memory only, so the Backroom
read still answers while the pool is exhausted.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field


class DbPoolSaturation(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    max_connections: Annotated[
        int, Field(ge=0, description="Pool ceiling: resident size plus overflow.")
    ]
    checked_out: Annotated[
        int, Field(ge=0, description="Connections held by requests right now.")
    ]
    idle: Annotated[int, Field(ge=0, description="Open connections not in use.")]
    checkout_timeout_seconds: Annotated[
        float,
        Field(ge=0, description="How long a request waits for a connection."),
    ]
    checkout_timeouts_total: Annotated[
        int,
        Field(
            ge=0,
            description=(
                "Requests that waited the full checkout timeout and failed "
                "(QueuePool limit reached) since tracking_since."
            ),
        ),
    ]
    first_checkout_timeout_at: datetime | None = None
    last_checkout_timeout_at: datetime | None = None


class PublicReadAdmissionState(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    enabled: bool
    limit: Annotated[
        int,
        Field(
            ge=0,
            description=(
                "Uncached anonymous /api/v1/public and /api/v1/generator reads "
                "admitted at once; never more than half the pool."
            ),
        ),
    ]
    queue_timeout_seconds: Annotated[float, Field(ge=0)]
    in_flight: Annotated[int, Field(ge=0)]
    waiting: Annotated[int, Field(ge=0)]
    admitted_total: Annotated[int, Field(ge=0)]
    shed_total: Annotated[
        int,
        Field(ge=0, description="Reads answered 503 + Retry-After since start."),
    ]


class ApiSaturation(BaseModel):
    """Live Platform API saturation, from this process's memory."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    observed_at: datetime
    tracking_since: datetime
    db_pool: DbPoolSaturation | None = Field(
        default=None,
        description="Absent only in a process started without its database engine.",
    )
    public_read_admission: PublicReadAdmissionState


__all__ = ["ApiSaturation", "DbPoolSaturation", "PublicReadAdmissionState"]
