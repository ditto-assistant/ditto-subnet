"""Crawler-facing documents and a short-lived HTML snapshot of the live board.

The dashboard SPA is client-rendered. Search engines and AI crawlers that do
not execute JavaScript would otherwise see an empty shell, and even Googlebot
would recrawl a boot-time HTML document for as long as its cache allowed.
This module:

* serves ``robots.txt``, ``sitemap.xml``, and ``llms.txt`` (the landing-astro
  discovery set, adapted for SN118);
* injects page-specific canonicals plus JSON-LD / ``<noscript>`` standings
  into the SPA HTML at request time;
* caches that snapshot for 30s so a crawl storm costs one leaderboard read
  and crawlers still see standings that are at most half a minute old.

A missing database, a failed board read, or a shell without injection
markers fail closed: the static SPA is served unchanged and no sample ranks
are invented.
"""

from __future__ import annotations

import asyncio
import html
import json
import logging
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote
from xml.sax.saxutils import escape as xml_escape

from fastapi import Request, Response

from ditto.api_models.public import PublicLeaderboardResponse
from ditto.api_server.benchmark_rollout import inference_activation_requirements
from ditto.db.queries.benchmark_rollout import (
    CANARY_BENCH_VERSION,
    bind_inference_activation_requirements,
)

logger = logging.getLogger(__name__)

# Match the public leaderboard's freshness contract. must-revalidate keeps a
# CDN or Googlebot from serving a snapshot past that window without checking.
HTML_CACHE_CONTROL = "public, max-age=30, stale-while-revalidate=120, must-revalidate"
DOC_CACHE_CONTROL = "public, max-age=30, stale-while-revalidate=120"
# robots.txt / llms.txt do not carry live ranks; a slightly longer TTL is fine.
STATIC_DOC_CACHE_CONTROL = "public, max-age=300, stale-while-revalidate=3600"

_SNAPSHOT_TTL_SECONDS = 30.0
_SNAPSHOT_FAILURE_TTL_SECONDS = 5.0
_SNAPSHOT_STALE_SECONDS = 120.0
_SNAPSHOT_WAIT_SECONDS = 0.5
_DEFAULT_ORIGIN = "https://dittobench.ai"
# These aliases serve the same dashboard (infra/ansible/host_vars/
# ditto-platform-prod.yml). Advertising each request host as canonical splits
# one page across competing HTML, sitemap, and structured-data URLs.
_PRODUCTION_DASHBOARD_HOSTS = frozenset(
    {
        "platform-api.heyditto.ai",
        "subnet.heyditto.ai",
        "dittobench.ai",
        "www.dittobench.ai",
        "api.dittobench.ai",
        "dittobench.com",
        "www.dittobench.com",
        "api.dittobench.com",
    }
)
_PROD_HOST_SUFFIX = "heyditto.ai"

_STATIC_DESCRIPTION = (
    "Live Ditto SN118 leaderboard scores, submission progress, and validator health."
)

# Pathnames the SPA also understands as pages. Hash routes stay valid; these
# exist so a sitemap URL is a real document URL, not a fragment. Discord and
# other unfurlers never see `#/operations`, so OG tags are keyed off this path.
CRAWLABLE_PAGES: tuple[tuple[str, str, str, str], ...] = (
    (
        "/",
        "overview",
        "Ditto SN118 · Subnet Leaderboard",
        _STATIC_DESCRIPTION,
    ),
    (
        "/overview",
        "overview",
        "Overview · Ditto SN118",
        _STATIC_DESCRIPTION,
    ),
    (
        "/leaderboard",
        "leaderboard",
        "Leaderboard · Ditto SN118",
        _STATIC_DESCRIPTION,
    ),
    (
        "/benchmark",
        "benchmark",
        "Benchmark · Ditto SN118",
        (
            "What DittoBench measures and the frozen scoring setup for the "
            "active benchmark."
        ),
    ),
    (
        "/pipeline",
        "pipeline",
        "Submission pipeline · Ditto SN118",
        (
            "Every SN118 submission from upload to scored: admission, "
            "validation, and source review."
        ),
    ),
    (
        "/operations",
        "operations",
        "Validator fleet · Ditto SN118",
        ("Live Ditto SN118 validator capacity, slot work, and health."),
    ),
    (
        "/operations/validators",
        "operations",
        "Validator fleet · Ditto SN118",
        "Live Ditto SN118 validator capacity, slot work, and health.",
    ),
    (
        "/operations/screeners",
        "operations",
        "Screener fleet · Ditto SN118",
        (
            "Live Ditto SN118 screener hosts, shared capacity, worker process "
            "state, and current screening work."
        ),
    ),
    (
        "/operations/builds",
        "operations",
        "Trusted builds · Ditto SN118",
        ("Live Ditto SN118 trusted miner-image build capacity and current build work."),
    ),
    (
        "/submissions",
        "submissions",
        "Recent submissions · Ditto SN118",
        (
            "Recent SN118 submissions with screening evidence and validator "
            "quorum progress."
        ),
    ),
    (
        "/ath",
        "ath",
        "ATH reviews · Ditto SN118",
        (
            "Public queue of held high-score SN118 submissions. Scores "
            "preserved, emissions paused."
        ),
    ),
)

