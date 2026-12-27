"""Async client for the platform's ``/screener/*`` HTTP API.

The worker is HTTP-decoupled from the platform: it pulls work and posts verdicts
over the public ``/screener/*`` contract, authenticating every request with a
bearer token and the ``X-Screener-Hotkey`` header. Verdict POSTs additionally
carry an sr25519 signature. It never touches the platform DB.
"""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import logging
import os
import re
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID, uuid4

import httpx
from pydantic import BaseModel, ConfigDict, ValidationError

from ditto_screener.enrollment import (
    NodeCredential,
    load_node_credential,
    parse_capability_tokens,
    refresh_signing_message,
    store_node_credential,
)
from ditto_screener.errors import (
    PlatformAuthOnlyFailure,
    PlatformAuthUnavailable,
    PlatformError,
    PlatformRejected,
    ScreenedImageUploadUnavailable,
)
from ditto_screener.heartbeat import (
    ScreenerHeartbeatRequest,
    ScreenerHeartbeatResponse,
)
from ditto_screener.review_settings import (
    EffectiveReviewSettings,
    ProbeBatteryObservationRequest,
    ReviewSettingsCache,
    ShadowReviewObservationRequest,
    ShadowReviewObservationResponse,
    bootstrap_review_settings,
)
from ditto_screening_protocol import (
    SCREENING_POLICY_VERSION,
    ArtifactResponse,
    ReviewLineagePacket,
    ScreenedImageCompletedPart,
    ScreenedImagePartUploadRequest,
    ScreenedImagePartUploadResponse,
    ScreenedImageUploadAbortRequest,
    ScreenedImageUploadAbortResponse,
    ScreenedImageUploadCompleteRequest,
    ScreenedImageUploadCompleteResponse,
    ScreenedImageUploadRequest,
    ScreenedImageUploadResponse,
    ScreenerQueueResponse,
    ScreenerReviewSettingsOverride,
    ScreenEvidenceItem,
    ScreeningReviewUsageRequest,
    ScreeningReviewUsageResponse,
    ScreenResultOutcome,
    ScreenResultRequest,
    ScreenResultResponse,
    ScreenReviewAudit,
    SourceReviewAdjudication,
    SourceReviewFinding,
    SourceReviewNote,
)

if TYPE_CHECKING:
    from ditto_screener.config import ScreenerConfig

logger = logging.getLogger(__name__)

_PREFIX = "/api/v1/screener"
_IMAGE_REQUEST_TIMEOUT = httpx.Timeout(300.0, connect=30.0, pool=30.0)
# Initiation is idempotent on ``image_upload_id`` (Platform answers a replay
# with the session it already opened), so it can wait out an API restart.
# Production 2026-11-01: a Platform deploy reloaded the single ditto-api process
# at 19:27:43Z and it served again at 19:28:05Z; the old 0.5s + 1.0s budget
# spent all three tries inside that window and failed the screen with 502.
_IMAGE_INIT_RETRY_DELAYS = (1.0, 2.0, 4.0, 8.0, 15.0, 30.0)
# Completion hashes the whole stored image server-side, so a gateway can drop
# the response (502) while Platform finishes the work. Platform answers a replay
# of a completed session as verified, so wait long enough for that to land.
_IMAGE_COMPLETE_RETRY_DELAYS = (5.0, 15.0, 30.0, 60.0)
_TRANSIENT_PLATFORM_RETRY_DELAYS = (1.0, 2.0, 4.0, 8.0, 15.0, 30.0)
_ROTATION_WINDOW = timedelta(minutes=15)
_CREDENTIAL_LOCK_GRACE_SECONDS = 30.0


@contextlib.asynccontextmanager
async def _node_credential_flock(
    lock_path: Path, *, timeout: float
) -> AsyncIterator[None]:
    """Bound lock contention without leaving a cancelled acquisition in a thread."""
    descriptor: int | None = None
    acquired = False
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    try:
        descriptor = os.open(lock_path, os.O_WRONLY | os.O_CREAT, 0o600)
        while not acquired:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
            except BlockingIOError as error:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    raise PlatformError(
                        "screener node credential lock timed out"
                    ) from error
                await asyncio.sleep(min(0.05, remaining))
                if loop.time() >= deadline:
                    raise PlatformError(
                        "screener node credential lock timed out"
                    ) from error
        yield
    finally:
        if descriptor is not None:
            try:
                if acquired:
                    fcntl.flock(descriptor, fcntl.LOCK_UN)
            finally:
                os.close(descriptor)


def _credential_needs_rotation(credential: NodeCredential) -> bool:
    expires_at = credential.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    return expires_at <= datetime.now(UTC) + _ROTATION_WINDOW


def _is_transient_platform_status(status_code: int) -> bool:
    return status_code in {408, 425, 429} or status_code >= 500


_UUID_RE = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE
)


class ClaimedAttemptRef(BaseModel):
    """What settling one claimed attempt needs, read leniently from a claim.

    Field names and defaults match ``ScreenerQueueItem``; everything else in
    the item is ignored, so a wire-contract skew elsewhere in the item still
    leaves the attempt recoverable.
    """

    model_config = ConfigDict(extra="ignore")

    agent_id: UUID
    attempt_id: UUID | None = None
    policy_version: int | None = None
    build_only: bool = False
    deferred_source_review: bool = False
    policy_only: bool = False
    review_settings_override: ScreenerReviewSettingsOverride | None = None


