"""Unit tests for Postgres TLS / mTLS configuration and asyncpg SSLContext wiring."""

from __future__ import annotations

import ssl
import subprocess
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest

from ditto.db.config import (
    PostgresConfig,
    build_asyncpg_ssl_connect_args,
    build_ssl_context,
    parse_postgres_config_from_env,
)
from ditto.db.errors import DatabaseConnectionError
from ditto.db.factory import create_db_engine

if TYPE_CHECKING:
    from pathlib import Path


def _generate_cert_pair(tmp_path: Path, prefix: str = "test") -> tuple[Path, Path]:
    cert = tmp_path / f"{prefix}.crt"
    key = tmp_path / f"{prefix}.key"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "ec",
            "-pkeyopt",
            "ec_paramgen_curve:prime256v1",
            "-keyout",
            str(key),
            "-out",
            str(cert),
            "-days",
            "1",
            "-nodes",
            "-subj",
            f"/CN={prefix}.hpcr.io",
        ],
        check=True,
        capture_output=True,
    )
    key.chmod(0o600)
    return cert, key


def _base_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_HOST", "10.30.0.4")
    monkeypatch.setenv("POSTGRES_PORT", "5432")
    monkeypatch.setenv("POSTGRES_USER", "app")
    monkeypatch.setenv("POSTGRES_PASSWORD", "test-pass")
    monkeypatch.setenv("POSTGRES_DB", "ditto_platform_prod")
    for var in (
        "POSTGRES_SSL_MODE",
        "POSTGRES_SSL_ROOT_CERT",
        "POSTGRES_SSL_CERT",
        "POSTGRES_SSL_KEY",
    ):
        monkeypatch.delenv(var, raising=False)


