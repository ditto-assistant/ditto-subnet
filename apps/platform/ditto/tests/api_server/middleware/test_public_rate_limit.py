"""PublicRateLimitMiddleware buckets, tiers, client keying, bypass, and route scope."""

from __future__ import annotations

import httpx
import pytest
from fastapi import FastAPI, Request, Response
from prometheus_client import REGISTRY
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from ditto.api_server.middleware.error_envelope import ERROR_CODE_RATE_LIMITED
from ditto.api_server.middleware.public_cache import PublicCacheMiddleware
from ditto.api_server.middleware.public_rate_limit import (
    PublicRateLimitMiddleware,
    TokenBuckets,
    default_write_rate_limit,
    rate_limit_key,
)

_ADMIN_TOKEN = "test-admin-token-for-rate-limit-bypass-32-chars"


class _Clock:
    def __init__(self) -> None:
        self.value = 1000.0

    def __call__(self) -> float:
        return self.value


def _refusals(route: str) -> float:
    return (
        REGISTRY.get_sample_value("ditto_public_rate_limited_total", {"route": route})
        or 0.0
    )


def _build(
    clock: _Clock,
    *,
    per_minute: int = 2,
    write_per_minute: int | None = None,
    admin_token: str | None = None,
    cached: bool = False,
) -> FastAPI:
    app = FastAPI()

    @app.get("/api/v1/upload/eval-pricing")
    async def pricing(request: Request) -> dict:
        return {"client": request.client.host if request.client else None}

    app.state.uploads = 0

    @app.post("/api/v1/upload/agent")
    async def upload(request: Request) -> dict:
        request.app.state.uploads += 1
        return {"bytes": len(await request.body())}

    @app.get("/api/v1/public/cached")
    async def public_cached(response: Response) -> dict:
        response.headers["Cache-Control"] = "public, max-age=60"
        return {}

    @app.get("/api/v1/public/live")
    async def public_live() -> dict:
        return {"ok": True}

    @app.get("/api/v1/retrieval/agent-by-hotkey")
    async def retrieval_agent() -> dict:
        return {"ok": True}

    @app.post("/api/v1/cla/sign")
    async def cla_sign() -> dict:
        return {"ok": True}

    @app.post("/api/v1/bounties/claims")
    async def bounty_claim() -> dict:
        return {"ok": True}

    @app.post("/api/v1/coldkey/ditto-link/start")
    async def coldkey_start() -> dict:
        return {"ok": True}

    @app.post("/api/v1/readmission/check")
    async def readmission_check() -> dict:
        return {"ok": True}

    @app.get("/api/v1/generator/board")
    async def generator_board() -> dict:
        return {"ok": True}

    @app.post("/api/v1/generator/submissions")
    async def generator_submit() -> dict:
        return {"ok": True}

    @app.post("/api/v1/model-context/submissions")
    async def model_context_submit() -> dict:
        return {"ok": True}

    @app.post("/api/v1/model-training/submissions")
    async def model_training_submit() -> dict:
        return {"ok": True}

    @app.post("/api/v1/miner-auth/device")
    async def miner_auth_device() -> dict:
        return {"ok": True}

    @app.post("/api/v1/miner-avatars")
    async def miner_avatar_set() -> dict:
        return {"ok": True}

    @app.post("/api/v1/miner-avatars/clear")
    async def miner_avatar_clear() -> dict:
        return {"ok": True}

    @app.get("/api/v1/name-claims")
    async def name_claims_list() -> dict:
        return {"ok": True}

    @app.post("/api/v1/name-claims")
    async def name_claims_create() -> dict:
        return {"ok": True}

    @app.post("/api/v1/name-claims/claim-1/withdraw")
    async def name_claims_withdraw() -> dict:
        return {"ok": True}

    @app.post("/api/v1/attestations/owner-link")
    async def attestation_owner_link() -> dict:
        return {"ok": True}

    @app.post("/mcp/oauth/token")
    async def mcp_oauth_token() -> dict:
        return {"ok": True}

    @app.get("/api/v1/validator/job")
    async def validator_job() -> dict:
        return {}

    @app.post("/api/v1/screener/nodes/register")
    async def screener_register() -> dict:
        return {}

    @app.get("/api/v1/admin/leaderboard")
    async def admin_leaderboard() -> dict:
        return {}

    @app.post("/api/v1/inference/chat/completions")
    async def inference_chat() -> dict:
        return {}

    @app.post("/api/v1/generator-scorer/results")
    async def generator_scorer_results() -> dict:
        return {}

    @app.post("/api/v1/model-context-scorer/results")
    async def model_context_scorer_results() -> dict:
        return {}

    @app.post("/api/v1/model-training-scorer/results")
    async def model_training_scorer_results() -> dict:
        return {}

    app.add_middleware(
        PublicRateLimitMiddleware,
        per_minute=per_minute,
        write_per_minute=write_per_minute,
        admin_token=admin_token,
        now=clock,
    )
    if cached:
        app.add_middleware(PublicCacheMiddleware, now=clock, disabled=False)
    return app


