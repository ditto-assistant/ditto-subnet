"""The SN-488 effective time for charging a proven harness OOM."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from ditto.api_server.harness_oom_policy import (
    HARNESS_OOM_CHARGE_EFFECTIVE_AT,
    harness_oom_charged,
)


def test_charge_is_keyed_on_the_lease_issue_time() -> None:
    at = HARNESS_OOM_CHARGE_EFFECTIVE_AT
    assert not harness_oom_charged(at - timedelta(microseconds=1))
    assert harness_oom_charged(at)
    assert harness_oom_charged(at + timedelta(days=1))
    # A naive database timestamp is UTC.
    assert harness_oom_charged(at.astimezone(UTC).replace(tzinfo=None))
    assert not harness_oom_charged(datetime(2026, 11, 22, 18, 34))
