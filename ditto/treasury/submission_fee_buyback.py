"""Fail-closed custody runner for SN118 submission-fee buyback-and-burn sweeps.

Custody signing stays strictly off the Platform VM. This module coordinates one
bounded sweep at a time:

1. Read ``GET /api/v1/admin/submission-fee-buyback/preview`` from Platform.
2. Read finalized Subtensor state: executor free balance, existential deposit,
   live ``SubnetTAO`` / ``SubnetAlphaIn`` reserves, optional ``sim_swap`` quote,
   and default stake target hotkey (``SubnetOwnerHotkey``).
3. Enforce explicit gas/existential reserve, optional ``--max-tao`` safety cap,
   and ``max_slippage_bps`` (fail-closed if unreadable, zero, or exceeded).
4. In ``--dry-run`` (default), print the full quote, blockers, and exact
   confirmation phrase without moving TAO.
5. In ``--execute``, verify ``preview.eligible_to_execute == True`` and exact
   confirmation, execute the on-chain buyback + ``burn_alpha`` /
   ``recycle_alpha`` transaction(s), extract exact amounts and coordinates from
   finalized chain events, persist a recoverable JSON receipt to disk BEFORE
   calling Platform, and POST the receipt to
   ``POST /api/v1/admin/submission-fee-buyback/receipts`` (idempotent on 409).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Literal, Protocol
from urllib.parse import urljoin
from uuid import uuid4

import httpx
from filelock import FileLock, Timeout
from pydantic import BaseModel, ConfigDict, Field

RAO_PER_TAO = 1_000_000_000
BASIS_POINTS_DENOMINATOR = 10_000
DEFAULT_GAS_RESERVE_RAO = 50_000_000  # 0.05 TAO
DEFAULT_PLATFORM_URL = "https://api.dittobench.ai"
DEFAULT_SUBTENSOR_NETWORK = "finney"
DEFAULT_RECEIPT_DIR = Path(".buyback-receipts")
BURN_EXTRINSIC_PERIOD = 64
MORTALITY_HEAD_BUFFER_BLOCKS = 16
MAX_RECONCILE_SCAN_BLOCKS = 256

BuybackMode = Literal["off", "shadow", "enforce"]
BurnAction = Literal["burn_alpha", "recycle_alpha"]


class BuybackSweepError(RuntimeError):
    """Base fail-closed error for buyback-and-burn sweep execution."""


class BuybackPreflightError(BuybackSweepError):
    """Refusal during preflight before any extrinsic is signed or submitted."""


class BuybackChainError(BuybackSweepError):
    """Chain query, submission, finalization, or event verification failure."""


class ReceiptRecordingError(BuybackSweepError):
    """On-chain burn succeeded and was persisted locally, but Platform POST failed."""

    def __init__(
        self, message: str, *, receipt_path: Path, receipt: BuybackReceipt
    ) -> None:
        super().__init__(message)
        self.receipt_path = receipt_path
        self.receipt = receipt


class SweepPreview(BaseModel):
    """Wire mirror of Platform's ``SubmissionFeeBuybackSweepPreview``."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    generated_at: str
    policy_revision: int = Field(ge=0)
    mode: BuybackMode
    buyback_burn_bps: int = Field(ge=0, le=BASIS_POINTS_DENOMINATOR)
    buyback_burn_pct: float = Field(ge=0.0, le=100.0)
    burn_action: BurnAction
    target_netuid: int = Field(ge=1, le=65535)
    deposit_address: str
    max_slippage_bps: int = Field(ge=10, le=1500)
    pending_obligation_rao: int = Field(ge=0)
    sweep_amount_rao: int = Field(ge=0)
    remaining_obligation_rao: int = Field(ge=0)
    capped_by_max_sweep: bool
    eligible_to_execute: bool
    blocked_reason: str | None = None


@dataclass(frozen=True)
class PoolSnapshot:
    block_number: int
    block_hash: str
    netuid: int
    subnet_tao_rao: int
    subnet_alpha_in_rao: int
    subnet_owner_coldkey: str
    subnet_owner_hotkey: str


@dataclass(frozen=True)
class BuybackQuote:
    effective_sweep_rao: int
    capped_by_cli_max_tao: bool
    spot_price_rao_per_alpha: int
    expected_alpha_rao: int
    quote_source: Literal["sim_swap", "constant_product"]
    effective_price_rao_per_alpha: int
    estimated_slippage_bps: int
    limit_price_rao_per_alpha: int
    min_expected_alpha_rao: int


@dataclass(frozen=True)
class StakeBuyProof:
    netuid: int
    executor_coldkey: str
    stake_hotkey: str
    tao_spent_rao: int
    alpha_acquired_rao: int
    tao_fee_rao: int
    block_number: int
    block_hash: str
    extrinsic_index: int
    extrinsic_hash: str


@dataclass(frozen=True)
class BurnExecutionProof:
    burn_action: BurnAction
    netuid: int
    executor_coldkey: str
    stake_hotkey: str
    alpha_burned_rao: int
    block_number: int
    block_hash: str
    extrinsic_index: int
    extrinsic_hash: str
    tao_spent_rao: int | None = None


@dataclass(frozen=True)
class BuybackReceipt:
    burn_action: BurnAction
    target_netuid: int
    tao_spent_rao: int
    alpha_burned_rao: int
    block_number: int
    block_hash: str
    extrinsic_index: int
    extrinsic_hash: str
    executor_coldkey: str
    note: str
    actor: str
    confirmation: str
    policy_revision: int
    stake_hotkey: str
    execution_mode: Literal["two_step", "add_stake_burn"]
    buy_proof: dict[str, Any] | None = None
    recorded_at: str | None = None

    def to_platform_payload(self, *, verify_on_chain: bool = True) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "burn_action": self.burn_action,
            "target_netuid": self.target_netuid,
            "tao_spent_rao": self.tao_spent_rao,
            "alpha_burned_rao": self.alpha_burned_rao,
            "block_number": self.block_number,
            "block_hash": self.block_hash,
            "extrinsic_index": self.extrinsic_index,
            "extrinsic_hash": self.extrinsic_hash,
            "executor_coldkey": self.executor_coldkey,
            "note": self.note,
            "actor": self.actor,
            "confirmation": self.confirmation,
        }
        if verify_on_chain:
            payload["verify_on_chain"] = True
        return payload


@dataclass(frozen=True)
class SweepPreflightReport:
    generated_at: str
    preview: dict[str, Any]
    executor_coldkey: str
    matches_deposit_address: bool
    stake_hotkey: str
    pool: dict[str, Any]
    free_balance_rao: int
    existential_deposit_rao: int
    required_reserve_rao: int
    quote: dict[str, Any] | None
    blockers: list[str]
    ready_to_execute: bool
    required_confirmation: str | None


@dataclass(frozen=True)
class SweepExecutionOutcome:
    mode: Literal["dry_run", "executed"]
    preflight: SweepPreflightReport
    receipt: BuybackReceipt | None = None
    receipt_path: str | None = None
    platform_response: dict[str, Any] | None = None
    already_recorded: bool = False


def execute_buyback_confirmation(
    *, effective_sweep_rao: int, burn_action: BurnAction, target_netuid: int
) -> str:
    return (
        f"EXECUTE SN118 BUYBACK {effective_sweep_rao} "
        f"{burn_action.upper()} NETUID:{target_netuid}"
    )


def record_buyback_receipt_confirmation(
    *, tao_spent_rao: int, alpha_burned_rao: int, block_number: int
) -> str:
    return (
        f"RECORD SUBMISSION FEE BUYBACK RECEIPT "
        f"{tao_spent_rao} {alpha_burned_rao} {block_number}"
    )


def tao_to_rao(value: str | Decimal, *, allow_zero: bool = False) -> int:
    """Parse a TAO decimal string into exact integer rao."""
    try:
        dec = value if isinstance(value, Decimal) else Decimal(str(value).strip())
    except InvalidOperation as exc:
        raise BuybackPreflightError(f"invalid TAO amount: {value!r}") from exc
    if not dec.is_finite() or (dec < 0 if allow_zero else dec <= 0):
        comparator = "non-negative" if allow_zero else "positive"
        raise BuybackPreflightError(f"TAO amount must be {comparator}, got {value!r}")
    rao_dec = dec * RAO_PER_TAO
    if rao_dec != int(rao_dec):
        raise BuybackPreflightError(
            f"TAO amount {value!r} exceeds 9-decimal rao precision"
        )
    return int(rao_dec)


def format_rao(rao: int) -> str:
    return f"{rao / RAO_PER_TAO:.9f}".rstrip("0").rstrip(".")


def normalize_hex_hash(raw: Any, *, field_name: str) -> str:
    if isinstance(raw, (bytes, bytearray)):
        hex_str = "0x" + bytes(raw).hex()
    elif isinstance(raw, str):
        cleaned = raw.strip()
        hex_str = cleaned if cleaned.startswith("0x") else f"0x{cleaned}"
    else:
        raise BuybackChainError(f"missing or invalid {field_name}: {raw!r}")
    if len(hex_str) != 66:
        raise BuybackChainError(f"invalid 32-byte {field_name}: {hex_str!r}")
    try:
        int(hex_str[2:], 16)
    except ValueError as exc:
        raise BuybackChainError(f"non-hex {field_name}: {hex_str!r}") from exc
    return hex_str.lower()