CRAWLABLE_PAGES += (
    (
        "/gamma",
        "gamma",
        "Gamma service treasury · Ditto SN118",
        "Service funding policy and finalized public wallet receipts. "
        "Chain transfers and confirmed service credits are separate evidence.",
    ),
    (
        "/activity",
        "activity",
        "Admin activity · Ditto SN118",
        "Public audit history of Backroom actions, settings changes, "
        "and canary requests.",
    ),
    (
        "/bounties",
        "bounties",
        "Build bounties · Ditto SN118",
        "Paid build work on Ditto repositories: signed terms, open slots, "
        "claims, review decisions, awards, and payments.",
    ),
    (
        "/generators",
        "generators",
        "Generator competition · Ditto SN118",
        "Case-generator rounds: committed seeds, per-generator case outcomes, "
        "panel standings, projected payouts, and the emission split.",
    ),
    (
        "/popi",
        "popi",
        "PoPI · Proof of Product Improvement · Ditto SN118",
        "Dynamic innovation-scaled burn, time-tapered lifetime PoPI leaderboard, "
        "shipped capabilities catalog, and public council evaluation lookup.",
    ),
    (
        "/mac-compute",
        "mac-compute",
        "Mac Compute (Shadow) · Apple Silicon Sub-IM · Ditto SN118",
        "Shadow-mode Apple Silicon compute leaderboard: Secure Enclave Tier 2 "
        "attestation, Metal GFLOPS, VM slot capacity, and simulated shadow weights "
        "(0% live emissions).",
    ),
)

# Miner and validator documentation. Mirrors DOCS_SECTIONS in the dashboard's
# lib/router.ts; `/docs` and `/docs/overview` are the same page.
_DOCS_OVERVIEW_DESCRIPTION = (
    "How SN118 pays miners: the PoPI buckets, royalty taper, gate slice, "
    "upload fees, and source privacy."
)
DOCS_PAGES: tuple[tuple[str, str, str, str], ...] = (
    (
        "/docs",
        "docs",
        "Subnet documentation · Ditto SN118",
        _DOCS_OVERVIEW_DESCRIPTION,
    ),
    (
        "/docs/overview",
        "docs",
        "Subnet documentation · Ditto SN118",
        _DOCS_OVERVIEW_DESCRIPTION,
    ),
    (
        "/docs/agent-popi",
        "docs",
        "Agent PoPI track · Ditto SN118 docs",
        "Stage-1 quality floor, DECLARATION.md, council grading, measured "
        "impact, and rejection codes for SN118 agent miners.",
    ),
    (
        "/docs/generator-pobi",
        "docs",
        "Generator PoBI track · Ditto SN118 docs",
        "Stage-1 discrimination floor, pack validation, and SemVer tiers for "
        "SN118 benchmark generator miners.",
    ),
    (
        "/docs/security-popi",
        "docs",
        "Report a mac-runner vulnerability · Ditto SN118 docs",
        "Report mac-runner vulnerabilities privately through GitHub, link your "
        "hotkey, and earn Security PoPI credit.",
    ),
    (
        "/docs/attribution-and-appeals",
        "docs",
        "Attribution and appeals · Ditto SN118 docs",
        "How SN118 credits a shipped improvement to a miner, and how to ask for "
        "an attribution review.",
    ),
    (
        "/docs/validators-and-api",
        "docs",
        "Validators, CLI and public API · Ditto SN118 docs",
        "Validator and miner guides, CLI commands, and the public SN118 API endpoints.",
    ),
    (
        "/docs/buy-and-stake",
        "docs",
        "Buy and stake SN118 · Ditto SN118 docs",
        "What $DITTO pays for, how to stake TAO into subnet 118, and what you "
        "risk. You don't need $DITTO to use Ditto.",
    ),
)
CRAWLABLE_PAGES += DOCS_PAGES

CRAWLABLE_PAGE_PATHS: tuple[str, ...] = tuple(
    path for path, _page, _title, _desc in CRAWLABLE_PAGES if path != "/"
)

# Champion title, live board description, Dataset/ItemList JSON-LD, and the
# noscript standings list belong on the board — not on fleet/pipeline pages.
_BOARD_PATHS = frozenset({"/", "/overview", "/leaderboard"})

# Pages reachable at two paths, mapped to the one search engines should keep.
_CANONICAL_ALIASES = {"/overview": "/", "/docs/overview": "/docs"}

