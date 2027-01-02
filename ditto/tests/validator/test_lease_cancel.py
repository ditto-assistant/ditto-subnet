"""Regressions for the platform-driven lease cancel (heartbeat protocol 17).

The behaviour under test: **a validator stops a run as soon as the platform's
authoritative roster stops listing its lease.** Before v17 an operator eviction
freed the platform-side slot instantly while the validator kept benchmarking to
completion on a lease it no longer held -- a full host slot burned for up to the
lease TTL to produce a score the platform then refused with a 409.

The other half of this file, and the half that matters more, is everything that
must *not* cancel. A false cancel destroys a healthy run that is minutes from a
verdict, so "the platform did not tell me" and "the platform told me I hold
nothing" are tested as separate states everywhere they can be confused.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest

from ditto.api_models.benchmark_capacity import ActiveBenchmarkSlot, BenchmarkCapacity
from ditto.api_models.validator import HeldLease, ValidatorHeartbeatResponse
from ditto.validator import worker as worker_module
from ditto.validator.errors import PlatformError, PlatformInfrastructureError
from ditto.validator.lease_roster import (
    plan_cancellations,
    read_roster,
)


def _capacity(*slots: tuple[str, UUID]) -> BenchmarkCapacity:
    return BenchmarkCapacity(
        configured_slots=max(len(slots), 1),
        healthy_slots=[slot_id for slot_id, _ in slots] or ["slot-0"],
        admission="accepting",
        active=[
            ActiveBenchmarkSlot(
                slot_id=slot_id, agent_id=agent_id, bench_version=2, progress=None
            )
            for slot_id, agent_id in slots
        ],
    )


def _response(
    leases: list[HeldLease] | None, *, accepted: bool = True
) -> ValidatorHeartbeatResponse:
    return ValidatorHeartbeatResponse(
        accepted=accepted, seen_at=datetime.now(UTC), leases=leases
    )


def _lease(
    slot_id: str, agent_id: UUID, *, deadline: datetime | None = None
) -> HeldLease:
    return HeldLease(
        slot_id=slot_id,
        agent_id=agent_id,
        bench_version=2,
        deadline=deadline or datetime.now(UTC) + timedelta(hours=1),
    )


class TestPlanningCancellations:
    def test_an_unknown_roster_cancels_nothing_even_with_work_advertised(self) -> None:
        """The single most important line in the feature.

        Absence of information must mean "keep running". A build that treated an
        unanswered heartbeat as an empty roster would kill every run on the fleet
        the first time the platform's query threw -- the false-idle verdict that
        ditto-platform #437, #443 and #496 were each written to undo.
        """
        agent_id = uuid4()
        roster = read_roster(_response(None))
        assert (
            plan_cancellations(roster, advertised=_capacity(("slot-0", agent_id))) == ()
        )


def _worker_with_scorer(
    scorer: Any,
    *,
    heartbeat: Any,
    jobs: list[Any] | None = None,
) -> tuple[Any, MagicMock, MagicMock]:
    """A worker wired to ``scorer``, with a caller-controlled heartbeat."""
    from ditto.tests.validator.test_worker import (  # noqa: PLC0415
        _config,
        _job,
        _platform_with_ledger,
    )

    platform = _platform_with_ledger(
        jobs=jobs if jobs is not None else [_job("5MinerA" + "x" * 41)], ledger=[]
    )
    platform.submit_heartbeat = heartbeat

    dittobench = MagicMock()
    dittobench.preflight = AsyncMock()
    dittobench.last_details = {}
    dittobench.score_tarball = AsyncMock(side_effect=scorer)

    worker = worker_module.ValidatorWorker(
        config=_config(),
        platform=platform,
        dittobench=dittobench,
        chain=MagicMock(put_weights=AsyncMock()),
        keypair=MagicMock(sign=MagicMock(return_value=b"\x01" * 64)),
    )
    return worker, platform, dittobench


@pytest.fixture(autouse=True)
def _fast_heartbeat_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """Match ``test_worker``: coalescing must not stall these sweeps."""
    from ditto.tests.validator.test_worker import (  # noqa: PLC0415
        _ImmediateHeartbeatClock,
    )

    monkeypatch.setattr(worker_module, "_new_heartbeat_clock", _ImmediateHeartbeatClock)


class _RosterHeartbeat:
    """Answer every heartbeat with a roster derived from what was advertised.

    ``evict`` names the agents the platform has stopped holding a lease for, so
    the double behaves exactly like the real endpoint: it echoes back the leases
    it still holds among those the reporter just claimed.
    """

    def __init__(self, *, evict: set[UUID] | None = None, leases: Any = ...) -> None:
        self._evict = evict or set()
        self._fixed = leases
        self.requests: list[Any] = []

    @property
    def mock(self) -> AsyncMock:
        """An ``AsyncMock`` the worker can await.

        Bound to ``respond`` rather than the instance: ``AsyncMock`` only awaits
        a ``side_effect`` that ``iscoroutinefunction`` recognises, and a callable
        object is not one.
        """
        return AsyncMock(side_effect=self.respond)

    async def respond(self, request: Any) -> ValidatorHeartbeatResponse:
        self.requests.append(request)
        if self._fixed is not ...:
            return _response(self._fixed)
        capacity = request.benchmark_capacity
        active = capacity.active if capacity is not None else []
        return _response(
            [
                _lease(slot.slot_id, slot.agent_id)
                for slot in active
                if slot.agent_id not in self._evict
            ]
        )


class TestTheWorkerActsOnTheRoster:
    async def test_one_evicted_slot_does_not_stop_its_healthy_sibling(self) -> None:
        """Cancellation is per lease, never per validator.

        An operator evicting one submission must not take down the other runs on
        the same host, so the roster answer is applied slot by slot.
        """
        from ditto.tests.validator.test_worker import _job, _report  # noqa: PLC0415

        # Keyed on the lease, the way test_lease_deadline does: the scorer sees
        # ``ticket_deadline`` and nothing else that identifies which job it is.
        evicted_deadline = datetime.now(UTC) + timedelta(hours=2)
        evicted = _job("5MinerA" + "x" * 41, deadline=evicted_deadline)
        kept = _job("5MinerB" + "x" * 41)

        async def score(*_args: object, **kwargs: object) -> Any:
            if kwargs.get("ticket_deadline") == evicted_deadline:
                await asyncio.sleep(3600)
            return _report("run-kept", 0.72)

        heartbeat = _RosterHeartbeat(evict={evicted.agent_id})
        worker, platform, _ = _worker_with_scorer(
            score, heartbeat=heartbeat.mock, jobs=[evicted, kept]
        )

        await asyncio.wait_for(worker.run_once(set_weights=False), timeout=20)

        # The surviving lease still produced and submitted a score.
        platform.submit_score.assert_awaited_once()
        platform.report_ticket_failed.assert_not_awaited()

    async def test_a_slot_that_moved_on_is_not_cancelled_by_the_old_answer(
        self,
    ) -> None:
        """The same race, one step later: the slot already took a new lease.

        Cancelling here would kill a run the platform does hold a lease for, so
        the live agent is re-checked against the roster's key before anything is
        stopped.
        """
        previous, current = uuid4(), uuid4()
        worker, _, _ = _worker_with_scorer(
            AsyncMock(), heartbeat=_RosterHeartbeat().mock
        )
        slot = worker._slots["slot-0"]
        slot.active_agent_id = current

        worker._apply_lease_roster(
            _response([_lease("slot-0", current)]),
            advertised=_capacity(("slot-0", previous)),
        )

        assert not slot.revoked.is_set()


def _retest_job(*, slot_id: str = "slot-0") -> Any:
    """A continual-retest (top-five confirmation) lease with one pinned seed."""
    from ditto.tests.validator.test_worker import (  # noqa: PLC0415
        _confirmation_pins,
        _job,
    )

    job = _job("5MinerR" + "x" * 41, slot_id=slot_id)
    return job.model_copy(
        update={
            "confirmation_datasets": _confirmation_pins(job.agent_id, count=1),
            "deadline": datetime.now(UTC) + timedelta(hours=3),
        }
    )


class TestTheRetestLaneActsOnTheRoster:
    """The continual-retest lane honours revocation exactly like canonical work.

    Before this, ``_run_top5_confirmation_lane`` ran its evaluation with no
    revocation watchdog. An operator reject that force-expired a retest lease
    set ``slot.revoked`` and nothing listened: the run went on until its own
    poll budget (hours), the sweep's ``asyncio.gather`` never returned, and once
    an updater drain landed every idle sibling slot had stopped polling -- a
    whole cohort issued nothing while heartbeats still said ``accepting``.
    """

    async def test_a_revoked_retest_lease_lets_the_sweep_end(self) -> None:
        """The incident shape: the sweep must not be held by a revoked retest.

        The canonical queue is empty, so the sweep dispatches the retest lane,
        which claims a lease whose run never returns on its own. The roster
        answering the run's own heartbeat omits that lease, and the whole sweep
        completes promptly instead of at the poll budget.
        """
        job = _retest_job()
        heartbeat = _RosterHeartbeat(evict={job.agent_id})
        worker, platform, _ = _worker_with_scorer(
            AsyncMock(), heartbeat=heartbeat.mock, jobs=[]
        )
        platform.request_job = AsyncMock(return_value=None)
        platform.request_top5_confirmation_job = AsyncMock(side_effect=[job, None])

        async def advertise_then_hang(*_args: object, **_kwargs: object) -> Any:
            # Stand in for the active-run heartbeat a real scorer emits.
            await worker._report_heartbeat("running_benchmark")
            await asyncio.sleep(3600)

        worker._evaluate = AsyncMock(  # type: ignore[method-assign]
            side_effect=advertise_then_hang
        )

        await asyncio.wait_for(worker.run_once(set_weights=False), timeout=20)

        # The roster really did see (and drop) the retest lease.
        assert any(
            slot.agent_id == job.agent_id
            for request in heartbeat.requests
            if request.benchmark_capacity is not None
            for slot in request.benchmark_capacity.active
        )
        platform.report_ticket_failed.assert_not_awaited()
        platform.submit_top5_confirmation_score.assert_not_awaited()
        assert all(slot.active_agent_id is None for slot in worker._slots.values())

    async def test_a_retest_submission_that_never_resolves_hands_nothing_back(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The lane's submission has the canonical bound: deadline plus grace.

        It runs after ``_run_within_lease``, so without its own bound a peer that
        never finishes the request would hold the slot indefinitely. Cut there,
        Platform may have committed the score, so nothing is handed back.
        """
        from ditto.tests.validator.test_worker import _report  # noqa: PLC0415

        job = _retest_job().model_copy(
            update={"deadline": datetime.now(UTC) + timedelta(minutes=5)}
        )
        seed = job.confirmation_datasets[0].seed
        monkeypatch.setattr(worker_module, "lease_budget_seconds", lambda *_a: 30.0)
        monkeypatch.setattr(worker_module, "_SCORE_SUBMIT_GRACE_SECONDS", 120.0)
        real_timeout = asyncio.timeout
        bounds: list[tuple[float | None, asyncio.Timeout]] = []

        def record_timeout(delay: float | None) -> asyncio.Timeout:
            bound = real_timeout(delay)
            bounds.append((delay, bound))
            return bound

        monkeypatch.setattr(asyncio, "timeout", record_timeout)
        worker, platform, _ = _worker_with_scorer(
            AsyncMock(), heartbeat=_RosterHeartbeat().mock, jobs=[]
        )
        platform.request_top5_confirmation_job = AsyncMock(side_effect=[job, None])
        worker._evaluate = AsyncMock(  # type: ignore[method-assign]
            return_value=_report("run-retest", 0.7).model_copy(update={"seed": seed})
        )

        async def never_resolves(*_args: object, **_kwargs: object) -> None:
            delay, bound = bounds[-1]
            # Confirm ``_submit_within_deadline_grace`` bounded the request by
            # ``deadline + _SCORE_SUBMIT_GRACE_SECONDS`` before expiring it
            # deterministically without waiting on wall-clock time.
            assert delay is not None and delay > 300.0
            bound.reschedule(asyncio.get_running_loop().time())
            await asyncio.sleep(3600)

        platform.submit_top5_confirmation_score = AsyncMock(side_effect=never_resolves)

        assert await asyncio.wait_for(worker._run_top5_confirmation_lane(), 20)

        platform.submit_top5_confirmation_score.assert_awaited_once()
        platform.report_ticket_failed.assert_not_awaited()
        assert all(slot.active_agent_id is None for slot in worker._slots.values())

    async def test_a_timeout_inside_a_bounded_submission_is_not_unresolved(
        self,
    ) -> None:
        """Only the bound's own expiry is an unresolved submission."""

        async def inner_timeout() -> None:
            raise TimeoutError("raised by the request itself")

        with pytest.raises(TimeoutError, match="raised by the request itself"):
            await worker_module.ValidatorWorker._submit_within_deadline_grace(
                inner_timeout,
                agent_id=uuid4(),
                deadline=datetime.now(UTC) + timedelta(seconds=60),
            )

    async def test_a_spent_bound_is_an_expired_ticket_not_an_unresolved_one(
        self,
    ) -> None:
        """Past deadline plus grace nothing is sent, so nothing is unresolved."""
        submit = AsyncMock()

        with pytest.raises(PlatformError, match="expired before score submission"):
            await worker_module.ValidatorWorker._submit_within_deadline_grace(
                submit,
                agent_id=uuid4(),
                deadline=datetime.now(UTC)
                - timedelta(seconds=worker_module._SCORE_SUBMIT_GRACE_SECONDS + 1),
            )
        submit.assert_not_awaited()

    async def test_a_stale_revocation_does_not_cancel_the_next_retest(self) -> None:
        """A revocation left over from a previous lease is not inherited."""
        from ditto.tests.validator.test_worker import _report  # noqa: PLC0415

        job = _retest_job()
        seed = job.confirmation_datasets[0].seed
        worker, platform, _ = _worker_with_scorer(
            AsyncMock(), heartbeat=_RosterHeartbeat().mock, jobs=[]
        )
        worker._slots[job.slot_id].revoked.set()
        platform.request_top5_confirmation_job = AsyncMock(side_effect=[job, None])
        worker._evaluate = AsyncMock(  # type: ignore[method-assign]
            return_value=_report("run-retest", 0.7).model_copy(update={"seed": seed})
        )

        assert await asyncio.wait_for(worker._run_top5_confirmation_lane(), 20)

        platform.submit_top5_confirmation_score.assert_awaited_once()
        platform.report_ticket_failed.assert_not_awaited()