class _ClaimedAttemptRefs(BaseModel):
    model_config = ConfigDict(extra="ignore")

    items: list[ClaimedAttemptRef]


class ClaimResponseInvalid(PlatformError):
    """A claim Platform committed but this build could not parse.

    ``attempts`` are the leases recovered from the response, which the worker
    must settle instead of leaving them to the orphan sweeper.
    """

    def __init__(self, message: str, attempts: tuple[ClaimedAttemptRef, ...]) -> None:
        super().__init__(message)
        self.attempts = attempts


class PlatformClient:
    """HTTP client for one platform base URL, screener-flavoured."""

    def __init__(
        self,
        config: ScreenerConfig,
        client: httpx.AsyncClient,
        *,
        keypair: Any | None = None,
    ) -> None:
        self._config = config
        self._client = client
        self._base = config.platform_api_url.rstrip("/")
        self._api_token = config.api_token
        self._capability_tokens: dict[str, str] = {}
        self._headers = {
            "Authorization": f"Bearer {self._api_token}",
            "X-Screener-Hotkey": config.screener_hotkey,
        }
        if config.node_credential_file:
            try:
                credential = load_node_credential(config.node_credential_file)
            except Exception:  # noqa: BLE001 - validated on first auth call
                pass
            else:
                self._apply_loaded_credential(credential)
        self._keypair = keypair
        self._credential_lock = asyncio.Lock()
        self._review_settings_cache = ReviewSettingsCache(
            config.review_settings_cache_file
        )
        self._review_settings: EffectiveReviewSettings | None = None
        self._review_settings_fetched_at = float("-inf")
        self._review_settings_source: Literal["platform", "cache", "bootstrap"] = (
            "bootstrap"
        )

    def _apply_loaded_credential(self, credential: NodeCredential) -> None:
        self._api_token = credential.api_token
        self._capability_tokens = dict(credential.capability_tokens)
        self._headers["Authorization"] = f"Bearer {self._api_token}"

    def _headers_for(self, capability: str | None = None) -> dict[str, str]:
        """Build auth headers using the capability-scoped token when present."""
        token = (
            self._capability_tokens.get(capability) if capability is not None else None
        )
        if capability is not None and self._capability_tokens and token is None:
            raise PlatformAuthUnavailable(
                f"no capability token issued for '{capability}'"
            )
        if token is None:
            token = self._api_token
        return {
            "Authorization": f"Bearer {token}",
            "X-Screener-Hotkey": self._config.screener_hotkey,
        }

    async def _auth_headers(self, capability: str | None = None) -> dict[str, str]:
        """Return current auth, rotating enrolled-node authority before expiry."""
        path = self._config.node_credential_file
        if path is None:
            return self._headers_for(capability)
        async with self._credential_lock:
            await self._refresh_auth_headers(Path(path))
            return self._headers_for(capability)

    async def conversation_request(
        self, path: str, payload: dict[str, Any] | None = None
    ) -> Any:
        """One dispatch only; an uncertain claim or result is never replayed."""
        capability = "verdict" if path.endswith("/result") else "queue"
        response = await self._client.post(
            self._base + _PREFIX + "/conversation-assessments" + path,
            json=payload,
            headers=await self._auth_headers(capability),
            timeout=30,
        )
        if response.status_code != 200:
            raise PlatformError(
                f"conversation control returned HTTP {response.status_code}"
            )
        return response.json()

    async def _refresh_auth_headers(self, path: Path) -> dict[str, str]:
        """Serialize credential rotation across every worker on one node."""
        # Atomic credential-file replacement lets ordinary requests read without
        # competing for the node-wide rotation lock.
        credential = load_node_credential(path)
        if not _credential_needs_rotation(credential):
            self._apply_loaded_credential(credential)
            return dict(self._headers)
        lock_path = path.with_name(f".{path.name}.refresh.lock")
        async with _node_credential_flock(
            lock_path,
            timeout=self._config.http_timeout_seconds + _CREDENTIAL_LOCK_GRACE_SECONDS,
        ):
            # A peer may have completed the rotation while this worker waited.
            credential = load_node_credential(path)
            if not _credential_needs_rotation(credential):
                self._apply_loaded_credential(credential)
                return dict(self._headers)
            if self._keypair is None:
                raise PlatformAuthUnavailable(
                    "enrolled node cannot rotate without its signing key"
                )
            refresh_id = credential.pending_refresh_id or uuid4()
            if credential.pending_refresh_id is None:
                credential = credential.model_copy(
                    update={"pending_refresh_id": refresh_id}
                )
                store_node_credential(path, credential)
            timestamp = int(time.time())
            signature = self._keypair.sign(
                refresh_signing_message(
                    node_id=credential.node_id,
                    screener_hotkey=credential.screener_hotkey,
                    timestamp=timestamp,
                    refresh_id=refresh_id,
                )
            ).hex()
            url = f"{self._base}{_PREFIX}/nodes/refresh"
            try:
                response = await self._client.post(
                    url,
                    json={
                        "node_id": credential.node_id,
                        "screener_hotkey": credential.screener_hotkey,
                        "timestamp": timestamp,
                        "signature": signature,
                        "refresh_id": str(refresh_id),
                    },
                    headers={
                        "Authorization": f"Bearer {credential.api_token}",
                        "X-Screener-Hotkey": credential.screener_hotkey,
                    },
                )
            except httpx.HTTPError as error:
                raise PlatformError(
                    "screener node credential refresh failed"
                ) from error
            if response.status_code in {401, 403}:
                raise PlatformAuthUnavailable(
                    "screener node credential refresh rejected "
                    f"({response.status_code}); credential revoked or unauthorized"
                )
            if response.status_code != 200:
                raise PlatformError(
                    "screener node credential refresh rejected "
                    f"({response.status_code})"
                )
            try:
                body = response.json()
                capability_tokens = parse_capability_tokens(
                    body.get("capability_tokens")
                )
                rotated = NodeCredential.model_validate(
                    {
                        **credential.model_dump(mode="python"),
                        "api_token": body["api_token"],
                        "capability_tokens": capability_tokens,
                        "expires_at": body["expires_at"],
                        "pending_refresh_id": None,
                    }
                )
            except (KeyError, TypeError, ValueError) as error:
                raise PlatformError(
                    "screener node credential refresh response is invalid"
                ) from error
            store_node_credential(path, rotated)
            self._apply_loaded_credential(rotated)
            return dict(self._headers)

    @property
    def review_settings_source(self) -> Literal["platform", "cache", "bootstrap"]:
        return self._review_settings_source

    async def get_review_settings(self, instance_id: str) -> EffectiveReviewSettings:
        """Fetch settings before a claim, falling back only to bounded valid state."""
        now = time.monotonic()
        if (
            self._review_settings is not None
            and now - self._review_settings_fetched_at
            < self._review_settings.max_age_seconds
        ):
            return self._review_settings
        url = f"{self._base}{_PREFIX}/review-settings"
        try:
            response = await self._client.get(
                url,
                params={"instance_id": instance_id},
                headers=await self._auth_headers("queue"),
            )
            if response.status_code != 200:
                raise PlatformError(
                    "review settings rejected "
                    f"({response.status_code}): {response.text[:200]}"
                )
            effective = EffectiveReviewSettings.model_validate_json(response.text)
            self._review_settings_cache.store(effective)
            self._review_settings = effective
            self._review_settings_source = "platform"
            self._review_settings_fetched_at = now
            return effective
        except (httpx.HTTPError, ValueError, OSError, PlatformError) as error:
            cached = self._review_settings_cache.load()
            if cached is not None:
                age = max(0, int(time.time()) - cached.cached_at)
                if age <= self._config.review_settings_max_stale_seconds:
                    logger.warning(
                        "using cached review settings revision=%d age_s=%d: %s",
                        cached.effective.revision,
                        age,
                        error,
                    )
                    self._review_settings = cached.effective
                    self._review_settings_source = "cache"
                    self._review_settings_fetched_at = now
                    return cached.effective
                if cached.effective.settings.mode == "enforce":
                    raise PlatformError(
                        "enforced review settings expired; refusing new claims"
                    ) from error
            bootstrap = bootstrap_review_settings(self._config)
            if bootstrap.settings.mode == "enforce":
                raise PlatformError(
                    "platform review settings unavailable in enforce mode"
                ) from error
            logger.warning("review settings unavailable; using bootstrap %s", error)
            self._review_settings = bootstrap
            self._review_settings_source = "bootstrap"
            self._review_settings_fetched_at = now
            return bootstrap

    async def _request_with_transient_retries(
        self,
        method: str,
        url: str,
        *,
        operation: str,
        capability: str | None = None,
        accepted_status: int = 200,
        transport_verb: str = "fetch",
        include_error_body: bool = True,
        include_transport_detail: bool = True,
        retry_delays: tuple[float, ...] | None = None,
        **kwargs: Any,
    ) -> httpx.Response:
        """Retry an idempotent post-claim Platform request across transient faults.

        Production 2026-12-05: a Platform deploy reloaded the single ditto-api
        process 111ms before an in-flight ``POST /claim`` returned 200. The
        worker's immediate ``GET /agent/{id}/artifact`` hit nginx 502 with zero
        retries and parked the submission as ``worker-platform-request-failed``,
        while ``submit_result`` waited out the exact same 29s restart to deliver
        that failure.
        """
        delays = (
            _TRANSIENT_PLATFORM_RETRY_DELAYS if retry_delays is None else retry_delays
        )
        last_error = f"{operation} did not run"
        last_cause: BaseException | None = None
        for retry_index in range(len(delays) + 1):
            try:
                headers = await self._auth_headers(capability)
            except PlatformAuthUnavailable:
                raise
            except PlatformError as error:
                last_error = f"{operation} auth refresh failed: {error}"
                last_cause = error
                transient = True
            else:
                try:
                    resp = await self._client.request(
                        method,
                        url,
                        headers=headers,
                        **kwargs,
                    )
                except httpx.HTTPError as error:
                    last_error = (
                        f"{operation} {transport_verb} failed: {error}"
                        if include_transport_detail
                        else f"{operation} {transport_verb} failed"
                    )
                    last_cause = error
                    transient = True
                else:
                    if resp.status_code == accepted_status:
                        return resp
                    body_suffix = f": {resp.text[:200]}" if include_error_body else ""
                    last_error = (
                        f"{operation} rejected ({resp.status_code}){body_suffix}"
                    )
                    last_cause = None
                    transient = _is_transient_platform_status(resp.status_code)
            if not transient or retry_index >= len(delays):
                if last_cause is not None:
                    raise PlatformError(last_error) from last_cause
                raise PlatformError(last_error)
            delay = delays[retry_index]
            logger.warning("%s; retrying in %.0fs", last_error, delay)
            await asyncio.sleep(delay)
        raise PlatformError(last_error)  # pragma: no cover

    async def get_review_settings_revision(
        self, revision: int
    ) -> EffectiveReviewSettings:
        """Fetch one immutable review posture attached to a claimed canary.

        Unlike the normal pre-claim settings, this must never fall back to the
        cache or bootstrap: an exact canary either executes the posture Platform
        bound into its lease or it fails closed.
        """
        url = f"{self._base}{_PREFIX}/review-settings/revisions/{revision}"
        response = await self._request_with_transient_retries(
            "GET",
            url,
            operation="review settings revision",
            capability="queue",
        )
        try:
            return EffectiveReviewSettings.model_validate_json(response.text)
        except ValueError as error:
            raise PlatformError(
                "review settings revision response is invalid"
            ) from error

    async def submit_heartbeat(
        self, request: ScreenerHeartbeatRequest
    ) -> ScreenerHeartbeatResponse:
        """Publish a best-effort signed fleet-health report."""
        url = f"{self._base}{_PREFIX}/heartbeat"
        try:
            resp = await self._client.post(
                url,
                json=request.model_dump(mode="json"),
                headers=await self._auth_headers("heartbeat"),
            )
        except httpx.HTTPError as error:
            raise PlatformError(f"screener heartbeat failed: {error}") from error
        if resp.status_code != 200:
            raise PlatformError(
                f"screener heartbeat rejected ({resp.status_code}): {resp.text[:200]}"
            )
        return ScreenerHeartbeatResponse.model_validate(resp.json())

    async def submit_shadow_review(
        self, agent_id: UUID, request: ShadowReviewObservationRequest
    ) -> ShadowReviewObservationResponse:
        """Persist bounded attempt-owned telemetry without changing outcome."""
        url = f"{self._base}{_PREFIX}/agent/{agent_id}/shadow-review"
        try:
            resp = await self._client.post(
                url,
                json=request.model_dump(mode="json"),
                headers=await self._auth_headers("verdict"),
            )
        except httpx.HTTPError as error:
            raise PlatformError(f"shadow review submission failed: {error}") from error
        if resp.status_code != 200:
            raise PlatformError(
                f"shadow review rejected ({resp.status_code}): {resp.text[:200]}"
            )
        return ShadowReviewObservationResponse.model_validate(resp.json())

    async def submit_review_usage(
        self, agent_id: UUID, request: ScreeningReviewUsageRequest
    ) -> ScreeningReviewUsageResponse:
        """Persist the attempt's model usage telemetry; never changes outcome."""
        url = f"{self._base}{_PREFIX}/agent/{agent_id}/review-usage"
        try:
            resp = await self._client.post(
                url,
                json=request.model_dump(mode="json"),
                headers=await self._auth_headers("verdict"),
            )
        except httpx.HTTPError as error:
            raise PlatformError(f"review usage submission failed: {error}") from error
        if resp.status_code != 200:
            raise PlatformError(
                f"review usage rejected ({resp.status_code}): {resp.text[:200]}"
            )
        return ScreeningReviewUsageResponse.model_validate(resp.json())

    async def submit_probe_battery(
        self, agent_id: UUID, request: ProbeBatteryObservationRequest
    ) -> ShadowReviewObservationResponse:
        """Persist report-only probe battery leads without changing outcome."""
        url = f"{self._base}{_PREFIX}/agent/{agent_id}/probe-battery"
        try:
            resp = await self._client.post(
                url,
                json=request.model_dump(mode="json"),
                headers=await self._auth_headers("verdict"),
            )
        except httpx.HTTPError as error:
            raise PlatformError(f"probe battery submission failed: {error}") from error
        if resp.status_code != 200:
            raise PlatformError(
                f"probe battery rejected ({resp.status_code}): {resp.text[:200]}"
            )
        return ShadowReviewObservationResponse.model_validate(resp.json())

    async def get_required_policy_version(self) -> int:
        """Read the platform policy without claiming or mutating queue state."""
        url = f"{self._base}{_PREFIX}/queue"
        try:
            # ``policy_only`` skips the queue query on Platform builds that know
            # it; older builds ignore the parameter and answer one item.
            resp = await self._client.get(
                url,
                params={"limit": 1, "policy_only": "true"},
                headers=await self._auth_headers("queue"),
            )
        except httpx.HTTPError as e:
            raise PlatformError(f"screening policy check failed: {e}") from e
        if resp.status_code != 200:
            raise PlatformError(
                f"screening policy check rejected ({resp.status_code}): "
                f"{resp.text[:200]}"
            )
        return ScreenerQueueResponse.model_validate(resp.json()).required_policy_version

    async def claim_next(
        self,
        *,
        policy_version: int,
        review_settings: EffectiveReviewSettings,
        instance_id: str,
    ) -> ScreenerQueueResponse:
        """Lease one agent for screening, oldest eligible first."""
        url = f"{self._base}{_PREFIX}/claim"
        params: dict[str, str | int] = {
            "limit": 1,
            "policy_version": policy_version,
            # New workers advertise their highest implemented policy without
            # changing the normal queue's required version. Platform uses this
            # only to keep an isolated scored-policy canary away from an older
            # worker that would not understand the item-bound target.
            "canary_policy_version": SCREENING_POLICY_VERSION,
            "renewable_lease": "true",
            "review_settings_revision": review_settings.revision,
            "review_settings_instance_id": instance_id,
            "review_settings_scope": review_settings.scope,
            "review_settings_checksum": review_settings.checksum,
        }
        try:
            resp = await self._client.post(
                url, params=params, headers=await self._auth_headers("queue")
            )
        except httpx.HTTPError as e:
            raise PlatformError(f"screening claim failed: {e}") from e
        if resp.status_code != 200:
            if resp.status_code == 409:
                # A settings revision can change between the cached preflight
                # and the atomic claim. Drop the cache so the next sweep heals
                # immediately instead of repeating the stale claim for a minute.
                self._review_settings = None
                self._review_settings_fetched_at = 0.0
            raise PlatformError(
                f"screening claim rejected ({resp.status_code}): {resp.text[:200]}"
            )
        # The nested signed V13 runtime lease keeps UUID fields strict. Parse
        # the HTTP JSON bytes as JSON, where UUID strings are the wire form.
        try:
            return ScreenerQueueResponse.model_validate_json(resp.content)
        except ValidationError as error:
            # Platform committed these leases before answering. Recover what
            # settling them needs rather than losing the attempt ids here.
            problems = "; ".join(
                f"{'.'.join(map(str, problem['loc']))}: {problem['msg']}"
                for problem in error.errors(include_url=False, include_input=False)[:3]
            )
            message = f"screening claim response invalid: {problems}"
            try:
                refs = _ClaimedAttemptRefs.model_validate_json(resp.content).items
            except ValidationError:
                logger.error(
                    "unrecoverable screening claim response; ids=%s",
                    ",".join(sorted(set(_UUID_RE.findall(resp.text)))),
                )
                raise ClaimResponseInvalid(message, ()) from error
            raise ClaimResponseInvalid(message, tuple(refs)) from error

    async def get_review_lineage(
        self, agent_id: UUID, *, attempt_id: UUID, artifact_sha256: str
    ) -> ReviewLineagePacket:
        """Fetch and bind the lineage-scoped review packet for one leased attempt.

        The packet must name exactly this agent, attempt and artifact; anything
        else is refused so a stale or crossed packet can never scope a review.
        """
        url = f"{self._base}{_PREFIX}/agent/{agent_id}/review-lineage"
        resp = await self._request_with_transient_retries(
            "POST",
            url,
            operation="lineage packet",
            capability="download",
            params={"attempt_id": str(attempt_id)},
        )
        try:
            packet = ReviewLineagePacket.model_validate(resp.json())
        except (ValueError, ValidationError) as error:
            # json.JSONDecodeError is a ValueError; the worker's lineage
            # fallback keys on PlatformError.
            raise PlatformError("lineage packet response is invalid") from error
        if (
            packet.agent_id != agent_id
            or packet.attempt_id != attempt_id
            or packet.artifact_sha256 != artifact_sha256.lower()
        ):
            raise PlatformError("lineage packet does not match the claimed attempt")
        return packet

    async def get_artifact(
        self, agent_id: UUID, *, attempt_id: UUID | None = None
    ) -> ArtifactResponse:
        """Get a presigned tarball download URL for ``agent_id``.

        Pass the claim ``attempt_id`` so the platform can bind the download to
        the active screening lease.
        """
        url = f"{self._base}{_PREFIX}/agent/{agent_id}/artifact"
        params = {"attempt_id": str(attempt_id)} if attempt_id is not None else None
        resp = await self._request_with_transient_retries(
            "GET",
            url,
            operation="artifact",
            capability="download",
            params=params,
        )
        return ArtifactResponse.model_validate(resp.json())

    async def claim_l2_report_canary(
        self,
        *,
        instance_id: str,
        settings_revision: int,
        settings_checksum: str,
    ) -> dict[str, Any] | None:
        """Claim an isolated, non-authoritative L2 audit only when idle.

        The settings are this worker's node-effective posture. The worker also
        declares that it applies a canary's pinned posture, so Platform may
        lease it a pinned canary even while that node posture is not current.
        """
        url = f"{self._base}{_PREFIX}/l2-report-canaries/claim"
        try:
            resp = await self._client.post(
                url,
                json={
                    "instance_id": instance_id,
                    "settings_revision": settings_revision,
                    "settings_checksum": settings_checksum,
                    "accepts_review_settings_override": True,
                },
                headers=await self._auth_headers("queue"),
            )
        except httpx.HTTPError as error:
            raise PlatformError(f"L2 canary claim failed: {error}") from error
        if resp.status_code != 200:
            raise PlatformError(
                f"L2 canary claim rejected ({resp.status_code}): {resp.text[:200]}"
            )
        value = resp.json()
        if value is not None and not isinstance(value, dict):
            raise PlatformError("L2 canary claim response is invalid")
        return value

    async def complete_l2_report_canary(
        self,
        canary_id: UUID,
        *,
        lease_token: str,
        lease_expires_at: datetime,
        status: str,
        report: dict[str, Any],
        error_code: str | None,
    ) -> None:
        """Commit one idempotent report within its lease; never post a verdict."""
        url = f"{self._base}{_PREFIX}/l2-report-canaries/{canary_id}/complete"
        body = {
            "lease_token": lease_token,
            "status": status,
            "report": report,
            "error_code": error_code,
        }
        last_error = "L2 canary completion did not run"
        for retry_index in range(len(_TRANSIENT_PLATFORM_RETRY_DELAYS) + 1):
            try:
                headers = await self._auth_headers("verdict")
            except PlatformAuthUnavailable:
                raise
            except PlatformError as error:
                last_error = f"L2 canary completion auth refresh failed: {error}"
                transient = True
            else:
                try:
                    resp = await self._client.post(url, json=body, headers=headers)
                except httpx.HTTPError as error:
                    last_error = f"L2 canary completion failed: {error}"
                    transient = True
                else:
                    if resp.status_code == 200:
                        return
                    last_error = (
                        f"L2 canary completion rejected ({resp.status_code}): "
                        f"{resp.text[:200]}"
                    )
                    transient = _is_transient_platform_status(resp.status_code)
            if not transient or retry_index >= len(_TRANSIENT_PLATFORM_RETRY_DELAYS):
                raise PlatformError(last_error)
            delay = _TRANSIENT_PLATFORM_RETRY_DELAYS[retry_index]
            if datetime.now(UTC) + timedelta(seconds=delay + 1) >= lease_expires_at:
                raise PlatformError(f"{last_error}; no lease time remains for retry")
            logger.warning(
                "%s; retrying report-only completion in %.0fs", last_error, delay
            )
            await asyncio.sleep(delay)
        raise PlatformError(last_error)  # pragma: no cover

    async def record_verification_receipt(
        self,
        agent_id: UUID,
        *,
        attempt_id: UUID,
        artifact_sha256: str,
        policy_version: int,
        check_code: str,
        evidence_sha256: str,
        image_sha256: str | None = None,
    ) -> None:
        """Record trusted mechanical evidence before the attempt settles.

        A rejected or lost write leaves the Platform readiness view as
        `not_recorded`; it never creates a synthetic pass.
        """
        await self._request_with_transient_retries(
            "POST",
            f"{self._base}{_PREFIX}/agent/{agent_id}/verification-receipts",
            operation="verification receipt",
            capability="verdict",
            accepted_status=204,
            transport_verb="transport",
            include_error_body=False,
            include_transport_detail=False,
            json={
                "attempt_id": str(attempt_id),
                "artifact_sha256": artifact_sha256,
                "policy_version": policy_version,
                "check_code": check_code,
                "evidence_sha256": evidence_sha256,
                "image_sha256": image_sha256,
            },
            timeout=30,
        )

    async def submit_result(
        self,
        agent_id: UUID,
        *,
        signature: str,
        passed: bool,
        policy_version: int,
        detail: str = "",
        attempt_id: UUID,
        outcome: ScreenResultOutcome | None = None,
        manifest_digest: str | None = None,
        finding_digest: str | None = None,
        review_audit_digest: str | None = None,
        adjudication_digest: str | None = None,
        review_notes_digest: str | None = None,
        review_settings_revision: int | None = None,
        review_settings_instance_id: str | None = None,
        review_settings_scope: str | None = None,
        review_settings_checksum: str | None = None,
        reason_code: str | None = None,
        private_failure_detail: str | None = None,
        private_failure_log_tail: str | None = None,
        evidence: list[ScreenEvidenceItem] | None = None,
        finding: SourceReviewFinding | None = None,
        review_audit: ScreenReviewAudit | None = None,
        adjudication: SourceReviewAdjudication | None = None,
        completion_receipt_signature: str | None = None,
        review_notes: list[SourceReviewNote] | None = None,
        image_sha256: str | None = None,
        image_size_bytes: int | None = None,
        image_id: str | None = None,
        image_ref: str | None = None,
        image_upload_id: UUID | None = None,
        build_only: bool = False,
        deferred_source_review: bool = False,
        policy_only: bool = False,
    ) -> ScreenResultResponse:
        """Report a signed pass/fail verdict for ``agent_id``."""
        url = f"{self._base}{_PREFIX}/agent/{agent_id}/result"
        payload = ScreenResultRequest(
            screener_hotkey=self._config.screener_hotkey,
            signature=signature,
            passed=passed,
            policy_version=policy_version,
            detail=detail,
            attempt_id=attempt_id,
            outcome=outcome,
            manifest_digest=manifest_digest,
            finding_digest=finding_digest,
            review_audit_digest=review_audit_digest,
            adjudication_digest=adjudication_digest,
            review_notes_digest=review_notes_digest,
            review_settings_revision=review_settings_revision,
            review_settings_instance_id=review_settings_instance_id,
            review_settings_scope=review_settings_scope,
            review_settings_checksum=review_settings_checksum,
            reason_code=reason_code,
            private_failure_detail=private_failure_detail,
            private_failure_log_tail=private_failure_log_tail,
            evidence=evidence,
            finding=finding,
            review_audit=review_audit,
            adjudication=adjudication,
            completion_receipt_signature=completion_receipt_signature,
            review_notes=review_notes,
            image_sha256=image_sha256,
            image_size_bytes=image_size_bytes,
            image_id=image_id,
            image_ref=image_ref,
            image_upload_id=image_upload_id,
            build_only=build_only,
            deferred_source_review=deferred_source_review,
            policy_only=policy_only,
        )
        body = payload.model_dump(mode="json")
        last_error = "verdict submit did not run"
        request_sent = False
        response_lost = False
        for retry_index in range(len(_TRANSIENT_PLATFORM_RETRY_DELAYS) + 1):
            try:
                headers = await self._auth_headers("verdict")
            except PlatformAuthUnavailable as error:
                last_error = f"verdict auth refresh failed: {error}"
                if not request_sent:
                    raise PlatformAuthOnlyFailure(last_error) from error
                raise PlatformError(last_error) from error
            except PlatformError as error:
                last_error = f"verdict auth refresh failed: {error}"
            else:
                try:
                    # Once dispatched, a transport failure may hide a committed
                    # verdict. Later auth failures must not erase that ambiguity.
                    request_sent = True
                    resp = await self._client.post(url, json=body, headers=headers)
                except httpx.HTTPError as error:
                    response_lost = True
                    last_error = f"verdict submit failed: {error}"
                else:
                    if resp.status_code == 200:
                        return ScreenResultResponse.model_validate(resp.json())
                    if not _is_transient_platform_status(resp.status_code):
                        # A previous dispatch may already have committed its
                        # verdict. A later rejection cannot prove otherwise.
                        if response_lost:
                            raise PlatformError(
                                f"verdict retry rejected ({resp.status_code}) "
                                "after an uncertain dispatch"
                            )
                        raise PlatformRejected(
                            status_code=resp.status_code, body=resp.text
                        )
                    last_error = (
                        f"verdict rejected ({resp.status_code}): {resp.text[:200]}"
                    )
            if retry_index >= len(_TRANSIENT_PLATFORM_RETRY_DELAYS):
                if not request_sent:
                    raise PlatformAuthOnlyFailure(last_error)
                raise PlatformError(last_error)
            delay = _TRANSIENT_PLATFORM_RETRY_DELAYS[retry_index]
            logger.warning(
                "%s; retrying signed verdict in %.0fs",
                last_error,
                delay,
            )
            await asyncio.sleep(delay)
        raise PlatformError(last_error)  # pragma: no cover

    async def upload_screened_image(
        self,
        agent_id: UUID,
        *,
        attempt_id: UUID,
        path: str,
        sha256: str,
        size_bytes: int,
        image_id: str,
        image_ref: str,
    ) -> UUID:
        """Upload an image in bounded parts and return its verified upload id."""
        archive = Path(path)
        if archive.stat().st_size != size_bytes:
            raise PlatformError("screened image changed before multipart upload")
        request = ScreenedImageUploadRequest(
            attempt_id=attempt_id,
            image_upload_id=uuid4(),
            sha256=sha256,
            size_bytes=size_bytes,
            image_id=image_id,
            image_ref=image_ref,
        )
        base_url = f"{self._base}{_PREFIX}/agent/{agent_id}/screened-image-upload"
        upload: ScreenedImageUploadResponse | None = None
        # --- Screener worker upload path uses capability="image_upload" ---
        try:
            response = await self._image_request(
                "POST",
                base_url,
                operation="image upload initiate",
                json=request.model_dump(mode="json"),
                auth_capability="image_upload",
                transient_retry_delays=_IMAGE_INIT_RETRY_DELAYS,
                fleet_owned=True,
            )
            upload = ScreenedImageUploadResponse.model_validate(response.json())
            if upload.image_upload_id != request.image_upload_id:
                raise PlatformError(
                    "image upload initiate response did not honor the idempotency ID"
                )
            completed: list[ScreenedImageCompletedPart] = []
            with archive.open("rb") as handle:
                part_number = 1
                uploaded_bytes = 0
                while uploaded_bytes < size_bytes:
                    part = await asyncio.to_thread(handle.read, upload.part_size_bytes)
                    if not part:
                        raise PlatformError(
                            "screened image ended before declared multipart size"
                        )
                    uploaded_bytes += len(part)
                    part_request = ScreenedImagePartUploadRequest(
                        attempt_id=attempt_id,
                        storage_upload_id=upload.storage_upload_id,
                        part_number=part_number,
                        size_bytes=len(part),
                    )
                    part_response = await self._image_request(
                        "POST",
                        f"{base_url}/{upload.image_upload_id}/part",
                        operation=f"image part {part_number} mint",
                        json=part_request.model_dump(mode="json"),
                        auth_capability="image_upload",
                        transient_retry_delays=_TRANSIENT_PLATFORM_RETRY_DELAYS,
                        fleet_owned=True,
                    )
                    part_upload = ScreenedImagePartUploadResponse.model_validate(
                        part_response.json()
                    )
                    stored = await self._image_request(
                        "PUT",
                        part_upload.upload_url,
                        operation=f"image part {part_number} upload",
                        content=part,
                        headers=part_upload.required_headers,
                        accepted=frozenset({200, 201, 204}),
                        transient_retry_delays=_TRANSIENT_PLATFORM_RETRY_DELAYS,
                        fleet_owned=True,
                    )
                    etag = stored.headers.get("etag")
                    if not etag:
                        raise PlatformError(
                            f"image part {part_number} upload returned no ETag"
                        )
                    completed.append(
                        ScreenedImageCompletedPart(
                            part_number=part_number,
                            etag=etag,
                        )
                    )
                    part_number += 1
            if uploaded_bytes != size_bytes or archive.stat().st_size != size_bytes:
                raise PlatformError(
                    "screened image size changed during multipart upload"
                )
            complete = ScreenedImageUploadCompleteRequest(
                attempt_id=attempt_id,
                storage_upload_id=upload.storage_upload_id,
                sha256=sha256,
                size_bytes=size_bytes,
                image_id=image_id,
                image_ref=image_ref,
                parts=completed,
            )
            completed_response = await self._image_request(
                "POST",
                f"{base_url}/{upload.image_upload_id}/complete",
                operation="image upload complete",
                json=complete.model_dump(mode="json"),
                auth_capability="image_upload",
                transient_retry_delays=_IMAGE_COMPLETE_RETRY_DELAYS,
            )
            ScreenedImageUploadCompleteResponse.model_validate(
                completed_response.json()
            )
            return upload.image_upload_id
        except BaseException:
            if upload is not None:
                with contextlib.suppress(Exception):
                    await asyncio.shield(
                        self._abort_screened_image_upload(
                            base_url,
                            upload,
                            attempt_id=attempt_id,
                        )
                    )
            raise

    async def _image_request(
        self,
        method: str,
        url: str,
        *,
        operation: str,
        auth_capability: str | None = None,
        accepted: frozenset[int] = frozenset({200}),
        transient_retry_delays: tuple[float, ...] = (),
        fleet_owned: bool = False,
        **kwargs: Any,
    ) -> httpx.Response:
        """Retry only explicitly idempotent calls on transient failures.

        With ``fleet_owned`` (a step whose work does not depend on the
        submission), a transport failure or a 5xx left after the retries raises
        :class:`ScreenedImageUploadUnavailable`, which Platform retries
        automatically. Every other failure is a plain :class:`PlatformError`.
        """
        for attempt in range(len(transient_retry_delays) + 1):
            request_kwargs = dict(kwargs)
            if auth_capability is not None:
                request_kwargs["headers"] = await self._auth_headers(auth_capability)
            try:
                response = await self._client.request(
                    method,
                    url,
                    timeout=_IMAGE_REQUEST_TIMEOUT,
                    **request_kwargs,
                )
            except httpx.TransportError as error:
                if attempt < len(transient_retry_delays):
                    await asyncio.sleep(transient_retry_delays[attempt])
                    continue
                transport_error = (
                    ScreenedImageUploadUnavailable if fleet_owned else PlatformError
                )
                raise transport_error(f"{operation} failed: {error}") from error
            if response.status_code in accepted:
                return response
            if attempt < len(transient_retry_delays) and _is_transient_platform_status(
                response.status_code
            ):
                await asyncio.sleep(transient_retry_delays[attempt])
                continue
            message = (
                f"{operation} rejected ({response.status_code}): {response.text[:200]}"
            )
            if fleet_owned and response.status_code >= 500:
                raise ScreenedImageUploadUnavailable(message)
            raise PlatformError(message)
        raise AssertionError("image request retry loop exhausted")

    async def _abort_screened_image_upload(
        self,
        base_url: str,
        upload: ScreenedImageUploadResponse,
        *,
        attempt_id: UUID,
    ) -> None:
        """Best-effort abort so failed multipart parts do not accumulate."""
        request = ScreenedImageUploadAbortRequest(
            attempt_id=attempt_id,
            storage_upload_id=upload.storage_upload_id,
        )
        try:
            response = await self._image_request(
                "POST",
                f"{base_url}/{upload.image_upload_id}/abort",
                operation="image upload abort",
                json=request.model_dump(mode="json"),
                auth_capability="image_upload",
            )
            ScreenedImageUploadAbortResponse.model_validate(response.json())
        except PlatformError as error:
            logger.warning(
                "failed to abort image_upload_id=%s: %s",
                upload.image_upload_id,
                error,
            )
