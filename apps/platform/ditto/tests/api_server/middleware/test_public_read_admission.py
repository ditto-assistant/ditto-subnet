"""PublicReadAdmissionMiddleware: bounded anonymous reads, protected control plane.

SN-531: anonymous crawler reads held every pooled connection, so admin reads,
validator polls and ``/health`` waited 30 seconds and timed out. These tests
pin the guarantee that replaced that failure mode. Public reads past the cap
are shed with 503 and never queue ahead of authenticated routes.
"""

from __future__ import annotations

import asyncio

import httpx
import pytest
from fastapi import FastAPI, Response
from prometheus_client import REGISTRY

from ditto.api_server.middleware.error_envelope import ERROR_CODE_OVERLOADED
from ditto.api_server.middleware.public_cache import PublicCacheMiddleware
from ditto.api_server.middleware.public_read_admission import (
    PublicReadAdmission,
    PublicReadAdmissionMiddleware,
    control_plane_read_limit,
    effective_public_read_limit,
    is_control_plane,
    is_gated,
)


def _shed_total(lane: str = "public") -> float:
    return (
        REGISTRY.get_sample_value("ditto_public_read_shed_total", {"lane": lane}) or 0.0
    )


class _Blocker:
    """Holds every admitted handler open until released."""

    def __init__(self) -> None:
        self.release = asyncio.Event()
        self.entered = 0

    async def hold(self) -> None:
        self.entered += 1
        await self.release.wait()


def _build(
    blocker: _Blocker,
    *,
    limit: int = 2,
    queue_seconds: float = 0.05,
    cached: bool = False,
    admin_token: str | None = None,
    control_limit: int = 1,
) -> tuple[FastAPI, PublicReadAdmission]:
    app = FastAPI()

    @app.get("/api/v1/public/agent/{agent_id}/pipeline")
    async def pipeline(agent_id: str) -> dict:
        await blocker.hold()
        return {"agent_id": agent_id}

    @app.get("/api/v1/generator/rounds/{round_index}")
    async def generator_round(round_index: int) -> dict:
        await blocker.hold()
        return {"round_index": round_index}

    @app.get("/api/v1/public/cached")
    async def cached_read(response: Response) -> dict:
        response.headers["Cache-Control"] = "public, max-age=60"
        await blocker.hold()
        return {}

    @app.get("/api/v1/admin/validator-capacity")
    async def admin_capacity() -> dict:
        return {"ok": True}

    @app.post("/api/v1/validator/job")
    async def validator_job() -> dict:
        return {"ok": True}

    @app.get("/api/v1/generator-scorer/dueling-work")
    async def scorer_work() -> dict:
        return {"ok": True}

    @app.post("/api/v1/generator/submissions")
    async def generator_upload() -> dict:
        return {"ok": True}

    @app.get("/health")
    async def health() -> dict:
        return {"status": "ok"}

    @app.get("/api/v1/public/activity")
    async def activity() -> dict:
        await blocker.hold()
        return {"status_counts": {}}

    gate = PublicReadAdmission(max_in_flight=limit, queue_timeout_seconds=queue_seconds)
    control = PublicReadAdmission(
        max_in_flight=control_limit,
        queue_timeout_seconds=queue_seconds,
        lane="control_plane",
    )
    app.state.control_plane = control
    app.add_middleware(
        PublicReadAdmissionMiddleware,
        admission=gate,
        control_plane=control,
        admin_token=admin_token,
    )
    if cached:
        app.add_middleware(PublicCacheMiddleware, disabled=False)
    return app, gate


def _client(app: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://t"
    )


