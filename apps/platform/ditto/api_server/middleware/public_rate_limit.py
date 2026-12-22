"""Tiered per-client-IP request limit for unauthenticated / wallet-signed routes.

Defense in depth behind the edge proxy (ditto-subnet#447). Caddy has no rate
limit and Cloudflare is DNS-only, so without this nothing stops one client from
driving upload verification (chain RPC, payment proofs, object storage,
fingerprinting), wallet-signed writes, or uncached public reads straight into
Postgres.

Off unless ``DITTO_PUBLIC_RATE_LIMIT_PER_MINUTE`` or
``DITTO_EXPENSIVE_WRITE_RATE_LIMIT_PER_MINUTE`` is positive; the factory does
not even install the middleware when both are ``0``.

Two independent per-IP token-bucket tiers separate read polling from expensive
mutations:

- **Read tier** (``per_minute``, from ``DITTO_PUBLIC_RATE_LIMIT_PER_MINUTE``):
  uncached ``GET`` / ``HEAD`` (and other non-mutating) requests on limited
  prefixes. This middleware sits inside :class:`PublicCacheMiddleware`, so
  cache hits never spend a client's read budget.
- **Write tier** (``write_per_minute``, from
  ``DITTO_EXPENSIVE_WRITE_RATE_LIMIT_PER_MINUTE``): ``POST`` / ``PUT`` /
  ``PATCH`` / ``DELETE`` requests on limited prefixes (uploads, payment
  verification, signed claims, OAuth flows, device auth, avatar writes). When
  ``write_per_minute`` is ``None`` and ``per_minute > 0``, the write tier
  automatically defaults to ``min(per_minute, max(10, per_minute // 6))`` so
  single-knob callers still get tighter protection on expensive mutations.

Only these unauthenticated / wallet-signed router prefixes are limited; none of
their routes authenticate a validator, screener, operator, or trusted scorer,
so no fleet control-plane caller can be throttled into dropping a lease:

- ``/api/v1/upload/``: pricing, pre-payment check, and tarball upload
  (refusal happens before the multipart body is read).
- ``/api/v1/retrieval/``: miner CLI status polls.
- ``/api/v1/public/``: uncached dashboard read API (cache hits bypass).
- ``/api/v1/cla/``: signed contributor CLA actions.
- ``/api/v1/bounties/``: signed bounty claims and fee confirmations.
- ``/api/v1/coldkey/``: coldkey-signed Ditto OAuth status, start, poll,
  confirm, and unlink endpoints.
- ``/api/v1/readmission/``: readmission payment check and commit.
- ``/api/v1/generator/``: generator competition terms, boards, and submissions
  (excludes ``/api/v1/generator-scorer/``).
- ``/api/v1/model-context/``: CPM terms, boards, and submissions
  (excludes ``/api/v1/model-context-scorer/``).
- ``/api/v1/model-training/``: model-training terms, boards, and submissions
  (excludes ``/api/v1/model-training-scorer/``).
- ``/api/v1/miner-auth/``: device auth, session status/revoke, and OAuth
  callbacks.
- ``/api/v1/miner-avatars`` / ``/api/v1/miner-avatars/``: signed avatar upload
  and clear.
- ``/api/v1/name-claims`` / ``/api/v1/name-claims/``: public claim reads and
  signed handle claims / endorsements / withdrawals.
- ``/api/v1/attestations/``: signed owner-link attestations.
- ``/mcp/oauth/``: public MCP OAuth registration, authorization, and token
  exchange.

Server-side Backroom calls that carry the configured ``admin_api_token`` bearer
(compared in constant time via :func:`secrets.compare_digest`) bypass both
tiers so operator reads of ``/api/v1/public/*`` never trip the per-IP limit.

The client is the ASGI transport peer (``scope["client"][0]``). Behind the
proxy that is already the proxy-appended hop: uvicorn's proxy-headers support
rewrites the peer from ``X-Forwarded-For`` only when the connection comes from
``FORWARDED_ALLOW_IPS`` (default ``127.0.0.1``, where Caddy connects from),
taking the right-most untrusted entry. A forwarding header from any other peer
is ignored, so a caller cannot choose its bucket.

Buckets are per process and in memory. IPv6 is keyed by /64, since one client
can rotate freely through its prefix.
"""

from __future__ import annotations

import math
import secrets
import time
from collections import OrderedDict
from collections.abc import Callable
from ipaddress import IPv6Address, ip_address, ip_network

from starlette.types import ASGIApp, Receive, Scope, Send

from ditto.api_server.middleware.error_envelope import (
    ERROR_CODE_RATE_LIMITED,
    envelope_response,
)
from ditto.metrics import PUBLIC_RATE_LIMITED

# Route prefix -> the closed ``route`` label on the refusal counter. Every
# prefix ends with ``/`` and matches either that prefix or the bare path
# without the trailing slash (e.g. ``POST /api/v1/miner-avatars`` and
# ``POST /api/v1/name-claims``), while never matching hyphenated sibling
# prefixes such as ``/api/v1/generator-scorer/``.
_LIMITED_PREFIXES: dict[str, str] = {
    "/api/v1/upload/": "upload",
    "/api/v1/retrieval/": "retrieval",
    "/api/v1/public/": "public",
    "/api/v1/cla/": "cla",
    "/api/v1/bounties/": "bounties",
    "/api/v1/coldkey/": "coldkey",
    "/api/v1/readmission/": "readmission",
    "/api/v1/generator/": "generator",
    "/api/v1/model-context/": "model_context",
    "/api/v1/model-training/": "model_training",
    "/api/v1/miner-auth/": "miner_auth",
    "/api/v1/miner-avatars/": "miner_avatars",
    "/api/v1/name-claims/": "name_claims",
    "/api/v1/attestations/": "attestations",
    "/mcp/oauth/": "mcp_oauth",
}

_WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

# Backstop on distinct clients held at once. Idle buckets are already dropped
# once full, so this only binds under a flood of distinct addresses; the oldest
# bucket goes first, which at worst hands that client a fresh bucket.
_MAX_CLIENTS = 65_536


def default_write_rate_limit(per_minute: int) -> int:
    """Default write-tier limit derived when only ``per_minute`` is set."""
    if per_minute <= 0:
        return 0
    return min(per_minute, max(10, per_minute // 6))


def _match_route(path: str) -> str | None:
    """Return the closed route label for ``path``, or ``None`` if unlimited."""
    for prefix, label in _LIMITED_PREFIXES.items():
        if path == prefix[:-1] or path.startswith(prefix):
            return label
    return None


def _scope_client_ip(scope: Scope) -> str | None:
    """Return the ASGI transport peer host, matching ``client_ip(request)``."""
    client = scope.get("client")
    if not client:
        return None
    return client[0] or None


def rate_limit_key(address: str | None) -> str:
    """Bucket key for a client address: the address, or its /64 for IPv6."""
    try:
        parsed = ip_address(address or "")
    except ValueError:
        return address or "-"
    if isinstance(parsed, IPv6Address):
        if parsed.ipv4_mapped is not None:
            return str(parsed.ipv4_mapped)
        return str(ip_network(f"{parsed}/64", strict=False))
    return str(parsed)


class TokenBuckets:
    """Per-key token buckets holding one minute of burst, refilled continuously.

    Buckets are kept in least-recently-used order. A bucket untouched for a full
    minute has refilled completely, which is indistinguishable from having no
    bucket, so it is dropped from the front on the next call. Memory therefore
    tracks the clients seen in the last minute, capped at ``max_clients``.
    """

    def __init__(
        self,
        per_minute: int,
        *,
        now: Callable[[], float] = time.monotonic,
        max_clients: int = _MAX_CLIENTS,
    ) -> None:
        if per_minute < 1:
            raise ValueError("per_minute must be positive")
        self._capacity = float(per_minute)
        self._rate = per_minute / 60.0
        self._now = now
        self._max_clients = max_clients
        self._buckets: OrderedDict[str, tuple[float, float]] = OrderedDict()

    def __len__(self) -> int:
        return len(self._buckets)

    def acquire(self, key: str) -> float:
        """Spend one token for ``key``; return ``0`` if admitted, else the wait."""
        now = self._now()
        while self._buckets:
            oldest, (_, touched) = next(iter(self._buckets.items()))
            if now - touched < 60.0 and len(self._buckets) < self._max_clients:
                break
            del self._buckets[oldest]
        tokens, touched = self._buckets.pop(key, (self._capacity, now))
        tokens = min(self._capacity, tokens + (now - touched) * self._rate)
        if tokens < 1.0:
            self._buckets[key] = (tokens, now)
            return (1.0 - tokens) / self._rate
        self._buckets[key] = (tokens - 1.0, now)
        return 0.0


class PublicRateLimitMiddleware:
    """Pure ASGI tiered per-IP rate limiter answering ``429`` + ``Retry-After``."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        per_minute: int = 0,
        write_per_minute: int | None = None,
        admin_token: str | None = None,
        now: Callable[[], float] = time.monotonic,
    ) -> None:
        if per_minute < 0:
            raise ValueError("per_minute must be non-negative")
        if write_per_minute is not None and write_per_minute < 0:
            raise ValueError("write_per_minute must be non-negative")
        self.app = app
        self._read_buckets = (
            TokenBuckets(per_minute, now=now) if per_minute > 0 else None
        )
        resolved_write = (
            default_write_rate_limit(per_minute)
            if write_per_minute is None
            else write_per_minute
        )
        self._write_buckets = (
            TokenBuckets(resolved_write, now=now) if resolved_write > 0 else None
        )
        self._admin_authorization = (
            f"Bearer {admin_token}".encode() if admin_token else None
        )

    def _is_admin(self, scope: Scope) -> bool:
        if self._admin_authorization is None:
            return False
        for name, value in scope.get("headers") or ():
            if name == b"authorization":
                return secrets.compare_digest(value, self._admin_authorization)
        return False

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        route = _match_route(scope["path"])
        if route is None or self._is_admin(scope):
            await self.app(scope, receive, send)
            return
        method = scope["method"].upper()
        buckets = (
            self._write_buckets if method in _WRITE_METHODS else self._read_buckets
        )
        if buckets is None:
            await self.app(scope, receive, send)
            return
        wait = buckets.acquire(rate_limit_key(_scope_client_ip(scope)))
        if wait == 0.0:
            await self.app(scope, receive, send)
            return
        PUBLIC_RATE_LIMITED.labels(route=route).inc()
        response = envelope_response(
            429,
            ERROR_CODE_RATE_LIMITED,
            "too many requests from this client; retry later",
            headers={"Retry-After": str(max(1, math.ceil(wait)))},
        )
        await response(scope, receive, send)
