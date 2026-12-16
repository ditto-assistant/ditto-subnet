"""Local verification of Cathedral eval attestation bundles.

``docs/design/cathedral-eval-offload.md`` sections 4, 5 and 8. Platform runs
scored evals in Cathedral (SN94) AMD SEV-SNP rooms and serves every bundle it
ingested on ``GET /validator/cathedral-eval/attestations``. This module pulls
that feed incrementally, verifies each bundle offline with
:func:`ditto_cathedral_attestation.verify_bundle` under the local trust anchor
(:mod:`ditto.validator.cathedral_trust`), and posts a verdict per bundle.

``VALIDATOR_CATHEDRAL_VERIFY_MODE``:

* ``off``: nothing is fetched or verified; the fold is unchanged.
* ``shadow``: bundles are verified and verdicts reported (heartbeat and
  ``POST /validator/cathedral-eval/verdicts``); the fold is unchanged.
* ``enforce``: as shadow, and a ledger entry that names
  ``cathedral_bundle_sha256s`` folds only if every named bundle verified here
  (:func:`ditto.validator.weights.filter_cathedral_verified`).

The validator is stateless. Verdicts live in a bounded in-memory cache keyed
by ``bundle_sha256``; a restart re-reads the feed from the beginning and
re-verifies, which costs a few milliseconds of signature checks per bundle.
Verification never touches the network: the bundle carries its AMD
certificates and guest receipts, and the lease and policy come with it.
"""

from __future__ import annotations

import asyncio
import logging
from collections import Counter, OrderedDict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final, Protocol

from ditto.api_models.cathedral_eval import (
    CathedralAttestation,
    CathedralAttestationPage,
    CathedralVerdictReport,
)
from ditto.api_models.validator import CathedralVerifierStatus, CathedralVerifyMode
from ditto.validator.cathedral_trust import DEFAULT_TRUST_ANCHOR, CathedralTrustAnchor
from ditto.validator.config import CATHEDRAL_VERIFY_MODES
from ditto_cathedral_attestation import (
    LeasePublic,
    RunnerPolicy,
    VerificationError,
    bundle_sha256,
    verify_bundle,
)

logger = logging.getLogger(__name__)

# Verdicts kept in memory. A verdict is a few hundred bytes; at the design's
# volume (three replicates per scored agent) this covers months of feed.
DEFAULT_MAX_CACHED_VERDICTS: Final = 50_000
# Bundles are 0.3-2 MB, so pages stay small.
DEFAULT_PAGE_LIMIT: Final = 25
# A single refresh reads at most this many pages, then reports "not at head".
DEFAULT_MAX_PAGES_PER_REFRESH: Final = 40
# Verdict reports per POST.
_VERDICT_POST_CHUNK: Final = 200
# Background poll cadence.
DEFAULT_POLL_SECONDS: Final = 120.0

# Recorded when Platform's ``bundle_sha256`` does not hash the served bundle.
_CODE_BUNDLE_MALFORMED: Final = "bundle_malformed"


class CathedralAttestationSource(Protocol):
    """The Platform side of the feed (``PlatformClient`` implements it)."""

    async def get_cathedral_attestations(
        self, *, after: str | None, limit: int
    ) -> CathedralAttestationPage: ...

    async def post_cathedral_verdicts(
        self, verdicts: Sequence[CathedralVerdictReport]
    ) -> None: ...


@dataclass(frozen=True)
class BundleVerdict:
    """The local outcome for one bundle, plus the lease facts the fold binds."""

    bundle_sha256: str
    verified: bool
    code: str | None
    agent_id: str | None = None
    miner_hotkey: str | None = None
    bench_version: int | None = None
    weight_eligible: bool = False
    nonce_hex: str | None = None
    warnings: tuple[str, ...] = ()

    def report(self) -> CathedralVerdictReport:
        return CathedralVerdictReport(
            bundle_sha256=self.bundle_sha256,
            verdict="verified" if self.verified else "rejected",
            code=self.code,
        )