# Miner sign-in is a form, not a public dataset. Keep it off the sitemap.
_NOINDEX_PATHS = frozenset({"/reviews"})

_HEAD_BLOCK = re.compile(
    r"<!--ditto:seo-head-->.*?<!--/ditto:seo-head-->",
    re.DOTALL,
)
_BODY_BLOCK = re.compile(
    r"<!--ditto:seo-body-->.*?<!--/ditto:seo-body-->",
    re.DOTALL,
)
_ENTITY_PATH = re.compile(
    r"^/(?P<kind>agent|miner|h|agents|miners|validators|screeners)"
    r"/(?P<ident>[^/]+)/?$"
)

# The brand-kit social card (1200x630): wordmark on the Carbon canvas.
_DEFAULT_OG_IMAGE = "/assets/dittobench-og.png"
_DEFAULT_OG_ALT = "Ditto Subnet 118 leaderboard"
_ORGANIZATION_LOGO = "/assets/icons/app-icon-512.png"


@dataclass(frozen=True)
class SeoMiner:
    """One ranked public-board row, stripped to what a crawler should see."""

    rank: int
    agent_id: str
    agent_name: str
    miner_hotkey: str
    official_composite: float
    handle: str | None
    avatar_url: str | None = None

    @property
    def label(self) -> str:
        return self.handle or self.agent_name

    @property
    def profile_path(self) -> str:
        if self.handle:
            return "/h/" + quote(self.handle, safe="")
        return "/miner/" + quote(self.miner_hotkey, safe="")


@dataclass(frozen=True)
class SeoSnapshot:
    """Cacheable projection of the public leaderboard for HTML / sitemap."""

    generated_at: datetime
    count: int
    bench_version: int
    champion_hotkey: str | None
    miners: tuple[SeoMiner, ...]

    def miner_for(self, ident: str) -> SeoMiner | None:
        needle = ident.casefold()
        for miner in self.miners:
            if miner.miner_hotkey == ident or miner.agent_id == ident:
                return miner
            if miner.handle is not None and miner.handle.casefold() == needle:
                return miner
        return None

    def champion(self) -> SeoMiner | None:
        if self.champion_hotkey:
            for miner in self.miners:
                if miner.miner_hotkey == self.champion_hotkey:
                    return miner
        return self.miners[0] if self.miners else None


@dataclass
class _SnapshotCache:
    expires_at: float
    snapshot: SeoSnapshot | None


_cache_lock = asyncio.Lock()
_cached: _SnapshotCache | None = None
_refresh_task: asyncio.Task[None] | None = None


def reset_seo_cache() -> None:
    """Drop the process-local snapshot (tests)."""
    global _cached, _refresh_task
    _cached = None
    if _refresh_task is not None:
        _refresh_task.cancel()
    _refresh_task = None


def public_origin(request: Request) -> str:
    """Absolute origin the HTML and sitemap should advertise.

    Consolidates known production aliases on the public dashboard domain.
    Other hosts retain their forwarded origin so previews and local servers
    never advertise themselves as production.
    """
    forwarded_host = (
        (request.headers.get("x-forwarded-host") or "").split(",", 1)[0].strip()
    )
    host = forwarded_host or request.headers.get("host") or request.url.netloc
    # Only DNS names in the allowlist are aliases; IPv6/local hosts pass through.
    hostname = host.partition(":")[0].lower().rstrip(".")
    if hostname in _PRODUCTION_DASHBOARD_HOSTS:
        return _DEFAULT_ORIGIN
    forwarded_proto = (
        (request.headers.get("x-forwarded-proto") or "").split(",", 1)[0].strip()
    )
    proto = forwarded_proto or request.url.scheme or "https"
    if host.endswith(_PROD_HOST_SUFFIX):
        proto = "https"
    if not host:
        return _DEFAULT_ORIGIN
    return f"{proto}://{host}"


def public_page_redirect_location(request: Request) -> str | None:
    """Move public HTML pages off the legacy API origin."""
    if request.url.hostname != "platform-api.heyditto.ai":
        return None

    path = quote(request.scope["path"])
    query = request.scope["query_string"].decode("latin-1")
    location = f"{_DEFAULT_ORIGIN}{path}"
    return f"{location}?{query}" if query else location


