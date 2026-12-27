"""Crawler documents and live HTML injection for the public dashboard."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from httpx import ASGITransport

from ditto.api_server import dashboard_seo, factory
from ditto.api_server.dashboard_seo import (
    DOC_CACHE_CONTROL,
    HTML_CACHE_CONTROL,
    STATIC_DOC_CACHE_CONTROL,
    SeoMiner,
    SeoSnapshot,
    inject_live_seo,
    public_origin,
    reset_seo_cache,
    sitemap_xml,
    snapshot_from_leaderboard,
)
from ditto.api_server.factory import create_api_server

from .conftest import make_api_server_config
from .test_dashboard import _get

_ORIGIN = "https://platform-api.heyditto.ai"

_MARKED_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <!--ditto:seo-head-->
  <title>Ditto SN118 · Subnet Leaderboard</title>
  <meta name="description" content="static fallback" />
  <!--/ditto:seo-head-->
</head>
<body>
  <!--ditto:seo-body-->
  <!--/ditto:seo-body-->
  <div id="root"></div>
</body>
</html>
"""


def _snapshot() -> SeoSnapshot:
    return SeoSnapshot(
        generated_at=datetime(2026, 8, 17, 12, 0, tzinfo=UTC),
        count=2,
        bench_version=11,
        champion_hotkey="5FHneW46xGXgs5mUiveU4sbTyGBzmstUspZC92UhjJM694ty",
        miners=(
            SeoMiner(
                rank=1,
                agent_id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
                agent_name="Jupiter v3",
                miner_hotkey="5FHneW46xGXgs5mUiveU4sbTyGBzmstUspZC92UhjJM694ty",
                official_composite=0.912345,
                handle="jupiter",
                avatar_url=(
                    "/api/v1/public/miners/"
                    "5FHneW46xGXgs5mUiveU4sbTyGBzmstUspZC92UhjJM694ty/avatar"
                ),
            ),
            SeoMiner(
                rank=2,
                agent_id="bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
                agent_name="Unnamed",
                miner_hotkey="5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY",
                official_composite=0.801,
                handle=None,
            ),
        ),
    )


class TestSitemap:
    def test_live_miners_are_listed_when_the_board_is_known(self) -> None:
        xml = sitemap_xml(_ORIGIN, _snapshot())
        assert "<loc>https://platform-api.heyditto.ai/h/jupiter</loc>" in xml
        assert (
            "<loc>https://platform-api.heyditto.ai/miner/"
            "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY</loc>"
        ) in xml
        assert (
            "<loc>https://platform-api.heyditto.ai/agent/"
            "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa</loc>"
        ) in xml
        assert "<lastmod>2026-08-17T12:00:00Z</lastmod>" in xml


class TestSnapshotFromLeaderboard:
    def test_drops_unranked_rows_and_keeps_reserved_handles(self) -> None:
        board = SimpleNamespace(
            generated_at=datetime(2026, 8, 17, tzinfo=UTC),
            count=2,
            active_bench_version=11,
            emissions=SimpleNamespace(
                champion_miner_hotkey="5FHneW46xGXgs5mUiveU4sbTyGBzmstUspZC92UhjJM694ty"
            ),
            entries=[
                SimpleNamespace(
                    rank=1,
                    agent_id=uuid4(),
                    agent_name="Jupiter v3",
                    miner_hotkey="5FHneW46xGXgs5mUiveU4sbTyGBzmstUspZC92UhjJM694ty",
                    official_composite=0.9,
                    name_handle=SimpleNamespace(status="reserved", stem="jupiter"),
                    avatar_url="/api/v1/public/miners/hk/avatar",
                ),
                SimpleNamespace(
                    rank=None,
                    agent_id=uuid4(),
                    agent_name="Provisional",
                    miner_hotkey="5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY",
                    official_composite=0.1,
                    name_handle=None,
                ),
            ],
        )
        snapshot = snapshot_from_leaderboard(board)  # type: ignore[arg-type]
        assert len(snapshot.miners) == 1
        assert snapshot.miners[0].handle == "jupiter"
        assert snapshot.miners[0].profile_path == "/h/jupiter"
        assert snapshot.champion_hotkey is not None
        assert snapshot.champion_hotkey.endswith("694ty")
        assert snapshot.miners[0].avatar_url == "/api/v1/public/miners/hk/avatar"