class TestDrainAdvertisesImmediately:
    async def test_a_withdrawn_drain_stops_advertising_draining(self) -> None:
        """Clearing the event mid-sweep restores ``accepting``."""
        heartbeat = _RosterHeartbeat()
        worker, _, _ = _worker_with_scorer(AsyncMock(), heartbeat=heartbeat.mock)
        drain = asyncio.Event()
        worker._drain_requested = drain

        drain.set()
        await worker._report_heartbeat("running_benchmark")
        assert heartbeat.requests[-1].benchmark_capacity.admission == "draining"

        drain.clear()
        await worker._report_heartbeat("running_benchmark")
        assert heartbeat.requests[-1].benchmark_capacity.admission == "accepting"


def _accepting_worker(
    *,
    upload: Any,
    job: Any,
) -> tuple[Any, MagicMock, _RosterHeartbeat]:
    """A canonical lease whose score Platform accepts, then drops from the roster.

    ``submit_score`` models the real endpoint: the ticket becomes ``SCORED`` and
    every roster answered afterwards omits it, exactly as
    ``tickets.py``'s ``ISSUED``-only roster query does. ``upload`` stands in for
    ``PlatformClient.submit_transcript``.
    """
    from ditto.tests.validator.test_worker import _report  # noqa: PLC0415

    report = _report("run-accepted", 0.8).model_copy(
        update={"details": {"transcript_sha256": "ee" * 32}}
    )

    async def score(*_args: object, **_kwargs: object) -> Any:
        return report

    heartbeat = _RosterHeartbeat()
    worker, platform, dittobench = _worker_with_scorer(
        score, heartbeat=heartbeat.mock, jobs=[job]
    )
    dittobench.take_transcript = MagicMock(return_value=b'{"cases":[]}')
    dittobench.take_harness_memory = MagicMock(return_value=None)

    async def accept(agent_id: UUID, **_kwargs: object) -> None:
        heartbeat._evict.add(agent_id)

    platform.submit_score = AsyncMock(side_effect=accept)
    platform.submit_transcript = AsyncMock(side_effect=upload)
    return worker, platform, heartbeat


