"""Run one Cathedral eval lease end to end, and the bounded lease loop.

Per lease: create a sealed room -> put ``lease.json`` (mode 600) -> exec the
policy's canonical command exactly -> get ``statement.json`` and
``per_case.jsonl`` -> delete the room and confirm ``deleted`` -> fetch evidence
until it ends in a terminal delete -> self-verify -> submit the bundle.

Nothing else touches the room: any extra action would add a guest receipt and
the bundle would fail ``receipt_shape_rejected``. Every Cathedral-side failure
is reported to Platform as infrastructure with a stable code; a bundle is
never submitted for a room whose deletion was not confirmed.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import json
import logging
import signal
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from functools import partial
from typing import Any, Final

import httpx

from ditto_cathedral_attestation import (
    BUNDLE_SCHEMA,
    LEASE_PATH,
    PER_CASE_PATH,
    STATEMENT_PATH,
    VerificationError,
    verify_bundle,
)

from .cathedral import CathedralClient, CathedralError, CathedralExecFailed
from .config import WorkerConfig, load_config, read_secret_file, template_ok
from .platform import IssuedLease, LeaseInvalid, PlatformClient, PlatformError

logger = logging.getLogger(__name__)

# Failure codes Platform records (infrastructure, never the miner's fault,
# except ``room_exec_failed``, whose exit code says which: 3 = the scorer
# refused or failed the run, 2 = bad lease input, 4/9x = room infrastructure).
FAILURE_CODES: Final = frozenset(
    {
        "cathedral_unavailable",
        "cathedral_evidence_incomplete",
        "cathedral_room_not_deleted",
        "room_exec_failed",
        "room_output_invalid",
        "lease_invalid",
        "lease_expired",
    }
)
STATEMENT_MAX_BYTES: Final = 1 << 16
# Aligned with Platform's RESULT_MAX_BYTES (8 MiB): 5 MiB raw expands to
# ~6.67 MiB base64, leaving ~1.33 MiB headroom for statement_b64 and evidence
# so the worker fails cleanly instead of hitting HTTP 413 on submit.
PER_CASE_MAX_BYTES: Final = 5 * 1024 * 1024
RESULT_MAX_BYTES: Final = 8 * 1024 * 1024
# Time kept back from the lease deadline for get, delete, evidence and submit.
_CLEANUP_MARGIN_SECONDS: Final = 900
_MIN_EXEC_SECONDS: Final = 300
_SUBMIT_ATTEMPTS: Final = 3


class LeaseFailure(Exception):
    def __init__(self, code: str, detail: str) -> None:
        assert code in FAILURE_CODES, code
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


class _CancelledLeaseFailure(LeaseFailure):
    """Internal signal that a lease was cancelled after room cleanup."""


def _keys(issued: IssuedLease) -> dict[str, str]:
    base = hashlib.sha256(
        f"{issued.lease.lease_id}\n{issued.lease.nonce_hex}".encode()
    ).hexdigest()
    return {
        "create": base,
        "put": f"{base}-put",
        "exec": f"{base}-exec",
        "delete": f"{base}-delete",
    }


class LeaseRunner:
    def __init__(
        self,
        config: WorkerConfig,
        cathedral: CathedralClient,
        platform: PlatformClient,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._config = config
        self._cathedral = cathedral
        self._platform = platform
        self._clock = clock

    async def run(self, issued: IssuedLease) -> None:
        """Run one lease and resolve it at Platform.

        Never raises ordinary exceptions; on cancellation, completes room
        cleanup and reports failure to Platform before re-raising.
        """
        lease_id = issued.lease.lease_id
        code, detail = "", ""
        try:
            bundle = await self._attempt(issued)
        except _CancelledLeaseFailure as cancelled:
            logger.warning("cathedral lease %s cancelled: %s", lease_id, cancelled.code)
            await self._resolve_uninterruptible(
                partial(
                    self._platform.report_failure,
                    lease_id,
                    cancelled.code,
                    cancelled.detail,
                ),
                lease_id,
            )
            raise asyncio.CancelledError from None
        except asyncio.CancelledError:
            logger.warning("cathedral lease %s cancelled", lease_id)
            await self._resolve_uninterruptible(
                partial(
                    self._platform.report_failure,
                    lease_id,
                    "cathedral_unavailable",
                    "lease cancelled during shutdown",
                ),
                lease_id,
            )
            raise
        except LeaseFailure as failure:
            logger.warning("cathedral lease %s failed: %s", lease_id, failure.code)
            code, detail = failure.code, failure.detail
        except Exception as error:  # noqa: BLE001 - every lease must resolve
            logger.exception("cathedral lease %s crashed", lease_id)
            code, detail = "cathedral_unavailable", type(error).__name__
        if code:
            await self._resolve(
                partial(self._platform.report_failure, lease_id, code, detail),
                lease_id,
            )
            return
        await self._resolve(
            partial(self._platform.submit_result, lease_id, bundle), lease_id
        )

    async def _resolve_uninterruptible(
        self, call: Callable[[], Awaitable[None]], lease_id: str
    ) -> None:
        task = asyncio.create_task(self._resolve(call, lease_id))
        while True:
            try:
                await asyncio.shield(task)
                return
            except asyncio.CancelledError:
                continue

    async def _resolve(
        self, call: Callable[[], Awaitable[None]], lease_id: str
    ) -> None:
        for attempt in range(1, _SUBMIT_ATTEMPTS + 1):
            try:
                await call()
                return
            except PlatformError as error:
                logger.warning(
                    "cathedral lease %s: Platform call %d failed: %s",
                    lease_id,
                    attempt,
                    error,
                )
                if attempt < _SUBMIT_ATTEMPTS:
                    await asyncio.sleep(min(30.0, 2.0 * attempt))
        logger.error("cathedral lease %s left unresolved at Platform", lease_id)

    def _windows(self, issued: IssuedLease) -> tuple[int, int]:
        """(room lifetime, exec timeout) in seconds, from the lease deadline."""
        remaining = issued.lease.deadline - int(self._clock())
        exec_seconds = min(
            self._config.max_exec_seconds, remaining - _CLEANUP_MARGIN_SECONDS
        )
        if exec_seconds < _MIN_EXEC_SECONDS:
            raise LeaseFailure(
                "lease_expired", f"only {remaining}s left before the lease deadline"
            )
        lifetime = max(
            self._config.min_lifetime_seconds,
            remaining + self._config.lifetime_slack_seconds,
        )
        return lifetime, exec_seconds

    async def _attempt(self, issued: IssuedLease) -> dict[str, Any]:
        policy = issued.policy
        if not template_ok(policy.template):
            raise LeaseFailure("lease_invalid", "runner policy template is malformed")
        lifetime, exec_seconds = self._windows(issued)
        keys = _keys(issued)
        image_digest = "sha256:" + policy.room_image_digest.removeprefix("sha256:")
        sandbox_id: str | None = None
        outputs: tuple[bytes, bytes] | None = None
        failure: LeaseFailure | None = None
        cancelled = False
        deleted = True
        try:
            sandbox_id = await self._cathedral.create_room(
                key=keys["create"],
                template=policy.template,
                image=self._config.room_image,
                lifetime_seconds=lifetime,
                max_spend_usd=self._config.max_spend_usd,
                hotel_id=self._config.hotel_id,
            )
            logger.info(
                "cathedral lease %s: room %s on %s",
                issued.lease.lease_id,
                sandbox_id,
                self._config.hotel_id or "shared tenancy",
            )
            await self._cathedral.wait_running(sandbox_id, image_digest=image_digest)
            await self._cathedral.put_file(
                sandbox_id, LEASE_PATH, issued.room_input, key=keys["put"]
            )
            await self._cathedral.run_exec(
                sandbox_id,
                policy.room_command(),
                timeout_seconds=exec_seconds,
                key=keys["exec"],
            )
            statement = await self._cathedral.get_file(
                sandbox_id, STATEMENT_PATH, max_bytes=STATEMENT_MAX_BYTES
            )
            per_case = await self._cathedral.get_file(
                sandbox_id, PER_CASE_PATH, max_bytes=PER_CASE_MAX_BYTES
            )
            outputs = (statement, per_case)
        except CathedralExecFailed as error:
            failure = LeaseFailure(
                "room_exec_failed",
                f"exit {error.exit_code!r}; output tail: {error.stdout_tail[-1500:]}",
            )
        except CathedralError as error:
            failure = LeaseFailure("cathedral_unavailable", str(error))
        except asyncio.CancelledError:
            cancelled = True
        finally:
            if sandbox_id is not None:
                # Shielded and awaited to completion: a cancelled worker must
                # still stop paying for the room and observe whether it deleted,
                # without firing a duplicate delete if cancelled again.
                delete_task = asyncio.create_task(
                    self._cathedral.delete_room(sandbox_id, key=keys["delete"])
                )
                while True:
                    try:
                        deleted = await asyncio.shield(delete_task)
                        break
                    except asyncio.CancelledError:
                        cancelled = True
        if not deleted:
            if cancelled:
                raise _CancelledLeaseFailure(
                    "cathedral_room_not_deleted",
                    f"room {sandbox_id} was not confirmed deleted; cancelled",
                )
            prior = f"; earlier: {failure.code}" if failure else ""
            raise LeaseFailure(
                "cathedral_room_not_deleted",
                f"room {sandbox_id} was not confirmed deleted{prior}",
            )
        if cancelled:
            raise _CancelledLeaseFailure(
                "cathedral_unavailable", "lease cancelled during shutdown"
            )
        if failure is not None:
            raise failure
        assert sandbox_id is not None and outputs is not None
        statement, per_case = outputs
        if not statement:
            raise LeaseFailure("room_output_invalid", "statement.json is empty")
        try:
            evidence = await self._cathedral.closed_evidence(sandbox_id)
        except CathedralError as error:
            raise LeaseFailure("cathedral_evidence_incomplete", str(error)) from error
        bundle = {
            "schema": BUNDLE_SCHEMA,
            "statement_b64": base64.b64encode(statement).decode("ascii"),
            "per_case_b64": base64.b64encode(per_case).decode("ascii"),
            "evidence": evidence,
        }
        payload_size = len(
            json.dumps({"bundle": bundle}, separators=(",", ":")).encode("utf-8")
        )
        if payload_size > RESULT_MAX_BYTES:
            raise LeaseFailure(
                "room_output_invalid",
                f"result bundle is {payload_size} bytes (cap {RESULT_MAX_BYTES})",
            )
        self._self_check(issued, bundle)
        return bundle

    def _self_check(self, issued: IssuedLease, bundle: dict[str, Any]) -> None:
        """Verify as Platform and validators will; log, but submit regardless.

        Platform verifies on ingest with the same library and records the code,
        so a failing bundle is still submitted rather than silently dropped.
        """
        try:
            verdict = verify_bundle(
                bundle,
                issued.lease,
                issued.policy,
                now=datetime.fromtimestamp(self._clock(), UTC),
            )
        except VerificationError as error:
            logger.warning(
                "cathedral lease %s: self-check rejected the bundle (%s)",
                issued.lease.lease_id,
                error.code,
            )
            return
        logger.info(
            "cathedral lease %s: bundle verifies (hotel %s, %d receipts)",
            issued.lease.lease_id,
            verdict.hotel,
            verdict.receipt_count,
        )


async def lease_loop(
    platform: PlatformClient,
    runner: LeaseRunner,
    *,
    max_rooms: int,
    poll_seconds: float,
    stop: asyncio.Event,
) -> None:
    """Lease while a room slot is free; drain running leases on stop."""
    slots = asyncio.Semaphore(max_rooms)
    running: set[asyncio.Task[None]] = set()

    async def wait(seconds: float) -> None:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=seconds)

    async def run_one(issued: IssuedLease) -> None:
        try:
            await runner.run(issued)
        finally:
            slots.release()

    while not stop.is_set():
        await slots.acquire()
        if stop.is_set():
            slots.release()
            break
        try:
            issued = await platform.lease()
        except LeaseInvalid as invalid:
            slots.release()
            logger.warning("Platform issued an unusable lease: %s", invalid)
            if invalid.lease_id:
                with contextlib.suppress(PlatformError):
                    await platform.report_failure(
                        invalid.lease_id, "lease_invalid", str(invalid)
                    )
            await wait(poll_seconds)
            continue
        except PlatformError as error:
            slots.release()
            logger.warning("lease request failed: %s", error)
            await wait(poll_seconds)
            continue
        if issued is None:
            slots.release()
            await wait(poll_seconds)
            continue
        task = asyncio.create_task(run_one(issued))
        running.add(task)
        task.add_done_callback(running.discard)
    if running:
        logger.info("draining %d running Cathedral lease(s)", len(running))
        await asyncio.gather(*running, return_exceptions=True)


async def amain() -> None:
    config = load_config()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop.set)
    async with httpx.AsyncClient() as http:
        cathedral = CathedralClient(
            config.cathedral_api_url,
            lambda: read_secret_file(
                config.cathedral_api_key_file, "CATHEDRAL_API_KEY"
            ),
            http,
            team_id=config.cathedral_team_id,
        )
        platform = PlatformClient(
            config.platform_url,
            lambda: read_secret_file(
                config.platform_token_file, "CATHEDRAL_EVAL_PLATFORM_TOKEN"
            ),
            http,
            worker_id=config.worker_id,
        )
        runner = LeaseRunner(config, cathedral, platform)
        logger.info(
            "cathedral eval worker %s: up to %d room(s) on %s",
            config.worker_id,
            config.max_rooms,
            config.hotel_id or "shared tenancy",
        )
        await lease_loop(
            platform,
            runner,
            max_rooms=config.max_rooms,
            poll_seconds=config.poll_seconds,
            stop=stop,
        )