def robots_txt(origin: str) -> str:
    # Query strings on dashboard pages are UI state (selected agent, round,
    # generator), not distinct documents; the sitemap lists only path URLs. A
    # crawler walking every /generators?agent=…&round=… permutation drove the
    # SN-531 outage, since each permutation fans out to several uncached API
    # reads. `Allow: /api/` is the longer match, so the public read API that
    # llms.txt advertises stays crawlable with its query parameters.
    return (
        "# robots.txt for the Ditto SN118 public dashboard\n"
        "# All crawlers (including AI bots) are welcome on every page in the\n"
        "# sitemap and on the public read API. Query-string variants of\n"
        "# dashboard pages are UI state; crawl the canonical path instead.\n"
        "\n"
        "User-agent: *\n"
        "Allow: /\n"
        "Allow: /api/\n"
        "Disallow: /*?\n"
        "Crawl-delay: 5\n"
        "\n"
        f"Sitemap: {origin}/sitemap.xml\n"
    )


def llms_txt(origin: str) -> str:
    api = f"{origin}/api/v1/public"
    return "\n".join(
        [
            "# Ditto SN118",
            "",
            "> Public transparency dashboard for Bittensor Subnet 118 (Ditto).",
            "> Live miner leaderboard, submission pipeline, validator fleet,",
            "> and DittoBench scoring. All numbers come from the platform's",
            "> public read API; nothing here is a sample.",
            "",
            "The dashboard is the human front door. The same data is available",
            "as JSON with `Cache-Control: public, max-age=30`, so a crawler",
            "that wants the current standings should fetch the API rather than",
            "scrape the SPA.",
            "",
            "## Live JSON (max-age=30s)",
            "",
            f"- Leaderboard: {api}/leaderboard",
            f"- Health: {api}/health",
            f"- Submission activity: {api}/activity",
            f"- Validator / screener fleet: {api}/operations",
            f"- Revealed on-chain weights: {api}/weights",
            f"- Benchmark timeline: {api}/bench/timeline",
            f"- Benchmark config: {api}/bench/config",
            f"- Benchmark glossary: {api}/bench/glossary",
            "",
            "## Pages",
            "",
            f"- Overview: {origin}/",
            f"- Leaderboard: {origin}/leaderboard",
            f"- Benchmark: {origin}/benchmark",
            f"- Submission pipeline: {origin}/pipeline",
            (
                f"- Validator fleet: {origin}/operations "
                f"(also {origin}/operations/validators)"
            ),
            f"- Screener fleet: {origin}/operations/screeners",
            f"- Recent submissions: {origin}/submissions",
            f"- ATH reviews: {origin}/ath",
            f"- Gamma service treasury: {origin}/gamma",
            f"- Build bounties: {origin}/bounties",
            f"- Generator competition: {origin}/generators",
            f"- Proof of Product Improvement (PoPI): {origin}/popi",
            f"- Miner and validator documentation: {origin}/docs",
            f"- Private mac-runner security reports: {origin}/docs/security-popi",
            f"- Miner profile: {origin}/miner/{{hotkey}}",
            f"  or {origin}/h/{{handle}}",
            f"- Agent evidence: {origin}/agent/{{agent_id}}",
            "",
            "## Quick facts",
            "",
            "- Subnet: Bittensor SN118 (Ditto)",
            f"- Dashboard: {origin}/",
            "- Product landing: https://heyditto.ai",
            "- App: https://assistant.heyditto.ai",
            "- Source: https://github.com/ditto-assistant/ditto-subnet",
            "- Company: Omni Aura LLC",
            "- Contact: support@heyditto.ai",
            "",
            "## What this site is",
            "",
            "SN118 scores miner-submitted AI memory agents on DittoBench.",
            "Validators independently score each submission; the platform",
            "publishes the aggregate board, the KOTH emissions projection,",
            "and the public evidence record. Rank is by official composite",
            "on the active benchmark, not raw median alone.",
            "",
            "This host is not the consumer Ditto assistant. It does not",
            "accept sign-ups and it does not serve private product data.",
            "",
            "## Machine-readable companion",
            "",
            f"- {origin}/llms-full.txt — public API map and scoring vocabulary",
            f"- {origin}/sitemap.xml — crawlable pages, refreshed with the board",
            "",
        ]
    )


