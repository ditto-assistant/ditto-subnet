"""Unit tests for :mod:`ditto.api_server.factory`."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from fastapi import FastAPI
from fastapi.routing import iter_route_contexts

from ditto.api_server import create_api_server
from ditto.api_server.errors import ApiServerConfigError, ApiServerLifespanError
from ditto.api_server.factory import (
    BountyDeadlineSweeper,
    CompetitionImprovementJob,
    CopyHoldCourt,
    GeneratorRoundLoop,
    LedgerPinLoop,
    OutageVoidSweeper,
    SourceEmissionCollector,
    UnreleasedCopySentinel,
    ValidatorNonceJanitor,
)
from ditto.api_server.middleware import (
    PublicCacheMiddleware,
    PublicRateLimitMiddleware,
    PublicReadAdmissionMiddleware,
    RequestIDMiddleware,
)
from ditto.api_server.middleware.error_envelope import ERROR_CODE_RATE_LIMITED
from ditto.api_server.treasury_ledger import TreasuryLedgerSampler
from ditto.api_server.treasury_manual_loop import TreasuryManualLoop
from ditto.tests.api_server.conftest import make_api_server_config


class TestCreateApiServer:
    """Sanity-checks the wiring."""

    def test_returns_fastapi_instance(self):
        app = create_api_server(make_api_server_config())
        assert isinstance(app, FastAPI)

    def test_state_carries_config(self):
        config = make_api_server_config()
        app = create_api_server(config)
        assert app.state.config is config
        assert app.state.commit_hash == "test-commit"

    def test_middleware_order_request_id_outermost(self):
        """Starlette inserts each middleware at position 0, so the LAST
        ``add_middleware`` call ends up outermost. RequestIDMiddleware
        must be outermost or future auth that short-circuits with 401
        before ``call_next`` would skip request-id setup entirely."""
        app = create_api_server(make_api_server_config())
        classes = [m.cls for m in app.user_middleware]
        assert classes[0] is RequestIDMiddleware

    def test_public_rate_limit_is_absent_by_default(self):
        app = create_api_server(make_api_server_config())
        classes = [m.cls for m in app.user_middleware]
        assert PublicRateLimitMiddleware not in classes

    def test_public_rate_limit_sits_inside_the_public_cache(self):
        """Cache hits must not spend a client's budget, so the limiter has to be
        inner to (listed after) PublicCacheMiddleware."""
        app = create_api_server(make_api_server_config(public_rate_limit_per_minute=5))
        classes = [m.cls for m in app.user_middleware]
        assert classes.index(PublicRateLimitMiddleware) > classes.index(
            PublicCacheMiddleware
        )

    def test_expensive_write_rate_limit_alone_installs_middleware(self):
        app = create_api_server(
            make_api_server_config(expensive_write_rate_limit_per_minute=10)
        )
        classes = [m.cls for m in app.user_middleware]
        index = classes.index(PublicRateLimitMiddleware)
        assert index > classes.index(PublicCacheMiddleware)
        options = app.user_middleware[index].kwargs
        assert options["per_minute"] == 0
        assert options["write_per_minute"] == 10

    async def test_public_rate_limit_passes_admin_bearer_bypass(self):
        token = "test-admin-token-for-factory-bypass-32-chars"
        app = create_api_server(
            make_api_server_config(
                public_rate_limit_per_minute=1,
                expensive_write_rate_limit_per_minute=1,
                admin_api_token=token,
            )
        )
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
            headers = {"Authorization": f"Bearer {token}"}
            for _ in range(3):
                assert (
                    await c.post("/api/v1/upload/check", json={}, headers=headers)
                ).status_code != 429
            await c.post("/api/v1/upload/check", json={})
            refused = await c.post("/api/v1/upload/check", json={})
        assert refused.status_code == 429
        assert refused.json()["error_code"] == ERROR_CODE_RATE_LIMITED

    def test_public_read_admission_is_on_by_default_inside_both_guards(self):
        """SN-531: anonymous reads are gated by default. Cache hits and reads the
        per-client limit refuses must never take a slot, so the gate is inner to
        both PublicCacheMiddleware and PublicRateLimitMiddleware."""
        app = create_api_server(make_api_server_config(public_rate_limit_per_minute=5))
        classes = [m.cls for m in app.user_middleware]
        gate = classes.index(PublicReadAdmissionMiddleware)
        assert gate > classes.index(PublicCacheMiddleware)
        assert gate > classes.index(PublicRateLimitMiddleware)
        options = app.user_middleware[gate].kwargs
        admission = options["admission"]
        assert admission is app.state.public_read_admission
        # Test config pool is the code default (10): held to half of it, and
        # the controller's lane to an eighth.
        assert admission.snapshot().limit == 5
        assert admission.snapshot().queue_timeout_seconds == 2.0
        assert options["control_plane"].snapshot().limit == 1

    def test_public_read_admission_can_be_disabled(self):
        app = create_api_server(make_api_server_config(public_read_max_in_flight=0))
        classes = [m.cls for m in app.user_middleware]
        assert PublicReadAdmissionMiddleware not in classes
        assert app.state.public_read_admission is None

    async def test_public_rate_limit_spares_authenticated_routes(self):
        app = create_api_server(make_api_server_config(public_rate_limit_per_minute=1))
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
            for method, path in (
                ("POST", "/api/v1/validator/job"),
                ("POST", "/api/v1/screener/nodes/register"),
                ("GET", "/api/v1/admin/leaderboard"),
            ):
                for _ in range(3):
                    assert (await c.request(method, path)).status_code != 429
            await c.post("/api/v1/upload/check", json={})
            refused = await c.post("/api/v1/upload/check", json={})
        assert refused.status_code == 429
        assert refused.json()["error_code"] == ERROR_CODE_RATE_LIMITED

    def test_no_middleware_poses_as_an_auth_gate(self):
        """Auth is enforced per endpoint. A no-op stack entry named for auth
        (the former AuthPassThroughMiddleware) would only mislead a reader
        into thinking requests are authenticated before routing."""
        app = create_api_server(make_api_server_config())
        names = [m.cls.__name__ for m in app.user_middleware]
        assert not [name for name in names if "auth" in name.lower()], names

    def test_redoc_disabled(self):
        app = create_api_server(make_api_server_config())
        assert app.redoc_url is None
        assert app.docs_url == "/api/docs"
        assert app.openapi_url == "/openapi.json"

    def test_health_and_metrics_excluded_from_schema(self):
        app = create_api_server(make_api_server_config())
        schema = app.openapi()
        # Ops routes have include_in_schema=False so they should not appear.
        assert "/health" not in schema["paths"]
        assert "/metrics" not in schema["paths"]

    def test_health_and_metrics_routes_registered(self):
        app = create_api_server(make_api_server_config())
        paths = {route.path for route in iter_route_contexts(app.routes)}
        assert "/health" in paths
        assert "/metrics" in paths

    def test_operator_reason_fields_have_no_upper_bound(self):
        """Detailed audit evidence must survive every API validation surface."""

        app = create_api_server(make_api_server_config())
        schema = app.openapi()
        bounded: list[str] = []

        def visit(node: object, path: str) -> None:
            if isinstance(node, dict):
                properties = node.get("properties")
                if isinstance(properties, dict):
                    reason = properties.get("reason")
                    if isinstance(reason, dict) and "maxLength" in reason:
                        bounded.append(f"{path}.reason={reason['maxLength']}")
                for key, value in node.items():
                    visit(value, f"{path}.{key}")
            elif isinstance(node, list):
                for index, value in enumerate(node):
                    visit(value, f"{path}[{index}]")

        visit(schema, "openapi")
        # Receipt selectors and exact manual custody envelopes carry bounded
        # transport annotations, not extensive source/policy review evidence.
        # An edge node's leave note is node-supplied edge/v1 wire text, not
        # operator evidence.
        assert bounded == [
            "openapi.paths./api/v1/edge/nodes/me/leave.post.requestBody.content"
            ".application/json.schema.reason=200",
            "openapi.components.schemas.ManualBatchRequest.reason=240",
            "openapi.components.schemas.ManualPreviewInput.reason=240",
            "openapi.components.schemas.ManualRequest.reason=240",
            "openapi.components.schemas.TreasuryReceiptSelector.reason=240",
        ]


class TestLifespanFailureCleanup:
    """``AsyncExitStack`` must dispose the engine if chain open fails."""

    async def test_engine_disposed_when_chain_open_raises(self):
        """Regression net for the ordering in ``_make_lifespan``: the
        engine must be registered as a stack callback BEFORE the chain
        client enters, so a chain-open failure unwinds the engine cleanly
        instead of leaking pooled Postgres connections."""
        engine = MagicMock()
        engine.dispose = AsyncMock()

        # The chain client's ``__aenter__`` raises during lifespan startup.
        chain_ctx = MagicMock()
        chain_ctx.__aenter__ = AsyncMock(side_effect=RuntimeError("pylon down"))
        chain_ctx.__aexit__ = AsyncMock(return_value=False)

        with (
            patch("ditto.api_server.factory.create_db_engine", return_value=engine),
            patch(
                "ditto.api_server.factory.create_session_maker",
                return_value=MagicMock(),
            ),
            patch(
                "ditto.api_server.factory.create_chain_client",
                return_value=chain_ctx,
            ),
        ):
            app = create_api_server(make_api_server_config())
            with pytest.raises(ApiServerLifespanError, match="pylon down"):
                async with app.router.lifespan_context(app):
                    pass

        engine.dispose.assert_awaited_once()


class TestRouteDiscoveryIsSingleton:
    """Only the platform role may run the provider-route discovery loop.

    ``ProviderRouteRefresher.refresh`` upserts ``InferenceRoutingPolicy`` and
    ``InferenceProviderRoute`` rows by hand -- ``session.get`` then
    ``session.add`` -- with no ON CONFLICT, no row lock and no savepoint, all
    inside one transaction per model. Two processes running it against the one
    shared database collide on the primary key, and because the insert shares
    that transaction the whole model's refresh cycle is discarded; the loop's
    handler logs only the exception type, so it degrades silently.

    The relay does not need it: route selection reads Postgres per request
    under ``FOR UPDATE``, so there is no in-memory route cache to keep warm.
    """

    @staticmethod
    async def _refresher_for_role(
        role: str | None,
        monkeypatch,
        *,
        capacity_event_janitor: MagicMock | None = None,
    ) -> tuple[MagicMock, SimpleNamespace]:
        if role is None:
            monkeypatch.delenv("DITTO_ROLE", raising=False)
        else:
            monkeypatch.setenv("DITTO_ROLE", role)

        refresher = MagicMock()
        refresher.start = AsyncMock()
        refresher.aclose = AsyncMock()
        if capacity_event_janitor is None:
            capacity_event_janitor = MagicMock()
            capacity_event_janitor.start = AsyncMock()
            capacity_event_janitor.aclose = AsyncMock()
        engine = MagicMock()
        engine.dispose = AsyncMock()
        chain_ctx = MagicMock()
        chain_ctx.__aenter__ = AsyncMock(return_value=MagicMock())
        chain_ctx.__aexit__ = AsyncMock(return_value=False)
        storage_ctx = MagicMock()
        storage_ctx.__aenter__ = AsyncMock(return_value=MagicMock())
        storage_ctx.__aexit__ = AsyncMock(return_value=False)
        closeable = MagicMock()
        closeable.aclose = AsyncMock()

        with (
            patch("ditto.api_server.factory.create_db_engine", return_value=engine),
            patch(
                "ditto.api_server.factory.create_session_maker",
                return_value=MagicMock(),
            ),
            patch(
                "ditto.api_server.factory.create_chain_client", return_value=chain_ctx
            ),
            patch(
                "ditto.api_server.factory.create_price_oracle", return_value=closeable
            ),
            patch("ditto.api_server.factory.create_payment_verifier"),
            patch(
                "ditto.api_server.factory.create_storage_client",
                return_value=storage_ctx,
            ),
            patch("ditto.api_server.factory.create_embedder", return_value=closeable),
            patch("ditto.api_server.factory.create_generator", return_value=closeable),
            patch(
                "ditto.api_server.factory.ProviderRouteRefresher",
                return_value=refresher,
            ),
            patch(
                "ditto.api_server.factory.ScreenerCapacityEventJanitor",
                return_value=capacity_event_janitor,
            ),
        ):
            app = create_api_server(make_api_server_config())
            app.state.validator_names.start = AsyncMock()
            app.state.validator_names.hydrate = AsyncMock()
            app.state.validator_names.aclose = AsyncMock()
            async with app.router.lifespan_context(app):
                # Opened by a public GitHub lookup; shutdown must close it.
                github_pool = app.state.github_link._public_client()
                sweeper = app.state.bounty_deadline_sweeper
                sweeping = sweeper._task is not None
                outage_sweeper = app.state.outage_void_sweeper
                outage_sweeping = outage_sweeper._task is not None
                validator_names = app.state.validator_names
        return refresher, SimpleNamespace(
            github_pool=github_pool,
            bounty_sweeping=sweeping,
            bounty_sweeper_closed=sweeper._task is None,
            outage_sweeping=outage_sweeping,
            outage_sweeper_closed=outage_sweeper._task is None,
            validator_names=validator_names,
        )

    @pytest.mark.parametrize(
        "role,expected", [("relay", False), ("platform", True), (None, True)]
    )
    async def test_only_platform_role_starts_capacity_event_retention(
        self, monkeypatch, role: str | None, expected: bool
    ) -> None:
        janitor = MagicMock()
        janitor.start = AsyncMock()
        janitor.aclose = AsyncMock()
        await self._refresher_for_role(
            role, monkeypatch, capacity_event_janitor=janitor
        )
        if expected:
            janitor.start.assert_awaited_once()
        else:
            janitor.start.assert_not_awaited()
        # Registered for cleanup on every role, so shutdown stays symmetric.
        janitor.aclose.assert_awaited_once()

    @pytest.mark.parametrize("role,sweeps", [("relay", False), ("platform", True)])
    async def test_only_platform_sweeps_bounty_deadlines(
        self, monkeypatch, role, sweeps
    ):
        *_, evidence = await self._refresher_for_role(role, monkeypatch)
        assert evidence.bounty_sweeping is sweeps
        assert evidence.bounty_sweeper_closed

    @pytest.mark.parametrize(
        "role,sweeps", [("relay", False), ("platform", True), (None, True)]
    )
    async def test_only_platform_role_starts_the_outage_void_sweep(
        self, monkeypatch, role, sweeps
    ):
        *_, evidence = await self._refresher_for_role(role, monkeypatch)
        assert evidence.outage_sweeping is sweeps
        # Registered for cleanup on every role, so shutdown stays symmetric.
        assert evidence.outage_sweeper_closed

    @pytest.mark.parametrize("role", ["relay", "platform"])
    async def test_shutdown_closes_the_github_lookup_pool(self, monkeypatch, role):
        *_, evidence = await self._refresher_for_role(role, monkeypatch)
        assert evidence.github_pool.is_closed

    async def test_shutdown_closes_bounty_credits_http_client(
        self, monkeypatch
    ) -> None:
        from ditto.api_server.bounty_credits import DittoBountyCreditsConfig

        monkeypatch.setenv("DITTO_ROLE", "platform")
        refresher = MagicMock()
        refresher.start = AsyncMock()
        refresher.aclose = AsyncMock()
        capacity_event_janitor = MagicMock()
        capacity_event_janitor.start = AsyncMock()
        capacity_event_janitor.aclose = AsyncMock()
        engine = MagicMock()
        engine.dispose = AsyncMock()
        chain_ctx = MagicMock()
        chain_ctx.__aenter__ = AsyncMock(return_value=MagicMock())
        chain_ctx.__aexit__ = AsyncMock(return_value=False)
        storage_ctx = MagicMock()
        storage_ctx.__aenter__ = AsyncMock(return_value=MagicMock())
        storage_ctx.__aexit__ = AsyncMock(return_value=False)
        closeable = MagicMock()
        closeable.aclose = AsyncMock()

        with (
            patch("ditto.api_server.factory.create_db_engine", return_value=engine),
            patch(
                "ditto.api_server.factory.create_session_maker",
                return_value=MagicMock(),
            ),
            patch(
                "ditto.api_server.factory.create_chain_client", return_value=chain_ctx
            ),
            patch(
                "ditto.api_server.factory.create_price_oracle", return_value=closeable
            ),
            patch("ditto.api_server.factory.create_payment_verifier"),
            patch(
                "ditto.api_server.factory.create_storage_client",
                return_value=storage_ctx,
            ),
            patch("ditto.api_server.factory.create_embedder", return_value=closeable),
            patch("ditto.api_server.factory.create_generator", return_value=closeable),
            patch(
                "ditto.api_server.factory.ProviderRouteRefresher",
                return_value=refresher,
            ),
            patch(
                "ditto.api_server.factory.ScreenerCapacityEventJanitor",
                return_value=capacity_event_janitor,
            ),
        ):
            app = create_api_server(
                make_api_server_config(
                    bounty_live_funding_enabled=True,
                    bounty_credits=DittoBountyCreditsConfig(
                        enabled=True,
                        grant_url="https://api.heyditto.ai/v1/credits/grants",
                        api_token="synthetic-token",
                    ),
                )
            )
            app.state.validator_names.start = AsyncMock()
            app.state.validator_names.hydrate = AsyncMock()
            app.state.validator_names.aclose = AsyncMock()
            credits_executor = app.state.bounty_transfer_executor.for_mode(
                simulated=False, asset="ditto_credits"
            )
            assert credits_executor._client.is_closed is False
            async with app.router.lifespan_context(app):
                assert credits_executor._client.is_closed is False
            assert credits_executor._client.is_closed is True

    async def test_relay_does_not_start_route_discovery(self, monkeypatch):
        refresher, _observed = await self._refresher_for_role("relay", monkeypatch)
        refresher.start.assert_not_awaited()
        # Still constructed and still registered for cleanup, so shutdown is
        # symmetric with the platform role.
        refresher.aclose.assert_awaited_once()

    @staticmethod
    def _singleton_loop_starts(monkeypatch) -> dict[str, AsyncMock]:
        """Replace each singleton loop's ``start`` so a test can count them."""
        starts: dict[str, AsyncMock] = {}
        for loop in (
            ValidatorNonceJanitor,
            BountyDeadlineSweeper,
            OutageVoidSweeper,
            CopyHoldCourt,
            UnreleasedCopySentinel,
            CompetitionImprovementJob,
            LedgerPinLoop,
            GeneratorRoundLoop,
            SourceEmissionCollector,
            TreasuryLedgerSampler,
            TreasuryManualLoop,
        ):
            starts[loop.__name__] = AsyncMock()
            monkeypatch.setattr(loop, "start", starts[loop.__name__])
        return starts

    async def test_primary_starts_every_singleton_loop(self, monkeypatch) -> None:
        monkeypatch.setenv("DITTO_PLATFORM_BACKGROUND_TASKS", "true")
        loops = self._singleton_loop_starts(monkeypatch)
        await self._refresher_for_role("platform", monkeypatch)
        for name, start in loops.items():
            assert start.await_count == 1, name

    async def test_standby_keeps_platform_access_without_singleton_loops(
        self, monkeypatch
    ) -> None:
        monkeypatch.setenv("DITTO_PLATFORM_BACKGROUND_TASKS", "false")
        janitor = MagicMock()
        janitor.start = AsyncMock()
        janitor.aclose = AsyncMock()
        loops = self._singleton_loop_starts(monkeypatch)
        refresher, observed = await self._refresher_for_role(
            "platform", monkeypatch, capacity_event_janitor=janitor
        )
        refresher.start.assert_not_awaited()
        janitor.start.assert_not_awaited()
        refresher.aclose.assert_awaited_once()
        janitor.aclose.assert_awaited_once()
        for name, start in loops.items():
            assert not start.await_count, name
        observed.validator_names.hydrate.assert_awaited_once()
        observed.validator_names.start.assert_not_awaited()

        # The standby is an identical HTTP server, including admin routes.
        app = create_api_server(make_api_server_config())
        assert any(
            route.path == "/api/v1/upload/agent"
            for route in iter_route_contexts(app.routes)
        )

    @pytest.mark.parametrize("role", [None, "platform"])
    async def test_platform_role_still_starts_route_discovery(
        self, monkeypatch, role: str | None
    ):
        refresher, _observed = await self._refresher_for_role(role, monkeypatch)
        refresher.start.assert_awaited_once()


