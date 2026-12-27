"""Unit tests for :mod:`ditto.api_server.bench`."""

from __future__ import annotations

from ditto.api_server.bench import CURRENT_BENCH_VERSION, stamp_bench_version


def test_fills_missing_version() -> None:
    assert stamp_bench_version({}) == {"bench_version": CURRENT_BENCH_VERSION}


def test_preserves_explicit_version() -> None:
    assert stamp_bench_version({"bench_version": 1}) == {"bench_version": 1}
