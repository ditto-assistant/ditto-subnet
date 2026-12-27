"""The screener sweep loop.

One sweep: lease one eligible agent from the platform, screen it through the
build gate, and post a lease-bound signed verdict. Agents are processed one at
a time because builds are heavy and serial execution keeps host load predictable.

A single bad submission or a transient platform error must never stall the loop:
each agent is guarded, and a failed platform call is logged and retried next
sweep. The loop drains promptly when the queue is non-empty and sleeps
``poll_seconds`` when it is idle, exiting cleanly when ``stop`` is set.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import logging
import os
import re
import socket
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast
from uuid import uuid4

from pydantic import ValidationError

from ditto_screener import __version__
from ditto_screener.errors import (
    PlatformAuthOnlyFailure,
    PlatformError,
    PlatformRejected,
)
from ditto_screener.gate import LeaseDeadline
from ditto_screener.heartbeat import (
    DockerHealth,
    FleetRelease,
    HostSpecs,
    ReviewSettingsStatus,
    ScreenerHeartbeatRequest,
    ScreenerProgress,
    ScreenerProgressStage,
    ScreenerRuntimeState,
    collect_fleet_release,
    collect_host_specs,
    probe_docker_health,
)
from ditto_screener.platform import ClaimedAttemptRef, ClaimResponseInvalid
from ditto_screener.policy import (
    PolicyEvidence,
    ScreeningOutcome,
    builtin_policy_manifest,
    core_decision,
)
from ditto_screener.review_settings import (
    MAX_SHADOW_PROVIDER_STAGES,
    EffectiveReviewSettings,
    ProbeBatteryObservationRequest,
    ShadowReviewObservationRequest,
    ShadowReviewUsage,
    bootstrap_review_settings,
)
from ditto_screener.review_usage import ReviewUsageCollector, collect_review_usage
from ditto_screener.router_screen import build_signed_router_source_screen
from ditto_screener.signing import (
    sign_completion_receipt,
    sign_heartbeat,
    sign_verdict,
)
from ditto_screener.verification_receipts import mechanical_evidence_sha256
from ditto_screening_protocol import (
    SCREENING_FLOOR_POLICY_VERSION,
    SCREENING_POLICY_VERSION,
    STRICT_TWO_OUTCOME_POLICY_VERSION,
    ReviewLineagePacket,
    ScreenerQueueItem,
    ScreenEvidenceItem,
    ScreeningReviewUsageRequest,
    ScreenResultOutcome,
    ScreenReviewAudit,
    SourceReviewAdjudication,
    SourceReviewFinding,
    SourceReviewNote,
    source_review_notes_digest,
)
from ditto_screening_protocol.private_failure import (
    PRIVATE_FAILURE_DETAIL_LIMIT,
    PRIVATE_FAILURE_LOG_TAIL_LIMIT,
    private_failure_text,
)
from ditto_screening_protocol.reason_codes import (
    EXECUTOR_ISOLATION_UNAVAILABLE,
    SOURCE_REVIEW_PROVIDER_CREDITS_EXHAUSTED,
    WORKER_CLAIM_NOT_STARTED,
)

if TYPE_CHECKING:
    from uuid import UUID

    from ditto_screener.config import ScreenerConfig
    from ditto_screener.gate import BuildGate, BuiltImageArtifact
    from ditto_screener.heartbeat import SystemMetricsCollector
    from ditto_screener.l2_review import L2RunResult
    from ditto_screener.platform import PlatformClient
    from ditto_screener.readiness import ReadinessServer

logger = logging.getLogger(__name__)

EXACT_CROSS_MINER_DUPLICATE = "exact-cross-miner-duplicate"
# A durable claim this worker settled before fetching or running anything of
# the artifact. Platform retries it automatically (INFRA_AUTO_RETRY_REASON_CODES).
CLAIM_NOT_STARTED_REASON_CODE = WORKER_CLAIM_NOT_STARTED


# Shadow mode appends this after the deciding evidence. It records sandbox
# headroom and never changes the typed outcome, so it must not become the
# public reason or a private-failure cause.
_SEED_ENVELOPE_OBSERVATION = "seed-envelope-usage"
# Likewise the tool-catalog probe's request-size record on every probed screen.
_PROBE_OBSERVATIONS = frozenset(
    {_SEED_ENVELOPE_OBSERVATION, "tool-catalog-request-size"}
)
# Shadow probe failures sit beside an outcome they did not decide.
_SHADOW_PROBE_PREFIXES = ("seed-", "tool-catalog-")
_PRIVATE_BUILD_FAILURE_CODES = frozenset(
    {"docker-build", "docker-build-infrastructure", "docker-build-timeout"}
)


# After a review gateway 402 the worker stops claiming, then lets one claim
# through as a probe; each further 402 doubles the pause up to the cap. A
# funded account therefore costs at most one attempt per worker per window.
CREDITS_PAUSE_INITIAL_SECONDS = 300.0
CREDITS_PAUSE_MAX_SECONDS = 1800.0


def _verdict_reason_code(
    outcome: ScreenResultOutcome,
    evidence: tuple[PolicyEvidence, ...],
) -> str | None:
    """Infer a reason for legacy decisions without an explicit deciding code.

    Seed and tool-catalog observations are appended last so they survive the
    evidence cap. Treating that tail as the reason relabels a quarantine or
    pass as a probe failure. The probes decide only deterministic rejections; successful
    oracle observations cannot explain a quarantine or inconclusive outcome.
    """
    if outcome == ScreenResultOutcome.PASS_INCONCLUSIVE:
        return "source-review-inconclusive"
    if not evidence:
        return None
    shadow_seed = outcome != ScreenResultOutcome.DETERMINISTIC_REJECT
    for item in reversed(evidence):
        if item.code in _PROBE_OBSERVATIONS:
            continue
        if shadow_seed and item.code.startswith(_SHADOW_PROBE_PREFIXES):
            continue
        if outcome in {
            ScreenResultOutcome.QUARANTINE,
            ScreenResultOutcome.INCONCLUSIVE,
        } and item.code in {"behavioral-oracle-passed", "challenge-observed"}:
            continue
        return item.code
    # No deciding evidence remains; do not reintroduce an observation as a reason.
    return None


def _attach_private_failure_feedback(
    outcome: ScreenResultOutcome, reason_code: str | None
) -> bool:
    """Private diagnostics are legal only on a protocol failure outcome.

    Pass and quarantine results cannot carry them. A shadow ``/seed`` code on
    those outcomes used to satisfy the reason check, and constructing the
    signed request then raised ``private failure feedback requires a failure
    outcome``, which the worker replaced with ``worker-result-processing-failed``.
    """
    if outcome in {
        ScreenResultOutcome.RETRYABLE_INFRA,
        ScreenResultOutcome.INCONCLUSIVE,
    }:
        return True
    if outcome != ScreenResultOutcome.DETERMINISTIC_REJECT:
        return False
    return reason_code in _PRIVATE_BUILD_FAILURE_CODES or (
        reason_code or ""
    ).startswith(_SHADOW_PROBE_PREFIXES)


def _private_failure_feedback(detail: str, reason_code: str | None) -> str:
    """Make a useful private failure message without exposing challenge bodies."""
    if reason_code is None:
        return detail
    status = reason_code.removeprefix("challenge-http-")
    if status.isdecimal() and len(status) == 3:
        return (
            "The isolated behavioral-oracle request to this submission's /run "
            f"endpoint returned HTTP {status}. Ensure /run accepts the canonical "
            "DittoBench request envelope."
        )
    if reason_code == "challenge-http-failure":
        return (
            "The isolated behavioral-oracle request to this submission's /run "
            "endpoint failed before a usable HTTP response."
        )
    if reason_code == "challenge-transport-failure":
        return (
            "The isolated behavioral-oracle request could not reach this "
            "submission's /run endpoint."
        )
    return detail


# v6 adds the announced host specs (CPU/RAM/disk). A worker that cannot read
# its own hardware still reports at v5 rather than going dark.
_HEARTBEAT_PROTOCOL_VERSION = 8
_HEARTBEAT_PROTOCOL_VERSION_WITHOUT_HOST_SPECS = 5
_SYSTEMD_WORKER_CGROUP = re.compile(
    r"(?:^|/)ditto-screener-worker@([1-9][0-9]*)\.service(?:/|$)"
)


def _resolve_instance_id() -> str:
    """Stable per-worker id for the heartbeat (the fleet shares one hotkey).

    On GCE ``gethostname()`` is the instance name (``ditto-screener-prod``,
    ``ditto-screener-fleet-xxxx``). Sanitized to the signed instance_id charset
    (no ':', <=63 chars) so an odd hostname can never break the signing message.
    """
    label = (socket.gethostname() or "screener").split(".", 1)[0]
    cleaned = re.sub(r"[^a-zA-Z0-9._-]", "-", label)[:63].strip("-")
    return cleaned or "screener"


def _systemd_worker_index() -> str | None:
    """Read this service instance's stable systemd worker index when present.

    The pull updater changes worker code and restarts units without needing an
    Ansible converge. Existing hosts therefore cannot depend solely on a newly
    rendered ``Environment=`` line to distinguish their workers. The cgroup
    name is assigned by systemd, not supplied by a miner or a queue payload.
    """
    try:
        cgroups = Path("/proc/self/cgroup").read_text(encoding="utf-8")
    except OSError:
        return None
    for line in cgroups.splitlines():
        match = _SYSTEMD_WORKER_CGROUP.search(line)
        if match is not None:
            return match.group(1)
    return None


def _configured_instance_id(config: ScreenerConfig) -> str:
    """Resolve a per-process telemetry identity without changing node authority."""
    # A specifically configured identity wins. The fleet's legacy env file
    # intentionally carried the node id here, so that exact value means "use
    # the node default" rather than a distinct local worker.
    if config.instance_id and config.instance_id != config.node_id:
        return config.instance_id
    if config.node_id:
        worker_index = _systemd_worker_index()
        if worker_index is not None:
            return f"{config.node_id}-worker-{worker_index}"
    return config.instance_id or config.node_id or _resolve_instance_id()


_HEARTBEAT_MIN_INTERVAL_SECONDS = 120.0
# Active jobs have a dedicated best-effort heartbeat task. Thirty seconds
# keeps the Fleet view useful for operator triage without changing idle fleet
# write volume (which remains throttled by _HEARTBEAT_MIN_INTERVAL_SECONDS).
_ACTIVE_HEARTBEAT_SECONDS = 30.0
# Slice of the lease reserved only for signing and POSTing the verdict. Export,
# multipart upload, and full-byte platform verification are part of the gate and
# must finish before its deadline; they do not consume this final response tail.
_LEASE_SUBMIT_MARGIN_SECONDS = 30.0


class ScreenerWorker:
    """Drains the screener queue, gating each agent and posting a verdict."""

    def __init__(
        self,
        *,
        config: ScreenerConfig,
        platform: PlatformClient,
        gate: BuildGate,
        keypair: Any,
        system_metrics: SystemMetricsCollector | None = None,
        readiness: ReadinessServer | None = None,
        executor_health_probe: Callable[[], DockerHealth] | None = None,
        host_specs_probe: Callable[[], HostSpecs | None] = collect_host_specs,
        fleet_release_probe: Callable[[], FleetRelease] | None = None,
    ) -> None:
        self._config = config
        self._platform = platform
        self._gate = gate
        self._keypair = keypair
        self._system_metrics = system_metrics
        self._readiness = readiness
        self._executor_health_probe = (
            executor_health_probe
            if executor_health_probe is not None
            else functools.partial(
                probe_docker_health,
                docker_host=config.docker_host,
                require_rootless=config.require_rootless_docker,
                docker_bin=config.docker_bin,
            )
        )
        # Hardware is fixed for this boot: sample it once here rather than on
        # every heartbeat, so the announced shape can never disagree with
        # itself between two reports from the same process.
        self._host_specs = host_specs_probe()
        # The build identity is likewise fixed for this process: the fleet
        # updater restarts every worker on activation, so sampling once here
        # is exact and lets Backroom see adoption without SSH (protocol v7).
        self._fleet_release: FleetRelease = (
            fleet_release_probe()
            if fleet_release_probe is not None
            else collect_fleet_release(builtin_policy_version=SCREENING_POLICY_VERSION)
        )
        # Start on the v7 wire so a rolling older Platform keeps accepting
        # heartbeats; switch to signed fixture capability only after its ack.
        self._fixture_protocol_adopted = False
        # A node can run multiple independent local workers. Their enrollment
        # identity remains the shared ``node_id`` while every heartbeat must
        # use its process identity, otherwise Platform overwrites concurrent
        # work from sibling workers in one (hotkey, instance_id) row.
        self._instance_id = _configured_instance_id(config)
        self._active_agent_id: UUID | None = None
        self._active_progress_stage: ScreenerProgressStage | None = None
        self._active_lease_deadline: LeaseDeadline | None = None
        self._active_lease_wall: datetime | None = None
        self._active_attempt_id: Any = None
        self._active_progress_at: int | None = None
        self._job_started_at: int | None = None
        self._credits_pause_until = float("-inf")
        self._credits_pause_seconds = 0.0
        self._last_heartbeat_timestamp = 0
        self._last_heartbeat_monotonic = float("-inf")
        self._last_heartbeat_state: ScreenerRuntimeState | None = None
        # Heartbeats describe the policy this worker is ready to claim now,
        # not merely the newest policy compiled into the binary. A release can
        # intentionally support a rollback range while Platform requires the
        # floor policy; advertising only the ceiling makes a capable dedicated
        # node look unavailable to the capacity controller.
        self._heartbeat_policy_version = SCREENING_POLICY_VERSION
        self._progress_heartbeat_tasks: set[asyncio.Task[None]] = set()
        bootstrap = bootstrap_review_settings(config)
        bootstrap_manifest = builtin_policy_manifest(
            bootstrap.settings.policy_manifest_profile,
            bootstrap.settings.policy_manifest_rotation_id,
        )
        self._review_settings_status = ReviewSettingsStatus(
            revision=bootstrap.revision,
            scope=bootstrap.scope,
            mode=bootstrap.settings.mode,
            checksum=bootstrap.checksum,
            source="bootstrap",
            policy_manifest_profile=bootstrap.settings.policy_manifest_profile,
            policy_manifest_rotation_id=bootstrap.settings.policy_manifest_rotation_id,
            policy_manifest_digest=bootstrap_manifest.digest,
        )

    def _active_lease_path(self) -> Path | None:
        journal = self._config.review_journal_file
        if not journal:
            return None
        return Path(journal).with_name("active-lease.json")

    def _publish_active_lease(self) -> None:
        """Local lease the release updater reads. It is not a verdict.

        Best effort: a local file error must never abort a claimed review, so
        failures are logged and the updater falls back to its drain bound.
        """
        path = self._active_lease_path()
        if path is None or self._active_attempt_id is None:
            return
        deadline = self._active_lease_wall
        # An open lease has no platform deadline. The updater must not invent one.
        if deadline is None:
            return
        body = {
            "agent_id": str(self._active_agent_id),
            "attempt_id": str(self._active_attempt_id),
            "lease_deadline": int(deadline.timestamp()),
            "progress_at": self._active_progress_at or int(time.time()),
            "revision": self._fleet_release.revision,
        }
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_suffix(".json.tmp")
            temporary.write_text(json.dumps(body, sort_keys=True), encoding="utf-8")
            os.replace(temporary, path)
        except OSError as error:
            logger.warning("could not publish the local drain lease: %s", error)

    def _clear_active_lease(self) -> None:
        path = self._active_lease_path()
        if path is None:
            return
        try:
            path.unlink(missing_ok=True)
        except OSError as error:
            logger.warning("could not clear the local drain lease: %s", error)

    def _set_progress(self, stage: ScreenerProgressStage) -> None:
        """Advance public-safe progress without waiting on telemetry I/O."""
        if self._active_agent_id is None or self._job_started_at is None:
            return
        self._active_progress_stage = stage
        self._active_progress_at = int(time.time())
        self._publish_active_lease()
        progress = ScreenerProgress(stage=stage, started_at=self._job_started_at)
        task = asyncio.create_task(
            self._report_heartbeat("screening", force=True, progress_override=progress)
        )
        self._progress_heartbeat_tasks.add(task)
        task.add_done_callback(self._progress_heartbeat_tasks.discard)

    def _screen_deadline(self, lease_deadline: datetime | None) -> LeaseDeadline | None:
        """Monotonic budget for one screen, or ``None`` when the lease is open.

        Converts the platform's wall-clock ``lease_deadline`` into a
        ``loop.time()`` bound and reserves ``_LEASE_SUBMIT_MARGIN_SECONDS`` for
        signing and posting the verdict. A past/near deadline yields a bound in
        the past so the caller skips the build and reports retryable at once.
        """
        if lease_deadline is None:
            return None
        remaining = (
            lease_deadline - datetime.now(UTC)
        ).total_seconds() - _LEASE_SUBMIT_MARGIN_SECONDS
        return LeaseDeadline(asyncio.get_running_loop().time() + remaining)

    async def run_forever(self, stop: asyncio.Event) -> bool:
        """Sweep until ``stop`` is set, sleeping when the queue is empty.

        Returns True when the worker exited because it stayed idle for
        ``idle_exit_seconds``. That check runs only after a sweep has returned,
        so no claim is in flight and no lease can be stranded by the exit.
        """
        logger.info(
            "screener worker started hotkey=%s netuid=%d platform=%s",
            self._config.screener_hotkey,
            self._config.netuid,
            self._config.platform_api_url,
        )
        # A lease file left by a process that died mid-review describes no live
        # work in this process; the updater must not wait on it.
        self._clear_active_lease()
        loop = asyncio.get_running_loop()
        last_work = loop.time()
        idle_limit = self._config.idle_exit_seconds
        while not stop.is_set():
            await self._report_heartbeat("polling")
            try:
                processed = await self._sweep(stop)
            except PlatformError as e:
                logger.warning("sweep failed (retrying next cycle): %s", e)
                processed = 0
            if processed > 0:
                last_work = loop.time()
            elif (
                not stop.is_set()
                and idle_limit is not None
                and loop.time() - last_work >= idle_limit
            ):
                # A failing Platform also counts as idle: an on-demand host that
                # cannot reach work must still power off rather than bill.
                logger.info(
                    "screener worker idle for %.0fs; exiting for host shutdown",
                    loop.time() - last_work,
                )
                return True
            if processed == 0 and not stop.is_set():
                await self._sleep_or_stop(stop, self._config.poll_seconds)
        logger.info("screener worker stopped")
        return False

    async def _report_heartbeat(
        self,
        state: ScreenerRuntimeState,
        *,
        force: bool = False,
        progress_override: ScreenerProgress | None = None,
    ) -> None:
        """Publish privacy-bounded fleet health without gating screening."""
        now_monotonic = time.monotonic()
        if (
            not force
            and state == self._last_heartbeat_state
            and now_monotonic - self._last_heartbeat_monotonic
            < _HEARTBEAT_MIN_INTERVAL_SECONDS
        ):
            return
        try:
            timestamp = max(int(time.time()), self._last_heartbeat_timestamp + 1)
            # Allocate before network I/O so concurrent best-effort stage reports
            # remain strictly ordered even if they arrive out of order.
            self._last_heartbeat_timestamp = timestamp
            metrics = (
                await asyncio.to_thread(self._system_metrics.collect)
                if self._system_metrics is not None
                else None
            )
            progress = progress_override or (
                ScreenerProgress(
                    stage=self._active_progress_stage,
                    started_at=self._job_started_at,
                )
                if state == "screening"
                and self._active_progress_stage is not None
                and self._job_started_at is not None
                else None
            )
            host_specs = self._host_specs
            protocol_version = (
                _HEARTBEAT_PROTOCOL_VERSION
                if host_specs is not None and self._fixture_protocol_adopted
                else (
                    7
                    if host_specs is not None
                    else _HEARTBEAT_PROTOCOL_VERSION_WITHOUT_HOST_SPECS
                )
            )
            release = (
                self._fleet_release
                if protocol_version >= 8
                else self._fleet_release.model_copy(update={"source_fixture_v1": False})
                if protocol_version >= 7
                else None
            )
            policy_version = self._heartbeat_policy_version
            nonce = uuid4()
            signature = sign_heartbeat(
                self._keypair,
                screener_hotkey=self._config.screener_hotkey,
                software_version=__version__,
                protocol_version=protocol_version,
                policy_version=policy_version,
                state=state,
                active_agent_id=self._active_agent_id,
                instance_id=self._instance_id,
                progress=progress,
                system_metrics=metrics,
                review_settings=self._review_settings_status,
                host_specs=host_specs,
                release=release,
                timestamp=timestamp,
                nonce=nonce,
            )
            request = ScreenerHeartbeatRequest(
                screener_hotkey=self._config.screener_hotkey,
                software_version=__version__,
                protocol_version=protocol_version,
                policy_version=policy_version,
                state=state,
                active_agent_id=self._active_agent_id,
                instance_id=self._instance_id,
                progress=progress,
                system_metrics=metrics,
                review_settings=self._review_settings_status,
                host_specs=host_specs,
                release=release,
                nonce=nonce,
                timestamp=timestamp,
                signature=signature,
            )
            response = await self._platform.submit_heartbeat(request)
            if response.accepted:
                self._fixture_protocol_adopted = getattr(
                    response, "source_fixture_v1_heartbeat_supported", False
                )
            if (
                response.accepted
                and response.lease_deadline is not None
                and self._active_lease_deadline is not None
            ):
                renewed = self._screen_deadline(response.lease_deadline)
                if renewed is not None:
                    self._active_lease_deadline.renew(renewed.expires_at)
                    # Keep the updater's local view on the renewed Platform
                    # lease, or a live review looks expired after one TTL.
                    self._active_lease_wall = response.lease_deadline
                    self._publish_active_lease()
        except Exception as error:  # noqa: BLE001 - observability is best effort
            self._fixture_protocol_adopted = False
            logger.warning("screener heartbeat failed (screening continues): %s", error)
        finally:
            # Throttle an older platform that has not deployed the optional
            # heartbeat endpoint yet; mixed deployment states remain safe.
            self._last_heartbeat_monotonic = now_monotonic
            self._last_heartbeat_state = state

    async def _heartbeat_while_active(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), timeout=_ACTIVE_HEARTBEAT_SECONDS)
            except TimeoutError:
                await self._report_heartbeat("screening", force=True)

    async def _sweep(self, stop: asyncio.Event) -> int:
        """Lease and screen the next eligible agent; return how many were done."""
        if self._config.require_rootless_docker:
            executor_health = await asyncio.to_thread(self._executor_health_probe)
            if executor_health.status == "unavailable":
                if self._readiness is not None:
                    self._readiness.set_unready()
                logger.warning(
                    "rootless Docker unavailable before claim; waiting for MIG "
                    "autohealing without leasing work"
                )
                return 0
            if self._readiness is not None:
                self._readiness.set_ready()
        review_settings = await self._platform.get_review_settings(self._instance_id)
        self._gate.apply_review_settings(review_settings)
        manifest = builtin_policy_manifest(
            review_settings.settings.policy_manifest_profile,
            review_settings.settings.policy_manifest_rotation_id,
        )
        self._review_settings_status = ReviewSettingsStatus(
            revision=review_settings.revision,
            scope=review_settings.scope,
            mode=review_settings.settings.mode,
            checksum=review_settings.checksum,
            source=self._platform.review_settings_source,
            policy_manifest_profile=review_settings.settings.policy_manifest_profile,
            policy_manifest_rotation_id=review_settings.settings.policy_manifest_rotation_id,
            policy_manifest_digest=manifest.digest,
        )
        required_policy = await self._platform.get_required_policy_version()
        if required_policy > SCREENING_POLICY_VERSION:
            raise PlatformError(
                "screening policy newer than this build before claim: platform "
                f"requires {required_policy}, worker supports "
                f"{SCREENING_POLICY_VERSION}. The platform activates each policy "
                "version on a schedule; deploy a build implementing the target "
                "version before its activation time."
            )
        if required_policy < SCREENING_FLOOR_POLICY_VERSION:
            raise PlatformError(
                "screening policy older than this build supports before claim: "
                f"platform requires {required_policy}, worker supports "
                f"{SCREENING_FLOOR_POLICY_VERSION}-{SCREENING_POLICY_VERSION}"
            )
        # A mixed-fleet platform may require the older policy during a
        # scheduled activation window; screen under exactly what it requires.
        screen_version = min(required_policy, SCREENING_POLICY_VERSION)
        if screen_version != self._heartbeat_policy_version:
            self._heartbeat_policy_version = screen_version
            # Correct the startup/previous-policy heartbeat before claiming so
            # the capacity controller can admit this node during a rollback.
            await self._report_heartbeat("polling", force=True)
        # A drain's SIGTERM can land during any await above. Once claim_next
        # returns the lease is durable, so a stopping worker must not claim.
        if stop.is_set():
            return 0
        if self._credits_paused():
            return 0
        try:
            queue = await self._platform.claim_next(
                policy_version=screen_version,
                review_settings=review_settings,
                instance_id=self._instance_id,
            )
        except ClaimResponseInvalid as error:
            logger.error("%s", error)
            await self._fail_unstarted_claims(
                error.attempts,
                policy_version=screen_version,
                review_settings=review_settings,
                error=error,
            )
            return 0
        claim_received_at = int(time.time())
        if queue.required_policy_version != required_policy:
            policy_changed = PlatformError(
                "platform changed screening policy during claim: expected "
                f"{required_policy}, received {queue.required_policy_version}"
            )
            logger.warning("%s", policy_changed)
            await self._fail_unstarted_claims(
                queue.items,
                policy_version=screen_version,
                review_settings=review_settings,
                error=policy_changed,
            )
            return 0
        if not queue.items:
            from ditto_screener.l2_report_canary import consume as consume_l2_canary

            canary_claimed = False

            def on_canary_claim(claim):  # type: ignore[no-untyped-def]
                nonlocal canary_claimed
                canary_claimed = True
                self._active_agent_id = claim.agent_id
                self._job_started_at = int(time.time())
                self._set_progress("preparing")

            canary_heartbeat_stop = asyncio.Event()
            canary_heartbeat = asyncio.create_task(
                self._heartbeat_while_active(canary_heartbeat_stop)
            )
            try:
                if await consume_l2_canary(
                    config=self._config,
                    platform=self._platform,
                    primary_gate=self._gate,
                    settings=review_settings,
                    instance_id=self._instance_id,
                    on_claim=on_canary_claim,
                    progress=self._set_progress,
                ):
                    return 1
            finally:
                canary_heartbeat_stop.set()
                await canary_heartbeat
                if canary_claimed:
                    progress_tasks = tuple(self._progress_heartbeat_tasks)
                    for task in progress_tasks:
                        task.cancel()
                    await asyncio.gather(*progress_tasks, return_exceptions=True)
                    self._progress_heartbeat_tasks.clear()
                    self._active_agent_id = None
                    self._active_progress_stage = None
                    self._job_started_at = None
                    await self._report_heartbeat("polling", force=True)
            # Only an idle primary worker may consume the optional shadow lane;
            # the Platform serializes its global budget and active assessment.
            from ditto_screener.conversation_worker import consume

            heartbeat_stop = asyncio.Event()
            heartbeat = asyncio.create_task(
                self._heartbeat_while_active(heartbeat_stop)
            )
            try:
                return int(await consume(self._config, self._platform))
            finally:
                heartbeat_stop.set()
                await heartbeat
        logger.info("screener sweep: %d agent(s) to screen", len(queue.items))
        done = 0
        for index, item in enumerate(queue.items):
            # The first claimed item is always screened, even when stop arrived
            # during the claim: _screen_one publishes the lease the drain waits
            # on. Any further item has not started and is settled instead.
            item_policy_version = item.policy_version or screen_version
            unstarted_error: PlatformError | None = None
            if index and stop.is_set():
                unstarted_error = PlatformError(
                    "screener worker stopped before starting this claimed attempt"
                )
            elif not (
                SCREENING_FLOOR_POLICY_VERSION
                <= item_policy_version
                <= SCREENING_POLICY_VERSION
            ):
                unstarted_error = PlatformError(
                    "claimed item policy is outside this worker's supported range: "
                    f"{item_policy_version}"
                )
                logger.warning("%s", unstarted_error)
            if unstarted_error is not None:
                await self._fail_unstarted_claims(
                    queue.items[index:],
                    policy_version=screen_version,
                    review_settings=review_settings,
                    error=unstarted_error,
                )
                return done
            await self._screen_one(
                item,
                policy_version=item_policy_version,
                normal_review_settings=review_settings,
                received_at=claim_received_at,
            )
            done += 1
        return done

    def _credits_paused(self) -> bool:
        remaining = self._credits_pause_until - time.monotonic()
        if remaining <= 0:
            return False
        logger.warning(
            "review gateway credits exhausted (HTTP 402); not claiming for "
            "another %ds so the queue keeps its attempts. Fund the review "
            "account or switch the endpoint's billing.",
            int(remaining),
        )
        return True

    def _observe_credits(self, reason_code: str | None) -> None:
        """Pause claiming after a 402; any other outcome means the account works."""
        if reason_code != SOURCE_REVIEW_PROVIDER_CREDITS_EXHAUSTED:
            self._credits_pause_seconds = 0.0
            self._credits_pause_until = float("-inf")
            return
        self._credits_pause_seconds = min(
            CREDITS_PAUSE_MAX_SECONDS,
            max(CREDITS_PAUSE_INITIAL_SECONDS, self._credits_pause_seconds * 2),
        )
        self._credits_pause_until = time.monotonic() + self._credits_pause_seconds
        logger.error(
            "review gateway credits exhausted (HTTP 402): pausing claims for %ds",
            int(self._credits_pause_seconds),
        )

    async def _review_lineage(
        self, item: ScreenerQueueItem, attempt_id: UUID
    ) -> ReviewLineagePacket | None:
        """The attempt's lineage packet, or None for an ordinary full review.

        A packet that cannot be fetched never blocks screening: the attempt
        falls back to the full review it would have had without a lineage.

        The packet is requested even when the claim named no parent: under
        the released-base lineage mode Platform may bind a declared, already
        screened public base at packet time, and otherwise answers 409. The
        bound reference may also differ from the claim-time parent.
        """
        try:
            packet = await self._platform.get_review_lineage(
                item.agent_id, attempt_id=attempt_id, artifact_sha256=item.sha256
            )
        except (PlatformError, ValidationError, ValueError) as error:
            if item.lineage_parent_agent_id is None:
                # The ordinary case for a first submission: no reference.
                logger.info(
                    "agent_id=%s no lineage reference; full review: %s",
                    item.agent_id,
                    str(error)[:120],
                )
            else:
                logger.warning(
                    "agent_id=%s lineage packet unavailable; full review: %s",
                    item.agent_id,
                    str(error)[:200],
                )
            return None
        logger.info(
            "agent_id=%s lineage parent=%s reference=%s scope=%s changed_files=%d "
            "rulings=%d findings=%d",
            item.agent_id,
            packet.parent.agent_id,
            packet.reference_kind or "same_owner_version",
            packet.scope.value,
            packet.changed_file_count,
            len(packet.rulings),
            len(packet.findings),
        )
        return packet

    async def _screen_one(
        self,
        item: ScreenerQueueItem,
        *,
        policy_version: int,
        normal_review_settings: EffectiveReviewSettings | None = None,
        received_at: int | None = None,
    ) -> None:
        """Gate one agent and post its signed verdict. Never raises.

        ``received_at`` is when the claim carrying ``item`` arrived. Its signed
        runtime lease is checked for freshness against that time once, not
        against the clock at each later use.
        """
        agent_id = item.agent_id
        if item.attempt_id is None:
            # Platform creates an attempt for every claim; without one there
            # is nothing to screen under or sign a result against.
            logger.error(
                "claimed agent_id=%s without a screening attempt id; skipping it",
                agent_id,
            )
            return
        attempt_id = item.attempt_id
        self._active_agent_id = agent_id
        self._active_lease_deadline = self._screen_deadline(item.lease_deadline)
        self._active_lease_wall = item.lease_deadline
        self._active_attempt_id = attempt_id
        self._job_started_at = int(time.time())
        if received_at is None:
            received_at = self._job_started_at
        self._set_progress("preparing")
        heartbeat_stop = asyncio.Event()
        heartbeat_task = asyncio.create_task(
            self._heartbeat_while_active(heartbeat_stop)
        )
        result_submission_started = False
        result_applied = False
        normal_review_settings = normal_review_settings or bootstrap_review_settings(
            self._config
        )
        applied_canary_settings = False
        effective_review_settings = normal_review_settings
        try:
            if item.review_settings_override is not None:
                override = await self._platform.get_review_settings_revision(
                    item.review_settings_override.revision
                )
                if (
                    override.revision != item.review_settings_override.revision
                    or override.scope != item.review_settings_override.scope
                    or override.checksum != item.review_settings_override.checksum
                ):
                    raise PlatformError(
                        "claimed review settings override does not match Platform"
                    )
                self._gate.apply_review_settings(override)
                effective_review_settings = override
                applied_canary_settings = True
            screened_image: BuiltImageArtifact | None = None
            screened_image_upload_id: UUID | None = None

            async def record_mechanical_verification(
                check_code: str, *, image_sha256: str | None = None
            ) -> None:
                if policy_version < 13:
                    return
                try:
                    await self._platform.record_verification_receipt(
                        agent_id,
                        attempt_id=attempt_id,
                        artifact_sha256=item.sha256.lower(),
                        policy_version=policy_version,
                        check_code=check_code,
                        evidence_sha256=mechanical_evidence_sha256(
                            check_code=check_code,
                            artifact_sha256=item.sha256.lower(),
                            image_sha256=image_sha256,
                        ),
                        image_sha256=image_sha256,
                    )
                except PlatformError:
                    # A rolling Platform upgrade or lost receipt transport
                    # must remain visible as `not_recorded`, never become a
                    # false screening failure or a fabricated check pass.
                    logger.warning(
                        "verification receipt not recorded agent_id=%s "
                        "attempt_id=%s check=%s",
                        agent_id,
                        attempt_id,
                        check_code,
                    )

            async def publish_image(image: BuiltImageArtifact) -> None:
                nonlocal screened_image, screened_image_upload_id
                screened_image_upload_id = await self._platform.upload_screened_image(
                    agent_id,
                    attempt_id=attempt_id,
                    path=image.path,
                    sha256=image.sha256,
                    size_bytes=image.size_bytes,
                    image_id=image.image_id,
                    image_ref=image.image_ref,
                )
                screened_image = image
                await record_mechanical_verification(
                    "build_image_digest", image_sha256=image.sha256.lower()
                )

            async def publish_held_image(image: BuiltImageArtifact) -> None:
                # Keep the verified artifact available for exact-attempt private
                # checks while the source decision remains quarantined. Never
                # attach it to the agent or the non-passing verdict.
                await self._platform.upload_screened_image(
                    agent_id,
                    attempt_id=attempt_id,
                    path=image.path,
                    sha256=image.sha256,
                    size_bytes=image.size_bytes,
                    image_id=image.image_id,
                    image_ref=image.image_ref,
                )
                await record_mechanical_verification(
                    "build_image_digest", image_sha256=image.sha256.lower()
                )

            async def record_archive_verification() -> None:
                await record_mechanical_verification("archive_sha")

            async def record_runtime_verification(
                check_code: str, evidence_sha256: str
            ) -> None:
                if policy_version < 13:
                    return
                try:
                    await self._platform.record_verification_receipt(
                        agent_id,
                        attempt_id=attempt_id,
                        artifact_sha256=item.sha256.lower(),
                        policy_version=policy_version,
                        check_code=check_code,
                        evidence_sha256=evidence_sha256,
                    )
                except PlatformError:
                    # An unavailable writer cannot turn an observation into a
                    # check pass. Backroom will retain `not_recorded`.
                    logger.warning(
                        "runtime verification receipt not recorded agent_id=%s "
                        "attempt_id=%s check=%s",
                        agent_id,
                        attempt_id,
                        check_code,
                    )

            # (collector, elapsed ms, lineage scope) of the model review, set
            # only when the gate actually ran for this attempt.
            review_usage_snapshot: (
                tuple[ReviewUsageCollector, int, str | None] | None
            ) = None
            if item.precheck_reason_code is not None:
                if item.precheck_reason_code != EXACT_CROSS_MINER_DUPLICATE:
                    raise PlatformError(
                        "unsupported platform precheck disposition: "
                        f"{item.precheck_reason_code}"
                    )
                result = core_decision(
                    ScreeningOutcome.DETERMINISTIC_REJECT,
                    code=EXACT_CROSS_MINER_DUPLICATE,
                    summary="artifact is an exact cross-miner duplicate",
                    detail="exact cross-miner duplicate",
                    policy_version=policy_version,
                )
            else:
                screen_deadline = self._active_lease_deadline
                if (
                    screen_deadline is not None
                    and screen_deadline.expires_at <= asyncio.get_running_loop().time()
                ):
                    logger.warning(
                        "agent_id=%s claimed with insufficient lease budget; "
                        "reporting infrastructure failure for manual retry",
                        agent_id,
                    )
                    result = core_decision(
                        ScreeningOutcome.RETRYABLE_INFRA,
                        code="lease-budget-exhausted",
                        summary="insufficient screening lease budget at claim",
                        detail="screener error: insufficient lease budget at claim",
                        policy_version=policy_version,
                    )
                else:
                    artifact = await self._platform.get_artifact(
                        agent_id, attempt_id=attempt_id
                    )
                    review_lineage = await self._review_lineage(item, attempt_id)

                    review_started = time.monotonic()
                    with collect_review_usage() as review_usage:
                        result = await self._gate.screen(
                            agent_id=agent_id,
                            attempt_id=attempt_id,
                            bench_version=item.bench_version,
                            miner_hotkey=item.miner_hotkey,
                            sha256=item.sha256,
                            download_url=str(artifact.download_url),
                            progress=self._set_progress,
                            deadline=screen_deadline,
                            publish_image=publish_image,
                            publish_held_image=publish_held_image,
                            record_archive_verification=record_archive_verification,
                            record_runtime_verification=record_runtime_verification,
                            # A build-only item requests the mechanical lane. That
                            # lane is used both for an already-adjudicated rebuild
                            # and for score-first admission when the complete source
                            # and behavioral review is intentionally deferred. It
                            # builds, serves, isolates, and exports the image without
                            # spending private-policy/model budget.
                            build_only=item.build_only,
                            policy_only=item.policy_only,
                            deferred_source_review=item.deferred_source_review,
                            policy_version=policy_version,
                            scored_runtime_evidence=item.scored_runtime_evidence,
                            scored_runtime_evidence_received_at=received_at,
                            review_lineage=review_lineage,
                            sandbox_memory_limit_mib=item.sandbox_memory_limit_mib,
                        )
                    review_usage_snapshot = (
                        review_usage,
                        int((time.monotonic() - review_started) * 1000),
                        review_lineage.scope.value if review_lineage else None,
                    )
            if result.policy_version != policy_version:
                raise PlatformError(
                    "screening decision policy version does not match the claim"
                )
            try:
                shadow_review = self._gate.pop_shadow_review(attempt_id)
                if shadow_review is not None:
                    await self._submit_shadow_review(
                        agent_id=agent_id,
                        attempt_id=attempt_id,
                        artifact_sha256=item.sha256.lower(),
                        result=shadow_review,
                    )
            except Exception as error:
                # Telemetry bugs must not discard the authoritative decision.
                # Exception text can contain private findings or credentials.
                logger.warning(
                    "shadow review telemetry failed attempt_id=%s error_type=%s",
                    attempt_id,
                    type(error).__name__,
                )
            if review_usage_snapshot is not None and not item.build_only:
                await self._submit_review_usage(
                    agent_id=agent_id,
                    attempt_id=attempt_id,
                    artifact_sha256=item.sha256.lower(),
                    snapshot=review_usage_snapshot,
                )
            try:
                battery = self._gate.pop_probe_battery(attempt_id)
                if battery is not None:
                    await self._submit_probe_battery(
                        agent_id=agent_id,
                        attempt_id=attempt_id,
                        artifact_sha256=item.sha256.lower(),
                        summary=battery,
                    )
            except Exception as error:
                # Same rule as the shadow review: report-only telemetry.
                logger.warning(
                    "probe battery telemetry failed attempt_id=%s error_type=%s",
                    attempt_id,
                    type(error).__name__,
                )
            if screened_image is not None:
                await self._emit_router_source_screen(
                    agent_id=agent_id,
                    agent_artifact_sha256=item.sha256.lower(),
                    screened_image_sha256=screened_image.sha256.lower(),
                    policy_version=policy_version,
                )
            # Typed non-verdicts still complete and park the attempt. Reporting
            # removes the false "running" state; Platform requires an exact
            # operator override before it can be claimed again. During a
            # platform-first rolling deploy,
            # an older platform can reject this report safely: the worker logs
            # the failure and the legacy lease-expiry path remains authoritative.
            submits_result = result.submits_verdict or result.outcome in {
                ScreeningOutcome.QUARANTINE,
                ScreeningOutcome.INCONCLUSIVE,
                ScreeningOutcome.PASS_INCONCLUSIVE,
            }
            if not submits_result:
                logger.warning(
                    "screening agent_id=%s outcome=%s manifest=%s; "
                    "no public verdict submitted and lease remains authoritative",
                    agent_id,
                    result.outcome,
                    result.manifest_digest,
                )
                return
            self._set_progress("submitting")
            typed_outcome = ScreenResultOutcome(result.outcome.value)
            passed = typed_outcome in {
                ScreenResultOutcome.PASS,
                ScreenResultOutcome.PASS_INCONCLUSIVE,
            }
            if (
                passed
                and not item.policy_only
                and (screened_image is None or screened_image_upload_id is None)
            ):
                raise PlatformError("passing screen did not publish a prebuilt image")
            is_quarantine = typed_outcome == ScreenResultOutcome.QUARANTINE
            is_audited_result = typed_outcome in {
                ScreenResultOutcome.QUARANTINE,
                ScreenResultOutcome.INCONCLUSIVE,
                ScreenResultOutcome.PASS_INCONCLUSIVE,
            }
            has_review_notes = bool(result.review_notes)
            has_persisted_review_evidence = is_audited_result or has_review_notes
            # The mechanical lane did not collect source-review evidence, so it
            # must never quarantine on that basis. The gate already guarantees
            # this; guard here too so a regression fails loudly.
            if item.build_only and not item.deferred_source_review and is_quarantine:
                raise PlatformError(
                    "build-only screen produced a quarantine outcome for "
                    f"agent_id={agent_id}"
                )
            reason_code = result.reason_code or _verdict_reason_code(
                typed_outcome, result.evidence
            )
            private_failure_detail: str | None = None
            private_failure_log_tail: str | None = None
            if _attach_private_failure_feedback(typed_outcome, reason_code):
                # The public reason stays generic. Preserve the exact bounded
                # diagnostic for the submission owner, with the same sanitizer
                # Platform applies before durable storage. This includes an
                # inconclusive private challenge: a parked result must explain
                # its safe failure class rather than forcing operators to chase
                # an opaque reason code in a worker log.
                feedback = _private_failure_feedback(result.detail, reason_code)
                private_failure_detail = private_failure_text(
                    feedback, limit=PRIVATE_FAILURE_DETAIL_LIMIT
                )
                private_failure_log_tail = private_failure_text(
                    feedback, limit=PRIVATE_FAILURE_LOG_TAIL_LIMIT
                )
            # The bounded review payloads ride along on quarantine so the
            # operator sees WHY, not just a digest. When a source-review
            # finding exists, the signed finding_digest binds that finding;
            # otherwise it anchors the last module evidence digest as before.
            finding = (
                SourceReviewFinding.model_validate(result.finding)
                if is_audited_result and result.finding is not None
                else None
            )
            evidence = (
                [
                    ScreenEvidenceItem(
                        module_id=item.module_id,
                        code=item.code,
                        summary=item.summary,
                        digest=item.digest,
                    )
                    for item in result.evidence
                ]
                if is_audited_result and result.evidence
                else None
            )
            review_audit = (
                ScreenReviewAudit.model_validate(result.review_audit)
                if (
                    typed_outcome == ScreenResultOutcome.PASS_INCONCLUSIVE
                    or (
                        policy_version >= STRICT_TWO_OUTCOME_POLICY_VERSION
                        and typed_outcome == ScreenResultOutcome.INCONCLUSIVE
                    )
                )
                and result.review_audit is not None
                else None
            )
            review_audit_digest = (
                review_audit.canonical_digest() if review_audit is not None else None
            )
            adjudication = (
                SourceReviewAdjudication.model_validate(result.adjudication)
                if result.adjudication is not None
                else None
            )
            adjudication_digest = (
                adjudication.canonical_digest() if adjudication is not None else None
            )
            review_notes = (
                [SourceReviewNote.model_validate(note) for note in result.review_notes]
                if result.review_notes
                else None
            )
            review_notes_digest = (
                source_review_notes_digest(review_notes)
                if review_notes is not None
                else None
            )
            finding_digest = (
                finding.canonical_digest()
                if finding is not None
                else next(
                    (item.digest for item in reversed(result.evidence) if item.digest),
                    None,
                )
                if is_audited_result
                else None
            )
            signature = sign_verdict(
                self._keypair,
                screener_hotkey=self._config.screener_hotkey,
                agent_id=agent_id,
                passed=passed,
                policy_version=policy_version,
                attempt_id=attempt_id,
                outcome=typed_outcome,
                manifest_digest=(
                    result.manifest_digest if has_persisted_review_evidence else None
                ),
                finding_digest=finding_digest,
                review_audit_digest=review_audit_digest,
                adjudication_digest=adjudication_digest,
                review_notes_digest=review_notes_digest,
                deferred_source_review=item.deferred_source_review,
                policy_only=item.policy_only,
                review_settings_revision=(
                    effective_review_settings.revision
                    if effective_review_settings.revision >= 1
                    else None
                ),
                review_settings_instance_id=(
                    self._instance_id
                    if effective_review_settings.revision >= 1
                    else None
                ),
                review_settings_scope=(
                    effective_review_settings.scope
                    if effective_review_settings.revision >= 1
                    else None
                ),
                review_settings_checksum=(
                    effective_review_settings.checksum
                    if effective_review_settings.revision >= 1
                    else None
                ),
                reason_code=reason_code,
                private_failure_detail=private_failure_detail,
                private_failure_log_tail=private_failure_log_tail,
                image_sha256=screened_image.sha256 if screened_image else None,
                image_size_bytes=screened_image.size_bytes if screened_image else None,
                image_id=screened_image.image_id if screened_image else None,
                image_ref=screened_image.image_ref if screened_image else None,
                image_upload_id=screened_image_upload_id,
            )
            completion_receipt_signature = (
                sign_completion_receipt(
                    self._keypair,
                    screener_hotkey=self._config.screener_hotkey,
                    agent_id=agent_id,
                    attempt_id=attempt_id,
                    artifact_sha256=item.sha256.lower(),
                    adjudication_digest=adjudication_digest,
                    receipt=adjudication.completion_receipt,
                )
                if adjudication is not None
                and adjudication.completion_receipt is not None
                and adjudication_digest is not None
                else None
            )
            result_submission_started = True
            resp = await self._platform.submit_result(
                agent_id,
                signature=signature,
                passed=passed,
                policy_version=policy_version,
                detail=result.detail,
                attempt_id=attempt_id,
                outcome=typed_outcome,
                manifest_digest=(
                    result.manifest_digest if has_persisted_review_evidence else None
                ),
                finding_digest=finding_digest,
                review_audit_digest=review_audit_digest,
                adjudication_digest=adjudication_digest,
                review_notes_digest=review_notes_digest,
                review_settings_revision=(
                    effective_review_settings.revision
                    if effective_review_settings.revision >= 1
                    else None
                ),
                review_settings_instance_id=(
                    self._instance_id
                    if effective_review_settings.revision >= 1
                    else None
                ),
                review_settings_scope=(
                    effective_review_settings.scope
                    if effective_review_settings.revision >= 1
                    else None
                ),
                review_settings_checksum=(
                    effective_review_settings.checksum
                    if effective_review_settings.revision >= 1
                    else None
                ),
                reason_code=reason_code,
                private_failure_detail=private_failure_detail,
                private_failure_log_tail=private_failure_log_tail,
                evidence=evidence,
                finding=finding,
                review_audit=review_audit,
                adjudication=adjudication,
                completion_receipt_signature=completion_receipt_signature,
                review_notes=review_notes,
                image_sha256=screened_image.sha256 if screened_image else None,
                image_size_bytes=screened_image.size_bytes if screened_image else None,
                image_id=screened_image.image_id if screened_image else None,
                image_ref=screened_image.image_ref if screened_image else None,
                image_upload_id=screened_image_upload_id,
                build_only=item.build_only,
                deferred_source_review=item.deferred_source_review,
                policy_only=item.policy_only,
            )
            result_applied = True
            if (
                reason_code == EXECUTOR_ISOLATION_UNAVAILABLE
                and self._readiness is not None
            ):
                self._readiness.set_unready()
            self._observe_credits(reason_code)
            logger.info(
                "screened agent_id=%s miner=%s outcome=%s passed=%s "
                "elapsed_s=%d -> %s%s",
                agent_id,
                item.miner_hotkey,
                result.outcome,
                passed,
                int(time.time()) - (self._job_started_at or int(time.time())),
                resp.status,
                f" detail={result.detail!r}" if result.detail else "",
            )
        except PlatformError as error:
            if result_submission_started:
                logger.warning(
                    "verdict for agent_id=%s not applied: %s", agent_id, error
                )
                # A definitive validation rejection or an auth-only failure
                # can be reported immediately. A plain PlatformError may hide
                # an accepted verdict. A 409 can follow an accepted request
                # whose response was lost, so never replace that verdict.
                fallback_reason = None
                if isinstance(error, PlatformRejected) and error.status_code in {
                    400,
                    413,
                    422,
                }:
                    fallback_reason = "worker-verdict-rejected"
                elif isinstance(error, PlatformAuthOnlyFailure):
                    fallback_reason = "worker-verdict-auth-failed"
                if fallback_reason is not None:
                    await self._submit_claim_failure(
                        item=item,
                        attempt_id=attempt_id,
                        policy_version=policy_version,
                        effective_review_settings=effective_review_settings,
                        reason_code=fallback_reason,
                        error=error,
                    )
            else:
                # A claim is already durable. Returning to polling without a
                # terminal result makes Platform infer worker-lease-orphaned
                # five minutes later and discards the actionable cause. Park it
                # immediately with an attempt-bound signed infrastructure result.
                logger.warning(
                    "screening request failed before verdict agent_id=%s: %s",
                    agent_id,
                    error,
                )
                await self._submit_claim_failure(
                    item=item,
                    attempt_id=attempt_id,
                    policy_version=policy_version,
                    effective_review_settings=effective_review_settings,
                    reason_code="worker-platform-request-failed",
                    error=error,
                )
        except Exception as error:  # noqa: BLE001 - one artifact cannot kill worker
            logger.exception(
                "unexpected screening worker failure agent_id=%s", agent_id
            )
            if not result_applied:
                await self._submit_claim_failure(
                    item=item,
                    attempt_id=attempt_id,
                    policy_version=policy_version,
                    effective_review_settings=effective_review_settings,
                    reason_code="worker-result-processing-failed",
                    error=error,
                )
        finally:
            # A review can finish before a later build/image step raises. Do not
            # retain that attempt's private result in the long-lived worker.
            try:
                self._gate.pop_shadow_review(attempt_id)
            except Exception as error:
                logger.warning(
                    "shadow review cleanup failed attempt_id=%s error_type=%s",
                    attempt_id,
                    type(error).__name__,
                )
            heartbeat_stop.set()
            await heartbeat_task
            progress_tasks = tuple(self._progress_heartbeat_tasks)
            for task in progress_tasks:
                task.cancel()
            await asyncio.gather(*progress_tasks, return_exceptions=True)
            self._progress_heartbeat_tasks.clear()
            self._clear_active_lease()
            self._active_agent_id = None
            self._active_attempt_id = None
            self._active_lease_wall = None
            self._active_progress_at = None
            self._active_progress_stage = None
            self._active_lease_deadline = None
            self._job_started_at = None
            if applied_canary_settings:
                self._gate.apply_review_settings(normal_review_settings)
            await self._report_heartbeat("polling", force=True)

    async def _fail_unstarted_claims(
        self,
        items: Sequence[ScreenerQueueItem | ClaimedAttemptRef],
        *,
        policy_version: int,
        review_settings: EffectiveReviewSettings,
        error: Exception,
    ) -> None:
        """Settle claims this worker will not screen instead of dropping them.

        Each lease is durable once ``claim_next`` returns. Dropped, it stays
        ``running`` until Platform infers ``worker-lease-orphaned`` and parks
        the agent for a manual retry. Nothing of the artifact was fetched or
        run, so this fleet-owned code is retried automatically. Each result is
        signed under the attempt's own policy, the only one Platform accepts.
        """
        for item in items:
            if item.attempt_id is None:
                logger.error(
                    "claimed agent_id=%s without a screening attempt id; "
                    "nothing to settle",
                    item.agent_id,
                )
                continue
            await self._submit_claim_failure(
                item=item,
                attempt_id=item.attempt_id,
                policy_version=item.policy_version or policy_version,
                effective_review_settings=review_settings,
                reason_code=CLAIM_NOT_STARTED_REASON_CODE,
                error=error,
            )

    async def _submit_claim_failure(
        self,
        *,
        item: ScreenerQueueItem | ClaimedAttemptRef,
        attempt_id: UUID,
        policy_version: int,
        effective_review_settings: EffectiveReviewSettings,
        reason_code: str,
        error: Exception,
    ) -> None:
        """Best-effort terminal result for a claimed pre-verdict failure.

        This is deliberately a minimal retryable-infrastructure payload. It
        carries no partially normalized policy evidence or image identity, so
        a malformed result cannot poison the fallback that preserves its cause.
        """
        raw_detail = f"screener error: {type(error).__name__}: {error}"
        detail = private_failure_text(raw_detail, limit=PRIVATE_FAILURE_DETAIL_LIMIT)
        log_tail = private_failure_text(
            raw_detail, limit=PRIVATE_FAILURE_LOG_TAIL_LIMIT
        )
        override = item.review_settings_override
        if override is not None:
            review_settings_revision = override.revision
            review_settings_scope = override.scope
            review_settings_checksum = override.checksum
        elif effective_review_settings.revision >= 1:
            review_settings_revision = effective_review_settings.revision
            review_settings_scope = effective_review_settings.scope
            review_settings_checksum = effective_review_settings.checksum
        else:
            review_settings_revision = None
            review_settings_scope = None
            review_settings_checksum = None
        review_settings_instance_id = (
            self._instance_id if review_settings_revision is not None else None
        )
        outcome = ScreenResultOutcome.RETRYABLE_INFRA
        try:
            signature = sign_verdict(
                self._keypair,
                screener_hotkey=self._config.screener_hotkey,
                agent_id=item.agent_id,
                passed=False,
                policy_version=policy_version,
                attempt_id=attempt_id,
                outcome=outcome,
                deferred_source_review=item.deferred_source_review,
                policy_only=item.policy_only,
                review_settings_revision=review_settings_revision,
                review_settings_instance_id=review_settings_instance_id,
                review_settings_scope=review_settings_scope,
                review_settings_checksum=review_settings_checksum,
                reason_code=reason_code,
                private_failure_detail=detail,
                private_failure_log_tail=log_tail,
            )
            response = await self._platform.submit_result(
                item.agent_id,
                signature=signature,
                passed=False,
                policy_version=policy_version,
                detail=detail,
                attempt_id=attempt_id,
                outcome=outcome,
                review_settings_revision=review_settings_revision,
                review_settings_instance_id=review_settings_instance_id,
                review_settings_scope=review_settings_scope,
                review_settings_checksum=review_settings_checksum,
                reason_code=reason_code,
                private_failure_detail=detail,
                private_failure_log_tail=log_tail,
                build_only=item.build_only,
                deferred_source_review=item.deferred_source_review,
                policy_only=item.policy_only,
            )
        except Exception as submit_error:  # noqa: BLE001 - preserve worker liveness
            logger.warning(
                "fallback verdict for agent_id=%s not applied: %s",
                item.agent_id,
                submit_error,
            )
            return
        logger.warning(
            "parked claimed agent_id=%s after worker failure code=%s -> %s",
            item.agent_id,
            reason_code,
            response.status,
        )

    async def _submit_probe_battery(
        self,
        *,
        agent_id: UUID,
        attempt_id: UUID,
        artifact_sha256: str,
        summary: dict[str, Any],
    ) -> None:
        """Best-effort report-only battery leads; never part of the verdict.

        The gate stamps the summary with the revision it ran under; the worker's
        current status may already name a later revision.
        """
        revision = summary.get("settings_revision")
        if not isinstance(revision, int) or revision < 1:
            logger.warning("discarding probe battery without an applied revision")
            return
        try:
            request = ProbeBatteryObservationRequest.model_validate(
                {
                    **summary,
                    "attempt_id": attempt_id,
                    "artifact_sha256": artifact_sha256,
                },
                strict=False,
            )
            await self._platform.submit_probe_battery(agent_id, request)
        except (ValidationError, ValueError, PlatformError) as error:
            logger.warning(
                "probe battery telemetry was not persisted attempt_id=%s error_type=%s",
                attempt_id,
                type(error).__name__,
            )

    async def _submit_review_usage(
        self,
        *,
        agent_id: UUID,
        attempt_id: UUID,
        artifact_sha256: str,
        snapshot: tuple[ReviewUsageCollector, int, str | None],
    ) -> None:
        """Best-effort per-attempt model usage telemetry before the verdict.

        Never raises: a telemetry fault must not discard the decision, and the
        exception text can carry private context, so only its type is logged.
        """
        collector, elapsed_ms, lineage_scope = snapshot
        if collector.empty:
            return
        try:
            await self._platform.submit_review_usage(
                agent_id,
                ScreeningReviewUsageRequest(
                    attempt_id=attempt_id,
                    artifact_sha256=artifact_sha256,
                    stages=collector.entries(),
                    elapsed_ms=max(0, elapsed_ms),
                    lineage_scope=lineage_scope,  # type: ignore[arg-type]
                    budget_stop=collector.budget_stop,
                ),
            )
        except Exception as error:
            logger.warning(
                "review usage telemetry failed attempt_id=%s error_type=%s",
                attempt_id,
                type(error).__name__,
            )

    async def _submit_shadow_review(
        self,
        *,
        agent_id: UUID,
        attempt_id: UUID,
        artifact_sha256: str,
        result: L2RunResult,
    ) -> None:
        """Best-effort telemetry that can never change the signed verdict."""
        settings = self._review_settings_status
        if settings is None or settings.mode != "shadow" or settings.revision < 1:
            logger.warning(
                "discarding shadow result without an applied platform revision"
            )
            return
        try:
            bounded = False

            def bound_text(value: str | None, limit: int) -> str | None:
                nonlocal bounded
                if value is not None and len(value) > limit:
                    bounded = True
                    return value[:limit]
                return value

            def bound_cost(value: float) -> float:
                nonlocal bounded
                cost = min(max(value, 0.0), 25.0)
                bounded |= cost != value
                return cost

            observation = result.observation
            risk_level = cast(
                Literal["low", "medium", "high"] | None, observation.risk_level
            )
            disposition: Literal[
                "safe", "violation", "inconclusive", "retryable_infra"
            ] = (
                "safe"
                if observation.ok and observation.risk_level == "low"
                else "violation"
                if observation.ok
                else "inconclusive"
                if observation.failure_disposition == "inconclusive"
                else "retryable_infra"
            )
            categories = tuple(value[:64] for value in observation.categories[:8])
            response_models = tuple(
                value[:100]
                for value in result.response_models[-MAX_SHADOW_PROVIDER_STAGES:]
            )
            response_providers = tuple(
                value[:100]
                for value in result.response_providers[-MAX_SHADOW_PROVIDER_STAGES:]
            )
            bounded = (
                categories != observation.categories
                or response_models != result.response_models
                or response_providers != result.response_providers
            )
            request = ShadowReviewObservationRequest(
                attempt_id=attempt_id,
                artifact_sha256=artifact_sha256,
                settings_revision=settings.revision,
                settings_scope=settings.scope,
                settings_checksum=settings.checksum,
                disposition=disposition,
                risk_level=risk_level,
                categories=categories,
                finding_digest=observation.finding_digest,
                resolution_basis=bound_text(result.resolution_basis, 80),
                clearance_path=bound_text(result.clearance_path, 100),
                critic_disposition=bound_text(result.critic_disposition, 80),
                adjudicator_disposition=bound_text(result.adjudicator_disposition, 80),
                response_models=response_models,
                response_providers=response_providers,
                usage=ShadowReviewUsage(
                    input_tokens=result.usage.input_tokens,
                    output_tokens=result.usage.output_tokens,
                    cached_input_tokens=result.usage.cached_input_tokens,
                    reasoning_tokens=result.usage.reasoning_tokens,
                    estimated_cost_usd=bound_cost(result.usage.estimated_cost_usd),
                    reported_cost_usd=(
                        bound_cost(result.usage.reported_cost_usd)
                        if result.usage.reported_cost_usd is not None
                        else None
                    ),
                ),
            )
            if bounded:
                logger.info(
                    "bounded shadow review telemetry attempt_id=%s "
                    "original_model_stages=%s original_provider_stages=%s",
                    attempt_id,
                    len(result.response_models),
                    len(result.response_providers),
                )
            await self._platform.submit_shadow_review(agent_id, request)
        except (ValidationError, ValueError, PlatformError) as error:
            # Do not log validation inputs or transport exception messages.
            logger.warning(
                "shadow review telemetry was not persisted attempt_id=%s error_type=%s",
                attempt_id,
                type(error).__name__,
            )

    async def _emit_router_source_screen(
        self,
        *,
        agent_id: UUID,
        agent_artifact_sha256: str,
        screened_image_sha256: str,
        policy_version: int,
    ) -> None:
        """Best-effort shadow router-track source screen. Verdict-neutral.

        Produces a signed, content-addressed router source-screen evidence next
        to the memory verdict. It is shadow-only (``weight_eligible=False``) and
        can never deny a submission or change its signed result. No paired
        held-out router arm is produced today, so ``sample=None`` maps to the
        benign ``INFRASTRUCTURE`` outcome — the opt-in / yes-and default. A future
        held-out arm producer feeds a real sample here without any other change.
        Only the content-addressed digest is logged; never the key or findings.
        """
        settings = self._review_settings_status
        if settings is None or settings.mode != "shadow" or settings.revision < 1:
            return
        try:
            evidence, signature = build_signed_router_source_screen(
                keypair=self._keypair,
                screener_hotkey=self._config.screener_hotkey,
                agent_artifact_sha256=agent_artifact_sha256,
                screened_image_sha256=screened_image_sha256,
                policy_version=policy_version,
                sample=None,
            )
        except Exception as error:  # noqa: BLE001 - shadow track must never raise
            logger.warning(
                "router source screen not produced agent_id=%s: %s",
                agent_id,
                error,
            )
            return
        logger.info(
            "router source screen agent_id=%s outcome=%s evidence_sha256=%s sig_len=%d",
            agent_id,
            evidence.outcome.value,
            evidence.evidence_sha256,
            len(signature),
        )

    async def _sleep_or_stop(self, stop: asyncio.Event, seconds: float) -> None:
        """Sleep up to ``seconds``, waking early if ``stop`` is set."""
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=seconds)