def compute_buyback_quote(
    *,
    pool: PoolSnapshot,
    effective_sweep_rao: int,
    max_slippage_bps: int,
    sim_swap_alpha_rao: int | None = None,
    capped_by_cli_max_tao: bool = False,
) -> BuybackQuote:
    """Compute conservative AMM quote, slippage bps, and on-chain limit price."""
    if effective_sweep_rao <= 0:
        raise BuybackPreflightError("effective_sweep_rao must be positive")
    if pool.subnet_tao_rao <= 0 or pool.subnet_alpha_in_rao <= 0:
        raise BuybackPreflightError(
            f"unreadable or empty SN{pool.netuid} AMM pool reserves: "
            f"SubnetTAO={pool.subnet_tao_rao}, SubnetAlphaIn={pool.subnet_alpha_in_rao}"
        )

    # Spot price in rao per 1 Alpha (ceiling division avoids under-pricing spot).
    spot_price_rao = (
        pool.subnet_tao_rao * RAO_PER_TAO + pool.subnet_alpha_in_rao - 1
    ) // pool.subnet_alpha_in_rao
    if spot_price_rao <= 0:
        raise BuybackPreflightError("computed spot price is non-positive")

    cp_alpha_rao = (effective_sweep_rao * pool.subnet_alpha_in_rao) // (
        pool.subnet_tao_rao + effective_sweep_rao
    )
    if sim_swap_alpha_rao is not None:
        if sim_swap_alpha_rao <= 0:
            raise BuybackPreflightError("sim_swap returned non-positive alpha output")
        # Take the more conservative (smaller) expected alpha between sim_swap and CP.
        if cp_alpha_rao > 0:
            expected_alpha_rao = min(sim_swap_alpha_rao, cp_alpha_rao)
            quote_source: Literal["sim_swap", "constant_product"] = (
                "sim_swap" if sim_swap_alpha_rao <= cp_alpha_rao else "constant_product"
            )
        else:
            expected_alpha_rao = sim_swap_alpha_rao
            quote_source = "sim_swap"
    else:
        expected_alpha_rao = cp_alpha_rao
        quote_source = "constant_product"

    if expected_alpha_rao <= 0:
        raise BuybackPreflightError(
            f"sweep amount {effective_sweep_rao} rao produces 0 expected Alpha"
        )

    effective_price_rao = (
        effective_sweep_rao * RAO_PER_TAO + expected_alpha_rao - 1
    ) // expected_alpha_rao
    estimated_slippage_bps = max(
        0,
        (
            (effective_price_rao - spot_price_rao) * BASIS_POINTS_DENOMINATOR
            + spot_price_rao
            - 1
        )
        // spot_price_rao,
    )
    limit_price_rao = max(
        1,
        (spot_price_rao * (BASIS_POINTS_DENOMINATOR + max_slippage_bps))
        // BASIS_POINTS_DENOMINATOR,
    )
    min_expected_alpha_rao = (effective_sweep_rao * RAO_PER_TAO) // limit_price_rao
    return BuybackQuote(
        effective_sweep_rao=effective_sweep_rao,
        capped_by_cli_max_tao=capped_by_cli_max_tao,
        spot_price_rao_per_alpha=spot_price_rao,
        expected_alpha_rao=expected_alpha_rao,
        quote_source=quote_source,
        effective_price_rao_per_alpha=effective_price_rao,
        estimated_slippage_bps=estimated_slippage_bps,
        limit_price_rao_per_alpha=limit_price_rao,
        min_expected_alpha_rao=min_expected_alpha_rao,
    )


def _parse_int_arg(raw: Any) -> int | None:
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str) and raw.isdigit():
        return int(raw)
    return None


def _extract_decoded_extrinsic_call(
    ext: Any,
) -> tuple[str, str, dict[str, Any]] | None:
    """Return ``(call_module, call_function, call_args)`` when decoded call exists."""
    raw_val = ext if isinstance(ext, dict) else getattr(ext, "value", None)
    call: Any = None
    if isinstance(raw_val, dict):
        call = raw_val.get("call")
    if call is None and not isinstance(ext, dict):
        call = getattr(ext, "call", None)
    call = getattr(call, "value", call)
    if not isinstance(call, dict):
        return None
    call_module = call.get("call_module")
    call_function = call.get("call_function")
    if not isinstance(call_module, str) or not isinstance(call_function, str):
        return None
    raw_args = call.get("call_args")
    args: dict[str, Any] = {}
    if isinstance(raw_args, dict):
        args = dict(raw_args)
    elif isinstance(raw_args, list):
        for item in raw_args:
            entry = getattr(item, "value", item)
            if isinstance(entry, dict):
                name = entry.get("name")
                val = entry.get("value")
            else:
                name = getattr(entry, "name", None)
                val = getattr(entry, "value", None)
            if isinstance(name, str):
                args[name] = val
    return call_module, call_function, args


def _iter_extrinsic_events(
    events: Any, extrinsic_index: int
) -> list[tuple[str, str, Any]]:
    """Return ``[(module_id, event_id, attributes), ...]`` for one extrinsic index."""
    raw_list = getattr(events, "value", events)
    if not isinstance(raw_list, list):
        raise BuybackChainError("unexpected System.Events payload shape")
    matched: list[tuple[str, str, Any]] = []
    for record in raw_list:
        rec = getattr(record, "value", record)
        if not isinstance(rec, dict):
            continue
        phase = rec.get("phase")
        if isinstance(phase, dict):
            idx = phase.get("ApplyExtrinsic")
        elif phase == "ApplyExtrinsic":
            idx = rec.get("extrinsic_idx")
        else:
            continue
        if idx != extrinsic_index:
            continue
        event = rec.get("event")
        src = event if isinstance(event, dict) else rec
        module_id = str(src.get("module_id") or "")
        event_id = str(src.get("event_id") or "")
        attrs = src.get("attributes")
        matched.append((module_id, event_id, attrs))
    return matched


def _assert_extrinsic_success(
    events: list[tuple[str, str, Any]], *, block_hash: str, extrinsic_index: int
) -> None:
    saw_success = False
    for module_id, event_id, _ in events:
        if module_id == "System" and event_id == "ExtrinsicFailed":
            raise BuybackChainError(
                f"extrinsic {block_hash}:{extrinsic_index} "
                "emitted System.ExtrinsicFailed"
            )
        if module_id == "System" and event_id == "ExtrinsicSuccess":
            saw_success = True
    if not saw_success:
        raise BuybackChainError(
            f"extrinsic {block_hash}:{extrinsic_index} missing System.ExtrinsicSuccess"
        )


def parse_stake_added_event(
    *,
    events: Any,
    extrinsic_index: int,
    block_number: int,
    block_hash: str,
    extrinsic_hash: str,
    expected_coldkey: str,
    expected_hotkey: str,
    expected_netuid: int,
) -> StakeBuyProof:
    """Extract exact TAO spent and Alpha acquired from finalized ``StakeAdded``."""
    ext_events = _iter_extrinsic_events(events, extrinsic_index)
    _assert_extrinsic_success(
        ext_events, block_hash=block_hash, extrinsic_index=extrinsic_index
    )
    for module_id, event_id, attrs in ext_events:
        if module_id != "SubtensorModule" or event_id != "StakeAdded":
            continue
        if isinstance(attrs, (list, tuple)) and len(attrs) >= 5:
            coldkey = str(attrs[0])
            hotkey = str(attrs[1])
            tao_rao = int(attrs[2])
            alpha_rao = int(attrs[3])
            netuid = int(attrs[4])
            fee_rao = int(attrs[5]) if len(attrs) >= 6 else 0
        elif isinstance(attrs, dict):
            coldkey = str(attrs.get("coldkey") or "")
            hotkey = str(attrs.get("hotkey") or "")
            tao_rao = int(attrs.get("tao") or attrs.get("amount") or 0)
            alpha_rao = int(attrs.get("alpha") or 0)
            netuid = int(attrs.get("netuid") or 0)
            fee_rao = int(attrs.get("fee") or 0)
        else:
            continue
        if (
            coldkey == expected_coldkey
            and hotkey == expected_hotkey
            and netuid == expected_netuid
            and tao_rao > 0
            and alpha_rao > 0
        ):
            return StakeBuyProof(
                netuid=netuid,
                executor_coldkey=coldkey,
                stake_hotkey=hotkey,
                tao_spent_rao=tao_rao,
                alpha_acquired_rao=alpha_rao,
                tao_fee_rao=fee_rao,
                block_number=block_number,
                block_hash=normalize_hex_hash(block_hash, field_name="block_hash"),
                extrinsic_index=extrinsic_index,
                extrinsic_hash=normalize_hex_hash(
                    extrinsic_hash, field_name="extrinsic_hash"
                ),
            )
    raise BuybackChainError(
        "no matching SubtensorModule.StakeAdded event at "
        f"{block_hash}:{extrinsic_index}"
    )