async def _until(predicate, timeout: float = 2.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("condition not reached")
        await asyncio.sleep(0.005)


class TestEffectiveLimit:
    @pytest.mark.parametrize(
        ("configured", "pool", "expected"),
        [
            (0, 30, 0),  # disabled
            (8, 30, 8),  # prod primary: configured value fits
            (8, 8, 4),  # standby process: held to half its pool
            (8, 10, 5),  # code default pool
            (8, 2, 1),  # smallest pool that can reserve half of itself
            (8, 1, 0),  # a one-connection pool reserves nothing: gate off
        ],
    )
    def test_never_more_than_half_the_pool(
        self, configured: int, pool: int, expected: int
    ) -> None:
        assert effective_public_read_limit(configured, pool) == expected

    @pytest.mark.parametrize(("pool", "expected"), [(30, 2), (16, 2), (10, 1), (8, 1)])
    def test_control_plane_lane_is_small(self, pool: int, expected: int) -> None:
        assert control_plane_read_limit(pool) == expected


class TestScope:
    @pytest.mark.parametrize(
        ("method", "path", "gated"),
        [
            ("GET", "/api/v1/public/agent/x/pipeline", True),
            ("HEAD", "/api/v1/public/leaderboard", True),
            ("GET", "/api/v1/generator/upload-terms", True),
            ("GET", "/api/v1/generator/rounds/26219", True),
            ("POST", "/api/v1/generator/submissions", False),
            ("GET", "/api/v1/generator-scorer/dueling-work", False),
            ("GET", "/api/v1/admin/validator-capacity", False),
            ("POST", "/api/v1/validator/job", False),
            ("GET", "/health", False),
            ("GET", "/generators", False),
            # The screener controller's tokenless reads are still bounded:
            # URL identity is not authentication. They admit through their
            # own lane (below).
            ("GET", "/api/v1/public/activity", True),
            ("GET", "/api/v1/public/screener-capacity-watchdog", True),
        ],
    )
    def test_only_anonymous_read_prefixes_are_gated(
        self, method: str, path: str, gated: bool
    ) -> None:
        assert is_gated(method, path) is gated

    def test_controller_reads_take_the_control_plane_lane(self) -> None:
        assert is_control_plane("/api/v1/public/activity")
        assert is_control_plane("/api/v1/public/screener-capacity-watchdog")
        assert not is_control_plane("/api/v1/public/activityx")
        assert not is_control_plane("/api/v1/public/leaderboard")


class TestPublicReadAdmission:
    async def test_saturated_public_reads_never_block_the_control_plane(
        self,
    ) -> None:
        blocker = _Blocker()
        app, gate = _build(blocker, limit=2)
        async with _client(app) as client:
            held = [
                asyncio.create_task(client.get(f"/api/v1/public/agent/a{i}/pipeline"))
                for i in range(2)
            ]
            await _until(lambda: blocker.entered == 2)
            assert gate.snapshot().in_flight == 2

            before = _shed_total()
            shed = await client.get("/api/v1/generator/rounds/7")
            assert shed.status_code == 503
            assert shed.headers["Retry-After"] == "5"
            assert shed.json()["error_code"] == ERROR_CODE_OVERLOADED
            assert _shed_total() == before + 1

            # The authenticated control plane and health are untouched.
            for method, path in (
                ("GET", "/api/v1/admin/validator-capacity"),
                ("POST", "/api/v1/validator/job"),
                ("GET", "/api/v1/generator-scorer/dueling-work"),
                ("POST", "/api/v1/generator/submissions"),
                ("GET", "/health"),
            ):
                response = await asyncio.wait_for(client.request(method, path), 1.0)
                assert response.status_code == 200, path

            blocker.release.set()
            assert [r.status_code for r in await asyncio.gather(*held)] == [200, 200]
        snapshot = gate.snapshot()
        assert (snapshot.in_flight, snapshot.waiting) == (0, 0)
        assert (snapshot.admitted_total, snapshot.shed_total) == (2, 1)

    async def test_a_waiting_read_is_admitted_when_a_slot_frees(self) -> None:
        blocker = _Blocker()
        app, gate = _build(blocker, limit=1, queue_seconds=2.0)
        async with _client(app) as client:
            first = asyncio.create_task(client.get("/api/v1/public/agent/a/pipeline"))
            await _until(lambda: blocker.entered == 1)
            second = asyncio.create_task(client.get("/api/v1/public/agent/b/pipeline"))
            await _until(lambda: gate.snapshot().waiting == 1)
            blocker.release.set()
            responses = await asyncio.gather(first, second)
        assert [r.status_code for r in responses] == [200, 200]
        assert gate.snapshot().shed_total == 0

    async def test_a_failing_handler_releases_its_slot(self) -> None:
        app = FastAPI()

        @app.get("/api/v1/public/boom")
        async def boom() -> dict:
            raise RuntimeError("handler failed")

        gate = PublicReadAdmission(max_in_flight=1, queue_timeout_seconds=0)
        app.add_middleware(
            PublicReadAdmissionMiddleware,
            admission=gate,
            control_plane=PublicReadAdmission(
                max_in_flight=1, queue_timeout_seconds=0, lane="control_plane"
            ),
        )
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
            for _ in range(3):
                assert (await c.get("/api/v1/public/boom")).status_code == 500
        assert gate.snapshot().in_flight == 0
        assert gate.snapshot().shed_total == 0

    async def test_cache_hits_do_not_take_a_slot(self) -> None:
        blocker = _Blocker()
        blocker.release.set()
        app, gate = _build(blocker, limit=1, queue_seconds=0, cached=True)
        async with _client(app) as client:
            assert (await client.get("/api/v1/public/cached")).status_code == 200
            blocker.release.clear()
            # Occupy the only slot with an uncached read.
            held = asyncio.create_task(client.get("/api/v1/public/agent/a/pipeline"))
            await _until(lambda: gate.snapshot().in_flight == 1)
            for _ in range(3):
                hit = await asyncio.wait_for(client.get("/api/v1/public/cached"), 1.0)
                assert hit.status_code == 200
            blocker.release.set()
            assert (await held).status_code == 200
        assert gate.snapshot().shed_total == 0

    async def test_the_admin_bearer_is_never_gated(self) -> None:
        """Backroom calls public routes server-side with the admin token."""
        blocker = _Blocker()
        app, gate = _build(blocker, limit=1, queue_seconds=0, admin_token="t" * 32)
        async with _client(app) as client:
            held = asyncio.create_task(client.get("/api/v1/public/agent/a/pipeline"))
            await _until(lambda: gate.snapshot().in_flight == 1)

            wrong = await client.get(
                "/api/v1/generator/rounds/1",
                headers={"Authorization": "Bearer " + "x" * 32},
            )
            assert wrong.status_code == 503

            admin = asyncio.create_task(
                client.get(
                    "/api/v1/generator/rounds/2",
                    headers={"Authorization": "Bearer " + "t" * 32},
                )
            )
            await _until(lambda: blocker.entered == 2)
            assert gate.snapshot().in_flight == 1  # the admin read took no slot
            blocker.release.set()
            assert (await admin).status_code == 200
            assert (await held).status_code == 200
        assert gate.snapshot().shed_total == 1

    async def test_crawler_load_never_sheds_the_controller_and_its_lane_is_bounded(
        self,
    ) -> None:
        """A saturated public lane leaves the controller's demand poll served;
        an anonymous flood on the controller's path is bounded by its own lane."""
        blocker = _Blocker()
        app, gate = _build(blocker, limit=1, queue_seconds=0, control_limit=1)
        control: PublicReadAdmission = app.state.control_plane
        async with _client(app) as client:
            crawler = asyncio.create_task(client.get("/api/v1/public/agent/a/pipeline"))
            await _until(lambda: gate.snapshot().in_flight == 1)
            assert (await client.get("/api/v1/generator/rounds/1")).status_code == 503

            # The public lane is full, yet the controller's poll is admitted.
            poll = asyncio.create_task(client.get("/api/v1/public/activity"))
            await _until(lambda: control.snapshot().in_flight == 1)
            assert gate.snapshot().in_flight == 1

            # A second, anonymous hit on the same path is bounded by the lane.
            before = _shed_total("control_plane")
            flood = await client.get("/api/v1/public/activity")
            assert flood.status_code == 503
            assert _shed_total("control_plane") == before + 1

            blocker.release.set()
            assert (await poll).status_code == 200
            assert (await crawler).status_code == 200
        assert control.snapshot().in_flight == 0
