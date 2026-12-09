"""Unit tests for :mod:`ditto.api_server.logging_config`."""

from __future__ import annotations

from ditto.api_server.logging_config import build_dict_config


class TestBuildDictConfig:
    """Shape checks for the dictConfig payload."""

    def test_root_level_takes_arg(self):
        for level in ("DEBUG", "INFO", "WARNING", "ERROR"):
            cfg = build_dict_config(level)
            assert cfg["root"]["level"] == level
