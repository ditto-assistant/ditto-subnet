"""Upload retry guidance follows the server clock and minute boundaries."""

from datetime import UTC, datetime, timedelta, timezone

import pytest

from ditto.api_server.upload_feedback import submission_cooldown_message


@pytest.mark.parametrize("naive", [False, True])
def test_countdown_uses_the_same_instant_across_time_zones(naive: bool) -> None:
    now = datetime(2026, 9, 28, 12, tzinfo=UTC)
    retry_at = datetime(2026, 9, 28, 16, tzinfo=timezone(timedelta(hours=3)))
    if naive:
        now = now.replace(tzinfo=None)
        retry_at = retry_at.astimezone(UTC).replace(tzinfo=None)

    assert submission_cooldown_message(retry_at, now=now).endswith(
        "Please try again in 1 hour and 0 minutes."
    )