def llms_full_txt(origin: str) -> str:
    api = f"{origin}/api/v1/public"
    extra = "\n".join(
        [
            "## Public API map",
            "",
            "All of the following are unauthenticated GET endpoints under",
            f"`{api}`. Successful responses are cacheable. Authenticated",
            "miner, validator, screener, and admin surfaces are out of",
            "scope for crawlers.",
            "",
            "| Path | What it is |",
            "| --- | --- |",
            "| `/leaderboard` | Ranked miners and KOTH emissions projection |",
            "| `/health` | Coarse subnet / API health |",
            "| `/activity` | Recent submission lifecycle events |",
            "| `/operations` | Validator and screener fleet snapshot |",
            "| `/weights` | Last publicly revealed SN118 weight matrix |",
            "| `/validators` | Signed validator worker availability |",
            "| `/screeners` | Screener heartbeats |",
            "| `/submissions` | Recent scored / in-flight submissions |",
            "| `/agent/{{id}}/summary` | Compact public evidence for one agent |",
            "| `/agent/{{id}}/scores` | Finalized k=3 score record |",
            "| `/agent/{{id}}/pipeline` | Screening + validator ticket history |",
            "| `/miners/{{hotkey}}/avatar` | Public miner avatar |",
            "| `/bench/config` | Frozen scoring setup for the active bench |",
            "| `/bench/glossary` | Metric and category vocabulary |",
            "| `/bench/timeline` | Historical bench releases |",
            "| `/bench/rollout` | Bench rollout progress and promotion gates |",
            "| `/bounties` | Build bounties: current terms and slot counts |",
            "| `/bounties/{{id}}` | One bounty: revisions, slots, and history |",
            "",
            "Source tarballs become downloadable only after the public-source",
            "window; review-held and rejected source stays private.",
            "In-progress score rows omit validator identity and ticket",
            "signatures.",
            "",
            "## Ranking vocabulary",
            "",
            "- `composite` — canonical three-validator median. Provenance,",
            "  not the rank key once continual waves or confirmation are",
            "  active.",
            "- `official_composite` — the quality that ranks the board and",
            "  drives the weight fold.",
            "- `rank` — 1-based order by `official_composite`. Null on",
            "  unranked provisional / confirmation-gated rows.",
            "- `emissions` — read-only KOTH projection. Validators still",
            "  compute and submit the authoritative weight vector; Yuma",
            "  combines revealed inputs.",
            "- `registered` — whether the miner hotkey currently has a UID.",
            "  A deregistered score stays visible but is excluded from",
            "  weights.",
            "",
            "Do not invent missing numbers. If an endpoint is unavailable,",
            "say so.",
            "",
            "## Related sites",
            "",
            "- Consumer product: https://heyditto.ai",
            "- Assistant app: https://assistant.heyditto.ai",
            f"- This dashboard: {origin}/",
            "",
        ]
    )
    return "# Ditto SN118 — full AI-readable reference\n\n" + llms_txt(origin) + extra


def sitemap_xml(origin: str, snapshot: SeoSnapshot | None) -> str:
    now = (
        snapshot.generated_at.astimezone(UTC)
        if snapshot is not None
        else datetime.now(UTC)
    )
    lastmod = now.replace(microsecond=0).isoformat().replace("+00:00", "Z")
    urls: list[tuple[str, str, str]] = [
        (origin + "/", "1.0", "always"),
        (origin + "/leaderboard", "0.9", "always"),
        (origin + "/benchmark", "0.7", "hourly"),
        (origin + "/pipeline", "0.6", "hourly"),
        (origin + "/operations", "0.6", "hourly"),
        (origin + "/operations/validators", "0.6", "hourly"),
        (origin + "/operations/screeners", "0.6", "hourly"),
        (origin + "/operations/builds", "0.5", "hourly"),
        (origin + "/submissions", "0.5", "hourly"),
        (origin + "/ath", "0.4", "hourly"),
        (origin + "/gamma", "0.4", "hourly"),
        (origin + "/bounties", "0.4", "hourly"),
        (origin + "/generators", "0.4", "hourly"),
        *(
            (origin + path, "0.6", "weekly")
            for path, *_meta in DOCS_PAGES
            if path not in _CANONICAL_ALIASES
        ),
    ]
    if snapshot is not None:
        seen: set[str] = set()
        for miner in snapshot.miners:
            agent_path = "/agent/" + quote(miner.agent_id, safe="")
            for path in (miner.profile_path, agent_path):
                loc = origin + path
                if loc in seen:
                    continue
                seen.add(loc)
                urls.append((loc, "0.5", "hourly"))

    parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">',
    ]
    for loc, priority, changefreq in urls:
        parts.extend(
            [
                "  <url>",
                f"    <loc>{xml_escape(loc)}</loc>",
                f"    <lastmod>{lastmod}</lastmod>",
                f"    <changefreq>{changefreq}</changefreq>",
                f"    <priority>{priority}</priority>",
                "  </url>",
            ]
        )
    parts.append("</urlset>\n")
    return "\n".join(parts)


def snapshot_from_leaderboard(board: PublicLeaderboardResponse) -> SeoSnapshot:
    miners: list[SeoMiner] = []
    for entry in board.entries:
        if entry.rank is None:
            continue
        handle = None
        if entry.name_handle is not None and entry.name_handle.status == "reserved":
            handle = entry.name_handle.stem
        miners.append(
            SeoMiner(
                rank=entry.rank,
                agent_id=str(entry.agent_id),
                agent_name=entry.agent_name,
                miner_hotkey=entry.miner_hotkey,
                official_composite=entry.official_composite,
                handle=handle,
                avatar_url=getattr(entry, "avatar_url", None),
            )
        )
    champion_hotkey = None
    if board.emissions is not None:
        champion_hotkey = board.emissions.champion_miner_hotkey
    return SeoSnapshot(
        generated_at=board.generated_at,
        count=board.count,
        bench_version=board.active_bench_version,
        champion_hotkey=champion_hotkey,
        miners=tuple(miners),
    )


