"""Backroom read of fleet validator capacity (ditto-subnet#2036)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_models.agent_status import AgentStatus
from ditto.api_models.public import PublicValidatorHeartbeat
from ditto.api_models.screener import SCREENING_POLICY_VERSION
from ditto.api_models.ticket_status import TicketPurpose, TicketStatus
from ditto.api_models.validator_slot_settings import ValidatorSlotSettings
from ditto.api_server.dependencies import get_session
from ditto.api_server.endpoints import admin_validator_capacity
from ditto.api_server.endpoints import public as public_endpoint
from ditto.db.models import (
    Agent,
    BenchmarkDataset,
    InferenceGrant,
    Score,
    ValidatorHeartbeat,
    ValidatorTicket,
)

pytestmark = pytest.mark.asyncio
_ADMIN_TOKEN = "test-admin-token-at-least-32-characters"
_HEADERS = {"Authorization": f"Bearer {_ADMIN_TOKEN}"}
_URL = "/api/v1/admin/validator-capacity"
# No rollout row is seeded, so the active era is the scoreable floor.
_BENCH = 7
_SERVING = "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"
_OBSOLETE = "5FHneW46xGXgs5mUiveU4sbTyGBzmstUspZC92UhjJM694ty"
_DRAINING = "5FLSigC9HGRKVhB9FiEo4Y3koPsNmBmLJbpXg2mp1hXcS59Y"
_STALE = "5DAAnrj7VHTznn2AWBemMuyBwZWs6FNFjdyVXUeYum3PTXFy"


class _SlotSettings:
    """A resolver stub: the app under test runs no lifespan to install one."""

    def __init__(self, settings: ValidatorSlotSettings) -> None:
        self._settings = settings

    async def resolve(self, _session_maker: Any) -> ValidatorSlotSettings:
        return self._settings


def _install(
    app: FastAPI,
    session_maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app.state.config = replace(app.state.config, admin_api_token=_ADMIN_TOKEN)
    app.state.validator_slot_settings = _SlotSettings(
        ValidatorSlotSettings(max_concurrent_slots=4, disk_percent_ceiling=90)
    )

    async def _session() -> AsyncIterator[AsyncSession]:
        async with session_maker() as session:
            yield session

    app.dependency_overrides[get_session] = _session
    # Serviceability is the fleet view's own verdict, pinned by test_public;
    # here only its effect on the roll-up matters, so choose it per hotkey.
    monkeypatch.setattr(
        public_endpoint,
        "_bench_serviceability",
        lambda row, **_: (
            "software_obsolete" if row.validator_hotkey == _OBSOLETE else "serving"
        ),
    )


async def _seed_agent(
    session: AsyncSession, *, name: str, created_at: datetime
) -> UUID:
    """One evaluating submission the fleet-wide queue filter admits."""
    agent_id = uuid4()
    session.add(
        Agent(
            agent_id=agent_id,
            miner_hotkey="5" + "F" * 47,
            name=name,
            sha256="ab" * 32,
            status=AgentStatus.EVALUATING,
            screening_policy_version=SCREENING_POLICY_VERSION,
            created_at=created_at,
            screened_image_sha256="12" * 32,
            screened_image_size_bytes=123,
            screened_image_id="sha256:" + "34" * 32,
            screened_image_ref=f"ditto-screen/{agent_id}:latest",
            screened_image_upload_id=uuid4(),
            screened_image_verified_at=created_at,
        )
    )
    await session.flush()
    session.add(
        BenchmarkDataset(
            agent_id=agent_id,
            bench_version=_BENCH,
            seed=1,
            sha256="cd" * 32,
            run_size="full",
        )
    )
    return agent_id


def _lease(
    agent_id: UUID, *, hotkey: str, slot_id: str, issued_at: datetime
) -> ValidatorTicket:
    return ValidatorTicket(
        agent_id=agent_id,
        validator_hotkey=hotkey,
        slot_id=slot_id,
        status=TicketStatus.ISSUED,
        purpose=TicketPurpose.CANONICAL_QUORUM,
        purpose_revision=1,
        issued_at=issued_at,
        deadline=issued_at + timedelta(hours=3),
        bench_version=_BENCH,
        attempt_count=1,
    )


def _live_grant(
    ticket: ValidatorTicket,
    *,
    requests: int,
    embeddings: int,
    last_activity_at: datetime,
) -> InferenceGrant:
    """The lease's own hosted-inference grant, with its served request count."""
    return InferenceGrant(
        grant_id=uuid4(),
        agent_id=ticket.agent_id,
        bench_version=ticket.bench_version,
        validator_hotkey=ticket.validator_hotkey,
        slot_id=ticket.slot_id,
        ticket_deadline=ticket.deadline,
        status="active",
        generation=1,
        allowed_models=["openai/gpt-oss-20b"],
        route_provider="openrouter",
        route_profile="openrouter-route-test-v1",
        request_budget=16384,
        token_budget=75_000_000,
        embedding_model="e",
        embedding_profile="openrouter-embedding-test-v1",
        embedding_provider="p",
        embedding_dimensions=768,
        embedding_request_budget=1000,
        embedding_token_budget=1_000_000,
        embedding_request_count=embeddings,
        embedding_tokens=0,
        embedding_cost_microusd=0,
        embedding_active_requests=0,
        request_count=requests,
        prompt_tokens=0,
        completion_tokens=0,
        cost_microusd=0,
        active_requests=0,
        expires_at=ticket.deadline,
        created_at=ticket.issued_at,
        updated_at=last_activity_at,
    )