def test_unset_ssl_preserves_legacy_connect_args(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _base_env(monkeypatch)
    cfg = parse_postgres_config_from_env()
    assert cfg.ssl_mode is None
    assert build_ssl_context(cfg) is None
    assert build_asyncpg_ssl_connect_args(cfg) == {}

    with patch("ditto.db.factory.create_async_engine") as mock_create:
        create_db_engine(cfg)
    connect_args = mock_create.call_args.kwargs["connect_args"]
    assert "ssl" not in connect_args
    assert "server_hostname" not in connect_args


def test_disable_mode_passes_ssl_false(monkeypatch: pytest.MonkeyPatch) -> None:
    _base_env(monkeypatch)
    monkeypatch.setenv("POSTGRES_SSL_MODE", "disable")
    cfg = parse_postgres_config_from_env()
    assert build_ssl_context(cfg) is False
    assert build_asyncpg_ssl_connect_args(cfg) == {"ssl": False}


def test_require_mode_builds_tls12_client_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _base_env(monkeypatch)
    monkeypatch.setenv("POSTGRES_SSL_MODE", "require")
    cfg = parse_postgres_config_from_env()
    ctx = build_ssl_context(cfg)
    assert isinstance(ctx, ssl.SSLContext)
    assert ctx.minimum_version == ssl.TLSVersion.TLSv1_2
    assert ctx.verify_mode == ssl.CERT_NONE
    assert ctx.check_hostname is False


def test_require_mode_with_root_cert_enforces_ca_verification(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _base_env(monkeypatch)
    ca_cert, _ = _generate_cert_pair(tmp_path, "ca")
    monkeypatch.setenv("POSTGRES_SSL_MODE", "require")
    monkeypatch.setenv("POSTGRES_SSL_ROOT_CERT", str(ca_cert))
    cfg = parse_postgres_config_from_env()
    ctx = build_ssl_context(cfg)
    assert isinstance(ctx, ssl.SSLContext)
    assert ctx.minimum_version == ssl.TLSVersion.TLSv1_2
    assert ctx.verify_mode == ssl.CERT_REQUIRED
    assert ctx.check_hostname is False


def test_verify_ca_with_mtls_client_cert_chain(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _base_env(monkeypatch)
    ca_cert, _ = _generate_cert_pair(tmp_path, "ca")
    client_cert, client_key = _generate_cert_pair(tmp_path, "client")

    monkeypatch.setenv("POSTGRES_SSL_MODE", "verify-ca")
    monkeypatch.setenv("POSTGRES_SSL_ROOT_CERT", str(ca_cert))
    monkeypatch.setenv("POSTGRES_SSL_CERT", str(client_cert))
    monkeypatch.setenv("POSTGRES_SSL_KEY", str(client_key))

    cfg = parse_postgres_config_from_env()
    connect_args = build_asyncpg_ssl_connect_args(cfg)
    ctx = connect_args["ssl"]
    assert isinstance(ctx, ssl.SSLContext)
    assert ctx.minimum_version == ssl.TLSVersion.TLSv1_2
    assert ctx.verify_mode == ssl.CERT_REQUIRED
    assert ctx.check_hostname is False
    assert "server_hostname" not in connect_args


def test_verify_full_enables_hostname_check_without_unsupported_kwargs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _base_env(monkeypatch)
    ca_cert, _ = _generate_cert_pair(tmp_path, "ca")
    client_cert, client_key = _generate_cert_pair(tmp_path, "client")

    monkeypatch.setenv("POSTGRES_HOST", "db-1a2b3c4d.hpcr.io")
    monkeypatch.setenv("POSTGRES_SSL_MODE", "verify-full")
    monkeypatch.setenv("POSTGRES_SSL_ROOT_CERT", str(ca_cert))
    monkeypatch.setenv("POSTGRES_SSL_CERT", str(client_cert))
    monkeypatch.setenv("POSTGRES_SSL_KEY", str(client_key))

    cfg = parse_postgres_config_from_env()
    with patch("ditto.db.factory.create_async_engine") as mock_create:
        create_db_engine(cfg)
    connect_args = mock_create.call_args.kwargs["connect_args"]
    ctx = connect_args["ssl"]
    assert isinstance(ctx, ssl.SSLContext)
    assert ctx.verify_mode == ssl.CERT_REQUIRED
    assert ctx.check_hostname is True
    assert "server_hostname" not in connect_args


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"POSTGRES_SSL_MODE": "allow"}, "invalid POSTGRES_SSL_MODE"),
        ({"POSTGRES_SSL_MODE": "verify-ca"}, "POSTGRES_SSL_ROOT_CERT is required"),
        ({"POSTGRES_SSL_MODE": "verify-full"}, "POSTGRES_SSL_ROOT_CERT is required"),
        (
            {
                "POSTGRES_SSL_MODE": "require",
                "POSTGRES_SSL_CERT": "/tmp/client.crt",
            },
            "must both be set",
        ),
        (
            {
                "POSTGRES_SSL_MODE": "disable",
                "POSTGRES_SSL_ROOT_CERT": "/tmp/ca.crt",
            },
            "cannot be set when POSTGRES_SSL_MODE=disable",
        ),
        (
            {"POSTGRES_SSL_ROOT_CERT": "/tmp/ca.crt"},
            "POSTGRES_SSL_MODE must be set explicitly",
        ),
    ],
)
def test_invalid_ssl_configurations_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
    overrides: dict[str, str],
    expected: str,
) -> None:
    _base_env(monkeypatch)
    for k, v in overrides.items():
        monkeypatch.setenv(k, v)
    with pytest.raises(DatabaseConnectionError, match=expected):
        parse_postgres_config_from_env()


def test_missing_or_mismatched_cert_files_fail_closed(tmp_path: Path) -> None:
    cfg_missing = PostgresConfig(
        host="10.0.0.2",
        port=5432,
        user="app",
        password="secret",
        database="app",
        ssl_mode="verify-ca",
        ssl_root_cert=str(tmp_path / "missing.crt"),
    )
    with pytest.raises(DatabaseConnectionError, match="does not exist"):
        build_ssl_context(cfg_missing)

    ca_cert, _ = _generate_cert_pair(tmp_path, "ca")
    cert_a, _ = _generate_cert_pair(tmp_path, "a")
    _, key_b = _generate_cert_pair(tmp_path, "b")
    cfg_mismatch = PostgresConfig(
        host="10.0.0.2",
        port=5432,
        user="app",
        password="secret",
        database="app",
        ssl_mode="verify-ca",
        ssl_root_cert=str(ca_cert),
        ssl_cert=str(cert_a),
        ssl_key=str(key_b),
    )
    with pytest.raises(
        DatabaseConnectionError, match="failed to initialize Postgres TLS context"
    ):
        build_ssl_context(cfg_mismatch)
