"""Gamma-route control: audited settings, dry-run decisions, no signer."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_models.gamma_route import (
    CATHEDRAL_NETUID,
    CATHEDRAL_SERVICE_HOTKEY,
    EVERYFRAME_BALANCE_URL,
    EVERYFRAME_NETUID,
    EVERYFRAME_SERVICE_HOTKEY,
    GammaRouteSettings,
    GammaRouteTargetSettings,
    cathedral_default_target_settings,
)
from ditto.api_server.dependencies import get_session
from ditto.api_server.gamma_route import GammaRouteLoop, evaluate_gamma_route
from ditto.chain.gamma_route_read import (
    GammaDepositReading,
    GammaRouteChainReading,
    read_gamma_route_chain,
)
from ditto.chain_gamma_route.everyframe import EveryFrameBalance, EveryFrameBalanceError
from ditto.chain_gamma_route.split import EMISSION_WEIGHT_ONE, bps_to_parts

pytestmark = pytest.mark.asyncio

_ADMIN_TOKEN = "test-admin-token-at-least-32-characters"
_HEADERS = {"Authorization": f"Bearer {_ADMIN_TOKEN}"}
_URL = "/api/v1/admin/gamma-route"
OWNER_CK_SS58 = "5HGXqHbQjEmwnQsnnMa8pm13VUv9PP2jB4Vuv9nw7NwUYiAN"
OWNER_HK_SS58 = "5HEouuDaDASnWdqDwYtwQATS5z916W9DyDAtK6WyB2jPRReb"
SERVICE = "5G9K4zDrdcAE8F1MaaZNxLGXuhMApR5ENZGTs2wAEhiptHEf"
WEIGHTS = (0, 0, 3320413933267719290, 9038904596117680291, 6087425544324152034)


def _install(app: FastAPI, maker: async_sessionmaker[AsyncSession]) -> None:
    app.state.config = replace(app.state.config, admin_api_token=_ADMIN_TOKEN)
    app.state.session_maker = maker

    async def _session() -> AsyncIterator[AsyncSession]:
        async with maker() as session:
            yield session

    app.dependency_overrides[get_session] = _session


def _payload(*, expected_revision: int = 0, **settings) -> dict:
    return {
        "expected_revision": expected_revision,
        "settings": {"mode": "dry_run", **settings},
        "reason": "observe EveryFrame reserve before routing",
        "actor": "operator@example.com",
        "confirmation": "APPLY GAMMA ROUTE SETTINGS",
    }


def _chain(**overrides) -> GammaRouteChainReading:
    values: dict[str, Any] = {
        "block_number": 9_650_554,
        "block_hash": "0x" + "ab" * 32,
        "spec_version": 498,
        "source_netuid": 118,
        "target_netuid": 117,
        "owner_coldkey": OWNER_CK_SS58,
        "owner_hotkey": OWNER_HK_SS58,
        "owner_owns_hotkey": True,
        "emission_weights": WEIGHTS,
        "gamma_shares": (),
        "target_whitelisted": True,
        "target_gamma_enabled": True,
        "network_gamma_enabled": True,
        "source_leased": False,
        "emission_weights_rate_limit_blocks": 360,
        "admin_freeze_window_blocks": 10,
        "tempo": 360,
        "blocks_since_last_step": 45,
        "last_emission_weights_change_block": 9_412_610,
        "alpha_out_per_block_units": 1_000_000_000,
        "source_alpha_price_tao": 0.0022466776,
        "tao_usd": 160.869547188,
        "tao_usd_fed_at_block": 9_650_535,
        "pending_gamma_emission_units": 0,
        "unconverted_gamma_emission_units": 0,
        "service_hotkey": SERVICE,
        "service_registered": True,
        "deposits": (
            GammaDepositReading(
                hotkey=OWNER_HK_SS58,
                balance_units=None,
                coldkey=None,
                daily_spend_cap_units=None,
                spent_at_service_units=0,
            ),
        ),
    }
    values.update(overrides)
    return GammaRouteChainReading(**values)


def _readers(chain: GammaRouteChainReading, *, remaining: float, used: float):
    async def read_chain(_settings):
        return chain

    async def read_balance(_settings, hotkey):
        return EveryFrameBalance(
            hotkey=hotkey,
            credited_usd=remaining + used,
            used_usd=used,
            remaining_usd=remaining,
        )

    return read_chain, read_balance


async def test_default_is_off_and_settings_are_audited(
    app: FastAPI, client: httpx.AsyncClient, session_maker
) -> None:
    _install(app, session_maker)
    initial = await client.get(_URL, headers=_HEADERS)
    assert initial.status_code == 200, initial.text
    body = initial.json()
    assert body["source"] == "default"
    assert body["effective"]["mode"] == "off"
    assert body["apply_path"] == "none"
    assert body["decisions"] == []

    wrong = await client.post(
        _URL, headers=_HEADERS, json={**_payload(), "confirmation": "yes"}
    )
    assert wrong.status_code == 409
    applied = await client.post(
        _URL, headers=_HEADERS, json=_payload(low_watermark_usd=200.0)
    )
    assert applied.status_code == 200, applied.text
    assert applied.json()["revision"] == 1
    stale = await client.post(_URL, headers=_HEADERS, json=_payload())
    assert stale.status_code == 409
    assert "refresh before applying" in stale.text

    after = (await client.get(_URL, headers=_HEADERS)).json()
    assert after["source"] == "revision"
    assert after["effective"]["mode"] == "dry_run"
    assert after["effective"]["low_watermark_usd"] == 200.0
    assert after["history"][0]["actor"] == "operator@example.com"


async def test_there_is_no_apply_mode(
    app: FastAPI, client: httpx.AsyncClient, session_maker
) -> None:
    _install(app, session_maker)
    refused = await client.post(_URL, headers=_HEADERS, json=_payload(mode="apply"))
    assert refused.status_code == 422
    incoherent = await client.post(
        _URL,
        headers=_HEADERS,
        json=_payload(low_watermark_usd=700.0, high_watermark_usd=600.0),
    )
    assert incoherent.status_code == 422
    over_cap = await client.post(_URL, headers=_HEADERS, json=_payload(cap_bps=1100))
    assert over_cap.status_code == 422


async def test_dry_run_records_would_set_with_signing_request(session_maker) -> None:
    settings = GammaRouteSettings(mode="dry_run")
    now = datetime(2026, 12, 4, tzinfo=UTC)
    # A day of history at ~3 USD/h of video spend.
    await evaluate_gamma_route(
        session_maker,
        settings=settings,
        settings_revision=1,
        read_chain=_readers(_chain(), remaining=92.0, used=0.0)[0],
        read_balance=_readers(_chain(), remaining=92.0, used=0.0)[1],
        now=now - timedelta(hours=24),
    )
    read_chain, read_balance = _readers(_chain(), remaining=20.0, used=72.0)
    row = await evaluate_gamma_route(
        session_maker,
        settings=settings,
        settings_revision=1,
        read_chain=read_chain,
        read_balance=read_balance,
        now=now,
    )
    assert row.action == "would_set"
    assert row.current_bps == 0
    assert row.target_bps and row.target_bps > 0 and row.target_bps % 25 == 0
    assert row.spend_usd_per_hour == pytest.approx(3.0)
    assert row.reserve_usd == pytest.approx(20.0)
    assert "reserve_below_low_watermark" in row.reasons
    request = row.signing_request
    assert request is not None
    assert request["call"]["function"] == "sudo_set_subnet_emission_weights_v2"
    assert (
        sum(int(parts) for _, parts in request["call"]["params"]["split"])
        == EMISSION_WEIGHT_ONE
    )
    assert request["owner_coldkey"] == OWNER_CK_SS58
    assert len(request["digest"]) == 64


async def test_dry_run_never_ramps_without_everyframe_balance(session_maker) -> None:
    async def read_chain(_settings):
        return _chain()

    async def read_balance(_settings, _hotkey):
        raise EveryFrameBalanceError("down")

    row = await evaluate_gamma_route(
        session_maker,
        settings=GammaRouteSettings(mode="dry_run"),
        settings_revision=1,
        read_chain=read_chain,
        read_balance=read_balance,
    )
    assert row.action == "hold"
    assert row.target_bps == 0
    assert row.reasons == ["everyframe_balance_unavailable:EveryFrameBalanceError"]
    assert row.everyframe_used_usd is None


async def test_chain_blockers_prevent_increases(session_maker) -> None:
    read_chain, read_balance = _readers(
        _chain(target_whitelisted=False), remaining=0.0, used=0.0
    )
    now = datetime(2026, 12, 4, tzinfo=UTC)
    for at in (now - timedelta(hours=1), now):
        row = await evaluate_gamma_route(
            session_maker,
            settings=GammaRouteSettings(mode="dry_run"),
            settings_revision=1,
            read_chain=read_chain,
            read_balance=read_balance,
            now=at,
        )
    assert row.action == "hold"
    assert "target_not_whitelisted" in row.reasons


async def test_unobservable_accrual_blocks_increases(session_maker) -> None:
    read_chain, read_balance = _readers(
        _chain(source_alpha_price_tao=0.0), remaining=0.0, used=0.0
    )
    settings = GammaRouteSettings(mode="dry_run")
    now = datetime(2026, 12, 4, tzinfo=UTC)
    for at in (now - timedelta(hours=1), now):
        row = await evaluate_gamma_route(
            session_maker,
            settings=settings,
            settings_revision=1,
            read_chain=read_chain,
            read_balance=read_balance,
            now=at,
        )
    assert row.action == "hold"
    assert "accrual_unobservable" in row.reasons


async def test_first_reading_holds_on_unknown_spend(session_maker) -> None:
    read_chain, read_balance = _readers(_chain(), remaining=0.0, used=0.0)
    row = await evaluate_gamma_route(
        session_maker,
        settings=GammaRouteSettings(mode="dry_run"),
        settings_revision=1,
        read_chain=read_chain,
        read_balance=read_balance,
    )
    assert row.action == "hold"
    assert row.reasons == ["spend_unknown"]
    assert row.spend_usd_per_hour is None
    assert row.everyframe_used_usd == 0.0


async def test_history_read_failure_is_an_audited_hold(
    session_maker, monkeypatch
) -> None:
    import ditto.api_server.gamma_route as module

    async def boom(_session, _since, **_kwargs):
        raise TimeoutError

    monkeypatch.setattr(module, "gamma_route_usage_since", boom)
    read_chain, read_balance = _readers(_chain(), remaining=0.0, used=0.0)
    row = await evaluate_gamma_route(
        session_maker,
        settings=GammaRouteSettings(mode="dry_run"),
        settings_revision=1,
        read_chain=read_chain,
        read_balance=read_balance,
    )
    assert row.action == "hold"
    assert row.reasons == ["usage_history_unavailable:TimeoutError", "spend_unknown"]

    # An emergency stop is still honoured without spend history.
    read_chain, read_balance = _readers(
        _chain(
            # 10% to SN117 taken from the 18% owner slot, so the split still sums.
            emission_weights=(
                0,
                0,
                3320413933267719290 - 1844674407370955161,
                9038904596117680291,
                6087425544324152034,
            ),
            gamma_shares=((117, 1844674407370955161),),
        ),
        remaining=0.0,
        used=0.0,
    )
    stopped = await evaluate_gamma_route(
        session_maker,
        settings=GammaRouteSettings(mode="dry_run", emergency_stop=True),
        settings_revision=1,
        read_chain=read_chain,
        read_balance=read_balance,
    )
    assert stopped.action == "would_set"
    assert stopped.current_bps == 1000 and stopped.target_bps == 0


async def test_chain_failure_is_an_audited_error_without_detail(session_maker) -> None:
    async def read_chain(_settings):
        raise ConnectionError("wss://secret-provider.example/key=abc")

    row = await evaluate_gamma_route(
        session_maker,
        settings=GammaRouteSettings(mode="dry_run"),
        settings_revision=1,
        read_chain=read_chain,
        read_balance=None,  # type: ignore[arg-type]
    )
    assert row.action == "error"
    assert row.error == "chain_read_failed:ConnectionError"


async def test_decisions_are_append_only(session_maker) -> None:
    read_chain, read_balance = _readers(_chain(), remaining=900.0, used=0.0)
    row = await evaluate_gamma_route(
        session_maker,
        settings=GammaRouteSettings(mode="dry_run"),
        settings_revision=1,
        read_chain=read_chain,
        read_balance=read_balance,
    )
    assert row.action == "hold"
    for statement in (
        "UPDATE gamma_route_decisions SET action = 'hold' WHERE id = :id",
        "DELETE FROM gamma_route_decisions WHERE id = :id",
    ):
        with pytest.raises(DBAPIError, match="append-only"):
            async with session_maker() as session, session.begin():
                await session.execute(text(statement), {"id": row.id})


async def test_loop_is_inert_until_dry_run(
    app: FastAPI, client: httpx.AsyncClient, session_maker
) -> None:
    _install(app, session_maker)
    read_chain, read_balance = _readers(_chain(), remaining=300.0, used=0.0)
    calls = []

    async def counting_chain(settings):
        calls.append(settings)
        return await read_chain(settings)

    loop = GammaRouteLoop(
        app.state, read_chain=counting_chain, read_balance=read_balance
    )
    settings, decision = await loop.tick()
    assert settings.mode == "off" and decision is None and calls == []
    assert loop.status == "off"

    applied = await client.post(_URL, headers=_HEADERS, json=_payload())
    assert applied.status_code == 200, applied.text
    settings, decision = await loop.tick()
    assert decision is not None and decision.settings_revision == 1
    assert loop.status == "dry_run" and len(calls) == 1
    app.state.gamma_route_loop = loop

    listed = (
        await client.get(_URL, headers=_HEADERS, params={"decision_limit": 5})
    ).json()
    assert listed["loop"]["state"] == "dry_run"
    assert listed["decisions"][0]["id"] == decision.id
    assert listed["decisions"][0]["evidence"]["owner_hotkey"] == OWNER_HK_SS58


class _FakeSubstrate:
    """Answers the storage reads with the shapes async-substrate-interface decodes."""

    def __init__(self) -> None:
        self.storage = {
            "SubnetOwner": OWNER_CK_SS58,
            "SubnetOwnerHotkey": OWNER_HK_SS58,
            "Owner": OWNER_CK_SS58,
            "SubnetEmissionWeights": list(WEIGHTS),
            "SubnetGammaEmission": [(117, 1844674407370955161)],
            "LastRateLimitedBlock": 9_412_610,
            "TaoUsdPrice": {
                "accepted": 160_869_547_188,
                "feed": 1,
                "fed_at": 9_650_535,
            },
            "SubnetTAO": 3_587_677_586_589,
            "SubnetAlphaIn": 1_596_881_352_938_680,
            "SubnetUidToLeaseId": None,
            "Services": {"url": "https://app.everyframe.studio/services.json"},
            "GammaDeposits": {
                "coldkey": OWNER_CK_SS58,
                "balance": 12_500_000_000,
                "daily_spend_cap": None,
            },
            "GammaSpent": 2_000_000_000,
            "SubnetGammaEmissionWhitelisted": True,
            "SubnetGammaEnabled": True,
            "GammaEnabled": True,
            "SubnetEmissionWeightsRateLimit": 360,
            "AdminFreezeWindow": 10,
            "Tempo": 360,
            "BlocksSinceLastStep": 45,
            "SubnetAlphaOutEmission": 1_000_000_000,
            "PendingGammaEmission": 7,
            "UnconvertedGammaEmission": 0,
        }
        self.queries: list[tuple[str, list]] = []

    async def get_chain_finalised_head(self):
        return "0xhead"

    async def get_block_number(self, _hash):
        return 9_650_554

    async def rpc_request(self, method, params):
        assert method == "state_getRuntimeVersion" and params == ["0xhead"]
        return {"result": {"specVersion": 498}}

    async def query(self, module, storage, params, block_hash=None):
        assert module == "SubtensorModule" and block_hash == "0xhead"
        self.queries.append((storage, params))
        return self.storage[storage]


async def test_chain_reader_decodes_one_consistent_snapshot() -> None:
    substrate = _FakeSubstrate()
    reading = await read_gamma_route_chain(
        substrate, source_netuid=118, target_netuid=117, service_hotkey=SERVICE
    )
    assert reading.spec_version == 498
    assert reading.current_share_parts == 1844674407370955161
    assert reading.chain_reserve_units == 12_500_000_000
    assert reading.tao_usd == pytest.approx(160.869547188)
    assert reading.last_emission_weights_change_block == 9_412_610
    assert reading.owner_owns_hotkey and not reading.source_leased
    assert reading.deposits[0].spent_at_service_units == 2_000_000_000
    assert (
        "LastRateLimitedBlock",
        [{"OwnerHyperparamUpdate": (118, "EmissionWeights")}],
    ) in substrate.queries
    assert ("GammaSpent", [117, SERVICE, OWNER_HK_SS58]) in substrate.queries


async def test_multi_target_loop_evaluates_sn117_and_sn94_with_isolated_usage(
    app: FastAPI, client: httpx.AsyncClient, session_maker
) -> None:
    _install(app, session_maker)
    sn117_target = GammaRouteTargetSettings(
        target_netuid=EVERYFRAME_NETUID,
        label="everyframe",
        mode="dry_run",
        service_hotkey=EVERYFRAME_SERVICE_HOTKEY,
        balance_url=EVERYFRAME_BALANCE_URL,
        low_watermark_usd=150.0,
        high_watermark_usd=600.0,
        cap_bps=500,
        step_bps=25,
    )
    sn94_target = cathedral_default_target_settings(mode="dry_run")

    applied = await client.post(
        _URL,
        headers=_HEADERS,
        json=_payload(
            mode="dry_run",
            max_total_gamma_bps=1_000,
            targets=[
                sn117_target.model_dump(mode="json"),
                sn94_target.model_dump(mode="json"),
            ],
        ),
    )
    assert applied.status_code == 200, applied.text

    seen_targets: list[int] = []

    async def read_chain(target_settings):
        seen_targets.append(target_settings.target_netuid)
        if target_settings.target_netuid == CATHEDRAL_NETUID:
            return _chain(
                target_netuid=CATHEDRAL_NETUID,
                service_hotkey=CATHEDRAL_SERVICE_HOTKEY,
            )
        return _chain(target_netuid=EVERYFRAME_NETUID)

    async def read_balance(target_settings, hotkey):
        if target_settings.target_netuid == CATHEDRAL_NETUID:
            return EveryFrameBalance(
                hotkey=hotkey,
                credited_usd=50.0,
                used_usd=10.0,
                remaining_usd=40.0,
            )
        return EveryFrameBalance(
            hotkey=hotkey,
            credited_usd=800.0,
            used_usd=500.0,
            remaining_usd=300.0,
        )

    loop = GammaRouteLoop(app.state, read_chain=read_chain, read_balance=read_balance)
    settings, decision = await loop.tick()
    assert len(settings.effective_targets()) == 2
    assert seen_targets == [117, 94]
    assert decision is not None
    assert decision.evidence["target_netuid"] == 94
    assert decision.evidence["service_label"] == "cathedral"

    listed = (
        await client.get(_URL, headers=_HEADERS, params={"decision_limit": 10})
    ).json()
    assert [d["target_netuid"] for d in listed["decisions"][:2]] == [94, 117]


async def test_aggregate_gamma_cap_clamps_sn94_increase(session_maker) -> None:
    sn94 = cathedral_default_target_settings(mode="dry_run")
    now = datetime(2026, 12, 5, tzinfo=UTC)
    # SN117 already occupies 950 bps on chain; aggregate cap is 1000 bps (50 bps left).
    sn117_parts = bps_to_parts(950)
    chain = _chain(
        target_netuid=CATHEDRAL_NETUID,
        service_hotkey=CATHEDRAL_SERVICE_HOTKEY,
        emission_weights=(
            0,
            0,
            WEIGHTS[2] - sn117_parts,
            WEIGHTS[3],
            WEIGHTS[4],
        ),
        gamma_shares=((117, sn117_parts),),
    )

    # Seed 24h usage history for SN94 at 1 USD/h (~$24/day -> wants 100 bps cap).
    read_c0, read_b0 = _readers(chain, remaining=100.0, used=0.0)
    await evaluate_gamma_route(
        session_maker,
        settings=sn94,
        settings_revision=1,
        read_chain=read_c0,
        read_balance=read_b0,
        now=now - timedelta(hours=24),
        max_total_gamma_bps=1_000,
    )
    read_c1, read_b1 = _readers(chain, remaining=20.0, used=24.0)
    row = await evaluate_gamma_route(
        session_maker,
        settings=sn94,
        settings_revision=1,
        read_chain=read_c1,
        read_balance=read_b1,
        now=now,
        max_total_gamma_bps=1_000,
    )
    assert row.action == "would_set"
    assert row.target_bps == 50
    assert "aggregate_gamma_cap_reached" in row.reasons
    assert row.signing_request is not None
    gamma_entries = [
        (slot["Gamma"]["netuid"], int(parts))
        for slot, parts in row.signing_request["call"]["params"]["split"]
        if isinstance(slot, dict) and "Gamma" in slot
    ]
    assert gamma_entries == [(94, bps_to_parts(50)), (117, sn117_parts)]