def _heartbeat(
    hotkey: str,
    *,
    seen_at: datetime,
    configured_slots: int = 8,
    admission: str = "accepting",
    active: list[dict[str, Any]] | None = None,
    healthy: list[str] | None = None,
    memory_total_mib: int | None = None,
) -> ValidatorHeartbeat:
    active = active or []
    if healthy is None:
        healthy = (
            [f"slot-{index}" for index in range(configured_slots)]
            if admission == "accepting"
            else []
        )
    return ValidatorHeartbeat(
        validator_hotkey=hotkey,
        software_version="0.36.0",
        # Host specs ride only v32+ heartbeats.
        protocol_version=32 if memory_total_mib is not None else 16,
        code_digest="ab" * 32,
        state="running_benchmark" if active else "idle",
        active_agent_id=None,
        first_seen_at=seen_at - timedelta(days=1),
        benchmark_capacity={
            "configured_slots": configured_slots,
            "healthy_slots": healthy,
            "admission": admission,
            "active": active,
        },
        claimed_slots=[
            {"slot_id": slot["slot_id"], "agent_id": slot["agent_id"]}
            for slot in active
        ],
        reported_at=seen_at,
        seen_at=seen_at,
        signature="ab" * 64,
        host_specs=(
            {
                "cpu_count": 8,
                "cpu_physical_cores": 4,
                "memory_total_mib": memory_total_mib,
                "disk_total_gib": 200,
                "architecture": "x86_64",
            }
            if memory_total_mib is not None
            else None
        ),
    )


