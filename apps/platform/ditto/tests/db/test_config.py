"""Unit tests for ditto.db.config.

Scope: env-var parsing + DSN composition. Frozen-dataclass behaviour and
field-default declarations are guaranteed by Python and not tested.
"""

from __future__ import annotations

import pytest

from ditto.db.config import PostgresConfig, parse_postgres_config_from_env
from ditto.db.errors import DatabaseConnectionError


def _clear_postgres_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove every ``POSTGRES_*`` env var so tests start from a known state."""
    for key in (
        "POSTGRES_HOST",
        "POSTGRES_PORT",
        "POSTGRES_USER",
        "POSTGRES_PASSWORD",
        "POSTGRES_DB",
        "POSTGRES_POOL_MIN_SIZE",
        "POSTGRES_POOL_MAX_SIZE",
        "POSTGRES_COMMAND_TIMEOUT",
    ):
        monkeypatch.delenv(key, raising=False)


class TestPostgresConfigDsn:
    """Tests for :attr:`PostgresConfig.dsn` and :attr:`PostgresConfig.async_dsn`."""

    def test_dsn_includes_every_field(self):
        config = PostgresConfig(
            host="db.internal",
            port=6543,
            user="ditto",
            password="hunter2",
            database="ditto_prod",
        )
        assert config.dsn == "postgresql://ditto:hunter2@db.internal:6543/ditto_prod"


class TestParsePostgresConfigFromEnv:
    """Tests for :func:`parse_postgres_config_from_env`."""

    @pytest.mark.parametrize(
        "missing",
        ["POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB"],
    )
    def test_missing_required_raises_database_connection_error(
        self, monkeypatch: pytest.MonkeyPatch, missing: str
    ):
        _clear_postgres_env(monkeypatch)
        # Set all required, then knock out the parametrized one.
        monkeypatch.setenv("POSTGRES_USER", "ditto")
        monkeypatch.setenv("POSTGRES_PASSWORD", "ditto")
        monkeypatch.setenv("POSTGRES_DB", "ditto")
        monkeypatch.delenv(missing, raising=False)

        with pytest.raises(DatabaseConnectionError, match="postgres env var missing"):
            parse_postgres_config_from_env()

    @pytest.mark.parametrize(
        "var,bad_value",
        [
            ("POSTGRES_PORT", "not-an-int"),
            ("POSTGRES_POOL_MIN_SIZE", "abc"),
            ("POSTGRES_POOL_MAX_SIZE", "xyz"),
            ("POSTGRES_COMMAND_TIMEOUT", "fast"),
        ],
    )
    def test_invalid_numeric_env_raises_database_connection_error(
        self, monkeypatch: pytest.MonkeyPatch, var: str, bad_value: str
    ):
        """``int()`` / ``float()`` failures map into the db error hierarchy."""
        _clear_postgres_env(monkeypatch)
        monkeypatch.setenv("POSTGRES_USER", "ditto")
        monkeypatch.setenv("POSTGRES_PASSWORD", "ditto")
        monkeypatch.setenv("POSTGRES_DB", "ditto")
        monkeypatch.setenv(var, bad_value)

        with pytest.raises(DatabaseConnectionError, match="invalid numeric"):
            parse_postgres_config_from_env()