async def load_seo_snapshot(request: Request) -> SeoSnapshot | None:
    """Serve HTML promptly even if the full leaderboard read is slow.

    A fresh snapshot is preferred. During a refresh, a bounded-old snapshot
    remains usable for crawler metadata; on a cold start the static shell is
    preferable to making every browser wait for the board query.
    """
    global _refresh_task
    now = time.monotonic()
    cached = _cached
    if cached is not None and now < cached.expires_at:
        return cached.snapshot
    if _refresh_task is None or _refresh_task.done():
        _refresh_task = asyncio.create_task(_refresh_seo_snapshot(request))
    if cached is not None:
        if (
            cached.snapshot is not None
            and now < cached.expires_at + _SNAPSHOT_STALE_SECONDS
        ):
            return cached.snapshot
        if cached.snapshot is None:
            return None
    refresh_task = _refresh_task
    assert refresh_task is not None
    try:
        await asyncio.wait_for(asyncio.shield(refresh_task), _SNAPSHOT_WAIT_SECONDS)
    except TimeoutError:
        return None
    except asyncio.CancelledError:
        current_task = asyncio.current_task()
        if refresh_task.cancelled() and (
            current_task is None or not current_task.cancelling()
        ):
            return None
        raise
    return _cached.snapshot if _cached is not None else None


async def _refresh_seo_snapshot(request: Request) -> None:
    global _cached
    async with _cache_lock:
        snapshot, ttl = await _read_snapshot(request)
        _cached = _SnapshotCache(expires_at=time.monotonic() + ttl, snapshot=snapshot)


async def _read_snapshot(request: Request) -> tuple[SeoSnapshot | None, float]:
    session_maker = getattr(request.app.state, "session_maker", None)
    if session_maker is None:
        return None, _SNAPSHOT_FAILURE_TTL_SECONDS
    # Imported lazily so importing this module from unit tests that never
    # touch the board does not pull the public endpoint's query graph.
    from ditto.api_server.endpoints.public import build_public_leaderboard

    try:
        async with session_maker() as session:
            config = getattr(request.app.state, "config", None)
            inference_proxy = getattr(config, "inference_proxy", None)
            if inference_proxy is not None:
                bind_inference_activation_requirements(
                    session,
                    inference_activation_requirements(
                        inference_proxy,
                        bench_version=CANARY_BENCH_VERSION,
                    ),
                )
            board = await build_public_leaderboard(request, Response(), session)
        return snapshot_from_leaderboard(board), _SNAPSHOT_TTL_SECONDS
    except Exception:
        logger.warning(
            "dashboard SEO snapshot failed; serving static shell",
            exc_info=True,
        )
        return None, _SNAPSHOT_FAILURE_TTL_SECONDS


def inject_live_seo(
    page: str,
    *,
    origin: str,
    path: str,
    snapshot: SeoSnapshot | None,
) -> str:
    """Replace the marked head/body regions with live crawler documents.

    Returns ``page`` unchanged when the shell has no markers (tests, an old
    dist, or a stripped static host).
    """
    if _HEAD_BLOCK.search(page) is None and _BODY_BLOCK.search(page) is None:
        return page
    title, description, canonical, robots = _page_meta(origin, path, snapshot)
    head = _render_head(
        origin=origin,
        path=path,
        title=title,
        description=description,
        canonical=canonical,
        robots=robots,
        snapshot=snapshot,
    )
    body = _render_body(
        origin=origin,
        path=path,
        title=title,
        description=description,
        snapshot=snapshot,
    )
    # Callable replacements: the JSON-LD payload contains `\u003c` escapes
    # that re.sub would otherwise treat as replacement-string syntax.
    out = _HEAD_BLOCK.sub(
        lambda _match: f"<!--ditto:seo-head-->\n{head}\n    <!--/ditto:seo-head-->",
        page,
        count=1,
    )
    return _BODY_BLOCK.sub(
        lambda _match: f"<!--ditto:seo-body-->\n{body}\n    <!--/ditto:seo-body-->",
        out,
        count=1,
    )


def _normalize_path(path: str) -> str:
    clean = path if path.startswith("/") else "/" + path
    if clean != "/" and clean.endswith("/"):
        return clean.rstrip("/")
    return clean


def _entity_miner(path: str, snapshot: SeoSnapshot | None) -> SeoMiner | None:
    if snapshot is None:
        return None
    match = _ENTITY_PATH.match(_normalize_path(path))
    if match is None:
        return None
    return snapshot.miner_for(match.group("ident"))


