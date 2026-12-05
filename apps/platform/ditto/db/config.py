"""Configuration model for the Postgres data layer."""

from __future__ import annotations

import os
import ssl
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, cast
from urllib.parse import quote

from ditto.db.errors import DatabaseConnectionError

PostgresSslMode = Literal["disable", "require", "verify-ca", "verify-full"]
_VALID_SSL_MODES: frozenset[str] = frozenset(
    {"disable", "require", "verify-ca", "verify-full"}
)


def _optional_env(name: str) -> str | None:
    value = os.environ.get(name, "").strip()
    return value or None


@dataclass(frozen=True)
class PostgresConfig:
    """Postgres connection configuration.

    Production services load this via :func:`parse_postgres_config_from_env`;
    tests build instances directly. Dev defaults in :file:`docker-compose.yml`
    line up with the ``POSTGRES_*`` block in :file:`.env.example`.
    """

    host: str
    """Postgres host. ``localhost`` when compose maps the port to the host."""

    port: int
    """Postgres TCP port. Default 5432."""

    user: str
    """Postgres role used for connections."""

    password: str = field(repr=False)
    """Postgres password for ``user``. Excluded from ``repr`` so logging
    the config does not surface the credential."""

    database: str
    """Database name the pool connects to."""

    pool_min_size: int = 2
    """Minimum connections held open by the pool."""

    pool_max_size: int = 10
    """Maximum connections. Acquirers block when the pool is exhausted."""

    command_timeout: float = 30.0
    """Per-command timeout in seconds. Long queries are cancelled at this limit."""

    ssl_mode: PostgresSslMode | None = None
    """Optional TLS posture (disable, require, verify-ca, or verify-full).

    ``None`` preserves the legacy default (no explicit ``ssl`` argument passed
    to asyncpg).
    """

    ssl_root_cert: str | None = None
    """Path to the PEM CA bundle (required for ``verify-ca`` and ``verify-full``)."""

    ssl_cert: str | None = None
    """Path to the PEM client certificate for mTLS (paired with ``ssl_key``)."""

    ssl_key: str | None = None
    """Path to the PEM client private key for mTLS (paired with ``ssl_cert``)."""

    def __post_init__(self) -> None:
        if self.ssl_mode is not None and self.ssl_mode not in _VALID_SSL_MODES:
            raise DatabaseConnectionError(
                f"invalid POSTGRES_SSL_MODE {self.ssl_mode!r}; "
                "expected disable, require, verify-ca, or verify-full"
            )
        if bool(self.ssl_cert) != bool(self.ssl_key):
            raise DatabaseConnectionError(
                "POSTGRES_SSL_CERT and POSTGRES_SSL_KEY must both be set for mTLS"
            )
        if self.ssl_mode == "disable" and any(
            (self.ssl_root_cert, self.ssl_cert, self.ssl_key)
        ):
            raise DatabaseConnectionError(
                "POSTGRES_SSL_* certificate options cannot be set "
                "when POSTGRES_SSL_MODE=disable"
            )
        if self.ssl_mode in ("verify-ca", "verify-full") and not self.ssl_root_cert:
            raise DatabaseConnectionError(
                "POSTGRES_SSL_ROOT_CERT is required when "
                f"POSTGRES_SSL_MODE={self.ssl_mode}"
            )
        if self.ssl_mode is None and any(
            (self.ssl_root_cert, self.ssl_cert, self.ssl_key)
        ):
            raise DatabaseConnectionError(
                "POSTGRES_SSL_MODE must be set explicitly when any "
                "POSTGRES_SSL_* option is configured"
            )

    @property
    def dsn(self) -> str:
        """asyncpg-compatible connection string built from the fields.

        User, password, and database are percent-encoded so reserved
        characters (``@``, ``:``, ``/``, ``#``) in secrets cannot
        corrupt the URL structure.
        """
        user = quote(self.user, safe="")
        password = quote(self.password, safe="")
        database = quote(self.database, safe="")
        return f"postgresql://{user}:{password}@{self.host}:{self.port}/{database}"

    @property
    def async_dsn(self) -> str:
        """SQLAlchemy async DSN selecting the asyncpg driver.

        Same percent-encoding as :attr:`dsn`.
        """
        user = quote(self.user, safe="")
        password = quote(self.password, safe="")
        database = quote(self.database, safe="")
        return (
            f"postgresql+asyncpg://{user}:{password}@{self.host}:{self.port}/{database}"
        )


def _require_readable_file(path_str: str, label: str) -> str:
    path = Path(path_str)
    if not path.is_file():
        raise DatabaseConnectionError(f"{label} file does not exist: {path_str}")
    if not os.access(path, os.R_OK):
        raise DatabaseConnectionError(f"{label} file is not readable: {path_str}")
    return str(path)