def parse_alpha_burn_event(
    *,
    events: Any,
    extrinsic_index: int,
    block_number: int,
    block_hash: str,
    extrinsic_hash: str,
    burn_action: BurnAction,
    expected_coldkey: str,
    expected_hotkey: str,
    expected_netuid: int,
) -> BurnExecutionProof:
    """Extract exact Alpha burned or recycled from finalized chain events."""
    ext_events = _iter_extrinsic_events(events, extrinsic_index)
    _assert_extrinsic_success(
        ext_events, block_hash=block_hash, extrinsic_index=extrinsic_index
    )
    target_event = "AlphaBurned" if burn_action == "burn_alpha" else "AlphaRecycled"
    for module_id, event_id, attrs in ext_events:
        if module_id != "SubtensorModule" or event_id != target_event:
            continue
        if isinstance(attrs, (list, tuple)) and len(attrs) >= 4:
            coldkey = str(attrs[0])
            hotkey = str(attrs[1])
            alpha_rao = int(attrs[2])
            netuid = int(attrs[3])
        elif isinstance(attrs, dict):
            coldkey = str(attrs.get("coldkey") or "")
            hotkey = str(attrs.get("hotkey") or "")
            alpha_rao = int(attrs.get("amount") or attrs.get("alpha") or 0)
            netuid = int(attrs.get("netuid") or 0)
        else:
            continue
        if (
            coldkey == expected_coldkey
            and hotkey == expected_hotkey
            and netuid == expected_netuid
            and alpha_rao > 0
        ):
            return BurnExecutionProof(
                burn_action=burn_action,
                netuid=netuid,
                executor_coldkey=coldkey,
                stake_hotkey=hotkey,
                alpha_burned_rao=alpha_rao,
                block_number=block_number,
                block_hash=normalize_hex_hash(block_hash, field_name="block_hash"),
                extrinsic_index=extrinsic_index,
                extrinsic_hash=normalize_hex_hash(
                    extrinsic_hash, field_name="extrinsic_hash"
                ),
            )
    raise BuybackChainError(
        f"no matching SubtensorModule.{target_event} event at "
        f"{block_hash}:{extrinsic_index}"
    )


def parse_add_stake_burn_event(
    *,
    events: Any,
    extrinsic_index: int,
    block_number: int,
    block_hash: str,
    extrinsic_hash: str,
    expected_coldkey: str,
    expected_hotkey: str,
    expected_netuid: int,
) -> BurnExecutionProof:
    """Extract exact TAO spent and Alpha burned from finalized ``AddStakeBurn``."""
    ext_events = _iter_extrinsic_events(events, extrinsic_index)
    _assert_extrinsic_success(
        ext_events, block_hash=block_hash, extrinsic_index=extrinsic_index
    )
    for module_id, event_id, attrs in ext_events:
        if module_id != "SubtensorModule" or event_id != "AddStakeBurn":
            continue
        if isinstance(attrs, dict):
            netuid = int(attrs.get("netuid") or 0)
            hotkey = str(attrs.get("hotkey") or "")
            tao_rao = int(attrs.get("amount") or 0)
            alpha_rao = int(attrs.get("alpha") or 0)
        elif isinstance(attrs, (list, tuple)) and len(attrs) >= 4:
            netuid = int(attrs[0])
            hotkey = str(attrs[1])
            tao_rao = int(attrs[2])
            alpha_rao = int(attrs[3])
        else:
            continue
        if (
            netuid == expected_netuid
            and hotkey == expected_hotkey
            and tao_rao > 0
            and alpha_rao > 0
        ):
            return BurnExecutionProof(
                burn_action="burn_alpha",
                netuid=netuid,
                executor_coldkey=expected_coldkey,
                stake_hotkey=hotkey,
                alpha_burned_rao=alpha_rao,
                tao_spent_rao=tao_rao,
                block_number=block_number,
                block_hash=normalize_hex_hash(block_hash, field_name="block_hash"),
                extrinsic_index=extrinsic_index,
                extrinsic_hash=normalize_hex_hash(
                    extrinsic_hash, field_name="extrinsic_hash"
                ),
            )
    raise BuybackChainError(
        "no matching SubtensorModule.AddStakeBurn event at "
        f"{block_hash}:{extrinsic_index}"
    )


class BuybackChainBackend(Protocol):
    """Abstract Subtensor backend for dry-run reads and finalized execution."""

    def get_pool_snapshot(self, netuid: int) -> PoolSnapshot: ...

    def get_free_balance_rao(self, coldkey_ss58: str) -> int: ...

    def get_existential_deposit_rao(self) -> int: ...

    def get_finalized_block_number(self) -> int: ...

    def find_finalized_burn_proof(
        self,
        *,
        burn_action: BurnAction,
        netuid: int,
        executor_coldkey: str,
        stake_hotkey: str,
        alpha_rao: int,
        from_block: int,
        through_block: int,
    ) -> BurnExecutionProof | None: ...

    def sim_swap_tao_to_alpha_rao(
        self, *, netuid: int, tao_rao: int, block_number: int
    ) -> int | None: ...

    def execute_add_stake_limit(
        self,
        *,
        netuid: int,
        stake_hotkey: str,
        amount_rao: int,
        limit_price_rao: int,
        mev_protection: bool = False,
    ) -> StakeBuyProof: ...

    def execute_alpha_burn_or_recycle(
        self,
        *,
        burn_action: BurnAction,
        netuid: int,
        stake_hotkey: str,
        alpha_rao: int,
        period: int = BURN_EXTRINSIC_PERIOD,
    ) -> BurnExecutionProof: ...

    def execute_add_stake_burn(
        self,
        *,
        netuid: int,
        stake_hotkey: str,
        amount_rao: int,
        limit_price_rao: int,
        mev_protection: bool = False,
    ) -> BurnExecutionProof: ...