def parse_cathedral_verify_mode(raw: str) -> CathedralVerifyMode:
    mode = raw.strip().lower()
    if mode == "off":
        return "off"
    if mode == "shadow":
        return "shadow"
    if mode == "enforce":
        return "enforce"
    raise ValueError(
        f"cathedral verify mode must be one of {sorted(CATHEDRAL_VERIFY_MODES)}, "
        f"got {raw!r}"
    )


class CathedralVerifier:
    """Verify the Platform attestation feed and remember verdicts."""

    def __init__(
        self,
        mode: CathedralVerifyMode,
        *,
        anchor: CathedralTrustAnchor = DEFAULT_TRUST_ANCHOR,
        clock: Callable[[], datetime] | None = None,
        max_cached: int = DEFAULT_MAX_CACHED_VERDICTS,
        page_limit: int = DEFAULT_PAGE_LIMIT,
        max_pages_per_refresh: int = DEFAULT_MAX_PAGES_PER_REFRESH,
    ) -> None:
        if mode not in CATHEDRAL_VERIFY_MODES:
            raise ValueError(f"unknown cathedral verify mode {mode!r}")
        if max_cached < 1 or page_limit < 1 or max_pages_per_refresh < 1:
            raise ValueError("cathedral verifier bounds must be positive")
        self._mode: CathedralVerifyMode = mode
        self._anchor = anchor
        self._clock = clock or (lambda: datetime.now(UTC))
        self._max_cached = max_cached
        self._page_limit = page_limit
        self._max_pages = max_pages_per_refresh
        self._verdicts: OrderedDict[str, BundleVerdict] = OrderedDict()
        # lease nonce -> the one bundle that verified under it.
        self._nonces: OrderedDict[str, str] = OrderedDict()
        self._cursor: str | None = None
        # Bundles whose verdict fell out of the cache. A ledger that still
        # names one triggers a rescan instead of reading it as "missing", so a
        # long-lived validator folds exactly what a fresh one does.
        self._evicted: OrderedDict[str, None] = OrderedDict()
        # Verdict reports Platform has not acknowledged yet; resent next refresh.
        self._unposted: list[CathedralVerdictReport] = []
        self._verified = 0
        self._rejected: Counter[str] = Counter()
        self._warned: Counter[str] = Counter()
        self._last_bundle_sha256: str | None = None
        self._feed_ok = True
        self._lock = asyncio.Lock()

    @property
    def mode(self) -> CathedralVerifyMode:
        return self._mode

    @property
    def enabled(self) -> bool:
        return self._mode != "off"

    @property
    def enforcing(self) -> bool:
        return self._mode == "enforce"

    # --- verification (offline, deterministic) -------------------------------

    def evaluate(self, item: CathedralAttestation) -> BundleVerdict:
        """Verify one feed item. Pure apart from reading the nonce map."""
        sha = item.bundle_sha256
        lease: LeasePublic | None = None
        warnings: tuple[str, ...] = ()
        try:
            if bundle_sha256(item.bundle) != sha:
                raise VerificationError(
                    _CODE_BUNDLE_MALFORMED, "bundle_sha256 does not hash the bundle"
                )
            lease = LeasePublic.from_json(item.lease)
            policy = RunnerPolicy.from_json(item.runner_policy)
            warnings = tuple(self._anchor.check_policy(policy, enforce=self.enforcing))
            verdict = verify_bundle(
                item.bundle,
                lease,
                policy,
                now=self._clock(),
                nonce_seen=lambda nonce: self._nonces.get(nonce, sha) != sha,
            )
            self._anchor.check_measurement(verdict.measurement)
        except VerificationError as exc:
            return self._verdict(sha, lease, verified=False, code=exc.code)
        except (KeyError, TypeError, ValueError) as exc:
            # A malformed field the package did not classify. Never folded.
            logger.debug("cathedral bundle %s malformed: %s", sha, exc)
            return self._verdict(sha, lease, verified=False, code="bundle_malformed")
        return self._verdict(sha, lease, verified=True, code=None, warnings=warnings)

    @staticmethod
    def _verdict(
        sha: str,
        lease: LeasePublic | None,
        *,
        verified: bool,
        code: str | None,
        warnings: tuple[str, ...] = (),
    ) -> BundleVerdict:
        return BundleVerdict(
            bundle_sha256=sha,
            verified=verified,
            code=code,
            agent_id=lease.agent_id if lease is not None else None,
            miner_hotkey=lease.miner_hotkey if lease is not None else None,
            bench_version=lease.bench_version if lease is not None else None,
            weight_eligible=bool(lease.weight_eligible) if lease is not None else False,
            nonce_hex=lease.nonce_hex if lease is not None else None,
            warnings=warnings,
        )

    def record(
        self, verdict: BundleVerdict, *, pin: frozenset[str] = frozenset()
    ) -> None:
        """Remember ``verdict`` (first verdict for a bundle wins) and count it."""
        sha = verdict.bundle_sha256
        if sha in self._verdicts:
            self._verdicts.move_to_end(sha)
            return
        self._verdicts[sha] = verdict
        self._evicted.pop(sha, None)
        if len(self._verdicts) > self._max_cached:
            evictable = [k for k in self._verdicts if k not in pin]
            for old in evictable[: len(self._verdicts) - self._max_cached]:
                self._verdicts.pop(old, None)
                self._evicted[old] = None
                while len(self._evicted) > self._max_cached:
                    self._evicted.popitem(last=False)
        if verdict.verified and verdict.nonce_hex is not None:
            self._nonces[verdict.nonce_hex] = sha
            while len(self._nonces) > self._max_cached:
                self._nonces.popitem(last=False)
        self._last_bundle_sha256 = sha
        if verdict.verified:
            self._verified += 1
            for code in verdict.warnings:
                self._warned[code] += 1
            if verdict.warnings:
                logger.warning(
                    "cathedral bundle %s verified in shadow with warning(s) %s "
                    "(enforce would reject it)",
                    sha,
                    ",".join(verdict.warnings),
                )
        else:
            self._rejected[verdict.code or "unknown"] += 1
            logger.warning(
                "cathedral bundle %s REJECTED locally: %s (agent %s)",
                sha,
                verdict.code,
                verdict.agent_id,
            )

    def verify_and_record(self, item: CathedralAttestation) -> BundleVerdict:
        known = self._verdicts.get(item.bundle_sha256)
        if known is not None:
            return known
        verdict = self.evaluate(item)
        self.record(verdict)
        return verdict

    def verdict_for(self, sha: str) -> BundleVerdict | None:
        return self._verdicts.get(sha)

    def was_evicted(self, sha: str) -> bool:
        return sha in self._evicted

    async def rescan(
        self,
        source: CathedralAttestationSource,
        *,
        needed: Sequence[str] = (),
    ) -> bool:
        """Re-read the feed from its start so evicted bundles get verdicts again."""
        async with self._lock:
            self._cursor = None
        pin = frozenset(needed)
        at_head = False
        # Each refresh reads up to max_pages; keep going until the head.
        for _ in range(1000):
            at_head = await self.refresh(source, _pin=pin)
            if at_head or not self._feed_ok:
                break
        return at_head

    def bundle_supports(
        self,
        sha: str,
        *,
        agent_id: str,
        miner_hotkey: str,
        bench_version: int | None,
    ) -> bool:
        """Whether ``sha`` verified here for exactly this ledger entry.

        The bundle must have verified, its lease must be weight-eligible, and
        the lease must name the entry's agent, miner and (when the entry
        carries one) bench version, so a valid bundle for one agent can never
        vouch for another.
        """
        verdict = self._verdicts.get(sha)
        return (
            verdict is not None
            and verdict.verified
            and verdict.weight_eligible
            and verdict.agent_id == agent_id
            and verdict.miner_hotkey == miner_hotkey
            and (bench_version is None or verdict.bench_version == bench_version)
        )

    # --- the Platform feed ---------------------------------------------------

    async def refresh(
        self,
        source: CathedralAttestationSource,
        *,
        _pin: frozenset[str] = frozenset(),
    ) -> bool:
        """Read the feed to its head, verify new bundles and post verdicts.

        Returns ``True`` only when the feed was read to its head, so every
        bundle Platform had ingested before the call has a local verdict.
        """
        if not self.enabled:
            return True
        async with self._lock:
            reports: list[CathedralVerdictReport] = []
            at_head = False
            try:
                for _ in range(self._max_pages):
                    page = await source.get_cathedral_attestations(
                        after=self._cursor, limit=self._page_limit
                    )
                    for item in page.items:
                        if item.bundle_sha256 in self._verdicts:
                            continue
                        # Signature checks are CPU-bound; keep the event loop
                        # (heartbeats, leases) responsive. Items run one at a
                        # time, so the nonce map is never read mid-write.
                        verdict = await asyncio.to_thread(self.evaluate, item)
                        self.record(verdict, pin=_pin)
                        reports.append(verdict.report())
                    advanced = (
                        page.next_cursor is not None
                        and page.next_cursor != self._cursor
                    )
                    if page.next_cursor is not None:
                        self._cursor = page.next_cursor
                    if not advanced or len(page.items) < self._page_limit:
                        at_head = True
                        break
            except Exception as exc:  # noqa: BLE001 - the feed is best-effort
                if self._feed_ok:
                    logger.warning("cathedral attestation feed unavailable: %s", exc)
                self._feed_ok = False
            else:
                if not self._feed_ok:
                    logger.info("cathedral attestation feed recovered")
                self._feed_ok = True
            if reports:
                logger.info(
                    "cathedral verifier (%s): %d new bundle(s), %d verified, "
                    "%d rejected",
                    self._mode,
                    len(reports),
                    sum(r.verdict == "verified" for r in reports),
                    sum(r.verdict == "rejected" for r in reports),
                )
                self._unposted.extend(reports)
                if len(self._unposted) > self._max_cached:
                    del self._unposted[: len(self._unposted) - self._max_cached]
            if self._unposted:
                await self._post(source)
            return at_head

    async def _post(self, source: CathedralAttestationSource) -> None:
        while self._unposted:
            chunk = self._unposted[:_VERDICT_POST_CHUNK]
            try:
                await source.post_cathedral_verdicts(chunk)
            except Exception as exc:  # noqa: BLE001 - reporting never gates folding
                logger.warning(
                    "cathedral verdict report failed (%d verdict(s)); will resend: %s",
                    len(self._unposted),
                    exc,
                )
                return
            del self._unposted[: len(chunk)]

    async def run_forever(
        self,
        source: CathedralAttestationSource,
        stop: asyncio.Event,
        *,
        poll_seconds: float = DEFAULT_POLL_SECONDS,
    ) -> None:
        """Poll the feed until ``stop`` is set. A no-op when ``off``."""
        if not self.enabled:
            return
        logger.info("cathedral verifier running in %s mode", self._mode)
        while not stop.is_set():
            try:
                await self.refresh(source)
            except Exception:  # noqa: BLE001 - never kill the validator
                logger.exception("cathedral verifier refresh failed")
            try:
                await asyncio.wait_for(stop.wait(), timeout=poll_seconds)
            except TimeoutError:
                continue

    # --- reporting -----------------------------------------------------------

    def status(self) -> CathedralVerifierStatus:
        return CathedralVerifierStatus(
            mode=self._mode,
            verified=self._verified,
            rejected_by_code=dict(sorted(self._rejected.items())),
            warned_by_code=dict(sorted(self._warned.items())),
            last_bundle_sha256=self._last_bundle_sha256,
        )