class TestInjectLiveSeo:
    def test_miner_path_gets_a_per_entity_canonical(self) -> None:
        html = inject_live_seo(
            _MARKED_HTML,
            origin=_ORIGIN,
            path="/h/jupiter",
            snapshot=_snapshot(),
        )
        assert "jupiter · SN118 rank #1" in html
        assert 'href="https://platform-api.heyditto.ai/h/jupiter"' in html
        assert 'rel="canonical"' in html

    def test_home_opengraph_keeps_the_brand_card_even_if_champion_has_an_avatar(
        self,
    ) -> None:
        html = inject_live_seo(
            _MARKED_HTML, origin=_ORIGIN, path="/", snapshot=_snapshot()
        )
        card = "https://platform-api.heyditto.ai/assets/dittobench-og.png"
        assert f'property="og:image" content="{card}"' in html
        assert f'name="twitter:image" content="{card}"' in html

    def test_miner_without_avatar_falls_back_to_the_brand_card(self) -> None:
        html = inject_live_seo(
            _MARKED_HTML,
            origin=_ORIGIN,
            path="/miner/5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY",
            snapshot=_snapshot(),
        )
        assert "dittobench-og.png" in html
        assert "og:image:width" in html

    def test_reviews_is_noindex(self) -> None:
        html = inject_live_seo(
            _MARKED_HTML, origin=_ORIGIN, path="/reviews", snapshot=_snapshot()
        )
        assert 'name="robots" content="noindex, nofollow"' in html


class TestPublicOrigin:
    def test_prefers_forwarded_host_and_forces_https_on_prod(self) -> None:
        request = SimpleNamespace(
            headers={
                "x-forwarded-host": "platform-api.heyditto.ai",
                "x-forwarded-proto": "http",
                "host": "127.0.0.1:8000",
            },
            url=SimpleNamespace(netloc="127.0.0.1:8000", scheme="http"),
        )
        assert public_origin(request) == "https://dittobench.ai"  # type: ignore[arg-type]

    @pytest.mark.parametrize(
        "origin",
        [
            "http://localhost:8000",
            "http://127.0.0.1:8000",
            "https://pr-42.preview.dittobench.ai",
            "https://platform-api-dev.heyditto.ai",
            "https://dittobench.ai.example.org",
        ],
    )
    def test_other_origins_are_preserved(self, origin: str) -> None:
        scheme, host = origin.split("://")
        request = SimpleNamespace(
            headers={"x-forwarded-host": host, "x-forwarded-proto": scheme},
            url=SimpleNamespace(netloc="internal:8000", scheme="http"),
        )
        assert public_origin(request) == origin  # type: ignore[arg-type]