def build_ssl_context(config: PostgresConfig) -> ssl.SSLContext | bool | None:
    """Build the ``ssl`` value for asyncpg ``connect_args`` from *config*.

    Returns ``None`` when TLS is unconfigured (legacy default), ``False`` for
    ``disable``, or a TLS 1.2+ :class:`ssl.SSLContext` for ``require``,
    ``verify-ca``, and ``verify-full``.
    """
    if config.ssl_mode is None:
        return None
    if config.ssl_mode == "disable":
        return False

    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2

    try:
        if config.ssl_mode == "require":
            ctx.check_hostname = False
            if config.ssl_root_cert:
                cafile = _require_readable_file(
                    config.ssl_root_cert, "POSTGRES_SSL_ROOT_CERT"
                )
                ctx.load_verify_locations(cafile=cafile)
                ctx.verify_mode = ssl.CERT_REQUIRED
            else:
                ctx.verify_mode = ssl.CERT_NONE
        elif config.ssl_mode == "verify-ca":
            assert config.ssl_root_cert is not None
            cafile = _require_readable_file(
                config.ssl_root_cert, "POSTGRES_SSL_ROOT_CERT"
            )
            ctx.load_verify_locations(cafile=cafile)
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_REQUIRED
        elif config.ssl_mode == "verify-full":
            assert config.ssl_root_cert is not None
            cafile = _require_readable_file(
                config.ssl_root_cert, "POSTGRES_SSL_ROOT_CERT"
            )
            ctx.load_verify_locations(cafile=cafile)
            ctx.verify_mode = ssl.CERT_REQUIRED
            ctx.check_hostname = True

        if config.ssl_cert and config.ssl_key:
            certfile = _require_readable_file(config.ssl_cert, "POSTGRES_SSL_CERT")
            keyfile = _require_readable_file(config.ssl_key, "POSTGRES_SSL_KEY")
            ctx.load_cert_chain(certfile=certfile, keyfile=keyfile)
    except DatabaseConnectionError:
        raise
    except (ssl.SSLError, OSError) as exc:
        raise DatabaseConnectionError(
            f"failed to initialize Postgres TLS context ({type(exc).__name__}): {exc}"
        ) from exc

    return ctx


def build_asyncpg_ssl_connect_args(config: PostgresConfig) -> dict[str, Any]:
    """Return extra ``connect_args`` entries for asyncpg TLS / mTLS.

    Empty dict when ``config.ssl_mode`` is ``None`` so existing callers remain
    byte-for-byte identical.
    """
    ssl_value = build_ssl_context(config)
    if ssl_value is None:
        return {}
    return {"ssl": ssl_value}


def parse_postgres_config_from_env() -> PostgresConfig:
    """Build a :class:`PostgresConfig` from ``POSTGRES_*`` env vars.

    Required env vars: ``POSTGRES_USER``, ``POSTGRES_PASSWORD``, ``POSTGRES_DB``.
    All others fall back to safe defaults.

    Raises:
        DatabaseConnectionError: When any required env var is unset, a numeric
            env var cannot be parsed, or ``POSTGRES_SSL_*`` settings are invalid.
    """
    raw_ssl_mode = _optional_env("POSTGRES_SSL_MODE")
    if raw_ssl_mode is not None:
        raw_ssl_mode = raw_ssl_mode.lower()
        if raw_ssl_mode not in _VALID_SSL_MODES:
            raise DatabaseConnectionError(
                f"invalid POSTGRES_SSL_MODE {raw_ssl_mode!r}; "
                "expected disable, require, verify-ca, or verify-full"
            )
    ssl_mode = cast("PostgresSslMode | None", raw_ssl_mode)

    try:
        return PostgresConfig(
            host=os.environ.get("POSTGRES_HOST", "localhost"),
            port=int(os.environ.get("POSTGRES_PORT", "5432")),
            user=os.environ["POSTGRES_USER"],
            password=os.environ["POSTGRES_PASSWORD"],
            database=os.environ["POSTGRES_DB"],
            pool_min_size=int(os.environ.get("POSTGRES_POOL_MIN_SIZE", "2")),
            pool_max_size=int(os.environ.get("POSTGRES_POOL_MAX_SIZE", "10")),
            command_timeout=float(os.environ.get("POSTGRES_COMMAND_TIMEOUT", "30.0")),
            ssl_mode=ssl_mode,
            ssl_root_cert=_optional_env("POSTGRES_SSL_ROOT_CERT"),
            ssl_cert=_optional_env("POSTGRES_SSL_CERT"),
            ssl_key=_optional_env("POSTGRES_SSL_KEY"),
        )
    except KeyError as e:
        raise DatabaseConnectionError(
            f"required postgres env var missing: {e.args[0]}"
        ) from e
    except ValueError as e:
        raise DatabaseConnectionError(f"invalid numeric postgres env var: {e}") from e