def _client(app, peer: str = "198.51.100.7") -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=(peer, 40000)),
        base_url="http://test",
    )


class TestTokenBuckets:
    def test_client_count_is_capped(self) -> None:
        buckets = TokenBuckets(1, now=_Clock(), max_clients=3)
        for key in ("a", "b", "c", "d", "e"):
            buckets.acquire(key)
        assert len(buckets) == 3
        # The oldest client was dropped, so it starts over with a full bucket.
        assert buckets.acquire("a") == 0.0

    def test_refills_continuously_with_clock_advance(self) -> None:
        clock = _Clock()
        buckets = TokenBuckets(2, now=clock)
        assert buckets.acquire("client") == 0.0
        assert buckets.acquire("client") == 0.0
        wait = buckets.acquire("client")
        assert wait == pytest.approx(30.0)
        clock.value += 29.0
        assert buckets.acquire("client") > 0.0
        clock.value += 1.0
        assert buckets.acquire("client") == 0.0


class TestDefaultWriteRateLimit:
    @pytest.mark.parametrize(
        ("per_minute", "expected"),
        [
            (0, 0),
            (1, 1),
            (5, 5),
            (10, 10),
            (60, 10),
            (120, 20),
            (300, 50),
        ],
    )
    def test_derives_tighter_write_limit(self, per_minute: int, expected: int) -> None:
        assert default_write_rate_limit(per_minute) == expected


class TestRateLimitKey:
    def test_ipv6_shares_its_slash_64(self) -> None:
        assert (
            rate_limit_key("2001:db8:1:2::1")
            == rate_limit_key("2001:db8:1:2:ffff::9")
            == "2001:db8:1:2::/64"
        )
        assert rate_limit_key("2001:db8:1:3::1") != rate_limit_key("2001:db8:1:2::1")

    def test_ipv4_and_mapped_ipv4_key_per_address(self) -> None:
        assert rate_limit_key("203.0.113.5") == "203.0.113.5"
        assert rate_limit_key("::ffff:203.0.113.5") == "203.0.113.5"

    def test_non_ip_peer_is_its_own_key(self) -> None:
        assert rate_limit_key("testclient") == "testclient"
        assert rate_limit_key(None) == "-"