def _absolute_url(origin: str, url: str) -> str:
    if url.startswith("https://") or url.startswith("http://"):
        return url
    if not url.startswith("/"):
        return origin + "/" + url
    return origin + url


def _og_image(
    origin: str, path: str, snapshot: SeoSnapshot | None
) -> tuple[str, str, bool]:
    """Return ``(url, alt, is_default_logo)``.

    Miner / handle / agent pages use the public avatar when the board has
    one. Board pages and miners without a picture keep the brand card.
    """
    miner = _entity_miner(path, snapshot)
    if miner is not None and miner.avatar_url:
        return _absolute_url(origin, miner.avatar_url), miner.label, False
    return origin + _DEFAULT_OG_IMAGE, _DEFAULT_OG_ALT, True


def _page_meta(
    origin: str, path: str, snapshot: SeoSnapshot | None
) -> tuple[str, str, str, str]:
    clean = _normalize_path(path)
    if clean.startswith("/docs/") and clean not in CRAWLABLE_PAGE_PATHS:
        clean = "/docs"
    title = "Ditto SN118 · Subnet Leaderboard"
    description = _STATIC_DESCRIPTION
    robots = "index, follow, max-image-preview:large"
    for route, _page, route_title, route_description in CRAWLABLE_PAGES:
        if route == clean:
            title = route_title
            description = route_description
            break
    if clean in _NOINDEX_PATHS:
        title = "Miner sign-in · Ditto SN118"
        description = "Sign in with your SN118 miner hotkey to manage submissions."
        robots = "noindex, nofollow"
    entity = _ENTITY_PATH.match(clean)
    miner = _entity_miner(clean, snapshot)
    if entity is not None:
        if miner is not None and snapshot is not None:
            title = f"{miner.label} · SN118 rank #{miner.rank}"
            description = (
                f"{miner.label} is rank {miner.rank} on Ditto SN118 with official "
                f"composite {miner.official_composite:.6f} on DittoBench v"
                f"{snapshot.bench_version}."
            )
        else:
            title = f"{entity.group('ident')} · Ditto SN118"
    elif snapshot is not None and clean in _BOARD_PATHS:
        description = _live_description(snapshot)
        champion = snapshot.champion()
        if champion is not None and clean in {"/", "/overview"}:
            title = f"Ditto SN118 · #{champion.rank} {champion.label}"
    canonical = origin + _CANONICAL_ALIASES.get(clean, clean)
    return title, description, canonical, robots


def _live_description(snapshot: SeoSnapshot) -> str:
    champion = snapshot.champion()
    if champion is None:
        return (
            f"Live Ditto SN118 leaderboard. {snapshot.count} scored miners on "
            f"DittoBench v{snapshot.bench_version}."
        )
    return (
        f"Live Ditto SN118 leaderboard. Current champion {champion.label} at "
        f"{champion.official_composite:.6f} official composite. "
        f"{snapshot.count} scored miners on DittoBench v{snapshot.bench_version}."
    )


def _render_head(
    *,
    origin: str,
    path: str,
    title: str,
    description: str,
    canonical: str,
    robots: str,
    snapshot: SeoSnapshot | None,
) -> str:
    esc_title = html.escape(title, quote=True)
    esc_desc = html.escape(description, quote=True)
    esc_canonical = html.escape(canonical, quote=True)
    image_url, image_alt, is_logo = _og_image(origin, path, snapshot)
    image = html.escape(image_url, quote=True)
    alt = html.escape(image_alt, quote=True)
    if is_logo:
        image_extras = (
            '    <meta property="og:image:type" content="image/png" />\n'
            '    <meta property="og:image:width" content="1200" />\n'
            '    <meta property="og:image:height" content="630" />\n'
        )
    else:
        image_extras = ""
    schemas = [_organization_schema(origin), _website_schema(origin, description)]
    if (
        snapshot is not None
        and robots.startswith("index")
        and _normalize_path(path) in _BOARD_PATHS
    ):
        schemas.append(_dataset_schema(origin, snapshot))
        if snapshot.miners:
            schemas.append(_item_list_schema(origin, snapshot))
    json_ld = "\n".join(
        '    <script type="application/ld+json">' + _json_ld(schema) + "</script>"
        for schema in schemas
    )
    return f"""    <title>{esc_title}</title>
    <meta name="description" content="{esc_desc}" />
    <meta name="robots" content="{html.escape(robots, quote=True)}" />
    <link rel="canonical" href="{esc_canonical}" />
    <meta property="og:title" content="{esc_title}" />
    <meta property="og:description" content="{esc_desc}" />
    <meta property="og:url" content="{esc_canonical}" />
    <meta property="og:image" content="{image}" />
{image_extras}    <meta property="og:image:alt" content="{alt}" />
    <meta name="twitter:title" content="{esc_title}" />
    <meta name="twitter:description" content="{esc_desc}" />
    <meta name="twitter:image" content="{image}" />
    <meta name="twitter:image:alt" content="{alt}" />
{json_ld}"""


