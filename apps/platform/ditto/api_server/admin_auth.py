"""Admin API authentication, cryptographic actor binding, and IP allowlisting.

Supports three bearer authentication modes for rolling-rollout coexistence:

1. Short-lived actor-bound HMAC-SHA256 signed tokens (``DITTO_ADMIN_SIGNING_KEYS``
   / ``DITTO_ADMIN_SIGNING_KEY``), format:
   ``ditto-admin-v1.<base64url(payload_json)>.<base64url(hmac_sha256_sig)>``
2. Per-operator named bearer credentials (``DITTO_ADMIN_OPERATOR_TOKENS``) with
   optional ISO-8601 expiry timestamps.
3. Legacy shared bearer token (``DITTO_ADMIN_API_TOKEN``), gated by
   ``DITTO_ADMIN_LEGACY_BEARER_ENABLED`` (default ``true``).

Whenever an admin request authenticates with a principal-bound credential
(modes 1 or 2), ``request.state.authenticated_admin_actor`` is set and any
``X-Admin-Actor`` header must match it case-insensitively or the request fails
with HTTP 403. Optional CIDR allowlisting (``DITTO_ADMIN_ALLOWED_CIDRS``) runs
before any credential is accepted.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from ipaddress import IPv4Network, IPv6Address, IPv6Network
from typing import TYPE_CHECKING, Literal, TypeGuard
from uuid import UUID, uuid4

from fastapi import HTTPException, Request

from ditto.api_server.artifact_audit import client_ip
from ditto.api_server.errors import ApiServerConfigError

if TYPE_CHECKING:
    from ditto.api_server.config import ApiServerConfig

logger = logging.getLogger(__name__)

ADMIN_TOKEN_PREFIX = "ditto-admin-v1"
MIN_ADMIN_SECRET_LENGTH = 32
DEFAULT_ADMIN_SIGNED_TOKEN_MAX_TTL_SECONDS = 300
MAX_ADMIN_SIGNED_TOKEN_MAX_TTL_SECONDS = 3600
SIGNED_TOKEN_CLOCK_SKEW_SECONDS = 30
MAX_ADMIN_ACTOR_LENGTH = 120
MAX_SIGNED_TOKEN_PAYLOAD_B64_LENGTH = 2048
# 32-byte SHA-256 HMAC digest encoded as unpadded base64url is always 43 chars.
_HMAC_SHA256_B64URL_LENGTH = 43

_KEY_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")
_B64URL_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_INTERNAL_SIGNING_DOMAIN = b"ditto-admin-internal-signing-v1"

AdminAuthMethod = Literal["signed_token", "operator_token", "legacy_bearer"]


@dataclass(frozen=True)
class AdminOperatorToken:
    """Named per-operator bearer credential with an optional expiry."""

    actor: str
    token: str
    expires_at: datetime | None = None


@dataclass(frozen=True)
class AuthenticatedAdmin:
    """Verified admin credential outcome attached to ``request.state``."""

    actor: str | None
    method: AdminAuthMethod
    key_id: str | None = None


def is_valid_admin_actor(value: object) -> TypeGuard[str]:
    """Return True when ``value`` is a canonical 1..120 printable ASCII actor."""
    if not isinstance(value, str):
        return False
    if value != value.strip() or not 1 <= len(value) <= MAX_ADMIN_ACTOR_LENGTH:
        return False
    return all(0x20 <= ord(ch) <= 0x7E for ch in value)


def is_valid_key_id(value: object) -> TypeGuard[str]:
    """Return True when ``value`` is a valid signing key identifier."""
    return isinstance(value, str) and bool(_KEY_ID_RE.fullmatch(value))


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(segment: str) -> bytes:
    if not segment or not _B64URL_RE.fullmatch(segment):
        raise ValueError("invalid base64url segment")
    padded = segment + ("=" * ((-len(segment)) % 4))
    raw = base64.urlsafe_b64decode(padded.encode("ascii"))
    if _b64url_encode(raw) != segment:
        raise ValueError("non-canonical base64url segment")
    return raw


def parse_admin_signing_keys_from_env() -> dict[str, str]:
    """Parse ``DITTO_ADMIN_SIGNING_KEYS`` and optional ``DITTO_ADMIN_SIGNING_KEY``."""
    keys: dict[str, str] = {}
    raw_keys = os.environ.get("DITTO_ADMIN_SIGNING_KEYS", "").strip()
    if raw_keys:
        try:
            parsed = json.loads(raw_keys)
        except json.JSONDecodeError:
            raise ApiServerConfigError(
                "DITTO_ADMIN_SIGNING_KEYS must be a JSON object mapping key IDs "
                "to secrets"
            ) from None
        if not isinstance(parsed, dict):
            raise ApiServerConfigError(
                "DITTO_ADMIN_SIGNING_KEYS must be a JSON object mapping key IDs "
                "to secrets"
            )
        for kid, secret in parsed.items():
            if not is_valid_key_id(kid):
                raise ApiServerConfigError(
                    "DITTO_ADMIN_SIGNING_KEYS contains an invalid key ID"
                )
            if not isinstance(secret, str) or len(secret) < MIN_ADMIN_SECRET_LENGTH:
                raise ApiServerConfigError(
                    f"DITTO_ADMIN_SIGNING_KEYS entry {kid!r} must be at least "
                    f"{MIN_ADMIN_SECRET_LENGTH} characters"
                )
            keys[kid] = secret

    single_key = os.environ.get("DITTO_ADMIN_SIGNING_KEY") or ""
    if single_key:
        kid = (
            os.environ.get("DITTO_ADMIN_SIGNING_KEY_ID", "primary").strip() or "primary"
        )
        if not is_valid_key_id(kid):
            raise ApiServerConfigError(
                "DITTO_ADMIN_SIGNING_KEY_ID must be 1..64 identifier characters"
            )
        if len(single_key) < MIN_ADMIN_SECRET_LENGTH:
            raise ApiServerConfigError(
                f"DITTO_ADMIN_SIGNING_KEY must be at least "
                f"{MIN_ADMIN_SECRET_LENGTH} characters"
            )
        existing = keys.get(kid)
        if existing is not None and not secrets.compare_digest(existing, single_key):
            raise ApiServerConfigError(
                f"DITTO_ADMIN_SIGNING_KEY conflicts with DITTO_ADMIN_SIGNING_KEYS "
                f"for key ID {kid!r}"
            )
        keys[kid] = single_key

    return keys


def parse_admin_signed_token_max_ttl_from_env() -> int:
    """Parse ``DITTO_ADMIN_SIGNED_TOKEN_MAX_TTL_SECONDS``."""
    raw = os.environ.get(
        "DITTO_ADMIN_SIGNED_TOKEN_MAX_TTL_SECONDS",
        str(DEFAULT_ADMIN_SIGNED_TOKEN_MAX_TTL_SECONDS),
    ).strip()
    try:
        return int(raw)
    except ValueError:
        raise ApiServerConfigError(
            "DITTO_ADMIN_SIGNED_TOKEN_MAX_TTL_SECONDS must be an integer"
        ) from None


def parse_admin_operator_tokens_from_env() -> tuple[AdminOperatorToken, ...]:
    """Parse ``DITTO_ADMIN_OPERATOR_TOKENS`` JSON list of per-operator tokens."""
    raw = os.environ.get("DITTO_ADMIN_OPERATOR_TOKENS", "").strip()
    if not raw:
        return ()
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        raise ApiServerConfigError(
            "DITTO_ADMIN_OPERATOR_TOKENS must be a JSON list of operator token objects"
        ) from None
    if not isinstance(parsed, list):
        raise ApiServerConfigError(
            "DITTO_ADMIN_OPERATOR_TOKENS must be a JSON list of operator token objects"
        )

    entries: list[AdminOperatorToken] = []
    for index, item in enumerate(parsed):
        if not isinstance(item, dict):
            raise ApiServerConfigError(
                f"DITTO_ADMIN_OPERATOR_TOKENS[{index}] must be an object"
            )
        raw_actor = item.get("actor")
        if not isinstance(raw_actor, str):
            raise ApiServerConfigError(
                f"DITTO_ADMIN_OPERATOR_TOKENS[{index}].actor must be a string"
            )
        actor = raw_actor.strip()
        if not is_valid_admin_actor(actor):
            raise ApiServerConfigError(
                f"DITTO_ADMIN_OPERATOR_TOKENS[{index}].actor must be 1..120 "
                "printable ASCII characters"
            )
        token = item.get("token")
        if not isinstance(token, str) or len(token) < MIN_ADMIN_SECRET_LENGTH:
            raise ApiServerConfigError(
                f"DITTO_ADMIN_OPERATOR_TOKENS[{index}].token must be at least "
                f"{MIN_ADMIN_SECRET_LENGTH} characters"
            )
        raw_expires = item.get("expires_at")
        expires_at: datetime | None = None
        if raw_expires is not None:
            if not isinstance(raw_expires, str) or not raw_expires.strip():
                raise ApiServerConfigError(
                    f"DITTO_ADMIN_OPERATOR_TOKENS[{index}].expires_at must be an "
                    "ISO-8601 datetime string"
                )
            try:
                expires_at = datetime.fromisoformat(raw_expires.strip())
            except ValueError:
                raise ApiServerConfigError(
                    f"DITTO_ADMIN_OPERATOR_TOKENS[{index}].expires_at is not a "
                    "valid ISO-8601 datetime"
                ) from None
            if expires_at.tzinfo is None or expires_at.utcoffset() is None:
                raise ApiServerConfigError(
                    f"DITTO_ADMIN_OPERATOR_TOKENS[{index}].expires_at must include "
                    "a timezone offset"
                )
        entries.append(
            AdminOperatorToken(actor=actor, token=token, expires_at=expires_at)
        )
    return tuple(entries)


def parse_admin_allowed_cidrs_from_env() -> tuple[IPv4Network | IPv6Network, ...]:
    """Parse ``DITTO_ADMIN_ALLOWED_CIDRS`` comma-separated IPv4/IPv6 CIDR list."""
    raw = os.environ.get("DITTO_ADMIN_ALLOWED_CIDRS", "").strip()
    if not raw:
        return ()
    networks: list[IPv4Network | IPv6Network] = []
    for part in raw.split(","):
        entry = part.strip()
        if not entry:
            continue
        try:
            networks.append(ipaddress.ip_network(entry, strict=True))
        except ValueError:
            raise ApiServerConfigError(
                f"DITTO_ADMIN_ALLOWED_CIDRS contains an invalid CIDR: {entry!r}"
            ) from None
    return tuple(networks)


def check_admin_auth_config(config: ApiServerConfig) -> None:
    """Validate all admin authentication configuration invariants at boot."""
    if (
        config.admin_api_token is not None
        and len(config.admin_api_token) < MIN_ADMIN_SECRET_LENGTH
    ):
        raise ApiServerConfigError(
            "DITTO_ADMIN_API_TOKEN must be at least "
            f"{MIN_ADMIN_SECRET_LENGTH} characters"
        )
    for kid, secret in config.admin_signing_keys.items():
        if not is_valid_key_id(kid):
            raise ApiServerConfigError(
                "admin signing key ID must be 1..64 identifier characters"
            )
        if not isinstance(secret, str) or len(secret) < MIN_ADMIN_SECRET_LENGTH:
            raise ApiServerConfigError(
                f"admin signing key {kid!r} must be at least "
                f"{MIN_ADMIN_SECRET_LENGTH} characters"
            )
    if (
        not 1
        <= config.admin_signed_token_max_ttl_seconds
        <= MAX_ADMIN_SIGNED_TOKEN_MAX_TTL_SECONDS
    ):
        raise ApiServerConfigError(
            "DITTO_ADMIN_SIGNED_TOKEN_MAX_TTL_SECONDS must be between 1 and "
            f"{MAX_ADMIN_SIGNED_TOKEN_MAX_TTL_SECONDS}"
        )
    if config.admin_signing_keys and config.admin_signed_token_max_ttl_seconds < 60:
        raise ApiServerConfigError(
            "DITTO_ADMIN_SIGNED_TOKEN_MAX_TTL_SECONDS must be at least 60 "
            "when signed admin credentials are configured"
        )
    seen_tokens: list[str] = []
    for index, entry in enumerate(config.admin_operator_tokens):
        if not is_valid_admin_actor(entry.actor):
            raise ApiServerConfigError(
                f"DITTO_ADMIN_OPERATOR_TOKENS[{index}].actor must be 1..120 "
                "printable ASCII characters"
            )
        if (
            not isinstance(entry.token, str)
            or len(entry.token) < MIN_ADMIN_SECRET_LENGTH
        ):
            raise ApiServerConfigError(
                f"DITTO_ADMIN_OPERATOR_TOKENS[{index}].token must be at least "
                f"{MIN_ADMIN_SECRET_LENGTH} characters"
            )
        if entry.expires_at is not None and (
            entry.expires_at.tzinfo is None or entry.expires_at.utcoffset() is None
        ):
            raise ApiServerConfigError(
                f"DITTO_ADMIN_OPERATOR_TOKENS[{index}].expires_at must be "
                "timezone-aware"
            )
        if any(secrets.compare_digest(entry.token, prev) for prev in seen_tokens):
            raise ApiServerConfigError(
                "DITTO_ADMIN_OPERATOR_TOKENS must not contain duplicate tokens"
            )
        seen_tokens.append(entry.token)
    for net in config.admin_allowed_cidrs:
        if not isinstance(net, (IPv4Network, IPv6Network)):
            raise ApiServerConfigError(
                "DITTO_ADMIN_ALLOWED_CIDRS entries must be IPv4 or IPv6 networks"
            )


def admin_auth_configured(config: ApiServerConfig) -> bool:
    """Return True when at least one admin authentication mechanism is enabled."""
    signing_keys = getattr(config, "admin_signing_keys", None) or {}
    operator_tokens = getattr(config, "admin_operator_tokens", ()) or ()
    legacy_enabled = getattr(config, "admin_legacy_bearer_enabled", True)
    api_token = getattr(config, "admin_api_token", None)
    return bool(
        signing_keys or operator_tokens or (legacy_enabled and api_token is not None)
    )


def admin_internal_signing_secret(config: ApiServerConfig) -> str:
    """Return a domain-separated HMAC secret for internal admin tokens.

    Selects material from ``admin_signing_keys`` (``"primary"`` or sorted first key),
    falling back to an enabled ``admin_api_token`` or the first per-operator token so
    batch previews keep working after ``DITTO_ADMIN_API_TOKEN`` is retired.
    """
    signing_keys = getattr(config, "admin_signing_keys", None) or {}
    operator_tokens = getattr(config, "admin_operator_tokens", ()) or ()
    legacy_enabled = getattr(config, "admin_legacy_bearer_enabled", True)
    api_token = getattr(config, "admin_api_token", None)
    raw: str | None = None
    if signing_keys:
        if "primary" in signing_keys:
            raw = signing_keys["primary"]
        else:
            raw = signing_keys[sorted(signing_keys)[0]]
    elif legacy_enabled and api_token is not None:
        raw = api_token
    elif operator_tokens:
        raw = operator_tokens[0].token
    elif api_token is not None:
        raw = api_token
    if raw is None:
        raise HTTPException(status_code=503, detail="admin API is not configured")
    return hmac.new(
        raw.encode("utf-8"), _INTERNAL_SIGNING_DOMAIN, hashlib.sha256
    ).hexdigest()


def mint_signed_admin_token(
    *,
    secret: str,
    key_id: str = "primary",
    actor: str,
    ttl_seconds: int = 60,
    now: int | None = None,
    jti: str | None = None,
) -> str:
    """Mint a ``ditto-admin-v1`` HMAC-SHA256 actor-bound bearer token."""
    if len(secret) < MIN_ADMIN_SECRET_LENGTH:
        raise ValueError(
            "admin signing secret must be at least "
            f"{MIN_ADMIN_SECRET_LENGTH} characters"
        )
    if not is_valid_key_id(key_id):
        raise ValueError("invalid admin signing key ID")
    canonical_actor = actor.strip()
    if not is_valid_admin_actor(canonical_actor):
        raise ValueError("actor must be 1..120 printable ASCII characters")
    if type(ttl_seconds) is not int or ttl_seconds < 1:
        raise ValueError("ttl_seconds must be a positive integer")
    iat = int(datetime.now(UTC).timestamp()) if now is None else now
    exp = iat + ttl_seconds
    token_jti = str(uuid4()) if jti is None else jti
    payload = {
        "v": 1,
        "kid": key_id,
        "sub": canonical_actor,
        "iat": iat,
        "exp": exp,
        "jti": token_jti,
    }
    payload_bytes = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    payload_b64 = _b64url_encode(payload_bytes)
    signing_input = f"{ADMIN_TOKEN_PREFIX}.{payload_b64}".encode("ascii")
    sig_b64 = _b64url_encode(
        hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    )
    return f"{ADMIN_TOKEN_PREFIX}.{payload_b64}.{sig_b64}"


def verify_signed_admin_token(
    token: str,
    *,
    signing_keys: Mapping[str, str],
    max_ttl_seconds: int,
    now: float | None = None,
) -> AuthenticatedAdmin:
    """Strictly verify a ``ditto-admin-v1.<payload>.<sig>`` bearer token."""
    if not signing_keys:
        raise HTTPException(status_code=401, detail="invalid admin bearer token")
    parts = token.split(".")
    if len(parts) != 3:
        raise HTTPException(status_code=401, detail="invalid admin bearer token")
    prefix, payload_b64, sig_b64 = parts
    if (
        prefix != ADMIN_TOKEN_PREFIX
        or not 1 <= len(payload_b64) <= MAX_SIGNED_TOKEN_PAYLOAD_B64_LENGTH
        or len(sig_b64) != _HMAC_SHA256_B64URL_LENGTH
        or not _B64URL_RE.fullmatch(sig_b64)
    ):
        raise HTTPException(status_code=401, detail="invalid admin bearer token")

    try:
        payload_bytes = _b64url_decode(payload_b64)
        payload = json.loads(payload_bytes.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(
            status_code=401, detail="invalid admin bearer token"
        ) from None
    if not isinstance(payload, dict):
        raise HTTPException(status_code=401, detail="invalid admin bearer token")

    kid = payload.get("kid")
    if not is_valid_key_id(kid) or kid not in signing_keys:
        raise HTTPException(status_code=401, detail="invalid admin bearer token")

    secret = signing_keys[kid]
    signing_input = f"{ADMIN_TOKEN_PREFIX}.{payload_b64}".encode("ascii")
    expected_sig_b64 = _b64url_encode(
        hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    )
    if not secrets.compare_digest(expected_sig_b64, sig_b64):
        raise HTTPException(status_code=401, detail="invalid admin bearer token")

    version = payload.get("v")
    if type(version) is not int or version != 1:
        raise HTTPException(status_code=401, detail="invalid admin bearer token")

    sub = payload.get("sub")
    if not is_valid_admin_actor(sub):
        raise HTTPException(status_code=401, detail="invalid admin bearer token")

    iat = payload.get("iat")
    exp = payload.get("exp")
    if type(iat) is not int or type(exp) is not int:
        raise HTTPException(status_code=401, detail="invalid admin bearer token")
    if exp <= iat or (exp - iat) > max_ttl_seconds:
        raise HTTPException(status_code=401, detail="invalid admin bearer token")

    now_ts = datetime.now(UTC).timestamp() if now is None else now
    if iat > now_ts + SIGNED_TOKEN_CLOCK_SKEW_SECONDS:
        raise HTTPException(status_code=401, detail="invalid admin bearer token")
    if now_ts >= exp:
        raise HTTPException(status_code=401, detail="admin signed token expired")

    jti = payload.get("jti")
    if not isinstance(jti, str) or jti != jti.strip() or not 1 <= len(jti) <= 64:
        raise HTTPException(status_code=401, detail="invalid admin bearer token")
    try:
        UUID(jti)
    except ValueError:
        raise HTTPException(
            status_code=401, detail="invalid admin bearer token"
        ) from None

    return AuthenticatedAdmin(actor=sub, method="signed_token", key_id=kid)


def is_client_ip_allowed(
    request: Request,
    allowed_cidrs: Sequence[IPv4Network | IPv6Network],
) -> bool:
    """Return True when ``allowed_cidrs`` is empty or peer IP is in any CIDR."""
    if not allowed_cidrs:
        return True
    raw_ip = client_ip(request)
    if not raw_ip:
        return False
    try:
        addr = ipaddress.ip_address(raw_ip)
    except ValueError:
        return False
    candidates = [addr]
    if isinstance(addr, IPv6Address) and addr.ipv4_mapped is not None:
        candidates.append(addr.ipv4_mapped)
    return any(
        candidate.version == network.version and candidate in network
        for candidate in candidates
        for network in allowed_cidrs
    )


def authenticate_admin_token(
    token: str,
    config: ApiServerConfig,
    *,
    now: datetime | None = None,
    log_legacy_warning: bool = True,
    request_path: str | None = None,
    request_method: str | None = None,
) -> AuthenticatedAdmin:
    """Authenticate a presented admin bearer token against configured modes."""
    if not token.isascii():
        raise HTTPException(status_code=401, detail="invalid admin bearer token")
    now_dt = datetime.now(UTC) if now is None else now
    signing_keys = getattr(config, "admin_signing_keys", None) or {}
    max_ttl_seconds = getattr(
        config,
        "admin_signed_token_max_ttl_seconds",
        DEFAULT_ADMIN_SIGNED_TOKEN_MAX_TTL_SECONDS,
    )
    operator_tokens = getattr(config, "admin_operator_tokens", ()) or ()
    legacy_enabled = getattr(config, "admin_legacy_bearer_enabled", True)
    api_token = getattr(config, "admin_api_token", None)

    if token.startswith(f"{ADMIN_TOKEN_PREFIX}."):
        return verify_signed_admin_token(
            token,
            signing_keys=signing_keys,
            max_ttl_seconds=max_ttl_seconds,
            now=now_dt.timestamp(),
        )

    matched_operator: AdminOperatorToken | None = None
    for entry in operator_tokens:
        if secrets.compare_digest(token, entry.token):
            matched_operator = entry
    if matched_operator is not None:
        if (
            matched_operator.expires_at is not None
            and now_dt >= matched_operator.expires_at
        ):
            raise HTTPException(status_code=401, detail="admin operator token expired")
        return AuthenticatedAdmin(actor=matched_operator.actor, method="operator_token")

    if (
        legacy_enabled
        and api_token is not None
        and secrets.compare_digest(token, api_token)
    ):
        if log_legacy_warning:
            logger.warning(
                "Admin request authenticated via legacy shared bearer token; "
                "migrate caller to signed or per-operator admin credentials",
                extra={"method": request_method, "path": request_path},
            )
        return AuthenticatedAdmin(actor=None, method="legacy_bearer")

    raise HTTPException(status_code=401, detail="invalid admin bearer token")


def is_valid_admin_authorization(
    authorization: str | None,
    config: ApiServerConfig,
) -> bool:
    """Quietly validate an ``Authorization`` header for admission-gate bypass."""
    prefix = "Bearer "
    if (
        not admin_auth_configured(config)
        or authorization is None
        or not authorization.startswith(prefix)
    ):
        return False
    token = authorization[len(prefix) :]
    if not token:
        return False
    try:
        authenticate_admin_token(token, config, log_legacy_warning=False)
    except HTTPException:
        return False
    return True


def authenticate_admin_request(
    request: Request,
    authorization: str | None,
) -> AuthenticatedAdmin:
    """Enforce admin API config, IP allowlist, bearer auth, and actor binding."""
    config: ApiServerConfig = request.app.state.config
    if not admin_auth_configured(config):
        raise HTTPException(status_code=503, detail="admin API is not configured")

    allowed_cidrs = getattr(config, "admin_allowed_cidrs", ()) or ()
    if allowed_cidrs and not is_client_ip_allowed(request, allowed_cidrs):
        raise HTTPException(
            status_code=403, detail="admin API access denied from this IP"
        )

    prefix = "Bearer "
    if authorization is None or not authorization.startswith(prefix):
        raise HTTPException(status_code=401, detail="missing admin bearer token")
    token = authorization[len(prefix) :]
    if not token:
        raise HTTPException(status_code=401, detail="missing admin bearer token")

    authenticated = authenticate_admin_token(
        token,
        config,
        request_path=request.url.path,
        request_method=request.method,
    )
    request.state.authenticated_admin_actor = authenticated.actor
    request.state.admin_auth_method = authenticated.method

    if authenticated.actor is not None:
        header_actor = request.headers.get("x-admin-actor")
        if (
            header_actor is not None
            and header_actor.strip().lower() != authenticated.actor.strip().lower()
        ):
            raise HTTPException(
                status_code=403,
                detail="X-Admin-Actor does not match authenticated admin credential",
            )

    return authenticated


__all__ = [
    "ADMIN_TOKEN_PREFIX",
    "AdminAuthMethod",
    "AdminOperatorToken",
    "AuthenticatedAdmin",
    "DEFAULT_ADMIN_SIGNED_TOKEN_MAX_TTL_SECONDS",
    "MAX_ADMIN_ACTOR_LENGTH",
    "MAX_ADMIN_SIGNED_TOKEN_MAX_TTL_SECONDS",
    "MIN_ADMIN_SECRET_LENGTH",
    "SIGNED_TOKEN_CLOCK_SKEW_SECONDS",
    "admin_auth_configured",
    "admin_internal_signing_secret",
    "authenticate_admin_request",
    "authenticate_admin_token",
    "check_admin_auth_config",
    "is_client_ip_allowed",
    "is_valid_admin_actor",
    "is_valid_admin_authorization",
    "is_valid_key_id",
    "mint_signed_admin_token",
    "parse_admin_allowed_cidrs_from_env",
    "parse_admin_operator_tokens_from_env",
    "parse_admin_signed_token_max_ttl_from_env",
    "parse_admin_signing_keys_from_env",
    "verify_signed_admin_token",
]