class TestPublicRateLimitMiddleware:
    async def test_public_cache_hits_do_not_spend_the_budget(self) -> None:
        async with _client(_build(_Clock(), per_minute=1, cached=True)) as client:
            for _ in range(5):
                response = await client.get("/api/v1/public/cached")
                assert response.status_code == 200
            # A cache-busting query string reaches the database, so it counts.
            busted = await client.get("/api/v1/public/cached?bust=1")
            assert busted.status_code == 429

    async def test_429_envelope_retry_after_refill_and_counter(self) -> None:
        clock = _Clock()
        app = _build(clock, per_minute=2, write_per_minute=1)
        before = _refusals("upload")
        async with _client(app) as client:
            ok = await client.post("/api/v1/upload/agent", content=b"abc")
            assert ok.status_code == 200
            assert app.state.uploads == 1

            refused = await client.post("/api/v1/upload/agent", content=b"def")
            assert refused.status_code == 429
            assert app.state.uploads == 1  # Refused before handler ran.
            body = refused.json()
            assert body["error_code"] == ERROR_CODE_RATE_LIMITED
            assert int(refused.headers["Retry-After"]) == 60
            assert _refusals("upload") == before + 1

            # Refill after 60s admits the next upload.
            clock.value += 60.0
            admitted = await client.post("/api/v1/upload/agent", content=b"ghi")
            assert admitted.status_code == 200
            assert app.state.uploads == 2

    async def test_read_and_write_tiers_are_isolated(self) -> None:
        clock = _Clock()
        app = _build(clock, per_minute=3, write_per_minute=1)
        async with _client(app) as client:
            # Exhaust the write tier.
            assert (
                await client.post("/api/v1/upload/agent", content=b"1")
            ).status_code == 200
            assert (
                await client.post("/api/v1/upload/agent", content=b"2")
            ).status_code == 429

            # Reads still have their entire 3-request budget untouched.
            for _ in range(3):
                assert (
                    await client.get("/api/v1/upload/eval-pricing")
                ).status_code == 200
            assert (await client.get("/api/v1/upload/eval-pricing")).status_code == 429

        # Reverse order: exhausting reads does not touch writes.
        app2 = _build(_Clock(), per_minute=1, write_per_minute=2)
        async with _client(app2) as client:
            assert (await client.get("/api/v1/public/live")).status_code == 200
            assert (await client.get("/api/v1/public/live")).status_code == 429
            assert (
                await client.post("/api/v1/upload/agent", content=b"1")
            ).status_code == 200
            assert (
                await client.post("/api/v1/upload/agent", content=b"2")
            ).status_code == 200
            assert (
                await client.post("/api/v1/upload/agent", content=b"3")
            ).status_code == 429

    async def test_write_tier_defaults_tighter_than_read_tier(self) -> None:
        clock = _Clock()
        # per_minute=60 -> derived write_per_minute=10
        app = _build(clock, per_minute=60, write_per_minute=None)
        async with _client(app) as client:
            for _ in range(10):
                assert (
                    await client.post("/api/v1/readmission/check")
                ).status_code == 200
            assert (await client.post("/api/v1/readmission/check")).status_code == 429
            # Read tier still admits well past 10.
            for _ in range(25):
                assert (await client.get("/api/v1/public/live")).status_code == 200

    async def test_single_tier_mode_limits_only_enabled_tier(self) -> None:
        # Write-only limiter leaves reads unlimited.
        write_only = _build(_Clock(), per_minute=0, write_per_minute=1)
        async with _client(write_only) as client:
            for _ in range(5):
                assert (await client.get("/api/v1/public/live")).status_code == 200
            assert (await client.post("/api/v1/readmission/check")).status_code == 200
            assert (await client.post("/api/v1/readmission/check")).status_code == 429

        # Read-only limiter (write_per_minute=0 explicit) leaves writes unlimited.
        read_only = _build(_Clock(), per_minute=1, write_per_minute=0)
        async with _client(read_only) as client:
            assert (await client.get("/api/v1/public/live")).status_code == 200
            assert (await client.get("/api/v1/public/live")).status_code == 429
            for _ in range(5):
                assert (
                    await client.post("/api/v1/readmission/check")
                ).status_code == 200

    async def test_admin_bearer_bypasses_both_tiers_and_wrong_bearer_does_not(
        self,
    ) -> None:
        app = _build(
            _Clock(),
            per_minute=1,
            write_per_minute=1,
            admin_token=_ADMIN_TOKEN,
        )
        valid_headers = {"Authorization": f"Bearer {_ADMIN_TOKEN}"}
        wrong_headers = {"Authorization": "Bearer wrong-admin-token-value-1234567890"}
        async with _client(app) as client:
            # Valid admin bearer never trips either tier.
            for _ in range(4):
                assert (
                    await client.get("/api/v1/public/live", headers=valid_headers)
                ).status_code == 200
                assert (
                    await client.post("/api/v1/upload/agent", headers=valid_headers)
                ).status_code == 200

            # Wrong bearer is still rate-limited on both tiers.
            assert (
                await client.get("/api/v1/public/live", headers=wrong_headers)
            ).status_code == 200
            assert (
                await client.get("/api/v1/public/live", headers=wrong_headers)
            ).status_code == 429
            assert (
                await client.post("/api/v1/upload/agent", headers=wrong_headers)
            ).status_code == 200
            assert (
                await client.post("/api/v1/upload/agent", headers=wrong_headers)
            ).status_code == 429

    @pytest.mark.parametrize(
        ("method", "path", "route_label"),
        [
            ("POST", "/api/v1/readmission/check", "readmission"),
            ("GET", "/api/v1/generator/board", "generator"),
            ("POST", "/api/v1/generator/submissions", "generator"),
            ("POST", "/api/v1/model-context/submissions", "model_context"),
            ("POST", "/api/v1/model-training/submissions", "model_training"),
            ("POST", "/api/v1/miner-auth/device", "miner_auth"),
            ("POST", "/api/v1/miner-avatars", "miner_avatars"),
            ("POST", "/api/v1/miner-avatars/clear", "miner_avatars"),
            ("GET", "/api/v1/name-claims", "name_claims"),
            ("POST", "/api/v1/name-claims", "name_claims"),
            ("POST", "/api/v1/name-claims/claim-1/withdraw", "name_claims"),
            ("POST", "/api/v1/attestations/owner-link", "attestations"),
            ("POST", "/mcp/oauth/token", "mcp_oauth"),
            ("POST", "/api/v1/cla/sign", "cla"),
            ("POST", "/api/v1/bounties/claims", "bounties"),
            ("POST", "/api/v1/coldkey/ditto-link/start", "coldkey"),
            ("GET", "/api/v1/retrieval/agent-by-hotkey", "retrieval"),
        ],
    )
    async def test_newly_added_and_existing_expensive_prefixes_are_limited(
        self, method: str, path: str, route_label: str
    ) -> None:
        app = _build(_Clock(), per_minute=1, write_per_minute=1)
        before = _refusals(route_label)
        async with _client(app) as client:
            first = await client.request(method, path)
            second = await client.request(method, path)
        assert first.status_code == 200
        assert second.status_code == 429
        assert second.json()["error_code"] == ERROR_CODE_RATE_LIMITED
        assert _refusals(route_label) == before + 1

    @pytest.mark.parametrize(
        ("method", "path"),
        [
            ("GET", "/api/v1/validator/job"),
            ("POST", "/api/v1/screener/nodes/register"),
            ("GET", "/api/v1/admin/leaderboard"),
            ("POST", "/api/v1/inference/chat/completions"),
            ("POST", "/api/v1/generator-scorer/results"),
            ("POST", "/api/v1/model-context-scorer/results"),
            ("POST", "/api/v1/model-training-scorer/results"),
        ],
    )
    async def test_authenticated_control_plane_and_scorer_routes_are_unlimited(
        self, method: str, path: str
    ) -> None:
        app = _build(_Clock(), per_minute=1, write_per_minute=1)
        async with _client(app) as client:
            for _ in range(5):
                assert (await client.request(method, path)).status_code == 200

    async def test_non_http_asgi_scope_passes_through(self) -> None:
        seen: list[str] = []

        async def inner(scope, _receive, _send) -> None:
            seen.append(scope["type"])

        mw = PublicRateLimitMiddleware(inner, per_minute=1)

        async def noop_receive():
            return {"type": "lifespan.startup"}

        async def noop_send(message):
            pass

        await mw({"type": "lifespan"}, noop_receive, noop_send)
        assert seen == ["lifespan"]


