"""Unit tests for ``ditto.miner_cli.formatting``."""

from __future__ import annotations

import pytest

from ditto.miner_cli.formatting import (
    format_int,
    format_score,
    format_table,
    short_id,
    short_ts,
)


def test_short_ts_normalizes_offsets_and_preserves_naive_or_invalid() -> None:
    assert short_ts("2026-12-20T07:24:00+02:00") == "2026-12-20 05:24Z"
    assert short_ts("2026-12-20T05:24:00Z") == "2026-12-20 05:24Z"
    assert short_ts("2026-12-20T05:24:00+00:00") == "2026-12-20 05:24Z"
    assert short_ts("2026-12-20T05:24:00") == "2026-12-20 05:24"
    assert short_ts("not-a-timestamp") == "not-a-timestamp"
    assert short_ts(None) == "-"
    assert short_ts("") == "-"


def test_format_primitives() -> None:
    assert short_id("1e5a9d7b-1eee-4b55-b848-f8bb34a81bf8") == "1e5a9d7b"
    assert short_id(None) == "-"
    assert format_score(0.12345) == "0.1235"
    assert format_score(None) == "-"
    assert format_score(True) == "-"
    assert format_int(0) == "0"
    assert format_int(42) == "42"
    assert format_int(None) == "-"
    assert format_int(False) == "-"


def test_format_table_aligns_and_rejects_mismatched_rows() -> None:
    rendered = format_table(["A", "LONG"], [["x", "1"], ["yyyy", "22"]])
    assert rendered.splitlines() == [
        "A     LONG",
        "----  ----",
        "x     1   ",
        "yyyy  22  ",
    ]
    with pytest.raises(ValueError, match="expected 2"):
        format_table(["A", "B"], [["only-one"]])
    with pytest.raises(ValueError, match="expected 1"):
        format_table(["A"], [["x", "extra"]])
