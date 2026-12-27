"""Read everything the SN117 gamma-route controller needs at one finalized block.

Public storage only, all at one block hash, so any reading can be re-derived
from an archive node. Nothing here signs, submits or needs a credential.
Storage items are those of subtensor runtime 498 (see
``docs/design/sn117-gamma-route.md``).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

_SUBTENSOR = "SubtensorModule"
_U64F64_ONE = 1 << 64
RAO_PER_UNIT = 1_000_000_000
"""Alpha, TAO and gamma all use nine decimals (1 gamma = 1e9 units = 1 USD)."""


@dataclass(frozen=True)
class GammaDepositReading:
    hotkey: str
    balance_units: int | None
    """Unspent SN117 gamma at this hotkey; None when no deposit exists."""
    coldkey: str | None
    daily_spend_cap_units: int | None
    """None means no cap. Zero means paused (spends refused)."""
    spent_at_service_units: int
    """``GammaSpent(target, service, hotkey)``: cumulative spend at the service."""


@dataclass(frozen=True)
class GammaRouteChainReading:
    block_number: int
    block_hash: str
    spec_version: int
    source_netuid: int
    target_netuid: int
    owner_coldkey: str
    owner_hotkey: str
    owner_owns_hotkey: bool
    """Conversion credits nothing while the owner coldkey does not own the hotkey."""
    emission_weights: tuple[int, ...]
    """``SubnetEmissionWeights``: [burn, recycle, owner, validator, miner] parts."""
    gamma_shares: tuple[tuple[int, int], ...]
    """``SubnetGammaEmission``: (target, parts)."""
    target_whitelisted: bool
    target_gamma_enabled: bool
    network_gamma_enabled: bool
    source_leased: bool
    emission_weights_rate_limit_blocks: int
    admin_freeze_window_blocks: int
    tempo: int
    blocks_since_last_step: int
    last_emission_weights_change_block: int | None
    alpha_out_per_block_units: int
    source_alpha_price_tao: float
    """Spot TAO per SN118 alpha: SubnetTAO / SubnetAlphaIn."""
    tao_usd: float | None
    """Accepted TAO/USD feed; None when unfed."""
    tao_usd_fed_at_block: int | None
    pending_gamma_emission_units: int
    unconverted_gamma_emission_units: int
    service_hotkey: str
    service_registered: bool
    deposits: tuple[GammaDepositReading, ...]

    @property
    def current_share_parts(self) -> int:
        return next(
            (
                parts
                for target, parts in self.gamma_shares
                if target == self.target_netuid
            ),
            0,
        )

    @property
    def chain_reserve_units(self) -> int:
        return sum(deposit.balance_units or 0 for deposit in self.deposits)


def _value(result: Any) -> Any:
    return None if result is None else getattr(result, "value", result)


def _fixed(raw: Any) -> float:
    """U64F64 storage (``{'bits': n}`` or a bare int) as a float."""
    if isinstance(raw, dict):
        raw = raw.get("bits", 0)
    return int(raw or 0) / _U64F64_ONE


def _shares(raw: Any) -> tuple[tuple[int, int], ...]:
    out = []
    for item in raw or ():
        target, parts = item if isinstance(item, (list, tuple)) else (None, None)
        if target is None:
            continue
        out.append((int(target), int(parts)))
    return tuple(sorted(out))


def _deposit(raw: Any) -> tuple[int | None, str | None, int | None]:
    if not raw:
        return None, None, None
    cap = raw.get("daily_spend_cap")
    cap_units = None
    if isinstance(cap, dict):
        cap_units = int(cap.get("cap", 0))
    return int(raw.get("balance", 0)), raw.get("coldkey"), cap_units


async def read_gamma_route_chain(
    substrate: Any,
    *,
    source_netuid: int,
    target_netuid: int,
    service_hotkey: str,
    reserve_hotkeys: Sequence[str] = (),
) -> GammaRouteChainReading:
    """One consistent snapshot at the finalized head of ``substrate``.

    The SN118 owner hotkey is always read as a reserve hotkey: it is where the
    chain credits converted gamma. ``reserve_hotkeys`` adds any hotkeys the
    owner coldkey later moves gamma to for spending.
    """
    block_hash = await substrate.get_chain_finalised_head()
    block_number = int(await substrate.get_block_number(block_hash))
    runtime = await substrate.rpc_request("state_getRuntimeVersion", [block_hash])
    spec_version = int(runtime["result"]["specVersion"])

    async def query(storage: str, params: list[Any] | None = None) -> Any:
        return _value(
            await substrate.query(
                _SUBTENSOR, storage, params or [], block_hash=block_hash
            )
        )

    owner_coldkey = str(await query("SubnetOwner", [source_netuid]))
    owner_hotkey = str(await query("SubnetOwnerHotkey", [source_netuid]))
    hotkey_owner = await query("Owner", [owner_hotkey])
    weights = tuple(
        int(value)
        for value in (await query("SubnetEmissionWeights", [source_netuid]) or ())
    )
    shares = _shares(await query("SubnetGammaEmission", [source_netuid]))
    last_change = await query(
        "LastRateLimitedBlock",
        [{"OwnerHyperparamUpdate": (source_netuid, "EmissionWeights")}],
    )
    tao_usd_state = await query("TaoUsdPrice")
    subnet_tao = int(await query("SubnetTAO", [source_netuid]) or 0)
    subnet_alpha_in = int(await query("SubnetAlphaIn", [source_netuid]) or 0)
    lease = await query("SubnetUidToLeaseId", [source_netuid])
    service = await query("Services", [target_netuid, service_hotkey])

    hotkeys = list(dict.fromkeys([owner_hotkey, *reserve_hotkeys]))
    deposits = []
    for hotkey in hotkeys:
        balance, coldkey, cap = _deposit(
            await query("GammaDeposits", [target_netuid, hotkey])
        )
        spent = int(
            await query("GammaSpent", [target_netuid, service_hotkey, hotkey]) or 0
        )
        deposits.append(
            GammaDepositReading(
                hotkey=hotkey,
                balance_units=balance,
                coldkey=coldkey,
                daily_spend_cap_units=cap,
                spent_at_service_units=spent,
            )
        )

    return GammaRouteChainReading(
        block_number=block_number,
        block_hash=str(block_hash),
        spec_version=spec_version,
        source_netuid=source_netuid,
        target_netuid=target_netuid,
        owner_coldkey=owner_coldkey,
        owner_hotkey=owner_hotkey,
        owner_owns_hotkey=str(hotkey_owner) == owner_coldkey,
        emission_weights=weights,
        gamma_shares=shares,
        target_whitelisted=bool(
            await query("SubnetGammaEmissionWhitelisted", [target_netuid])
        ),
        target_gamma_enabled=bool(await query("SubnetGammaEnabled", [target_netuid])),
        network_gamma_enabled=bool(await query("GammaEnabled")),
        source_leased=lease is not None,
        emission_weights_rate_limit_blocks=int(
            await query("SubnetEmissionWeightsRateLimit") or 0
        ),
        admin_freeze_window_blocks=int(await query("AdminFreezeWindow") or 0),
        tempo=int(await query("Tempo", [source_netuid]) or 0),
        blocks_since_last_step=int(
            await query("BlocksSinceLastStep", [source_netuid]) or 0
        ),
        last_emission_weights_change_block=int(last_change) if last_change else None,
        alpha_out_per_block_units=int(
            await query("SubnetAlphaOutEmission", [source_netuid]) or 0
        ),
        source_alpha_price_tao=(subnet_tao / subnet_alpha_in)
        if subnet_alpha_in
        else 0.0,
        tao_usd=(
            int(tao_usd_state["accepted"]) / RAO_PER_UNIT
            if isinstance(tao_usd_state, dict) and tao_usd_state.get("accepted")
            else None
        ),
        tao_usd_fed_at_block=(
            int(tao_usd_state["fed_at"]) if isinstance(tao_usd_state, dict) else None
        ),
        pending_gamma_emission_units=int(
            await query("PendingGammaEmission", [source_netuid]) or 0
        ),
        unconverted_gamma_emission_units=int(
            await query("UnconvertedGammaEmission", [source_netuid, target_netuid]) or 0
        ),
        service_hotkey=service_hotkey,
        service_registered=service is not None,
        deposits=tuple(deposits),
    )