class BittensorBuybackChain:
    """Live Finney/Subtensor backend powered by ``bittensor`` 10.5+."""

    def __init__(
        self,
        *,
        network: str = DEFAULT_SUBTENSOR_NETWORK,
        wallet: Any | None = None,
    ) -> None:
        import bittensor

        self._subtensor = bittensor.Subtensor(network=network)
        self._wallet = wallet

    def _require_wallet(self) -> Any:
        if self._wallet is None:
            raise BuybackPreflightError(
                "wallet is required to sign and submit on-chain extrinsics"
            )
        return self._wallet

    def get_pool_snapshot(self, netuid: int) -> PoolSnapshot:
        sub = self._subtensor.substrate
        block_hash = normalize_hex_hash(
            sub.get_chain_finalised_head(), field_name="block_hash"
        )
        block_number = int(sub.get_block_number(block_hash))

        def _query(storage: str, params: list[Any]) -> Any:
            raw = sub.query("SubtensorModule", storage, params, block_hash=block_hash)
            return getattr(raw, "value", raw)

        subnet_tao = int(_query("SubnetTAO", [netuid]) or 0)
        subnet_alpha_in = int(_query("SubnetAlphaIn", [netuid]) or 0)
        owner = str(_query("SubnetOwner", [netuid]) or "")
        owner_hotkey = str(_query("SubnetOwnerHotkey", [netuid]) or "")
        return PoolSnapshot(
            block_number=block_number,
            block_hash=block_hash,
            netuid=netuid,
            subnet_tao_rao=subnet_tao,
            subnet_alpha_in_rao=subnet_alpha_in,
            subnet_owner_coldkey=owner,
            subnet_owner_hotkey=owner_hotkey,
        )

    def get_free_balance_rao(self, coldkey_ss58: str) -> int:
        sub = self._subtensor.substrate
        block_hash = sub.get_chain_finalised_head()
        account = sub.query("System", "Account", [coldkey_ss58], block_hash=block_hash)
        val = getattr(account, "value", account)
        if not isinstance(val, dict):
            raise BuybackChainError(f"unable to read balance for {coldkey_ss58}")
        data = val.get("data") or {}
        return int(data.get("free", 0))

    def get_existential_deposit_rao(self) -> int:
        return int(self._subtensor.get_existential_deposit().rao)

    def get_finalized_block_number(self) -> int:
        sub = self._subtensor.substrate
        block_hash = normalize_hex_hash(
            sub.get_chain_finalised_head(), field_name="block_hash"
        )
        return int(sub.get_block_number(block_hash))

    def find_finalized_burn_proof(
        self,
        *,
        burn_action: BurnAction,
        netuid: int,
        executor_coldkey: str,
        stake_hotkey: str,
        alpha_rao: int,
        from_block: int,
        through_block: int,
    ) -> BurnExecutionProof | None:
        if through_block < from_block:
            return None
        span = through_block - from_block + 1
        if span > MAX_RECONCILE_SCAN_BLOCKS:
            raise BuybackChainError(
                f"refusing to reconcile burn across {span} finalized blocks "
                f"({from_block}..{through_block}); exceeds bound "
                f"{MAX_RECONCILE_SCAN_BLOCKS}"
            )
        sub = self._subtensor.substrate
        target_event = "AlphaBurned" if burn_action == "burn_alpha" else "AlphaRecycled"
        for block_number in range(from_block, through_block + 1):
            raw_hash = sub.get_block_hash(block_number)
            block_hash = normalize_hex_hash(raw_hash, field_name="block_hash")
            events = sub.get_events(block_hash=block_hash)
            raw_list = getattr(events, "value", events)
            if not isinstance(raw_list, list):
                raise BuybackChainError(
                    "unexpected System.Events payload at finalized block "
                    f"{block_number}"
                )
            candidate_indices: set[int] = set()
            for record in raw_list:
                rec = getattr(record, "value", record)
                if not isinstance(rec, dict):
                    continue
                phase = rec.get("phase")
                if isinstance(phase, dict):
                    idx = phase.get("ApplyExtrinsic")
                elif phase == "ApplyExtrinsic":
                    idx = rec.get("extrinsic_idx")
                else:
                    continue
                if not isinstance(idx, int):
                    continue
                event = rec.get("event")
                src = event if isinstance(event, dict) else rec
                if (
                    str(src.get("module_id") or "") == "SubtensorModule"
                    and str(src.get("event_id") or "") == target_event
                ):
                    candidate_indices.add(idx)
            if not candidate_indices:
                continue
            block = sub.get_block(block_hash=block_hash)
            if not isinstance(block, dict):
                raise BuybackChainError(
                    f"unable to load block body for finalized block {block_number}"
                )
            extrinsics = block.get("extrinsics")
            if not isinstance(extrinsics, list):
                raise BuybackChainError(
                    f"missing extrinsics list for finalized block {block_number}"
                )
            for idx in sorted(candidate_indices):
                if not (0 <= idx < len(extrinsics)):
                    continue
                ext_obj = extrinsics[idx]
                raw_ext_hash = (
                    ext_obj.get("extrinsic_hash")
                    if isinstance(ext_obj, dict)
                    else getattr(ext_obj, "extrinsic_hash", None)
                )
                if raw_ext_hash is None:
                    ext_val = getattr(ext_obj, "value", None)
                    if isinstance(ext_val, dict):
                        raw_ext_hash = ext_val.get("extrinsic_hash")
                ext_hash = normalize_hex_hash(raw_ext_hash, field_name="extrinsic_hash")
                try:
                    proof = parse_alpha_burn_event(
                        events=events,
                        extrinsic_index=idx,
                        block_number=block_number,
                        block_hash=block_hash,
                        extrinsic_hash=ext_hash,
                        burn_action=burn_action,
                        expected_coldkey=executor_coldkey,
                        expected_hotkey=stake_hotkey,
                        expected_netuid=netuid,
                    )
                except BuybackChainError:
                    continue
                decoded_call = _extract_decoded_extrinsic_call(ext_obj)
                if decoded_call is not None:
                    call_module, call_function, call_args = decoded_call
                    call_amount = _parse_int_arg(call_args.get("amount"))
                    call_netuid = _parse_int_arg(call_args.get("netuid"))
                    raw_hotkey = call_args.get("hotkey")
                    if isinstance(raw_hotkey, dict):
                        raw_hotkey = raw_hotkey.get("Id")
                    call_hotkey = str(raw_hotkey) if isinstance(raw_hotkey, str) else ""
                    if (
                        call_module == "SubtensorModule"
                        and call_function == burn_action
                        and call_amount == alpha_rao
                        and call_netuid == netuid
                        and call_hotkey == stake_hotkey
                        and 0 < proof.alpha_burned_rao <= alpha_rao
                    ):
                        return proof
                elif proof.alpha_burned_rao == alpha_rao:
                    return proof
        return None

    def sim_swap_tao_to_alpha_rao(
        self, *, netuid: int, tao_rao: int, block_number: int
    ) -> int | None:
        import bittensor

        try:
            sim = self._subtensor.sim_swap(
                origin_netuid=0,
                destination_netuid=netuid,
                amount=bittensor.Balance.from_rao(tao_rao),
                block=block_number,
            )
            return int(sim.alpha_amount.rao)
        except Exception:
            return None

    def _extract_receipt_coords(self, response: Any) -> tuple[int, str, int, str]:
        if not getattr(response, "success", False):
            raise BuybackChainError(
                f"extrinsic rejected: {getattr(response, 'message', 'unknown error')}"
            )
        receipt = getattr(response, "extrinsic_receipt", None)
        if receipt is None:
            raise BuybackChainError("extrinsic succeeded without extrinsic_receipt")
        block_hash = normalize_hex_hash(
            getattr(receipt, "block_hash", None), field_name="block_hash"
        )
        extrinsic_idx = getattr(receipt, "extrinsic_idx", None)
        if extrinsic_idx is None:
            raise BuybackChainError("extrinsic_receipt missing extrinsic_idx")
        extrinsic_index = int(extrinsic_idx)
        raw_bn = getattr(receipt, "block_number", None)
        block_number = (
            int(raw_bn)
            if raw_bn
            else int(self._subtensor.substrate.get_block_number(block_hash))
        )
        raw_ext_hash = getattr(receipt, "extrinsic_hash", None)
        if raw_ext_hash is None:
            block = self._subtensor.substrate.get_block(block_hash=block_hash)
            if not isinstance(block, dict):
                raise BuybackChainError(
                    f"unable to load block body for {block_hash} to read extrinsic_hash"
                )
            extrinsics = block.get("extrinsics")
            if not isinstance(extrinsics, list) or not (
                0 <= extrinsic_index < len(extrinsics)
            ):
                raise BuybackChainError(
                    f"extrinsic index {extrinsic_index} out of range for {block_hash}"
                )
            ext = extrinsics[extrinsic_index]
            raw_ext_hash = getattr(ext, "extrinsic_hash", None)
        extrinsic_hash = normalize_hex_hash(raw_ext_hash, field_name="extrinsic_hash")
        return block_number, block_hash, extrinsic_index, extrinsic_hash

    def execute_add_stake_limit(
        self,
        *,
        netuid: int,
        stake_hotkey: str,
        amount_rao: int,
        limit_price_rao: int,
        mev_protection: bool = False,
    ) -> StakeBuyProof:
        wallet = self._require_wallet()
        coldkey = str(wallet.coldkeypub.ss58_address)
        call = self._subtensor.substrate.compose_call(
            call_module="SubtensorModule",
            call_function="add_stake_limit",
            call_params={
                "hotkey": stake_hotkey,
                "netuid": netuid,
                "amount_staked": amount_rao,
                "limit_price": limit_price_rao,
                "allow_partial": False,
            },
        )
        if mev_protection:
            from bittensor.core.extrinsics.mev_shield import submit_encrypted_extrinsic

            response = submit_encrypted_extrinsic(
                subtensor=self._subtensor,
                wallet=wallet,
                call=call,
                wait_for_inclusion=True,
                wait_for_finalization=True,
                wait_for_revealed_execution=True,
                raise_error=True,
            )
        else:
            response = self._subtensor.sign_and_send_extrinsic(
                call=call,
                wallet=wallet,
                wait_for_inclusion=True,
                wait_for_finalization=True,
                use_nonce=True,
                nonce_key="coldkeypub",
                raise_error=True,
            )
        bn, bh, idx, ext_hash = self._extract_receipt_coords(response)
        events = self._subtensor.substrate.get_events(block_hash=bh)
        return parse_stake_added_event(
            events=events,
            extrinsic_index=idx,
            block_number=bn,
            block_hash=bh,
            extrinsic_hash=ext_hash,
            expected_coldkey=coldkey,
            expected_hotkey=stake_hotkey,
            expected_netuid=netuid,
        )

    def execute_alpha_burn_or_recycle(
        self,
        *,
        burn_action: BurnAction,
        netuid: int,
        stake_hotkey: str,
        alpha_rao: int,
        period: int = BURN_EXTRINSIC_PERIOD,
    ) -> BurnExecutionProof:
        wallet = self._require_wallet()
        coldkey = str(wallet.coldkeypub.ss58_address)
        call = self._subtensor.substrate.compose_call(
            call_module="SubtensorModule",
            call_function=burn_action,
            call_params={
                "hotkey": stake_hotkey,
                "amount": alpha_rao,
                "netuid": netuid,
            },
        )
        response = self._subtensor.sign_and_send_extrinsic(
            call=call,
            wallet=wallet,
            wait_for_inclusion=True,
            wait_for_finalization=True,
            use_nonce=True,
            nonce_key="coldkeypub",
            period=period,
            raise_error=True,
        )
        bn, bh, idx, ext_hash = self._extract_receipt_coords(response)
        events = self._subtensor.substrate.get_events(block_hash=bh)
        return parse_alpha_burn_event(
            events=events,
            extrinsic_index=idx,
            block_number=bn,
            block_hash=bh,
            extrinsic_hash=ext_hash,
            burn_action=burn_action,
            expected_coldkey=coldkey,
            expected_hotkey=stake_hotkey,
            expected_netuid=netuid,
        )

    def execute_add_stake_burn(
        self,
        *,
        netuid: int,
        stake_hotkey: str,
        amount_rao: int,
        limit_price_rao: int,
        mev_protection: bool = False,
    ) -> BurnExecutionProof:
        import bittensor

        wallet = self._require_wallet()
        coldkey = str(wallet.coldkeypub.ss58_address)
        response = self._subtensor.add_stake_burn(
            wallet=wallet,
            netuid=netuid,
            hotkey_ss58=stake_hotkey,
            amount=bittensor.Balance.from_rao(amount_rao),
            limit_price=bittensor.Balance.from_rao(limit_price_rao),
            mev_protection=mev_protection,
            wait_for_inclusion=True,
            wait_for_finalization=True,
            raise_error=True,
        )
        bn, bh, idx, ext_hash = self._extract_receipt_coords(response)
        events = self._subtensor.substrate.get_events(block_hash=bh)
        return parse_add_stake_burn_event(
            events=events,
            extrinsic_index=idx,
            block_number=bn,
            block_hash=bh,
            extrinsic_hash=ext_hash,
            expected_coldkey=coldkey,
            expected_hotkey=stake_hotkey,
            expected_netuid=netuid,
        )