class TestForwardedClient:
    """The limiter keys on the peer as uvicorn's proxy-headers support leaves it."""

    @staticmethod
    def _behind_uvicorn(peer: str) -> httpx.AsyncClient:
        app = ProxyHeadersMiddleware(
            _build(_Clock(), per_minute=1),  # type: ignore[arg-type]
            trusted_hosts="127.0.0.1",
        )
        return _client(app, peer)

    async def test_trusted_proxy_uses_right_most_untrusted_forwarded_for(self) -> None:
        async with self._behind_uvicorn("127.0.0.1") as client:
            first = await client.get(
                "/api/v1/upload/eval-pricing",
                headers={"X-Forwarded-For": "203.0.113.1, 198.51.100.10"},
            )
            assert first.status_code == 200
            assert first.json()["client"] == "198.51.100.10"

            # Changing the spoofed left-most entry does not escape the bucket
            # for 198.51.100.10 (the hop appended by the trusted proxy).
            spoofed_left = await client.get(
                "/api/v1/upload/eval-pricing",
                headers={"X-Forwarded-For": "203.0.113.99, 198.51.100.10"},
            )
            assert spoofed_left.status_code == 429

            # A distinct real client behind the same trusted proxy has its own bucket.
            other_client = await client.get(
                "/api/v1/upload/eval-pricing",
                headers={"X-Forwarded-For": "203.0.113.99, 198.51.100.11"},
            )
            assert other_client.status_code == 200
            assert other_client.json()["client"] == "198.51.100.11"

    async def test_untrusted_peer_cannot_spoof_forwarded_for(self) -> None:
        async with self._behind_uvicorn("198.51.100.42") as client:
            first = await client.get(
                "/api/v1/upload/eval-pricing",
                headers={"X-Forwarded-For": "203.0.113.1"},
            )
            assert first.status_code == 200
            assert first.json()["client"] == "198.51.100.42"

            # Rotating X-Forwarded-For from an untrusted peer still hits the
            # same transport peer bucket.
            second = await client.get(
                "/api/v1/upload/eval-pricing",
                headers={"X-Forwarded-For": "203.0.113.2"},
            )
            assert second.status_code == 429