class TestAnAcceptedScoreIsNotRevoked:
    """#2966: once Platform accepts the score, the lease is spent, not revoked.

    ``submit_score`` marks the ticket ``SCORED`` and the roster drops it at
    once, while the slot is still uploading the signed transcript. A heartbeat
    in that window -- the slot's own 10 s tick or any sibling slot's, since
    every heartbeat carries every slot -- must not cancel the upload as a
    revocation, and the lease budget must not turn a slow upload into a
    ``scoring_error`` hand-back for a ticket that is already scored.
    """

    async def test_a_heartbeat_during_the_transcript_upload_does_not_revoke(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        from ditto.tests.validator.test_worker import _job  # noqa: PLC0415

        job = _job("5MinerA" + "x" * 41)
        finished: list[str] = []
        worker: Any = None

        async def upload(*_args: object, run_id: str, **_kw: object) -> None:
            # The roster answering this heartbeat no longer lists the lease.
            await worker._report_heartbeat("running_benchmark")
            await asyncio.sleep(0.05)
            finished.append(run_id)

        worker, platform, heartbeat = _accepting_worker(upload=upload, job=job)
        after_score = MagicMock()
        worker._after_score = after_score

        with caplog.at_level("WARNING"):
            await asyncio.wait_for(worker.run_once(set_weights=False), timeout=20)

        # The heartbeat really did advertise the slot after acceptance.
        assert job.agent_id in heartbeat._evict
        platform.submit_score.assert_awaited_once()
        assert finished == ["run-accepted"]
        after_score.assert_called_once_with(job.agent_id, 8)
        platform.report_ticket_failed.assert_not_awaited()
        assert "revoked by the platform" not in caplog.text
        assert all(slot.active_agent_id is None for slot in worker._slots.values())

    async def test_a_roster_read_while_the_accept_is_in_flight_does_not_revoke(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Platform commits ``SCORED`` before ``submit_score``'s answer arrives.

        A sibling heartbeat answered in that gap omits the lease while the slot
        is not yet marked accepted, so it does set ``revoked``. The watchdog
        must still let the accepted score's transcript finish.
        """
        from ditto.tests.validator.test_worker import _job  # noqa: PLC0415

        job = _job("5MinerA" + "x" * 41)
        finished: list[str] = []
        worker: Any = None

        async def upload(*_args: object, run_id: str, **_kw: object) -> None:
            await asyncio.sleep(0.05)
            finished.append(run_id)

        worker, platform, heartbeat = _accepting_worker(upload=upload, job=job)

        async def accept_then_heartbeat(agent_id: UUID, **_kwargs: object) -> None:
            heartbeat._evict.add(agent_id)
            await worker._report_heartbeat("running_benchmark")

        platform.submit_score = AsyncMock(side_effect=accept_then_heartbeat)

        with caplog.at_level("WARNING"):
            await asyncio.wait_for(worker.run_once(set_weights=False), timeout=20)

        assert finished == ["run-accepted"]
        platform.report_ticket_failed.assert_not_awaited()
        assert "revoked by the platform" not in caplog.text

    async def test_a_refused_submission_on_a_revoked_lease_hands_nothing_back(
        self,
    ) -> None:
        """The other answer to the same race: Platform really took the lease.

        The submission is not cancelled, so Platform refuses it with a 409. The
        roster already said the lease was gone, so this is the revocation it
        was -- silence on the wire, never a ``scoring_error`` that would spend
        an attempt Platform already withdrew.
        """
        from ditto.tests.validator.test_worker import _job  # noqa: PLC0415

        job = _job("5MinerA" + "x" * 41)
        worker: Any = None

        async def upload(*_args: object, **_kwargs: object) -> None:
            raise AssertionError("a refused score has no transcript to publish")

        worker, platform, heartbeat = _accepting_worker(upload=upload, job=job)

        async def revoked_then_refused(agent_id: UUID, **_kwargs: object) -> None:
            heartbeat._evict.add(agent_id)
            await worker._report_heartbeat("running_benchmark")
            raise PlatformError("score rejected (409): no live lease")

        platform.submit_score = AsyncMock(side_effect=revoked_then_refused)
        stages: list[str] = []
        publish = worker._publish_benchmark_progress

        async def record_stage(stage: str, **kwargs: Any) -> bool:
            stages.append(stage)
            return bool(await publish(stage, **kwargs))

        worker._publish_benchmark_progress = record_stage

        await asyncio.wait_for(worker.run_once(set_weights=False), timeout=20)

        platform.submit_score.assert_awaited_once()
        platform.submit_transcript.assert_not_awaited()
        platform.report_ticket_failed.assert_not_awaited()
        # Exactly the wire of a watchdog revocation: no failure progress either.
        assert "submitting_result" in stages
        assert "failed_retrying" not in stages
        assert all(slot.active_agent_id is None for slot in worker._slots.values())

    async def test_a_refused_submission_on_a_held_lease_is_still_handed_back(
        self,
    ) -> None:
        """The control: without a revocation, a refusal is a scoring failure."""
        from ditto.tests.validator.test_worker import _job  # noqa: PLC0415

        job = _job("5MinerA" + "x" * 41)

        async def upload(*_args: object, **_kwargs: object) -> None:
            raise AssertionError("a refused score has no transcript to publish")

        worker, platform, _ = _accepting_worker(upload=upload, job=job)
        platform.submit_score = AsyncMock(
            side_effect=PlatformError("score rejected (422): bad signature")
        )

        await asyncio.wait_for(worker.run_once(set_weights=False), timeout=20)

        platform.report_ticket_failed.assert_awaited_once()
        assert platform.report_ticket_failed.await_args.args[1] == "scoring_error"

    async def test_a_hung_upload_is_bounded_without_a_hand_back(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Post-acceptance work has its own bound, so a hung upload frees the slot."""
        from ditto.tests.validator.test_worker import _job  # noqa: PLC0415

        monkeypatch.setattr(worker_module, "_POST_SCORE_TIMEOUT_SECONDS", 0.2)
        job = _job("5MinerA" + "x" * 41)

        async def hang(*_args: object, **_kwargs: object) -> None:
            await asyncio.sleep(3600)

        worker, platform, _ = _accepting_worker(upload=hang, job=job)
        after_score = MagicMock()
        worker._after_score = after_score

        await asyncio.wait_for(worker.run_once(set_weights=False), timeout=20)

        platform.submit_score.assert_awaited_once()
        platform.report_ticket_failed.assert_not_awaited()
        # The canary offer still follows the accepted score.
        after_score.assert_called_once_with(job.agent_id, 8)
        assert all(slot.active_agent_id is None for slot in worker._slots.values())

    async def test_hung_cleanup_after_an_accepted_score_is_bounded(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Acceptance moves the lease bound to the cleanup; it does not lift it.

        Closing the inference session behind an accepted score hangs on a peer
        that never finishes. The slot is still freed within the post-score
        bound, and the score stands: it is reported scored and nothing is
        handed back.
        """
        from ditto.tests.validator.test_worker import _job  # noqa: PLC0415

        monkeypatch.setattr(worker_module, "_POST_SCORE_LEASE_SECONDS", 0.3)
        job = _job("5MinerA" + "x" * 41)
        uploaded: list[str] = []

        async def upload(*_args: object, run_id: str, **_kw: object) -> None:
            uploaded.append(run_id)

        worker, platform, _ = _accepting_worker(upload=upload, job=job)
        dittobench = worker._dittobench
        broker = MagicMock(session_id="session-1")
        worker._activate_ticket_inference = AsyncMock(return_value=broker)

        async def hang(*_args: object, **_kwargs: object) -> None:
            await asyncio.sleep(3600)

        dittobench.cancel_inference_session = AsyncMock(side_effect=hang)

        with caplog.at_level("WARNING"):
            report = await asyncio.wait_for(
                worker._score_job_within_lease(job), timeout=5
            )

        assert report.run_id == "run-accepted"
        platform.submit_score.assert_awaited_once()
        dittobench.cancel_inference_session.assert_awaited_once_with("session-1")
        assert uploaded == ["run-accepted"]
        assert "the score stands" in caplog.text
        slot = worker._slots[job.slot_id]
        assert slot.active_agent_id is None
        assert slot.accepted_report is None
        assert slot.lease_timeout is None

    async def test_a_transcript_upload_error_is_not_logged_as_the_bound(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Only the upload bound's own expiry is reported as running out of time."""
        from ditto.tests.validator.test_worker import _job  # noqa: PLC0415

        job = _job("5MinerA" + "x" * 41)

        async def upload(*_args: object, **_kwargs: object) -> None:
            raise TimeoutError("socket timed out")

        worker, platform, _ = _accepting_worker(upload=upload, job=job)

        with caplog.at_level("WARNING"):
            await asyncio.wait_for(worker.run_once(set_weights=False), timeout=20)

        platform.report_ticket_failed.assert_not_awaited()
        assert "transcript publication failed" in caplog.text
        assert "did not finish within" not in caplog.text

    async def test_a_submission_that_never_resolves_hands_nothing_back(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A peer that never finishes the request is cut, but not as a failure.

        The per-request HTTP timeout never fires for it, so the grace past the
        deadline is the slot's hard bound. Platform may have committed the
        score, so neither ``scoring_error`` nor failure progress is reported.
        """
        from ditto.tests.validator.test_worker import _job  # noqa: PLC0415

        monkeypatch.setattr(worker_module, "lease_budget_seconds", lambda *_a: 30.0)
        monkeypatch.setattr(worker_module, "_SCORE_SUBMIT_GRACE_SECONDS", 120.0)
        job = _job(
            "5MinerA" + "x" * 41,
            deadline=datetime.now(UTC) + timedelta(minutes=5),
        )
        worker, platform, _ = _accepting_worker(upload=AsyncMock(), job=job)

        async def never_resolves(*_args: object, **_kwargs: object) -> None:
            timeout = worker._slots["slot-0"].lease_timeout
            assert timeout is not None
            when = timeout.when()
            assert when is not None
            # Confirm ``_bound_submission_past_deadline`` extended the lease
            # timeout past the 30 s lease budget into the post-deadline grace
            # window, then fire the bound immediately without wall-clock races.
            now_loop = asyncio.get_running_loop().time()
            assert when > now_loop + 300.0
            timeout.reschedule(now_loop)
            await asyncio.sleep(3600)

        platform.submit_score = AsyncMock(side_effect=never_resolves)
        stages: list[str] = []
        publish = worker._publish_benchmark_progress

        async def record_stage(stage: str, **kwargs: Any) -> bool:
            stages.append(stage)
            return bool(await publish(stage, **kwargs))

        worker._publish_benchmark_progress = record_stage

        await asyncio.wait_for(worker.run_once(set_weights=False), timeout=20)

        platform.submit_score.assert_awaited_once()
        platform.submit_transcript.assert_not_awaited()
        platform.report_ticket_failed.assert_not_awaited()
        assert "submitting_result" in stages
        assert "failed_retrying" not in stages
        slot = worker._slots["slot-0"]
        assert slot.active_agent_id is None
        assert not slot.submission_unresolved

    async def test_an_outer_cancel_after_a_mid_submission_revocation_propagates(
        self,
    ) -> None:
        """Only the watchdog's own cancel is a revocation.

        The roster dropped the lease while the score was being submitted, so
        ``revoked`` is set without a cancel, and Platform accepted the score.
        A cancel from an enclosing scope during the upload (shutdown, an outer
        ``wait_for``) must reach the caller, not be swallowed as a revocation
        that lets the slot go on claiming leases.
        """
        from ditto.tests.validator.test_worker import _job  # noqa: PLC0415

        job = _job("5MinerA" + "x" * 41)
        worker: Any = None

        async def upload(*_args: object, **_kwargs: object) -> None:
            current = asyncio.current_task()
            assert current is not None
            current.cancel()
            await asyncio.sleep(1)

        worker, platform, heartbeat = _accepting_worker(upload=upload, job=job)

        async def revoked_then_accepted(agent_id: UUID, **_kwargs: object) -> None:
            heartbeat._evict.add(agent_id)
            await worker._report_heartbeat("running_benchmark")

        platform.submit_score = AsyncMock(side_effect=revoked_then_accepted)

        run = asyncio.create_task(worker.run_once(set_weights=False))
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(run, timeout=20)
        platform.report_ticket_failed.assert_not_awaited()

    async def test_an_unparseable_answer_on_a_dropped_lease_is_not_a_revocation(
        self,
    ) -> None:
        """A 200 that does not parse more likely carried an accepted score.

        ``submit_score`` raises it as infrastructure (see ``test_platform``), so
        it is never relabelled as a silent revocation. It is contained as an
        ``infrastructure`` hand-back, as on a held lease, rather than escaping
        the sweep.
        """
        from ditto.tests.validator.test_worker import _job  # noqa: PLC0415

        job = _job("5MinerA" + "x" * 41)
        worker: Any = None

        async def upload(*_args: object, **_kwargs: object) -> None:
            raise AssertionError("a failed submission has no transcript to publish")

        worker, platform, heartbeat = _accepting_worker(upload=upload, job=job)

        async def dropped_then_unparseable(agent_id: UUID, **_kwargs: object) -> None:
            heartbeat._evict.add(agent_id)
            await worker._report_heartbeat("running_benchmark")
            raise PlatformInfrastructureError(
                "score submission returned an invalid response: did not validate"
            )

        platform.submit_score = AsyncMock(side_effect=dropped_then_unparseable)

        await asyncio.wait_for(worker.run_once(set_weights=False), timeout=20)

        platform.submit_score.assert_awaited_once()
        assert worker._slots["slot-0"].revoked.is_set()
        platform.report_ticket_failed.assert_awaited_once()
        assert platform.report_ticket_failed.await_args.args[1] == "infrastructure"
        assert all(slot.active_agent_id is None for slot in worker._slots.values())
