"""Unit tests for ditto.db.factory."""

from __future__ import annotations

import pytest

from ditto.db.errors import DatabaseConnectionError
from ditto.db.factory import create_db_engine
from ditto.tests.db.conftest import make_postgres_config


class TestCreateDbEngine:
    """Tests for :func:`create_db_engine`."""

    def test_wraps_oserror_in_database_connection_error(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        def boom(*_args: object, **_kwargs: object) -> object:
            raise OSError("connection refused")

        monkeypatch.setattr("ditto.db.factory.create_async_engine", boom)

        with pytest.raises(DatabaseConnectionError, match="failed to open engine"):
            create_db_engine(make_postgres_config())