class PlatformBuybackClient:
    """Thin admin API client for previewing sweeps and recording receipts."""

    def __init__(
        self,
        *,
        platform_url: str = DEFAULT_PLATFORM_URL,
        admin_token: str,
        timeout_seconds: float = 30.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if not admin_token.strip():
            raise BuybackPreflightError(
                "DITTO_ADMIN_API_TOKEN / --admin-token is required"
            )
        self._base_url = platform_url.rstrip("/") + "/"
        self._headers = {
            "Authorization": f"Bearer {admin_token.strip()}",
            "Accept": "application/json",
        }
        self._timeout = timeout_seconds
        self._transport = transport

    def _client(self) -> httpx.Client:
        return httpx.Client(
            headers=self._headers,
            timeout=self._timeout,
            transport=self._transport,
        )

    def fetch_preview(self) -> SweepPreview:
        url = urljoin(self._base_url, "api/v1/admin/submission-fee-buyback/preview")
        with self._client() as client:
            resp = client.get(url)
        if resp.status_code != 200:
            raise BuybackPreflightError(
                f"Platform preview failed ({resp.status_code}): {resp.text}"
            )
        return SweepPreview.model_validate(resp.json())

    def record_receipt(
        self,
        receipt: BuybackReceipt,
        *,
        verify_on_chain: bool = True,
        max_attempts: int = 3,
        retry_delay_seconds: float = 2.0,
    ) -> tuple[dict[str, Any] | None, bool]:
        """POST receipt with bounded retry; returns ``(body, already_recorded)``."""
        url = urljoin(self._base_url, "api/v1/admin/submission-fee-buyback/receipts")
        payload = receipt.to_platform_payload(verify_on_chain=verify_on_chain)
        last_error = ""
        for attempt in range(1, max_attempts + 1):
            try:
                with self._client() as client:
                    resp = client.post(url, json=payload)
            except httpx.HTTPError as exc:
                last_error = str(exc)
                if attempt < max_attempts:
                    time.sleep(retry_delay_seconds)
                    continue
                raise BuybackSweepError(
                    f"Platform receipt POST failed after {max_attempts} attempts: "
                    f"{last_error}"
                ) from exc

            if resp.status_code == 201:
                return resp.json(), False
            if resp.status_code == 409 and "already recorded" in resp.text.lower():
                return None, True
            if resp.status_code >= 500 and attempt < max_attempts:
                last_error = f"HTTP {resp.status_code}: {resp.text}"
                time.sleep(retry_delay_seconds)
                continue
            raise BuybackSweepError(
                f"Platform receipt POST rejected ({resp.status_code}): {resp.text}"
            )
        raise BuybackSweepError(
            f"Platform receipt POST failed after {max_attempts} attempts: {last_error}"
        )


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
    tmp.replace(path)


def _persist_receipt(receipt_dir: Path, receipt: BuybackReceipt) -> Path:
    path = (
        receipt_dir
        / f"buyback-receipt-{receipt.block_number}-{receipt.extrinsic_index}.json"
    )
    _atomic_write_json(path, asdict(receipt))
    return path


def _pending_buy_path(receipt_dir: Path, buy_proof: StakeBuyProof) -> Path:
    return (
        receipt_dir
        / f"pending-buy-{buy_proof.block_number}-{buy_proof.extrinsic_index}.json"
    )


def _persist_pending_buy(
    receipt_dir: Path,
    *,
    buy_proof: StakeBuyProof,
    burn_action: BurnAction,
    policy_revision: int,
    actor: str,
    note: str | None,
    burn_attempt: dict[str, Any] | None = None,
) -> Path:
    path = _pending_buy_path(receipt_dir, buy_proof)
    _atomic_write_json(
        path,
        {
            "saved_at": datetime.now(UTC).isoformat(),
            "burn_action": burn_action,
            "policy_revision": policy_revision,
            "actor": actor,
            "note": note,
            "buy_proof": asdict(buy_proof),
            "burn_attempt": burn_attempt,
        },
    )
    return path


_PENDING_LOCK_GUARD = threading.Lock()
_PENDING_THREAD_LOCKS: dict[Path, threading.Lock] = {}


@contextmanager
def _acquire_pending_buy_lock(pending_buy_path: Path) -> Iterator[None]:
    """Acquire an exclusive in-process + cross-process lock for ``pending_buy_path``.

    Uses a stable sidecar ``.lock`` file (not the pending JSON path itself,
    which ``_atomic_write_json`` replaces via rename). Fails closed immediately
    if another thread or process already holds the lock so concurrent resumes
    cannot read-reconcile-submit the same pending burn twice.
    """
    resolved = pending_buy_path.resolve()
    lock_path = resolved.with_suffix(".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with _PENDING_LOCK_GUARD:
        thread_lock = _PENDING_THREAD_LOCKS.setdefault(lock_path, threading.Lock())
    if not thread_lock.acquire(blocking=False):
        raise BuybackChainError(
            f"pending buy {pending_buy_path} is already locked by another active "
            "burn or resume operation; refusing concurrent submission"
        )
    file_lock = FileLock(str(lock_path), timeout=0)
    try:
        try:
            file_lock.acquire(timeout=0)
        except Timeout as exc:
            raise BuybackChainError(
                f"pending buy {pending_buy_path} is already locked by another process; "
                "refusing concurrent submission"
            ) from exc
        try:
            yield
        finally:
            file_lock.release()
    finally:
        thread_lock.release()


def _reconcile_burn_range_chunked(
    *,
    chain: BuybackChainBackend,
    pending_buy_path: Path,
    raw: dict[str, Any],
    burn_action: BurnAction,
    netuid: int,
    executor_coldkey: str,
    stake_hotkey: str,
    alpha_rao: int,
    from_block: int,
    through_block: int,
) -> BurnExecutionProof | None:
    """Scan ``[from_block, through_block]`` in bounded resumable chunks.

    Checkpoints ``reconciled_through_block`` to ``pending_buy_path`` after each
    clean chunk so old pending buys (>256 blocks behind finalized head) can be
    reconciled completely without skipping older blocks or hitting the per-call
    scan bound.
    """
    if through_block < from_block:
        return None
    prior_checkpoint = raw.get("reconciled_through_block")
    cursor = from_block
    if isinstance(prior_checkpoint, int) and prior_checkpoint >= from_block:
        cursor = prior_checkpoint + 1
    while cursor <= through_block:
        chunk_end = min(through_block, cursor + MAX_RECONCILE_SCAN_BLOCKS - 1)
        found = chain.find_finalized_burn_proof(
            burn_action=burn_action,
            netuid=netuid,
            executor_coldkey=executor_coldkey,
            stake_hotkey=stake_hotkey,
            alpha_rao=alpha_rao,
            from_block=cursor,
            through_block=chunk_end,
        )
        if found is not None:
            return found
        raw["reconciled_through_block"] = chunk_end
        _atomic_write_json(pending_buy_path, raw)
        cursor = chunk_end + 1
    return None


def _execute_or_reconcile_pending_burn(
    *,
    chain: BuybackChainBackend,
    pending_buy_path: Path,
    burn_action: BurnAction,
    netuid: int,
    executor_coldkey: str,
    stake_hotkey: str,
    alpha_rao: int,
    buy_block_number: int,
    period: int = BURN_EXTRINSIC_PERIOD,
    _lock_held: bool = False,
) -> BurnExecutionProof:
    """Reconcile any prior burn attempt on finalized chain state before burning.

    Serializes access via ``_acquire_pending_buy_lock(pending_buy_path)`` unless
    the caller already holds the exclusive sidecar lock (``_lock_held=True``).
    Before broadcasting a burn/recycle extrinsic, persists a durable in-flight
    attempt record bound to a finite mortal ``period``. On resume, scans
    finalized chain events in bounded resumable chunks for a matching proof:
    - If found, returns the finalized proof without submitting a second burn.
    - If an in-flight attempt's mortality window has not yet finalized past
      ``expiry_block``, refuses to retry and preserves the pending file.
    - Only when the prior attempt is provably expired and absent from finalized
      blocks (or no attempt has ever been started) does it record a new attempt
      and submit the extrinsic.
    """
    if not _lock_held:
        with _acquire_pending_buy_lock(pending_buy_path):
            return _execute_or_reconcile_pending_burn(
                chain=chain,
                pending_buy_path=pending_buy_path,
                burn_action=burn_action,
                netuid=netuid,
                executor_coldkey=executor_coldkey,
                stake_hotkey=stake_hotkey,
                alpha_rao=alpha_rao,
                buy_block_number=buy_block_number,
                period=period,
                _lock_held=True,
            )

    if not pending_buy_path.exists():
        raise BuybackChainError(
            f"pending buy file {pending_buy_path} was already completed or removed"
        )
    raw = json.loads(pending_buy_path.read_text())
    finalized_head = chain.get_finalized_block_number()
    attempt = raw.get("burn_attempt")

    if isinstance(attempt, dict) and attempt.get("status") == "in_flight":
        scan_from = int(attempt.get("from_block", buy_block_number))
        expiry_block = int(
            attempt.get(
                "expiry_block", scan_from + period + MORTALITY_HEAD_BUFFER_BLOCKS
            )
        )
        scan_through = min(finalized_head, expiry_block)
        reconciled = _reconcile_burn_range_chunked(
            chain=chain,
            pending_buy_path=pending_buy_path,
            raw=raw,
            burn_action=burn_action,
            netuid=netuid,
            executor_coldkey=executor_coldkey,
            stake_hotkey=stake_hotkey,
            alpha_rao=alpha_rao,
            from_block=scan_from,
            through_block=scan_through,
        )
        if reconciled is not None:
            return reconciled
        if finalized_head <= expiry_block:
            raise BuybackChainError(
                f"prior {burn_action} attempt {attempt.get('attempt_id')} "
                f"(from block {scan_from}, expires after finalized block "
                f"{expiry_block}, current finalized {finalized_head}) has "
                "ambiguous outcome; refusing to submit a second burn while "
                "still within its mortality window"
            )
    else:
        reconciled = _reconcile_burn_range_chunked(
            chain=chain,
            pending_buy_path=pending_buy_path,
            raw=raw,
            burn_action=burn_action,
            netuid=netuid,
            executor_coldkey=executor_coldkey,
            stake_hotkey=stake_hotkey,
            alpha_rao=alpha_rao,
            from_block=buy_block_number,
            through_block=finalized_head,
        )
        if reconciled is not None:
            return reconciled

    # Record durable in-flight attempt BEFORE broadcasting the burn extrinsic.
    new_attempt = {
        "attempt_id": str(uuid4()),
        "submitted_at": datetime.now(UTC).isoformat(),
        "status": "in_flight",
        "from_block": finalized_head,
        "expiry_block": finalized_head + period + MORTALITY_HEAD_BUFFER_BLOCKS,
        "period": period,
        "burn_action": burn_action,
        "netuid": netuid,
        "executor_coldkey": executor_coldkey,
        "stake_hotkey": stake_hotkey,
        "alpha_rao": alpha_rao,
    }
    raw["burn_attempt"] = new_attempt
    raw["reconciled_through_block"] = None
    _atomic_write_json(pending_buy_path, raw)

    return chain.execute_alpha_burn_or_recycle(
        burn_action=burn_action,
        netuid=netuid,
        stake_hotkey=stake_hotkey,
        alpha_rao=alpha_rao,
        period=period,
    )


def load_persisted_receipt(path: Path) -> BuybackReceipt:
    raw = json.loads(path.read_text())
    return BuybackReceipt(
        burn_action=raw["burn_action"],
        target_netuid=int(raw["target_netuid"]),
        tao_spent_rao=int(raw["tao_spent_rao"]),
        alpha_burned_rao=int(raw["alpha_burned_rao"]),
        block_number=int(raw["block_number"]),
        block_hash=str(raw["block_hash"]),
        extrinsic_index=int(raw["extrinsic_index"]),
        extrinsic_hash=str(raw["extrinsic_hash"]),
        executor_coldkey=str(raw["executor_coldkey"]),
        note=str(raw["note"]),
        actor=str(raw["actor"]),
        confirmation=str(raw["confirmation"]),
        policy_revision=int(raw.get("policy_revision", 0)),
        stake_hotkey=str(raw.get("stake_hotkey", "")),
        execution_mode=raw.get("execution_mode", "two_step"),
        buy_proof=raw.get("buy_proof"),
        recorded_at=raw.get("recorded_at"),
    )


def run_buyback_sweep(
    *,
    platform: PlatformBuybackClient,
    chain: BuybackChainBackend,
    executor_coldkey: str,
    stake_hotkey: str | None = None,
    max_tao_cap_rao: int | None = None,
    gas_reserve_rao: int = DEFAULT_GAS_RESERVE_RAO,
    execute: bool = False,
    confirm: str | None = None,
    allow_non_deposit_executor: bool = False,
    use_add_stake_burn: bool = False,
    mev_protection: bool = False,
    receipt_dir: Path = DEFAULT_RECEIPT_DIR,
    actor: str = "custody_cli",
    note: str | None = None,
    verify_on_chain: bool = True,
    emit_recoverable_receipt_stream: Any = None,
    max_record_attempts: int = 3,
    retry_delay_seconds: float = 2.0,
) -> SweepExecutionOutcome:
    """Preflight and optionally execute one SN118 fee buyback-and-burn sweep."""
    if max_tao_cap_rao is not None and max_tao_cap_rao <= 0:
        raise BuybackPreflightError("max_tao_cap_rao must be positive")
    if gas_reserve_rao < 0:
        raise BuybackPreflightError("gas_reserve_rao must be non-negative")

    preview = platform.fetch_preview()
    pool = chain.get_pool_snapshot(preview.target_netuid)
    resolved_hotkey = (stake_hotkey or pool.subnet_owner_hotkey).strip()
    if not resolved_hotkey:
        raise BuybackPreflightError(
            f"unable to resolve stake hotkey for SN{preview.target_netuid}; "
            "pass --hotkey"
        )

    free_balance_rao = chain.get_free_balance_rao(executor_coldkey)
    existential_deposit_rao = chain.get_existential_deposit_rao()
    required_reserve_rao = max(gas_reserve_rao, existential_deposit_rao)

    blockers: list[str] = []
    if not preview.eligible_to_execute:
        blockers.append(f"platform_preview:{preview.blocked_reason or 'not_eligible'}")
    matches_deposit_address = executor_coldkey == preview.deposit_address
    if not matches_deposit_address and not allow_non_deposit_executor:
        blockers.append(
            f"executor_coldkey_is_not_deposit_address:have={executor_coldkey}:"
            f"want={preview.deposit_address}"
        )
    if use_add_stake_burn:
        if preview.burn_action != "burn_alpha":
            blockers.append("add_stake_burn_only_supports_burn_alpha")
        if executor_coldkey != pool.subnet_owner_coldkey:
            blockers.append("add_stake_burn_requires_subnet_owner_coldkey")

    effective_sweep_rao = preview.sweep_amount_rao
    capped_by_cli = False
    if max_tao_cap_rao is not None and effective_sweep_rao > max_tao_cap_rao:
        effective_sweep_rao = max_tao_cap_rao
        capped_by_cli = True

    quote: BuybackQuote | None = None
    if effective_sweep_rao > 0:
        if free_balance_rao < effective_sweep_rao + required_reserve_rao:
            blockers.append(
                f"insufficient_free_balance:have={free_balance_rao}:"
                f"need={effective_sweep_rao + required_reserve_rao}"
            )
        if pool.subnet_tao_rao <= 0 or pool.subnet_alpha_in_rao <= 0:
            blockers.append("amm_pool_reserves_unreadable")
        else:
            sim_alpha = chain.sim_swap_tao_to_alpha_rao(
                netuid=preview.target_netuid,
                tao_rao=effective_sweep_rao,
                block_number=pool.block_number,
            )
            quote = compute_buyback_quote(
                pool=pool,
                effective_sweep_rao=effective_sweep_rao,
                max_slippage_bps=preview.max_slippage_bps,
                sim_swap_alpha_rao=sim_alpha,
                capped_by_cli_max_tao=capped_by_cli,
            )
            if quote.estimated_slippage_bps > preview.max_slippage_bps:
                blockers.append(
                    f"slippage_exceeds_limit:estimated_bps={quote.estimated_slippage_bps}:"
                    f"max_bps={preview.max_slippage_bps}"
                )
    else:
        if not blockers:
            blockers.append("zero_sweep_amount")

    required_conf = (
        execute_buyback_confirmation(
            effective_sweep_rao=effective_sweep_rao,
            burn_action=preview.burn_action,
            target_netuid=preview.target_netuid,
        )
        if effective_sweep_rao > 0
        else None
    )

    preflight = SweepPreflightReport(
        generated_at=datetime.now(UTC).isoformat(),
        preview=preview.model_dump(),
        executor_coldkey=executor_coldkey,
        matches_deposit_address=matches_deposit_address,
        stake_hotkey=resolved_hotkey,
        pool=asdict(pool),
        free_balance_rao=free_balance_rao,
        existential_deposit_rao=existential_deposit_rao,
        required_reserve_rao=required_reserve_rao,
        quote=asdict(quote) if quote is not None else None,
        blockers=blockers,
        ready_to_execute=(len(blockers) == 0 and quote is not None),
        required_confirmation=required_conf,
    )

    if not execute:
        return SweepExecutionOutcome(mode="dry_run", preflight=preflight)

    if blockers or quote is None:
        raise BuybackPreflightError(
            "refusing to execute buyback sweep due to blockers: "
            + ", ".join(blockers or ["missing_quote"])
        )
    if confirm != required_conf:
        raise BuybackPreflightError(
            f"exact confirmation phrase required: {required_conf!r}"
        )

    buy_proof_dict: dict[str, Any] | None = None
    pending_buy_path: Path | None = None

    if use_add_stake_burn:
        burn_proof = chain.execute_add_stake_burn(
            netuid=preview.target_netuid,
            stake_hotkey=resolved_hotkey,
            amount_rao=quote.effective_sweep_rao,
            limit_price_rao=quote.limit_price_rao_per_alpha,
            mev_protection=mev_protection,
        )
        if burn_proof.tao_spent_rao is None or burn_proof.tao_spent_rao <= 0:
            raise BuybackChainError("AddStakeBurn proof missing tao_spent_rao")
        tao_spent_rao = burn_proof.tao_spent_rao
        execution_mode: Literal["two_step", "add_stake_burn"] = "add_stake_burn"
        default_note = (
            f"SN{preview.target_netuid} fee buyback via add_stake_burn "
            f"(rev {preview.policy_revision})"
        )
    else:
        buy_proof = chain.execute_add_stake_limit(
            netuid=preview.target_netuid,
            stake_hotkey=resolved_hotkey,
            amount_rao=quote.effective_sweep_rao,
            limit_price_rao=quote.limit_price_rao_per_alpha,
            mev_protection=mev_protection,
        )
        buy_proof_dict = asdict(buy_proof)
        pending_buy_path = _pending_buy_path(receipt_dir, buy_proof)
        with _acquire_pending_buy_lock(pending_buy_path):
            _persist_pending_buy(
                receipt_dir,
                buy_proof=buy_proof,
                burn_action=preview.burn_action,
                policy_revision=preview.policy_revision,
                actor=actor,
                note=note,
            )
            burn_proof = _execute_or_reconcile_pending_burn(
                chain=chain,
                pending_buy_path=pending_buy_path,
                burn_action=preview.burn_action,
                netuid=preview.target_netuid,
                executor_coldkey=buy_proof.executor_coldkey,
                stake_hotkey=resolved_hotkey,
                alpha_rao=buy_proof.alpha_acquired_rao,
                buy_block_number=buy_proof.block_number,
                _lock_held=True,
            )
            tao_spent_rao = buy_proof.tao_spent_rao
            execution_mode = "two_step"
            default_note = (
                f"SN{preview.target_netuid} fee buyback ({preview.burn_action}) "
                f"rev {preview.policy_revision}; buy_tx={buy_proof.extrinsic_hash}"
            )
            final_note = note.strip() if note and note.strip() else default_note
            receipt = BuybackReceipt(
                burn_action=burn_proof.burn_action,
                target_netuid=burn_proof.netuid,
                tao_spent_rao=tao_spent_rao,
                alpha_burned_rao=burn_proof.alpha_burned_rao,
                block_number=burn_proof.block_number,
                block_hash=burn_proof.block_hash,
                extrinsic_index=burn_proof.extrinsic_index,
                extrinsic_hash=burn_proof.extrinsic_hash,
                executor_coldkey=burn_proof.executor_coldkey,
                note=final_note,
                actor=actor,
                confirmation=record_buyback_receipt_confirmation(
                    tao_spent_rao=tao_spent_rao,
                    alpha_burned_rao=burn_proof.alpha_burned_rao,
                    block_number=burn_proof.block_number,
                ),
                policy_revision=preview.policy_revision,
                stake_hotkey=resolved_hotkey,
                execution_mode=execution_mode,
                buy_proof=buy_proof_dict,
            )
            receipt_path = _persist_receipt(receipt_dir, receipt)
            if pending_buy_path.exists():
                pending_buy_path.unlink()

    if use_add_stake_burn:
        final_note = note.strip() if note and note.strip() else default_note
        receipt = BuybackReceipt(
            burn_action=burn_proof.burn_action,
            target_netuid=burn_proof.netuid,
            tao_spent_rao=tao_spent_rao,
            alpha_burned_rao=burn_proof.alpha_burned_rao,
            block_number=burn_proof.block_number,
            block_hash=burn_proof.block_hash,
            extrinsic_index=burn_proof.extrinsic_index,
            extrinsic_hash=burn_proof.extrinsic_hash,
            executor_coldkey=burn_proof.executor_coldkey,
            note=final_note,
            actor=actor,
            confirmation=record_buyback_receipt_confirmation(
                tao_spent_rao=tao_spent_rao,
                alpha_burned_rao=burn_proof.alpha_burned_rao,
                block_number=burn_proof.block_number,
            ),
            policy_revision=preview.policy_revision,
            stake_hotkey=resolved_hotkey,
            execution_mode=execution_mode,
            buy_proof=buy_proof_dict,
        )
        receipt_path = _persist_receipt(receipt_dir, receipt)

    # Emit recoverable JSON BEFORE calling Platform so an API hiccup or SIGKILL
    # can never lose a finalized on-chain burn receipt.
    if emit_recoverable_receipt_stream is not None:
        print(
            json.dumps(
                {
                    "event": "recoverable_buyback_receipt_saved",
                    "receipt_path": str(receipt_path),
                    "receipt": asdict(receipt),
                },
                sort_keys=True,
            ),
            file=emit_recoverable_receipt_stream,
            flush=True,
        )

    try:
        platform_resp, already_recorded = platform.record_receipt(
            receipt,
            verify_on_chain=verify_on_chain,
            max_attempts=max_record_attempts,
            retry_delay_seconds=retry_delay_seconds,
        )
    except BuybackSweepError as exc:
        raise ReceiptRecordingError(
            f"{exc}. Finalized on-chain burn receipt was saved to {receipt_path}; "
            f"re-submit with --record-receipt-file {receipt_path}",
            receipt_path=receipt_path,
            receipt=receipt,
        ) from exc

    recorded_receipt = BuybackReceipt(
        **{
            **asdict(receipt),
            "recorded_at": datetime.now(UTC).isoformat(),
        }
    )
    _persist_receipt(receipt_dir, recorded_receipt)

    return SweepExecutionOutcome(
        mode="executed",
        preflight=preflight,
        receipt=recorded_receipt,
        receipt_path=str(receipt_path),
        platform_response=platform_resp,
        already_recorded=already_recorded,
    )


def record_persisted_receipt_file(
    *,
    platform: PlatformBuybackClient,
    receipt_path: Path,
    verify_on_chain: bool = True,
    max_record_attempts: int = 3,
    retry_delay_seconds: float = 2.0,
) -> tuple[BuybackReceipt, dict[str, Any] | None, bool]:
    """Retry posting a previously persisted receipt JSON file to Platform."""
    receipt = load_persisted_receipt(receipt_path)
    resp, already_recorded = platform.record_receipt(
        receipt,
        verify_on_chain=verify_on_chain,
        max_attempts=max_record_attempts,
        retry_delay_seconds=retry_delay_seconds,
    )
    recorded = BuybackReceipt(
        **{**asdict(receipt), "recorded_at": datetime.now(UTC).isoformat()}
    )
    _atomic_write_json(receipt_path, asdict(recorded))
    return recorded, resp, already_recorded


def resume_pending_buy_file(
    *,
    platform: PlatformBuybackClient,
    chain: BuybackChainBackend,
    pending_buy_path: Path,
    receipt_dir: Path = DEFAULT_RECEIPT_DIR,
    verify_on_chain: bool = True,
    emit_recoverable_receipt_stream: Any = None,
    max_record_attempts: int = 3,
    retry_delay_seconds: float = 2.0,
) -> tuple[BuybackReceipt, Path, dict[str, Any] | None, bool]:
    """Complete burn/recycle + Platform receipt recording for a saved pending buy."""
    with _acquire_pending_buy_lock(pending_buy_path):
        if not pending_buy_path.exists():
            raise BuybackChainError(
                f"pending buy file {pending_buy_path} was already completed or removed"
            )
        raw = json.loads(pending_buy_path.read_text())
        bp = raw["buy_proof"]
        burn_action: BurnAction = raw["burn_action"]
        policy_revision = int(raw.get("policy_revision", 0))
        actor = str(raw.get("actor", "custody_cli"))
        raw_note = raw.get("note")
        netuid = int(bp["netuid"])
        executor_coldkey = str(bp["executor_coldkey"])
        stake_hotkey = str(bp["stake_hotkey"])
        tao_spent_rao = int(bp["tao_spent_rao"])
        alpha_acquired_rao = int(bp["alpha_acquired_rao"])
        buy_block_number = int(bp["block_number"])

        burn_proof = _execute_or_reconcile_pending_burn(
            chain=chain,
            pending_buy_path=pending_buy_path,
            burn_action=burn_action,
            netuid=netuid,
            executor_coldkey=executor_coldkey,
            stake_hotkey=stake_hotkey,
            alpha_rao=alpha_acquired_rao,
            buy_block_number=buy_block_number,
            _lock_held=True,
        )
        final_note = (
            str(raw_note).strip()
            if raw_note and str(raw_note).strip()
            else (
                f"SN{netuid} fee buyback ({burn_action}) rev {policy_revision}; "
                f"buy_tx={bp['extrinsic_hash']}"
            )
        )
        receipt = BuybackReceipt(
            burn_action=burn_proof.burn_action,
            target_netuid=burn_proof.netuid,
            tao_spent_rao=tao_spent_rao,
            alpha_burned_rao=burn_proof.alpha_burned_rao,
            block_number=burn_proof.block_number,
            block_hash=burn_proof.block_hash,
            extrinsic_index=burn_proof.extrinsic_index,
            extrinsic_hash=burn_proof.extrinsic_hash,
            executor_coldkey=burn_proof.executor_coldkey,
            note=final_note,
            actor=actor,
            confirmation=record_buyback_receipt_confirmation(
                tao_spent_rao=tao_spent_rao,
                alpha_burned_rao=burn_proof.alpha_burned_rao,
                block_number=burn_proof.block_number,
            ),
            policy_revision=policy_revision,
            stake_hotkey=stake_hotkey,
            execution_mode="two_step",
            buy_proof=bp,
        )
        receipt_path = _persist_receipt(receipt_dir, receipt)
        if pending_buy_path.exists():
            pending_buy_path.unlink()
    if emit_recoverable_receipt_stream is not None:
        print(
            json.dumps(
                {
                    "event": "recoverable_buyback_receipt_saved",
                    "receipt_path": str(receipt_path),
                    "receipt": asdict(receipt),
                },
                sort_keys=True,
            ),
            file=emit_recoverable_receipt_stream,
            flush=True,
        )
    try:
        resp, already_recorded = platform.record_receipt(
            receipt,
            verify_on_chain=verify_on_chain,
            max_attempts=max_record_attempts,
            retry_delay_seconds=retry_delay_seconds,
        )
    except BuybackSweepError as exc:
        raise ReceiptRecordingError(
            f"{exc}. Finalized on-chain burn receipt was saved to {receipt_path}; "
            f"re-submit with --record-receipt-file {receipt_path}",
            receipt_path=receipt_path,
            receipt=receipt,
        ) from exc
    recorded = BuybackReceipt(
        **{**asdict(receipt), "recorded_at": datetime.now(UTC).isoformat()}
    )
    _persist_receipt(receipt_dir, recorded)
    return recorded, receipt_path, resp, already_recorded


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Fail-closed operator runner for SN118 submission-fee buyback-and-burn. "
            "Defaults to --dry-run (moves zero TAO)."
        )
    )
    parser.add_argument(
        "--platform-url",
        default=os.environ.get("DITTO_PLATFORM_URL", DEFAULT_PLATFORM_URL),
        help=f"Platform API base URL (default: {DEFAULT_PLATFORM_URL})",
    )
    parser.add_argument(
        "--admin-token",
        default=os.environ.get("DITTO_ADMIN_API_TOKEN", ""),
        help="Platform admin Bearer token (or set DITTO_ADMIN_API_TOKEN)",
    )
    parser.add_argument(
        "--network",
        default=os.environ.get("DITTO_SUBTENSOR_NETWORK", DEFAULT_SUBTENSOR_NETWORK),
        help="Subtensor network name or ws:// endpoint (default: finney)",
    )
    parser.add_argument(
        "--wallet-name",
        default=os.environ.get("DITTO_BUYBACK_WALLET_NAME"),
        help="Bittensor wallet name holding the executor coldkey",
    )
    parser.add_argument(
        "--wallet-path",
        default=os.environ.get("DITTO_BUYBACK_WALLET_PATH", "~/.bittensor/wallets"),
        help="Path to Bittensor wallets directory (default: ~/.bittensor/wallets)",
    )
    parser.add_argument(
        "--executor-coldkey",
        default=None,
        help="Coldkey SS58 for read-only --dry-run without loading a local wallet",
    )
    parser.add_argument(
        "--hotkey",
        default=None,
        help=(
            "Target SN118 hotkey SS58 to stake/burn through "
            "(defaults to live SubnetOwnerHotkey on chain)"
        ),
    )
    parser.add_argument(
        "--max-tao",
        default=None,
        help="Optional safety cap in TAO for this sweep (e.g. --max-tao 0.1)",
    )
    parser.add_argument(
        "--gas-reserve-tao",
        default="0.05",
        help="Minimum free TAO reserve kept in executor coldkey (default: 0.05)",
    )
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--dry-run",
        action="store_true",
        default=True,
        help="Quote and validate only without moving TAO (default)",
    )
    mode_group.add_argument(
        "--execute",
        action="store_true",
        default=False,
        help=(
            "Sign and broadcast the on-chain buyback-and-burn sweep "
            "(requires --confirm)"
        ),
    )
    parser.add_argument(
        "--confirm",
        default=None,
        help="Exact confirmation phrase printed by --dry-run (required with --execute)",
    )
    parser.add_argument(
        "--allow-non-deposit-executor",
        action="store_true",
        default=False,
        help=(
            "Allow executing from a coldkey other than Platform's configured "
            "deposit_address (opt-in for bounded live tests)"
        ),
    )
    parser.add_argument(
        "--use-add-stake-burn",
        action="store_true",
        default=False,
        help="Use owner-only atomic SubtensorModule.add_stake_burn (burn_alpha only)",
    )
    parser.add_argument(
        "--mev-protection",
        action="store_true",
        default=False,
        help="Encrypt buy extrinsic via MevShield",
    )
    parser.add_argument(
        "--receipt-dir",
        type=Path,
        default=DEFAULT_RECEIPT_DIR,
        help=(
            f"Directory for recoverable JSON receipts (default: {DEFAULT_RECEIPT_DIR})"
        ),
    )
    parser.add_argument(
        "--actor",
        default=os.environ.get("DITTO_BUYBACK_ACTOR", "custody_cli"),
        help="Operator identifier recorded on Platform receipt",
    )
    parser.add_argument(
        "--note",
        default=None,
        help="Optional operator note recorded on Platform receipt",
    )
    parser.add_argument(
        "--no-verify-on-chain",
        action="store_true",
        default=False,
        help="Disable Platform server-side Finney verification when recording receipt",
    )
    parser.add_argument(
        "--record-receipt-file",
        type=Path,
        default=None,
        help="Recovery mode: POST an already-persisted burn receipt JSON to Platform",
    )
    parser.add_argument(
        "--resume-burn-file",
        type=Path,
        default=None,
        help="Recovery mode: finish burn/recycle for a saved pending-buy JSON file",
    )
    return parser