@pytest.fixture
def seo_dist(tmp_path, monkeypatch: pytest.MonkeyPatch):
    """A Vite-shaped dist with SEO markers so factory injection is exercised."""
    dist = tmp_path / "dist"
    assets = dist / "assets"
    assets.mkdir(parents=True)
    html = _MARKED_HTML + "<!-- padding so gzip tests stay above the 1KB floor -->\n"
    html = html + ("<!-- " + ("x" * 1200) + " -->\n")
    (dist / "index.html").write_text(html, encoding="utf-8")
    (assets / "index-Ab12Cd34.js").write_text(
        'console.log("ditto dashboard bundle");\n', encoding="utf-8"
    )
    (assets / "dittobench-og.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)
    monkeypatch.setattr(factory, "_DASHBOARD_DIST", dist)
    monkeypatch.setattr(factory, "_DASHBOARD_FILE", dist / "index.html")
    monkeypatch.setattr(factory, "_DASHBOARD_ASSETS", assets)
    reset_seo_cache()
    yield dist
    reset_seo_cache()


@pytest.mark.usefixtures("seo_dist")
class TestSeoRoutes:
    async def test_robots_and_llms_are_served_next_to_the_spa(self) -> None:
        app = create_api_server(make_api_server_config(dashboard_enabled=True))
        robots = await _get(app, "/robots.txt")
        assert robots.status_code == 200
        assert robots.headers["Cache-Control"] == STATIC_DOC_CACHE_CONTROL
        assert "Sitemap: http://test/sitemap.xml" in robots.text
        # SN-531: query-string permutations of dashboard pages are UI state; the
        # public read API (with its query parameters) stays crawlable.
        lines = robots.text.splitlines()
        assert "Disallow: /*?" in lines
        assert "Allow: /api/" in lines
        assert "Disallow: /" not in lines

        llms = await _get(app, "/llms.txt")
        assert llms.status_code == 200
        assert "/api/v1/public/leaderboard" in llms.text
        assert llms.headers["Cache-Control"] == STATIC_DOC_CACHE_CONTROL

        full = await _get(app, "/llms-full.txt")
        assert full.status_code == 200
        assert "official_composite" in full.text

    async def test_sitemap_is_short_cached_and_lists_public_pages(self) -> None:
        app = create_api_server(make_api_server_config(dashboard_enabled=True))
        resp = await _get(app, "/sitemap.xml")
        assert resp.status_code == 200
        assert resp.headers["Cache-Control"] == DOC_CACHE_CONTROL
        assert resp.headers["content-type"].startswith("application/xml")
        assert "<loc>http://test/leaderboard</loc>" in resp.text
        assert "<loc>http://test/docs</loc>" in resp.text
        assert "<loc>http://test/docs/security-popi</loc>" in resp.text
        assert "<loc>http://test/docs/overview</loc>" not in resp.text
        assert "/reviews" not in resp.text

    async def test_crawlable_page_paths_serve_the_spa_shell(self) -> None:
        app = create_api_server(make_api_server_config(dashboard_enabled=True))
        resp = await _get(app, "/leaderboard")
        assert resp.status_code == 200
        assert resp.headers["Cache-Control"] == HTML_CACHE_CONTROL
        assert '<div id="root">' in resp.text

    @pytest.mark.parametrize(
        ("path", "canonical", "title"),
        [
            ("/docs", "/docs", "Subnet documentation"),
            ("/docs/overview", "/docs", "Subnet documentation"),
            (
                "/docs/security-popi",
                "/docs/security-popi",
                "Report a mac-runner vulnerability",
            ),
            ("/docs/not-a-section", "/docs", "Subnet documentation"),
        ],
    )
    async def test_docs_paths_carry_their_own_metadata(
        self, path: str, canonical: str, title: str
    ) -> None:
        app = create_api_server(make_api_server_config(dashboard_enabled=True))
        resp = await _get(app, path)
        assert resp.status_code == 200
        assert f'<link rel="canonical" href="http://test{canonical}" />' in resp.text
        assert f"<title>{title} ·" in resp.text


@pytest.mark.usefixtures("seo_dist")
class TestLiveHtmlThroughFactory:
    async def test_reset_during_cold_seo_read_serves_static_shell(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        started = asyncio.Event()

        async def slow_snapshot(_request):
            started.set()
            await asyncio.Event().wait()
            return _snapshot(), 30.0

        monkeypatch.setattr(dashboard_seo, "_read_snapshot", slow_snapshot)
        app = create_api_server(make_api_server_config(dashboard_enabled=True))
        async with httpx.AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            pending = asyncio.create_task(client.get("/"))
            await asyncio.wait_for(started.wait(), timeout=1)
            reset_seo_cache()
            page = await asyncio.wait_for(pending, timeout=1)
            assert page.status_code == 200
            assert '<div id="root">' in page.text
            assert '"@type":"ItemList"' not in page.text

    async def test_caller_cancellation_still_stops_cold_seo_request(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        started = asyncio.Event()

        async def slow_snapshot(_request):
            started.set()
            await asyncio.Event().wait()
            return _snapshot(), 30.0

        monkeypatch.setattr(dashboard_seo, "_read_snapshot", slow_snapshot)
        app = create_api_server(make_api_server_config(dashboard_enabled=True))
        async with httpx.AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            pending = asyncio.create_task(client.get("/"))
            await asyncio.wait_for(started.wait(), timeout=1)
            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending

    async def test_slow_seo_read_does_not_block_the_dashboard_shell(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        started = asyncio.Event()
        release = asyncio.Event()

        async def slow_snapshot(_request):
            started.set()
            await release.wait()
            return _snapshot(), 30.0

        monkeypatch.setattr(dashboard_seo, "_read_snapshot", slow_snapshot)
        app = create_api_server(make_api_server_config(dashboard_enabled=True))
        async with httpx.AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            first = await asyncio.wait_for(client.get("/"), timeout=2)
            await asyncio.wait_for(started.wait(), timeout=1)
            assert first.status_code == 200
            assert '<div id="root">' in first.text
            assert '"@type":"ItemList"' not in first.text

            release.set()
            refresh = dashboard_seo._refresh_task
            assert refresh is not None
            await asyncio.wait_for(refresh, timeout=1)
            second = await client.get("/")
            assert second.status_code == 200
            assert '"@type":"ItemList"' in second.text
