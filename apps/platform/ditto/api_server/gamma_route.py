"""Dry-run SN118 -> SN117 gamma-route evaluation and its background loop.

Each evaluation reads one finalized chain snapshot and EveryFrame's public
balances, runs the pure controller and appends one audited decision. A
``would_set`` decision carries an unsigned signing request. Nothing here
loads a key, signs or submits: there is no apply mode (see
``docs/design/sn117-gamma-route.md``).

The loop is inert until an operator stores a settings revision with
``mode = "dry_run"``; with no revision it only re-reads the settings.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import ValidationError

from ditto.api_models.gamma_route import (
    GammaRouteSettings,
    GammaRouteTargetSettings,
)
from ditto.chain.gamma_route_read import (
    RAO_PER_UNIT,
    GammaRouteChainReading,
    read_gamma_route_chain,
)
from ditto.chain_gamma_route.apply_path import build_signing_request
from ditto.chain_gamma_route.balance import (
    GammaServiceBalance,
    read_gamma_service_balance,
)
from ditto.chain_gamma_route.controller import (
    ControllerInputs,
    ControllerParams,
    UsageSample,
    accrual_usd_per_hour_per_bps,
    decide,
    estimate_spend_usd_per_hour,
)
from ditto.chain_gamma_route.split import EmissionSplit, SplitError, parts_to_bps
from ditto.db.models import GammaRouteDecision
from ditto.db.queries.gamma_route import (
    gamma_route_usage_since,
    insert_gamma_route_decision,
    latest_gamma_route_settings_revision,
)

logger = logging.getLogger(__name__)

DEFAULT_SETTINGS = GammaRouteSettings()
SPEND_LOOKBACK = timedelta(days=7)
OFF_POLL_SECONDS = 60.0

PolicyTarget = GammaRouteSettings | GammaRouteTargetSettings
ChainReader = Callable[[PolicyTarget], Awaitable[GammaRouteChainReading]]
BalanceReader = Callable[[PolicyTarget, str], Awaitable[GammaServiceBalance]]


def settings_from_row(row: Any) -> GammaRouteSettings:
    """The stored policy, or the inert default.

    An unreadable revision falls back to the default, which is ``off``: the
    failure direction of this control is to stop observing, never to act.
    """
    if row is None:
        return DEFAULT_SETTINGS
    try:
        return GammaRouteSettings.model_validate(row.settings)
    except ValidationError:
        logger.warning(
            "gamma route revision %s is invalid; using defaults", row.revision
        )
        return DEFAULT_SETTINGS


def controller_params(settings: PolicyTarget) -> ControllerParams:
    return ControllerParams(
        low_watermark_usd=settings.low_watermark_usd,
        high_watermark_usd=settings.high_watermark_usd,
        horizon_hours=settings.horizon_hours,
        cap_bps=settings.cap_bps,
        step_bps=settings.step_bps,
        min_change_blocks=settings.min_change_blocks,
        emergency_stop=settings.emergency_stop,
    )


def _increase_blockers(chain: GammaRouteChainReading) -> list[str]:
    """Chain states in which a larger share would be refused or credit nothing."""
    blockers = []
    if not chain.target_whitelisted:
        blockers.append("target_not_whitelisted")
    if not (chain.target_gamma_enabled and chain.network_gamma_enabled):
        blockers.append("target_gamma_disabled")
    if chain.source_leased:
        blockers.append("source_subnet_leased")
    if not chain.owner_owns_hotkey:
        blockers.append("owner_coldkey_does_not_own_owner_hotkey")
    if not chain.service_registered:
        blockers.append("service_not_registered")
    if chain.tao_usd is None:
        blockers.append("tao_usd_price_unavailable")
    return blockers


def _evidence(
    chain: GammaRouteChainReading,
    balances: list[GammaServiceBalance],
    *,
    service_label: str | None = None,
) -> dict:
    body = asdict(chain)
    body["emission_weights"] = [str(value) for value in chain.emission_weights]
    body["gamma_shares"] = [
        [target, str(parts)] for target, parts in chain.gamma_shares
    ]
    body["everyframe_balances"] = [asdict(balance) for balance in balances]
    body["service_balances"] = [asdict(balance) for balance in balances]
    if service_label:
        body["service_label"] = service_label
    return body


async def evaluate_gamma_route(
    session_maker: Any,
    *,
    settings: PolicyTarget,
    settings_revision: int,
    read_chain: ChainReader,
    read_balance: BalanceReader,
    now: datetime | None = None,
    max_total_gamma_bps: int | None = None,
) -> GammaRouteDecision:
    """Run one dry-run evaluation for one target subnet and append its audit row."""
    now = now or datetime.now(UTC)
    service_label = getattr(settings, "label", None)
    effective_max_total_bps = (
        max_total_gamma_bps
        if max_total_gamma_bps is not None
        else getattr(settings, "max_total_gamma_bps", 1_000)
    )
    base: dict[str, Any] = {
        # The spend series is computed from these timestamps against ``now``;
        # stamp them with the same clock rather than the database's.
        "created_at": now,
        "settings_revision": settings_revision,
        "mode": settings.mode,
        "reasons": [],
        "evidence": {"target_netuid": settings.target_netuid},
    }
    try:
        chain = await read_chain(settings)
    except Exception as error:  # noqa: BLE001 - recorded, never raised
        # Class name only: provider URLs must not reach the audit trail.
        return await _store(
            session_maker,
            {
                **base,
                "action": "error",
                "error": f"chain_read_failed:{type(error).__name__}",
            },
        )

    hotkeys = list(dict.fromkeys([chain.owner_hotkey, *settings.reserve_hotkeys]))
    balances: list[GammaServiceBalance] = []
    reasons: list[str] = []
    try:
        for hotkey in hotkeys:
            balances.append(await read_balance(settings, hotkey))
    except Exception as error:  # noqa: BLE001
        balances = []
        reasons.append(f"everyframe_balance_unavailable:{type(error).__name__}")

    current_parts = chain.current_share_parts
    current_bps = parts_to_bps(current_parts)
    other_gamma_bps = sum(
        parts_to_bps(parts)
        for target_id, parts in chain.gamma_shares
        if target_id != chain.target_netuid
    )
    chain_reserve = chain.chain_reserve_units / RAO_PER_UNIT
    accrual = accrual_usd_per_hour_per_bps(
        alpha_out_per_block=chain.alpha_out_per_block_units / RAO_PER_UNIT,
        alpha_price_tao=chain.source_alpha_price_tao,
        tao_usd=chain.tao_usd or 0.0,
        conversion_efficiency=settings.conversion_efficiency,
    )
    record: dict[str, Any] = {
        **base,
        "block_number": chain.block_number,
        "block_hash": chain.block_hash,
        "spec_version": chain.spec_version,
        "current_bps": current_bps,
        "chain_reserve_usd": chain_reserve,
        "accrual_usd_per_hour_per_bps": accrual,
        "evidence": _evidence(chain, balances, service_label=service_label),
    }
    if not balances:
        # Without the service's ledger the reserve is unknown; never ramp on it.
        return await _store(
            session_maker,
            {**record, "action": "hold", "target_bps": current_bps, "reasons": reasons},
        )

    remaining = sum(balance.remaining_usd for balance in balances)
    used = sum(balance.used_usd for balance in balances)
    reserve = chain_reserve + remaining
    spend: float | None
    try:
        async with session_maker() as session:
            history = await gamma_route_usage_since(
                session,
                now - SPEND_LOOKBACK,
                target_netuid=chain.target_netuid,
            )
    except Exception as error:  # noqa: BLE001 - recorded, never raised
        # Spend is unknown, so decide() holds, except that an emergency stop
        # or a reserve above the high watermark still lowers the share.
        reasons.append(f"usage_history_unavailable:{type(error).__name__}")
        spend = None
    else:
        samples = [UsageSample(at=at, used_usd=value) for at, value in history]
        samples.append(UsageSample(at=now, used_usd=used))
        spend = estimate_spend_usd_per_hour(samples, now=now)

    decision = decide(
        controller_params(settings),
        ControllerInputs(
            block=chain.block_number,
            reserve_usd=reserve,
            spend_usd_per_hour=spend,
            current_bps=current_bps,
            accrual_usd_per_hour_per_bps=accrual,
            last_change_block=chain.last_emission_weights_change_block,
            chain_rate_limit_blocks=chain.emission_weights_rate_limit_blocks,
        ),
    )
    reasons.extend(decision.reasons)
    target = decision.target_bps
    blockers = _increase_blockers(chain)
    if accrual <= 0:
        blockers.append("accrual_unobservable")
    if decision.would_change and target > current_bps:
        available_headroom = max(0, effective_max_total_bps - other_gamma_bps)
        step = settings.step_bps
        clamped_headroom = (available_headroom // step) * step
        if target > clamped_headroom:
            reasons.append("aggregate_gamma_cap_reached")
            target = max(current_bps, clamped_headroom)
    if decision.would_change and target > current_bps and blockers:
        reasons.extend(blockers)
        target = current_bps
    record.update(
        {
            "desired_bps": decision.desired_bps,
            "reserve_usd": reserve,
            "everyframe_remaining_usd": remaining,
            "everyframe_used_usd": used,
            "spend_usd_per_hour": spend,
            "forecast_usd": decision.forecast_usd,
            "earliest_change_block": decision.earliest_change_block,
        }
    )
    if target == current_bps:
        return await _store(
            session_maker,
            {**record, "action": "hold", "target_bps": current_bps, "reasons": reasons},
        )
    try:
        request = build_signing_request(
            source_netuid=chain.source_netuid,
            target_netuid=chain.target_netuid,
            current_split=EmissionSplit.from_chain(
                chain.emission_weights, chain.gamma_shares
            ),
            target_bps=target,
            block=chain.block_number,
            block_hash=chain.block_hash,
            spec_version=chain.spec_version,
            owner_coldkey=chain.owner_coldkey,
            owner_hotkey=chain.owner_hotkey,
            earliest_block=decision.earliest_change_block,
            freeze_window_blocks=chain.admin_freeze_window_blocks,
            max_total_gamma_bps=effective_max_total_bps,
        )
    except SplitError as error:
        return await _store(
            session_maker,
            {
                **record,
                "action": "error",
                "target_bps": target,
                "reasons": reasons,
                "error": f"split_refused:{error}",
            },
        )
    logger.warning(
        "gamma route dry run: would set SN%d gamma share %d -> %d bps (digest %s)",
        chain.target_netuid,
        current_bps,
        target,
        request.digest,
    )
    return await _store(
        session_maker,
        {
            **record,
            "action": "would_set",
            "target_bps": target,
            "reasons": reasons,
            "signing_request": request.to_json(),
        },
    )


async def _store(session_maker: Any, values: dict[str, Any]) -> GammaRouteDecision:
    async with session_maker() as session, session.begin():
        row = await insert_gamma_route_decision(session, **values)
    return row


class GammaRouteLoop:
    """Evaluate on the configured interval while ``mode`` is ``dry_run``."""

    def __init__(
        self,
        app_state: Any,
        *,
        read_chain: ChainReader | None = None,
        read_balance: BalanceReader | None = None,
    ) -> None:
        self.state = app_state
        self._read_chain = read_chain or self._default_read_chain
        self._read_balance = read_balance or self._default_read_balance
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()
        self._http: Any = None
        self.status = "stopped"
        self.last_run_at: datetime | None = None
        self.last_error: str | None = None

    async def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="gamma-route")

    async def aclose(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        if self._http is not None:
            await self._http.aclose()
            self._http = None
        self.status = "stopped"

    async def _default_read_chain(
        self, settings: PolicyTarget
    ) -> GammaRouteChainReading:
        async with asyncio.timeout(120):
            async with self.state.chain._new_treasury_substrate() as substrate:
                return await read_gamma_route_chain(
                    substrate,
                    source_netuid=self.state.config.chain.netuid,
                    target_netuid=settings.target_netuid,
                    service_hotkey=settings.service_hotkey,
                    reserve_hotkeys=settings.reserve_hotkeys,
                )

    async def _default_read_balance(
        self, settings: PolicyTarget, hotkey: str
    ) -> GammaServiceBalance:
        if self._http is None:
            import httpx

            self._http = httpx.AsyncClient(timeout=10.0, follow_redirects=False)
        return await read_gamma_service_balance(
            self._http, settings.balance_url, hotkey
        )

    async def tick(self) -> tuple[GammaRouteSettings, GammaRouteDecision | None]:
        async with self.state.session_maker() as session:
            row = await latest_gamma_route_settings_revision(session)
        settings = settings_from_row(row)
        active_targets = [
            target for target in settings.effective_targets() if target.mode != "off"
        ]
        if not active_targets:
            self.status = "off"
            return settings, None
        revision = row.revision if row is not None else 0
        last_decision: GammaRouteDecision | None = None
        for target in active_targets:
            last_decision = await evaluate_gamma_route(
                self.state.session_maker,
                settings=target,
                settings_revision=revision,
                read_chain=self._read_chain,
                read_balance=self._read_balance,
                max_total_gamma_bps=settings.max_total_gamma_bps,
            )
        self.status = "dry_run"
        self.last_run_at = datetime.now(UTC)
        self.last_error = last_decision.error if last_decision is not None else None
        return settings, last_decision

    async def _run(self) -> None:
        while not self._stop.is_set():
            wait = OFF_POLL_SECONDS
            try:
                settings, decision = await self.tick()
                if decision is not None:
                    wait = float(settings.interval_seconds)
            except Exception as error:  # noqa: BLE001
                self.status = "blocked"
                self.last_error = type(error).__name__
                logger.warning("gamma route evaluation blocked: %s", self.last_error)
            with suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), wait)