class TestProcessRole:
    """``DITTO_ROLE=relay`` serves the inference plane and nothing else.

    The relay exists to get the inference hot path off the event loop that
    ingests validator heartbeats, because proxy load delaying that ingest is
    what lets the platform force-expire live leases and destroy in-flight runs.
    It is the same codebase deployed twice, so these tests pin the only thing
    that actually differs between the two roles: the mounted surface.
    """

    @staticmethod
    def _paths(app: FastAPI) -> set[str]:
        return {route.path or "" for route in iter_route_contexts(app.routes)}

    def test_relay_serves_inference_health_and_metrics_only(self, monkeypatch):
        monkeypatch.setenv("DITTO_ROLE", "relay")
        paths = self._paths(create_api_server(make_api_server_config()))
        assert "/api/v1/inference/chat/completions" in paths
        assert "/api/v1/inference/embeddings" in paths
        assert "/api/v1/inference/exchange" in paths
        assert "/health" in paths
        assert "/metrics" in paths

    def test_relay_does_not_mount_the_platform_surface(self, monkeypatch):
        """A relay host must not serve uploads, scoring, validator, or admin.

        This is the containment property: even if the relay is reachable and
        holds valid credentials, there is no route on it to drive the rest of
        the platform.
        """
        monkeypatch.setenv("DITTO_ROLE", "relay")
        paths = self._paths(create_api_server(make_api_server_config()))
        forbidden = [
            path
            for path in paths
            if path.startswith("/api/v1/") and not path.startswith("/api/v1/inference/")
        ]
        assert forbidden == []

    def test_platform_role_is_the_default_and_is_unchanged(self, monkeypatch):
        monkeypatch.delenv("DITTO_ROLE", raising=False)
        default = self._paths(create_api_server(make_api_server_config()))
        monkeypatch.setenv("DITTO_ROLE", "platform")
        explicit = self._paths(create_api_server(make_api_server_config()))
        assert default == explicit
        assert "/api/v1/upload/agent" in default
        assert "/api/v1/inference/chat/completions" in default

    def test_relay_is_a_strict_subset_of_the_platform_surface(self, monkeypatch):
        """The relay must never expose a route the platform does not.

        Same code, same routers -- if this ever fails, the two roles have
        diverged into two implementations, which is exactly what this design
        exists to prevent.
        """
        monkeypatch.setenv("DITTO_ROLE", "platform")
        platform = self._paths(create_api_server(make_api_server_config()))
        monkeypatch.setenv("DITTO_ROLE", "relay")
        relay = self._paths(create_api_server(make_api_server_config()))
        assert relay <= platform

    @pytest.mark.parametrize("value", ["proxy", "RELAY ", "", "platfrom", "true"])
    def test_unknown_role_fails_boot_instead_of_defaulting(self, monkeypatch, value):
        """A typo must not silently serve the full admin surface from a relay.

        Only the empty string and exact casings of the two known roles are
        tolerated; everything else is a configuration error at boot.
        """
        monkeypatch.setenv("DITTO_ROLE", value)
        if value.strip().lower() in {"", "relay", "platform"}:
            create_api_server(make_api_server_config())
            return
        with pytest.raises(ApiServerConfigError):
            create_api_server(make_api_server_config())