def _load_wallet(wallet_name: str, wallet_path: str, *, unlock: bool) -> Any:
    import bittensor

    wallet = bittensor.Wallet(name=wallet_name, path=wallet_path)
    if unlock:
        wallet.unlock_coldkey()
    return wallet


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    try:
        platform = PlatformBuybackClient(
            platform_url=args.platform_url,
            admin_token=args.admin_token,
        )

        verify_on_chain = not bool(args.no_verify_on_chain)

        if args.record_receipt_file is not None:
            receipt, resp, already = record_persisted_receipt_file(
                platform=platform,
                receipt_path=args.record_receipt_file,
                verify_on_chain=verify_on_chain,
            )
            print(
                json.dumps(
                    {
                        "mode": "record_receipt_recovery",
                        "already_recorded": already,
                        "receipt": asdict(receipt),
                        "platform_response": resp,
                    },
                    indent=2,
                    sort_keys=True,
                )
            )
            return 0

        if args.resume_burn_file is not None:
            if not args.wallet_name:
                raise BuybackPreflightError(
                    "--wallet-name is required with --resume-burn-file"
                )
            pending_raw = json.loads(args.resume_burn_file.read_text())
            expected_coldkey = str(pending_raw["buy_proof"]["executor_coldkey"])
            wallet = _load_wallet(args.wallet_name, args.wallet_path, unlock=True)
            if str(wallet.coldkeypub.ss58_address) != expected_coldkey:
                raise BuybackPreflightError(
                    f"wallet coldkey {wallet.coldkeypub.ss58_address} does not match "
                    f"pending buy executor_coldkey {expected_coldkey}"
                )
            chain = BittensorBuybackChain(network=args.network, wallet=wallet)
            receipt, receipt_path, resp, already = resume_pending_buy_file(
                platform=platform,
                chain=chain,
                pending_buy_path=args.resume_burn_file,
                receipt_dir=args.receipt_dir,
                verify_on_chain=verify_on_chain,
                emit_recoverable_receipt_stream=sys.stderr,
            )
            print(
                json.dumps(
                    {
                        "mode": "resume_burn_recovery",
                        "already_recorded": already,
                        "receipt_path": str(receipt_path),
                        "receipt": asdict(receipt),
                        "platform_response": resp,
                    },
                    indent=2,
                    sort_keys=True,
                )
            )
            return 0

        wallet = None
        if args.execute:
            if not args.wallet_name:
                raise BuybackPreflightError("--wallet-name is required with --execute")
            wallet = _load_wallet(args.wallet_name, args.wallet_path, unlock=True)
            executor_coldkey = str(wallet.coldkeypub.ss58_address)
        elif args.wallet_name:
            wallet = _load_wallet(args.wallet_name, args.wallet_path, unlock=False)
            executor_coldkey = str(wallet.coldkeypub.ss58_address)
        elif args.executor_coldkey:
            executor_coldkey = args.executor_coldkey.strip()
        else:
            preview_only = platform.fetch_preview()
            executor_coldkey = preview_only.deposit_address

        max_tao_cap_rao = tao_to_rao(args.max_tao) if args.max_tao is not None else None
        gas_reserve_rao = tao_to_rao(args.gas_reserve_tao, allow_zero=True)
        chain = BittensorBuybackChain(network=args.network, wallet=wallet)

        outcome = run_buyback_sweep(
            platform=platform,
            chain=chain,
            executor_coldkey=executor_coldkey,
            stake_hotkey=args.hotkey,
            max_tao_cap_rao=max_tao_cap_rao,
            gas_reserve_rao=gas_reserve_rao,
            execute=bool(args.execute),
            confirm=args.confirm,
            allow_non_deposit_executor=bool(args.allow_non_deposit_executor),
            use_add_stake_burn=bool(args.use_add_stake_burn),
            mev_protection=bool(args.mev_protection),
            receipt_dir=args.receipt_dir,
            actor=args.actor,
            note=args.note,
            verify_on_chain=verify_on_chain,
            emit_recoverable_receipt_stream=sys.stderr,
        )
        print(json.dumps(asdict(outcome), indent=2, sort_keys=True))
        return 0
    except ReceiptRecordingError as exc:
        print(
            json.dumps(
                {
                    "error": str(exc),
                    "receipt_path": str(exc.receipt_path),
                    "recoverable_receipt": asdict(exc.receipt),
                },
                indent=2,
                sort_keys=True,
            ),
            file=sys.stderr,
        )
        return 2
    except BuybackSweepError as exc:
        print(
            json.dumps({"error": str(exc)}, indent=2, sort_keys=True), file=sys.stderr
        )
        return 1
    except Exception as exc:
        print(
            json.dumps(
                {"error": f"{type(exc).__name__}: {exc}"},
                indent=2,
                sort_keys=True,
            ),
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
