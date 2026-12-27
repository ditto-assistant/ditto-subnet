"""The SN-485 readmission activation predicate (pure)."""

from datetime import UTC, datetime, timedelta

import pytest

from ditto.db.queries.readmission_gate import (
    READMISSION_NOTICE_PERIOD,
    ReadmissionAnnouncementError,
    readmission_activation,
    submitted_before_activation,
    validate_new_announcement,
)

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


def _activation(announced_at: datetime | None, bench_version: int = 19):
    return readmission_activation(
        announced_at=announced_at,
        active_bench_version=bench_version,
        fee_amount_rao=75_000_000,
        settings_revision=4,
        now=NOW,
    )


def test_active_from_exactly_seven_days_on_v19() -> None:
    announced = NOW - READMISSION_NOTICE_PERIOD
    state = _activation(announced)
    assert state.active
    assert state.inactive_reasons == ()
    assert state.effective_at == NOW
    assert state.fee_amount_rao == 75_000_000
    assert state.notice_period_seconds == 7 * 86400
    # A submission made before the fee went live keeps today's behaviour.
    assert submitted_before_activation(state, NOW - timedelta(seconds=1))
    assert not submitted_before_activation(state, NOW)


@pytest.mark.parametrize(
    ("value", "message"),
    [
        (datetime(2026, 12, 1, 12, 0), "timezone"),
        (NOW - timedelta(hours=1, seconds=1), "backdated"),
        (NOW + timedelta(days=30, seconds=1), "ahead"),
    ],
)
def test_new_announcement_outside_the_window_is_refused(
    value: datetime, message: str
) -> None:
    with pytest.raises(ReadmissionAnnouncementError, match=message):
        validate_new_announcement(value, now=NOW)
