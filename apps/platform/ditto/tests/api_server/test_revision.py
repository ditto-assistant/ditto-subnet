"""Unit tests for :mod:`ditto.api_server.revision`."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from ditto.api_server import revision


@pytest.fixture(autouse=True)
def _clear_cache():
    revision.reset_cache()
    yield
    revision.reset_cache()


class TestResolveCommitHash:
    def test_invalid_release_commit_fails_closed(self, monkeypatch):
        monkeypatch.setenv("DITTO_BUILD_COMMIT", "main")
        with patch("ditto.api_server.revision.subprocess.run") as run:
            assert revision.resolve_commit_hash() == "unknown"
        run.assert_not_called()

    def test_non_zero_exit_falls_back_to_unknown(self):
        result = MagicMock(returncode=128, stdout="")
        with patch("ditto.api_server.revision.subprocess.run", return_value=result):
            assert revision.resolve_commit_hash() == "unknown"


class TestCheckedOutCommit:
    """The checkout is re-read, but not once per request."""

    async def test_re_reads_after_the_ttl_expires(self):
        with patch(
            "ditto.api_server.revision.resolve_commit_hash", return_value="aaa111"
        ):
            assert await revision.checked_out_commit() == "aaa111"

        # A deploy moved the checkout; once the cache ages out, the probe must
        # see the new value rather than the boot-time one.
        with (
            patch(
                "ditto.api_server.revision.resolve_commit_hash", return_value="bbb222"
            ),
            patch("ditto.api_server.revision.CHECKED_OUT_TTL_SECONDS", -1.0),
        ):
            assert await revision.checked_out_commit() == "bbb222"

    async def test_unresolvable_checkout_is_unknown_not_an_error(self):
        with patch(
            "ditto.api_server.revision.subprocess.run",
            side_effect=FileNotFoundError(),
        ):
            assert await revision.checked_out_commit() == "unknown"


class TestCommitsDiverged:
    """Drift is only claimed when both revisions are actually known."""

    @pytest.mark.parametrize(
        ("running", "checked_out"),
        [
            ("unknown", "bbb222"),
            ("aaa111", "unknown"),
            ("", "bbb222"),
            ("aaa111", ""),
            ("unknown", "unknown"),
        ],
    )
    def test_missing_revision_is_not_drift(self, running: str, checked_out: str):
        assert revision.commits_diverged(running, checked_out) is False