def _render_body(
    *,
    origin: str,
    path: str,
    title: str,
    description: str,
    snapshot: SeoSnapshot | None,
) -> str:
    if _normalize_path(path) not in _BOARD_PATHS:
        return (
            "    <noscript>\n"
            f"      <h1>{html.escape(title)}</h1>\n"
            f"      <p>{html.escape(description)}</p>\n"
            "    </noscript>"
        )
    if snapshot is None or not snapshot.miners:
        return (
            "    <noscript>\n"
            "      <p>Ditto SN118 public leaderboard. Enable JavaScript for the "
            "live dashboard, or read the machine-readable board at "
            f'<a href="{html.escape(origin, quote=True)}/api/v1/public/leaderboard">'
            " /api/v1/public/leaderboard</a>.</p>\n"
            "    </noscript>"
        )
    generated = (
        snapshot.generated_at.astimezone(UTC)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )
    rows = []
    for miner in snapshot.miners:
        href = html.escape(origin + miner.profile_path, quote=True)
        label = html.escape(miner.label)
        score = f"{miner.official_composite:.6f}"
        item = f'#{miner.rank} <a href="{href}">{label}</a> — {score}'
        rows.append(f"        <li>{item}</li>")
    items = "\n".join(rows)
    board_href = html.escape(origin, quote=True) + "/api/v1/public/leaderboard"
    summary = (
        f"Updated {html.escape(generated)}. "
        f"DittoBench v{snapshot.bench_version}. "
        f"{snapshot.count} scored miners."
    )
    return (
        "    <noscript>\n"
        "      <h1>Ditto SN118 leaderboard</h1>\n"
        f"      <p>{summary}</p>\n"
        "      <ol>\n"
        f"{items}\n"
        "      </ol>\n"
        f'      <p>JSON: <a href="{board_href}">/api/v1/public/leaderboard</a></p>\n'
        "    </noscript>"
    )


def _json_ld(schema: dict[str, Any]) -> str:
    """Serialize JSON-LD so ``<`` cannot break out of the script element."""
    return (
        json.dumps(schema, separators=(",", ":"), ensure_ascii=True)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )


def _organization_schema(origin: str) -> dict[str, Any]:
    return {
        "@context": "https://schema.org",
        "@type": "Organization",
        "name": "Ditto",
        "url": "https://heyditto.ai",
        "logo": origin + _ORGANIZATION_LOGO,
        "description": (
            "Ditto is the smart home for your agents. SN118 is the public "
            "Bittensor subnet that scores miner-submitted memory agents "
            "on DittoBench."
        ),
        "sameAs": [
            "https://x.com/heydittoai",
            "https://github.com/ditto-assistant",
            "https://heyditto.ai",
        ],
        "contactPoint": {
            "@type": "ContactPoint",
            "email": "support@heyditto.ai",
            "contactType": "customer support",
        },
    }


def _website_schema(origin: str, description: str) -> dict[str, Any]:
    return {
        "@context": "https://schema.org",
        "@type": "WebSite",
        "name": "Ditto SN118",
        "url": origin + "/",
        "description": description,
        "publisher": {"@type": "Organization", "name": "Ditto"},
    }


def _dataset_schema(origin: str, snapshot: SeoSnapshot) -> dict[str, Any]:
    generated = (
        snapshot.generated_at.astimezone(UTC)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )
    return {
        "@context": "https://schema.org",
        "@type": "Dataset",
        "name": "Ditto SN118 leaderboard",
        "description": _live_description(snapshot),
        "url": origin + "/leaderboard",
        "dateModified": generated,
        "creator": {"@type": "Organization", "name": "Ditto"},
        "variableMeasured": "official_composite",
        "distribution": {
            "@type": "DataDownload",
            "contentUrl": origin + "/api/v1/public/leaderboard",
            "encodingFormat": "application/json",
        },
    }


def _item_list_schema(origin: str, snapshot: SeoSnapshot) -> dict[str, Any]:
    elements = []
    for miner in snapshot.miners:
        elements.append(
            {
                "@type": "ListItem",
                "position": miner.rank,
                "name": miner.label,
                "url": origin + miner.profile_path,
                "additionalProperty": {
                    "@type": "PropertyValue",
                    "name": "official_composite",
                    "value": miner.official_composite,
                },
            }
        )
    return {
        "@context": "https://schema.org",
        "@type": "ItemList",
        "name": "Current SN118 ranked miners",
        "numberOfItems": len(elements),
        "itemListOrder": "https://schema.org/ItemListOrderAscending",
        "itemListElement": elements,
    }