class TestAuth:
    async def test_read_requires_the_admin_token(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _install(app, session_maker, monkeypatch)
        assert (await client.get(_URL)).status_code == 401


class TestCapacitySummary:
    async def test_mixed_fleet_separates_serviceable_from_claimed_slots(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _install(app, session_maker, monkeypatch)
        now = datetime.now(UTC)
        seen_at = now - timedelta(seconds=30)
        issued_at = seen_at - timedelta(minutes=60)
        async with session_maker() as session, session.begin():
            reporting = await _seed_agent(
                session, name="reporting", created_at=now - timedelta(hours=5)
            )
            silent = await _seed_agent(
                session, name="silent", created_at=now - timedelta(hours=4)
            )
            await _seed_agent(
                session, name="oldest-waiting", created_at=now - timedelta(hours=2)
            )
            await _seed_agent(
                session, name="newer-waiting", created_at=now - timedelta(minutes=30)
            )
            session.add(
                _lease(
                    reporting, hotkey=_SERVING, slot_id="slot-0", issued_at=issued_at
                )
            )
            session.add(
                _lease(silent, hotkey=_SERVING, slot_id="slot-1", issued_at=issued_at)
            )
            session.add(
                _heartbeat(
                    _SERVING,
                    seen_at=seen_at,
                    active=[
                        {
                            "slot_id": "slot-0",
                            "agent_id": str(reporting),
                            "bench_version": _BENCH,
                            "progress": {
                                "stage": "running_benchmark",
                                "completed": 30,
                                "total": 90,
                                "ticket_deadline": (
                                    issued_at + timedelta(hours=3)
                                ).isoformat(),
                            },
                        },
                        {
                            "slot_id": "slot-1",
                            "agent_id": str(silent),
                            "bench_version": _BENCH,
                            "progress": None,
                        },
                    ],
                )
            )
            session.add(_heartbeat(_OBSOLETE, seen_at=seen_at, configured_slots=2))
            session.add(_heartbeat(_DRAINING, seen_at=seen_at, admission="draining"))

        response = await client.get(_URL, headers=_HEADERS)

        assert response.status_code == 200, response.text
        body = response.json()
        rows = {row["validator_hotkey"]: row for row in body["validators"]}
        # Eight advertised under a cap of four; the other two fund nothing.
        assert rows[_SERVING]["serviceable_slots"] == 4
        assert rows[_SERVING]["claimed_slots"] == 2
        assert rows[_OBSOLETE]["bench_serviceability"] == "software_obsolete"
        assert rows[_OBSOLETE]["serviceable_slots"] == 0
        assert rows[_DRAINING]["admission"] == "draining"
        assert rows[_DRAINING]["serviceable_slots"] == 0
        assert body["live_validator_count"] == 3
        assert body["serviceable_validator_count"] == 1
        assert body["serviceable_slots"] == 4
        assert body["claimed_slots"] == 2
        assert body["active_assignment_count"] == 2

        # Every configured slot is labelled: two leased, two more funded under
        # the cap of four, and the rest refused by the platform cap.
        states = {
            slot["slot_id"]: (slot["state"], slot["reason"])
            for slot in rows[_SERVING]["slots"]
        }
        assert states == {
            "slot-0": ("claimed", None),
            "slot-1": ("claimed", None),
            "slot-2": ("free", None),
            "slot-3": ("free", None),
            **{
                f"slot-{index}": ("unusable", "platform_slot_cap")
                for index in range(4, 8)
            },
        }
        assert rows[_SERVING]["unusable_slots"] == 4
        assert rows[_SERVING]["memory_admitted_slots"] is None
        assert {slot["reason"] for slot in rows[_OBSOLETE]["slots"]} == {
            "bench_software_obsolete"
        }
        assert {slot["reason"] for slot in rows[_DRAINING]["slots"]} == {
            "admission_draining"
        }
        assert body["configured_slots"] == 18
        assert body["unusable_slots_by_reason"] == {
            "admission_draining": 8,
            "bench_software_obsolete": 2,
            "platform_slot_cap": 4,
        }

        by_slot = {item["slot_id"]: item for item in rows[_SERVING]["assignments"]}
        # 30 checks in the 60 minutes from issue to heartbeat: 0.5/min, so the
        # remaining 60 checks project to 120 slot-minutes.
        assert by_slot["slot-0"]["completed_checks"] == 30
        assert by_slot["slot-0"]["total_checks"] == 90
        assert by_slot["slot-0"]["checks_per_minute"] == 0.5
        assert by_slot["slot-0"]["estimated_remaining_slot_minutes"] == 120.0
        assert by_slot["slot-0"]["age_seconds"] >= 60 * 60
        # A leased slot with no progress yet is unknown, never zero.
        assert by_slot["slot-1"]["stage"] is None
        assert by_slot["slot-1"]["checks_per_minute"] is None
        assert by_slot["slot-1"]["estimated_remaining_slot_minutes"] is None
        assert body["estimated_remaining_slot_minutes"] == 120.0
        assert body["unestimated_assignment_count"] == 1

        # The two leased submissions are not waiting; the older of the other
        # two sets the queue age.
        assert body["eligible_unleased_count"] == 2
        oldest = body["oldest_eligible_unleased_age_seconds"]
        assert 2 * 60 * 60 <= oldest < 2 * 60 * 60 + 60

    async def test_a_stale_heartbeat_contributes_nothing(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _install(app, session_maker, monkeypatch)
        now = datetime.now(UTC)
        async with session_maker() as session, session.begin():
            session.add(_heartbeat(_STALE, seen_at=now - timedelta(minutes=20)))
            session.add(_heartbeat(_SERVING, seen_at=now - timedelta(seconds=30)))

        body = (await client.get(_URL, headers=_HEADERS)).json()

        assert [row["validator_hotkey"] for row in body["validators"]] == [_SERVING]
        assert body["live_validator_count"] == 1
        assert body["serviceable_slots"] == 4

    async def test_rows_are_capped_but_totals_cover_the_whole_fleet(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _install(app, session_maker, monkeypatch)
        monkeypatch.setattr(admin_validator_capacity, "VALIDATOR_ROW_LIMIT", 2)
        now = datetime.now(UTC)
        async with session_maker() as session, session.begin():
            for hotkey in (_SERVING, _DRAINING, _STALE):
                session.add(_heartbeat(hotkey, seen_at=now - timedelta(seconds=30)))

        body = (await client.get(_URL, headers=_HEADERS)).json()

        assert len(body["validators"]) == 2
        assert body["validators_truncated"] is True
        assert body["live_validator_count"] == 3
        assert body["serviceable_slots"] == 12


class TestPrepareStageStalls:
    async def test_a_preparing_lease_calling_the_relay_is_not_stalled(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A run whose heartbeat never left ``preparing`` (a generator-round
        panel run from a validator before it forwarded scorer progress) reads
        as stalled after 15 minutes. Its grant serving requests says otherwise,
        and the capacity row shows the evidence."""
        _install(app, session_maker, monkeypatch)
        now = datetime.now(UTC)
        seen_at = now - timedelta(seconds=10)
        issued_at = now - timedelta(minutes=40)
        async with session_maker() as session, session.begin():
            busy = await _seed_agent(
                session, name="busy", created_at=now - timedelta(hours=3)
            )
            wedged = await _seed_agent(
                session, name="wedged", created_at=now - timedelta(hours=3)
            )
            busy_lease = _lease(
                busy, hotkey=_SERVING, slot_id="slot-0", issued_at=issued_at
            )
            wedged_lease = _lease(
                wedged, hotkey=_SERVING, slot_id="slot-1", issued_at=issued_at
            )
            session.add_all([busy_lease, wedged_lease])
            await session.flush()
            session.add(
                _live_grant(
                    busy_lease,
                    requests=1713,
                    embeddings=7,
                    last_activity_at=now - timedelta(seconds=20),
                )
            )
            # Activated, then silent: activation alone is not activity.
            session.add(
                _live_grant(
                    wedged_lease,
                    requests=0,
                    embeddings=0,
                    last_activity_at=now - timedelta(minutes=1),
                )
            )
            preparing = [
                {
                    "slot_id": slot_id,
                    "agent_id": str(agent_id),
                    "bench_version": _BENCH,
                    "progress": {
                        "stage": "preparing",
                        "ticket_deadline": (issued_at + timedelta(hours=3)).isoformat(),
                    },
                }
                for slot_id, agent_id in (("slot-0", busy), ("slot-1", wedged))
            ]
            session.add(_heartbeat(_SERVING, seen_at=seen_at, active=preparing))

        body = (await client.get(_URL, headers=_HEADERS)).json()

        by_slot = {
            item["slot_id"]: item for item in body["validators"][0]["assignments"]
        }
        assert by_slot["slot-0"]["stage"] == "preparing"
        assert by_slot["slot-0"]["stalled"] is False
        assert by_slot["slot-0"]["inference_chat_requests"] == 1713
        assert by_slot["slot-0"]["inference_embedding_requests"] == 7
        assert 0 <= by_slot["slot-0"]["inference_idle_seconds"] < 120
        assert by_slot["slot-1"]["stalled"] is True
        assert by_slot["slot-1"]["inference_chat_requests"] == 0
        assert by_slot["slot-1"]["inference_last_activity_at"] is None
        assert by_slot["slot-1"]["inference_idle_seconds"] is None

        # The public fleet view judges the same leases the same way.
        fleet = (await client.get("/api/v1/public/validators")).json()
        entry = next(
            row for row in fleet["validators"] if row["validator_hotkey"] == _SERVING
        )
        stalled = {
            item["slot_id"]: item["stalled"] for item in entry["active_benchmarks"]
        }
        assert stalled == {"slot-0": False, "slot-1": True}

        # So does every per-agent projection built from the same active work.
        for agent_id, expected in ((busy, False), (wedged, True)):
            summary = await client.get(f"/api/v1/public/agent/{agent_id}/summary")
            assert summary.status_code == 200, summary.text
            assert [
                item["stalled"] for item in summary.json()["active_benchmarks"]
            ] == [expected]


class TestSlotBreakdown:
    async def test_slots_past_host_memory_admission_name_that_reason(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The live incident's shape: eight configured, memory admits two."""
        _install(app, session_maker, monkeypatch)
        now = datetime.now(UTC)
        async with session_maker() as session, session.begin():
            # Default live cap is 6144 MiB: (15987 - 1024) // 6144 == 2.
            session.add(
                _heartbeat(
                    _SERVING,
                    seen_at=now - timedelta(seconds=30),
                    healthy=["slot-0", "slot-1"],
                    memory_total_mib=15987,
                )
            )
            # A slot the validator dropped below its memory admission is the
            # validator's own call, not memory.
            session.add(
                _heartbeat(
                    _DRAINING,
                    seen_at=now - timedelta(seconds=30),
                    configured_slots=4,
                    healthy=["slot-0"],
                    memory_total_mib=64085,
                )
            )

        response = await client.get(_URL, headers=_HEADERS)

        assert response.status_code == 200, response.text
        body = response.json()
        rows = {row["validator_hotkey"]: row for row in body["validators"]}
        assert body["sandbox_memory_limit_mib"] == 6144
        assert rows[_SERVING]["memory_admitted_slots"] == 2
        assert [
            (slot["slot_id"], slot["state"], slot["reason"])
            for slot in rows[_SERVING]["slots"]
        ] == [
            ("slot-0", "free", None),
            ("slot-1", "free", None),
            *(
                (f"slot-{index}", "unusable", "host_memory_admission")
                for index in range(2, 8)
            ),
        ]
        assert rows[_DRAINING]["memory_admitted_slots"] == 10
        assert [slot["reason"] for slot in rows[_DRAINING]["slots"]] == [
            None,
            "validator_unhealthy",
            "validator_unhealthy",
            "validator_unhealthy",
        ]
        assert body["unusable_slots_by_reason"] == {
            "host_memory_admission": 6,
            "validator_unhealthy": 3,
        }
        # The fix path: 8 x 6144 + the 1024 MiB reserve.
        assert rows[_SERVING]["memory_required_mib"] == 50176
        assert rows[_SERVING]["memory_note"] == (
            "host memory admits 2 of 8 slots at the 6,144 MiB harness cap "
            "(15,987 MiB host); needs at least 50,176 MiB for all 8"
        )
        assert rows[_DRAINING]["memory_note"] is None
        # 2 on the small host, and the big host's 4 configured, not its 10.
        assert body["memory_admitted_slots"] == 6

    async def test_a_host_that_fits_no_harness_reads_critical_with_its_fix_path(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The 5Cg3DiRf shape: accepting and serving, yet no slot fits.

        The public fleet view used to call it ``healthy``. It now reads
        ``critical`` with the same reason and fix path operators see.
        """
        _install(app, session_maker, monkeypatch)
        now = datetime.now(UTC)
        async with session_maker() as session, session.begin():
            # Below one 6144 MiB cap plus its 1024 MiB headroom.
            session.add(
                _heartbeat(
                    _SERVING,
                    seen_at=now - timedelta(seconds=30),
                    healthy=[],
                    memory_total_mib=6000,
                )
            )
            session.add(
                _heartbeat(
                    _DRAINING,
                    seen_at=now - timedelta(seconds=30),
                    configured_slots=2,
                    memory_total_mib=64085,
                )
            )

        fleet = await client.get("/api/v1/public/validators")

        assert fleet.status_code == 200, fleet.text
        body = fleet.json()
        assert body["sandbox_memory_limit_mib"] == 6144
        rows = {row["validator_hotkey"]: row for row in body["validators"]}
        small = rows[_SERVING]
        note = (
            "host memory admits no benchmark slot at the 6,144 MiB harness cap "
            "(6,000 MiB host); needs at least 7,168 MiB for 1 slot and "
            "50,176 MiB for all 8"
        )
        assert small["admission"] == "accepting"
        assert small["memory_admitted_slots"] == 0
        assert small["memory_note"] == note
        assert small["health"] == "critical"
        assert small["health_reasons"][0] == note
        # A host whose memory covers every configured slot says nothing extra.
        big = rows[_DRAINING]
        assert big["memory_admitted_slots"] == 10
        assert big["memory_required_mib"] == 13312
        assert big["memory_note"] is None
        assert note not in big["health_reasons"]

        # The dashboard reads the fleet from the operations snapshot, so it
        # must carry the same memory fields as /validators.
        operations = await client.get("/api/v1/public/operations")
        assert operations.status_code == 200, operations.text
        snapshot = operations.json()["validators"]
        assert snapshot["sandbox_memory_limit_mib"] == 6144
        ops_rows = {row["validator_hotkey"]: row for row in snapshot["validators"]}
        assert ops_rows[_SERVING]["memory_note"] == note
        assert ops_rows[_SERVING]["health"] == "critical"


def _validator_view(**fields: Any) -> PublicValidatorHeartbeat:
    """Only the fields the slot breakdown reads; the rest are not needed."""
    base: dict[str, Any] = {
        "configured_slots": 4,
        "healthy_slots": ["slot-0", "slot-1", "slot-2", "slot-3"],
        "allowed_slots": 4,
        "reserved_round_slots": 0,
        "bench_serviceability": "serving",
        "issuance_paused": False,
        "admission": "accepting",
        "host_specs": None,
    }
    base.update(fields)
    return PublicValidatorHeartbeat.model_construct(**base)


class TestSlotBreakdownRules:
    async def test_round_reserve_takes_the_highest_funded_slots(self) -> None:
        slots = admin_validator_capacity._slot_breakdown(
            _validator_view(reserved_round_slots=1, allowed_slots=3),
            claimed={"slot-0"},
            memory_admitted=None,
        )
        assert [(slot.state, slot.reason) for slot in slots] == [
            ("claimed", None),
            ("free", None),
            ("reserved_round", None),
            ("unusable", "platform_slot_cap"),
        ]

    async def test_paused_issuance_labels_every_unclaimed_slot(self) -> None:
        slots = admin_validator_capacity._slot_breakdown(
            _validator_view(issuance_paused=True, allowed_slots=0),
            claimed={"slot-2"},
            memory_admitted=4,
        )
        assert [(slot.state, slot.reason) for slot in slots] == [
            ("unusable", "issuance_paused"),
            ("unusable", "issuance_paused"),
            ("claimed", None),
            ("unusable", "issuance_paused"),
        ]

    async def test_slot_ids_sort_numerically(self) -> None:
        slots = admin_validator_capacity._slot_breakdown(
            _validator_view(configured_slots=8, healthy_slots=[], allowed_slots=8),
            claimed=set(),
            memory_admitted=0,
        )
        assert [slot.slot_id for slot in slots] == [f"slot-{i}" for i in range(8)]
        assert {slot.reason for slot in slots} == {"host_memory_admission"}

    async def test_source_free_required_marks_unclaimed_slots_unusable(self) -> None:
        slots = admin_validator_capacity._slot_breakdown(
            _validator_view(source_free_screened_images=False),
            claimed={"slot-0"},
            memory_admitted=4,
            require_source_free=True,
        )
        assert [(slot.state, slot.reason) for slot in slots] == [
            ("claimed", None),
            ("unusable", "source_free_required"),
            ("unusable", "source_free_required"),
            ("unusable", "source_free_required"),
        ]

        entry = admin_validator_capacity._entry(
            _validator_view(
                validator_hotkey=_SERVING,
                seen_at=datetime.now(UTC),
                source_free_screened_images=False,
                assigned_benchmarks=[],
                active_benchmarks=[],
                claimed_slots=[],
                orphaned_slots=[],
            ),
            now=datetime.now(UTC),
            require_source_free=True,
        )
        assert entry.serviceable_slots == 0
        assert {slot.reason for slot in entry.slots} == {"source_free_required"}

        source_free_entry = admin_validator_capacity._entry(
            _validator_view(
                validator_hotkey=_SERVING,
                seen_at=datetime.now(UTC),
                source_free_screened_images=True,
                assigned_benchmarks=[],
                active_benchmarks=[],
                claimed_slots=[],
                orphaned_slots=[],
            ),
            now=datetime.now(UTC),
            require_source_free=True,
        )
        assert source_free_entry.serviceable_slots == 4
        assert all(slot.state == "free" for slot in source_free_entry.slots)


def _ended_lease(
    agent_id: UUID,
    *,
    hotkey: str,
    issued_at: datetime,
    status: TicketStatus,
    failure_detail: str | None = None,
) -> ValidatorTicket:
    ticket = _lease(agent_id, hotkey=hotkey, slot_id="slot-0", issued_at=issued_at)
    ticket.status = status
    if status == TicketStatus.EXPIRED:
        ticket.failure_reason = "scoring_error"
        ticket.failure_detail = failure_detail
        ticket.failed_at = issued_at + timedelta(minutes=16)
    return ticket


def _score(agent_id: UUID, *, hotkey: str, written_at: datetime) -> Score:
    return Score(
        agent_id=agent_id,
        validator_hotkey=hotkey,
        bench_version=_BENCH,
        run_id=f"run-{agent_id}-{hotkey[:6]}",
        seed=1,
        composite=0.5,
        tool_mean=0.5,
        memory_mean=0.5,
        median_ms=500,
        n=100,
        generated_at=written_at,
        created_at=written_at,
        updated_at=written_at,
    )


class TestRunHealth:
    """A host twice as slow as its peers, dropping runs in /seed (#2921)."""

    async def test_slow_host_with_seed_stalls_gets_every_reason(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _install(app, session_maker, monkeypatch)
        now = datetime.now(UTC)
        seen_at = now - timedelta(seconds=30)
        slow, peers = _SERVING, (_OBSOLETE, _DRAINING)
        async with session_maker() as session, session.begin():
            for index in range(6):
                agent = await _seed_agent(
                    session, name=f"shared-{index}", created_at=now - timedelta(hours=6)
                )
                issued = now - timedelta(hours=5, minutes=index)
                for hotkey, minutes in ((slow, 20), (peers[0], 10), (peers[1], 10)):
                    session.add(
                        _ended_lease(
                            agent,
                            hotkey=hotkey,
                            issued_at=issued,
                            status=TicketStatus.SCORED,
                        )
                    )
                    session.add(
                        _score(
                            agent,
                            hotkey=hotkey,
                            written_at=issued + timedelta(minutes=minutes),
                        )
                    )
            # Three drops on agents both peers scored: two /seed deadlines and
            # one anonymous scoring_error. A provider-outage park is the fleet's,
            # and a drop on an agent nobody scored proves nothing about the host.
            for index, detail in enumerate(
                (
                    "seed_deadline_exceeded",
                    "seed_deadline_exceeded",
                    None,
                    "model_relay_unavailable:provider_outage_parked",
                )
            ):
                agent = await _seed_agent(
                    session,
                    name=f"dropped-{index}",
                    created_at=now - timedelta(hours=6),
                )
                issued = now - timedelta(hours=4, minutes=index)
                session.add(
                    _ended_lease(
                        agent,
                        hotkey=slow,
                        issued_at=issued,
                        status=TicketStatus.EXPIRED,
                        failure_detail=detail,
                    )
                )
                for peer in peers:
                    session.add(
                        _ended_lease(
                            agent,
                            hotkey=peer,
                            issued_at=issued,
                            status=TicketStatus.SCORED,
                        )
                    )
                    session.add(
                        _score(
                            agent,
                            hotkey=peer,
                            written_at=issued + timedelta(minutes=10),
                        )
                    )
            unscored = await _seed_agent(
                session, name="nobody-scored", created_at=now - timedelta(hours=6)
            )
            session.add(
                _ended_lease(
                    unscored,
                    hotkey=slow,
                    issued_at=now - timedelta(hours=3),
                    status=TicketStatus.EXPIRED,
                    failure_detail="seed_deadline_exceeded",
                )
            )
            for hotkey in (slow, *peers):
                session.add(_heartbeat(hotkey, seen_at=seen_at))

        response = await client.get(_URL, headers=_HEADERS)

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["run_health_window_hours"] == 48
        assert body["run_health_flagged_validator_count"] == 1
        rows = {row["validator_hotkey"]: row for row in body["validators"]}
        health = rows[slow]["run_health"]
        assert health == {
            "scored_runs": 6,
            "shared_agent_runs": 6,
            "median_run_seconds": 1200.0,
            "median_peer_run_ratio": 2.0,
            "dropped_leases": 3,
            "drop_rate": round(3 / 9, 4),
            "seed_deadline_expiries": 2,
            "reasons": ["slow_runs", "peer_scored_expiries", "seed_deadline_expiries"],
        }
        # Telemetry only: the slow host still reads serving with funded slots.
        assert rows[slow]["bench_serviceability"] == "serving"
        assert rows[slow]["serviceable_slots"] == 4
        for peer in peers:
            assert rows[peer]["run_health"]["reasons"] == []
            assert rows[peer]["run_health"]["dropped_leases"] == 0

    async def test_one_slow_run_is_not_a_slow_host(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _install(app, session_maker, monkeypatch)
        now = datetime.now(UTC)
        async with session_maker() as session, session.begin():
            agent = await _seed_agent(
                session, name="one-run", created_at=now - timedelta(hours=2)
            )
            issued = now - timedelta(hours=1)
            for hotkey, minutes in ((_SERVING, 50), (_DRAINING, 10)):
                session.add(
                    _ended_lease(
                        agent,
                        hotkey=hotkey,
                        issued_at=issued,
                        status=TicketStatus.SCORED,
                    )
                )
                session.add(
                    _score(
                        agent,
                        hotkey=hotkey,
                        written_at=issued + timedelta(minutes=minutes),
                    )
                )
            # A score written after the lease's deadline is not that lease's run.
            late = await _seed_agent(
                session, name="late-write", created_at=now - timedelta(hours=8)
            )
            session.add(
                _ended_lease(
                    late,
                    hotkey=_SERVING,
                    issued_at=now - timedelta(hours=7),
                    status=TicketStatus.SCORED,
                )
            )
            session.add(
                _score(late, hotkey=_SERVING, written_at=now - timedelta(hours=1))
            )
            for hotkey in (_SERVING, _DRAINING):
                session.add(_heartbeat(hotkey, seen_at=now - timedelta(seconds=30)))

        response = await client.get(_URL, headers=_HEADERS)

        assert response.status_code == 200, response.text
        body = response.json()
        rows = {row["validator_hotkey"]: row for row in body["validators"]}
        health = rows[_SERVING]["run_health"]
        assert health["scored_runs"] == 1
        assert health["shared_agent_runs"] == 1
        assert health["median_peer_run_ratio"] is None
        assert health["reasons"] == []
        assert body["run_health_flagged_validator_count"] == 0

    async def test_a_reissued_lease_does_not_inherit_the_last_attempts_cause(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Reissue keeps the previous report; a silent expiry does not replace
        it. That stale cause must neither excuse nor misname this lease's drop."""
        _install(app, session_maker, monkeypatch)
        now = datetime.now(UTC)
        stale_details = (
            "model_relay_unavailable:provider_outage_parked",
            "model_relay_unavailable:provider_outage_parked",
            "seed_deadline_exceeded",
        )
        async with session_maker() as session, session.begin():
            for index, stale in enumerate(stale_details):
                agent = await _seed_agent(
                    session,
                    name=f"reissued-{index}",
                    created_at=now - timedelta(hours=8),
                )
                issued = now - timedelta(hours=4, minutes=index)
                lease = _ended_lease(
                    agent,
                    hotkey=_SERVING,
                    issued_at=issued,
                    status=TicketStatus.EXPIRED,
                    failure_detail=stale,
                )
                # The report is the previous attempt's, made before this lease.
                lease.failed_at = issued - timedelta(hours=2)
                session.add(lease)
                session.add(
                    _ended_lease(
                        agent,
                        hotkey=_DRAINING,
                        issued_at=issued,
                        status=TicketStatus.SCORED,
                    )
                )
                session.add(
                    _score(
                        agent,
                        hotkey=_DRAINING,
                        written_at=issued + timedelta(minutes=10),
                    )
                )
            for hotkey in (_SERVING, _DRAINING):
                session.add(_heartbeat(hotkey, seen_at=now - timedelta(seconds=30)))

        response = await client.get(_URL, headers=_HEADERS)

        assert response.status_code == 200, response.text
        rows = {row["validator_hotkey"]: row for row in response.json()["validators"]}
        health = rows[_SERVING]["run_health"]
        # Three silent timeouts of this host's own leases, none excused by an
        # old outage park, and none named a /seed stall by an old report.
        assert health["dropped_leases"] == 3
        assert health["seed_deadline_expiries"] == 0
        assert health["reasons"] == ["peer_scored_expiries"]
