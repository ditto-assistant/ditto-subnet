"""Epoch-pinned validator ledger: one frozen fold input per chain epoch.

``GET /scoring/scores`` was a time-based read. Validators poll it once per
epoch at their own phase, so a ledger change at phase *p* split the fleet into
"read before *p*" and "read after *p*" for exactly one Yuma fold, and whichever
side lost the stake vote was clipped. The pin removes the phase from the fold
input: the first read after ``SubnetEpochIndex`` advances (or the background
loop, whichever comes first) materializes the ledger once, stores it immutably,
and every validator that reads during that epoch receives the identical bytes.

Two invariants this module keeps:

* **Never mix.** Within one epoch the platform serves either the pin or, when
  the pin cannot be produced, the previous pin flagged ``stale`` -- to every
  validator alike. The live time-based read is reached only when no pin has
  ever been taken (bootstrap).
* **Failed pins are never cached.** A chain read or materialization error stores
  no pin; the next caller retries. Bounded diagnostic evidence remains visible.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID

from pydantic import TypeAdapter, ValidationError
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from ditto.api_models import LedgerEntry, LedgerResponse
from ditto.api_models.popi import PopiWeightEnvelope
from ditto.api_models.treasury_readiness import (
    LedgerPinFailure,
    LedgerPinFailureKind,
    LedgerPinLoopDiagnostic,
    LedgerPinProducerDiagnostic,
    LedgerPinStage,
)
from ditto.api_models.validator import ConfirmationSeedAnchorPin
from ditto.api_server.koth import (
    CONFIRMATION_SEED_CEILING,
    CrownGate,
    crown_gate_marker,
    koth_entries_from_ledger,
    project_koth,
)
from ditto.api_server.treasury_read_diagnostics import record_treasury_read
from ditto.api_server.treasury_shadow import observe_shadow_treasury
from ditto.chain.errors import (
    ChainConnectionError,
    ChainError,
    ChainTimeoutError,
    ChainTreasuryActivationReadError,
    ChainTreasuryReadTimeoutError,
)
from ditto.db.queries.emission_allocation import latest_emission_allocation_number
from ditto.db.queries.ledger_epochs import (
    LedgerPinDraft,
    get_pin,
    insert_pin,
    latest_pin,
)
from ditto.metrics import LEDGER_PIN_LOOP_RUNS, LEDGER_PIN_MATERIALIZATIONS
from ditto_screening_protocol.treasury import TreasuryLedgerPin
from ditto_screening_protocol.treasury_enforcement import (
    EnforcingTreasuryPin,
    TreasuryPin,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from ditto.chain.models import EpochSchedule
    from ditto.db.models import LedgerEpochSnapshot

logger = logging.getLogger(__name__)

# The chain read is one WebSocket round trip per storage item; a pin that
# cannot be keyed within this budget is retried on the next call.
DEFAULT_SCHEDULE_TIMEOUT_SECONDS = 8.0
# Two blocks. The worker commits at boundary + 270 blocks, so a pin landing
# within a few blocks of the boundary leaves the whole fleet folding it.
DEFAULT_LEDGER_PIN_LOOP_INTERVAL_SECONDS = 24.0


def _diagnostic_failure(error: Exception) -> LedgerPinFailure:
    """Return no messages, locals, provider paths, SQL or validation inputs."""
    if isinstance(error, ChainTreasuryActivationReadError):
        error = error.read_error
    read_step = (
        error.read_step if isinstance(error, ChainTreasuryReadTimeoutError) else None
    )
    kind: LedgerPinFailureKind = "other"
    labels: tuple[tuple[type[Exception], LedgerPinFailureKind], ...] = (
        (TimeoutError, "timeout"),
        (ChainTimeoutError, "timeout"),
        (ConnectionError, "connection"),
        (ChainConnectionError, "connection"),
        (SQLAlchemyError, "database"),
        (ValidationError, "validation"),
        (ValueError, "value"),
        (TypeError, "type"),
        (KeyError, "key"),
        (RuntimeError, "runtime"),
        (ChainError, "chain"),
    )
    for error_type, label in labels:
        if isinstance(error, error_type):
            kind = label
            break
    location = None
    traceback = error.__traceback__
    while traceback is not None:
        try:
            path = (
                Path(traceback.tb_frame.f_code.co_filename)
                .resolve()
                .relative_to(Path(__file__).resolve().parents[1])
            )
        except ValueError:
            path = None
        if path is not None and path.parts[0] in {"api_server", "chain", "db"}:
            relative = "ditto/" + path.as_posix()
            if (
                relative.endswith(".py")
                and len(relative) < 240
                and all(c.isascii() and (c.isalnum() or c in "/_.-") for c in relative)
            ):
                location = f"{relative}:{traceback.tb_lineno}"
        traceback = traceback.tb_next
    return LedgerPinFailure(kind=kind, location=location, read_step=read_step)


@dataclass(frozen=True)
class LedgerPin:
    """In-memory projection of one ``ledger_epoch_snapshots`` row."""

    netuid: int
    epoch_index: int
    last_epoch_block: int
    pinned_block: int
    pinned_block_hash: str
    pinned_at: datetime
    bench_version: int
    entries: tuple[LedgerEntry, ...]
    context: dict[str, Any]
    ledger_digest: str
    champion_agent_id: Any | None = None
    incumbent_agent_id: Any | None = None
    snapshot_id: UUID | None = None

    @classmethod
    def from_row(cls, row: LedgerEpochSnapshot) -> LedgerPin:
        pinned_at = row.pinned_at
        if pinned_at.tzinfo is None:
            pinned_at = pinned_at.replace(tzinfo=UTC)
        return cls(
            snapshot_id=row.snapshot_id,
            netuid=row.netuid,
            epoch_index=row.epoch_index,
            last_epoch_block=row.last_epoch_block,
            pinned_block=row.pinned_block,
            pinned_block_hash=row.pinned_block_hash,
            pinned_at=pinned_at,
            bench_version=row.bench_version,
            entries=tuple(LedgerEntry.model_validate(item) for item in row.entries),
            context=dict(row.context),
            ledger_digest=row.ledger_digest,
            champion_agent_id=row.champion_agent_id,
            incumbent_agent_id=row.incumbent_agent_id,
        )


def canonical_entries(
    entries: list[LedgerEntry] | tuple[LedgerEntry, ...],
) -> list[dict]:
    """The exact JSON the pin stores and the digest covers."""
    return [entry.model_dump(mode="json", exclude_none=True) for entry in entries]


def ledger_digest(entries_json: list[dict], served_context: dict[str, Any]) -> str:
    """SHA-256 over canonical JSON of the entries plus the served fold markers.

    Two validators folding the same pin hold the same digest; a validator
    echoing it back lets the platform show which snapshot a weight vector came
    from without re-deriving anything.
    """
    payload = json.dumps(
        {"entries": entries_json, "served": served_context},
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def served_rank_shares(served: dict[str, Any]) -> list[float] | None:
    """The protocol-31 payout curve frozen with a pin, or ``None`` for the frozen one.

    Anything other than five positive shares summing to one is treated as
    absent, exactly as validators do, so the board never projects a curve the
    fleet would refuse.
    """
    raw = served.get("rank_shares")
    if not isinstance(raw, list) or len(raw) != 5:
        return None
    try:
        shares = [float(share) for share in raw]
    except (TypeError, ValueError):
        return None
    if any(not math.isfinite(share) or share <= 0.0 for share in shares):
        return None
    if not math.isclose(sum(shares), 1.0, rel_tol=0.0, abs_tol=1e-12):
        return None
    return shares


def served_crown_gate(served: dict[str, Any]) -> CrownGate | None:
    """The protocol-34 crown rules frozen with a pin, or ``None`` for none.

    Validated exactly as validators validate ``LedgerResponse.crown_gate``:
    anything malformed folds the pre-34 walk on every side.
    """
    raw = served.get("crown_gate")
    if not isinstance(raw, dict):
        return None
    min_seeds = raw.get("min_dethrone_confirmations")
    standing = raw.get("champion_standing_rank")
    if (
        isinstance(min_seeds, bool)
        or isinstance(standing, bool)
        or not isinstance(min_seeds, int)
        or not isinstance(standing, int)
        or not 2 <= min_seeds <= CONFIRMATION_SEED_CEILING
        or not 1 <= standing <= 5
    ):
        return None
    # Protocol 35: out of range reads as absent, as the validator reads it.
    window = raw.get("duel_window_pairs")
    duel_window = (
        window
        if isinstance(window, int)
        and not isinstance(window, bool)
        and 2 <= window <= CONFIRMATION_SEED_CEILING
        else None
    )
    return CrownGate(
        min_shared_seeds=min_seeds, standing_rank=standing, duel_window=duel_window
    )


def served_track_shares(served: dict[str, Any]) -> dict[str, int]:
    """The protocol-33 track split frozen with a pin, or ``{}`` for none.

    Anything validators would refuse (non-integer or out-of-range bps, an
    over-cap sum) reads as absent, exactly as ``resolve_track_shares`` folds it.
    """
    raw = served.get("track_shares_bps")
    if not isinstance(raw, dict) or not raw:
        return {}
    shares: dict[str, int] = {}
    for track, bps in raw.items():
        if (
            not isinstance(track, str)
            or not track
            or isinstance(bps, bool)
            or not isinstance(bps, int)
            or not 0 <= bps <= 10_000
        ):
            return {}
        shares[track] = bps
    if sum(shares.values()) > 10_000:
        return {}
    # A validator reads a missing memory share as the full pool, so any other
    # positive share is over the cap and folds the compiled split instead.
    if "memory" not in shares and any(bps > 0 for bps in shares.values()):
        return {}
    return shares


def pin_generator_fraction(served: dict[str, Any]) -> float:
    """The share of the paid miner pool a pin's split can route to generators.

    ``0.0`` without a served generator share, or when PoPI enforcement replaces
    the legacy multi-track fold (PoPI embeds ``generator_pobi`` directly inside
    ``popi_weight_envelope.weights``). Otherwise the generator's bps over the
    bps memory and generator claim together: a validator folds memory at
    exactly that complement when generators are paid, and at the full pool when
    none is eligible (the generator share falls back to memory).
    """
    popi_envelope = served_popi_weight_envelope(served)
    if popi_envelope is not None and popi_envelope.mode == "enforce":
        return 0.0
    shares = served_track_shares(served)
    generator = shares.get("generator", 0)
    memory = shares.get("memory", 10_000)
    if generator <= 0 or generator + memory <= 0:
        return 0.0
    return generator / (generator + memory)


# The parser ``LedgerResponse.unpaid_fractions`` applies to its keys.
_UUID_KEY: TypeAdapter[UUID] = TypeAdapter(UUID)


def served_unpaid_fractions(
    served: dict[str, Any], *, entry_ids: Collection[UUID] | None = None
) -> dict[UUID, float]:
    """The protocol-36 clean-board fractions frozen with a pin, or ``{}``.

    Keyed into ``served`` only when non-empty, so it is part of the digest and
    every pin without one keeps its digest. A malformed map reads as absent
    whole, the way validators refuse it, so the board never projects a burn
    the fleet would not fold. With ``entry_ids`` (the pin's payable entries) a
    key outside them also voids the map, as ``_ledger_unpaid_fractions`` does
    on every validator.
    """
    raw = served.get("unpaid_fractions")
    if not isinstance(raw, dict) or not raw:
        return {}
    fractions: dict[UUID, float] = {}
    for key, value in raw.items():
        try:
            agent_id = _UUID_KEY.validate_python(key)
        except ValidationError:
            return {}
        if entry_ids is not None and agent_id not in entry_ids:
            return {}
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or not 0.0 < value <= 1.0
        ):
            return {}
        fractions[agent_id] = float(value)
    return fractions


def clean_board_shadow_fractions(context: dict[str, Any]) -> dict[UUID, float]:
    """What the clean-board policy computed at pin time, served or not.

    Frozen in the pin's context (outside the digest) as the audit record of the
    rehearsal for exactly the pool the fleet folded that epoch. The public
    board does not read it: like every other emission field there, its
    clean-board numbers are the live projection of the next pin.
    """
    raw = context.get("clean_board_fractions")
    if not isinstance(raw, dict):
        return {}
    fractions: dict[UUID, float] = {}
    for key, value in raw.items():
        try:
            fractions[UUID(str(key))] = float(value)
        except (TypeError, ValueError):
            continue
    return fractions


def pin_provisional_incumbent(served: dict[str, Any]) -> LedgerEntry | None:
    """The crown-only incumbent a pin froze (protocol 28), or ``None``.

    Keyed into ``served`` only when present, so it is part of the digest and
    every pin without one keeps its digest. Only meaningful under ``crown_mode:
    incumbent``, the only posture that ever stores one.
    """
    item = served.get("provisional_incumbent")
    if item is None or served.get("crown_mode") != "incumbent":
        return None
    return LedgerEntry.model_validate(item)


def served_popi_weight_envelope(
    served: Mapping[str, Any],
) -> PopiWeightEnvelope | None:
    """Restore the frozen PoPI weight envelope from pin context, if present."""
    raw = served.get("popi_weight_envelope")
    if not isinstance(raw, Mapping):
        return None
    try:
        return PopiWeightEnvelope.model_validate(raw)
    except ValidationError:
        logger.warning("ignoring malformed popi_weight_envelope in ledger pin context")
        return None


def response_from_pin(pin: LedgerPin, *, stale: bool, now: datetime) -> LedgerResponse:
    """Replay a pin onto the validator wire exactly as it was frozen.

    Every fold marker comes from the pin's own context, never re-resolved:
    a Backroom flip after the pin was taken lands at the next pin, for the
    whole fleet at once. The requester-specific factor safety edge of the live
    path (``_snapshot_can_be_shared``) does not apply here -- the pin is built
    without a requesting hotkey, so factors on it ride purely on fleet
    readiness and are identical for every reader.
    """
    served = pin.context.get("served", {})
    treasury = treasury_pin_from_context(pin)
    age = max(0, int((now - pin.pinned_at).total_seconds()))
    return LedgerResponse(
        treasury_pin=treasury,
        entries=list(pin.entries),
        active_bench_version=pin.bench_version,
        v9_confirmation_mode=served.get("v9_confirmation_mode"),
        # Frozen with the pin like every other marker: a posture flip after the
        # pin was taken lands at the next pin, for the whole fleet at once.
        reward_eligibility_mode=served.get("reward_eligibility_mode"),
        tie_weighting_mode=served.get("tie_weighting_mode"),
        dethrone_band_mode=served.get("dethrone_band_mode"),
        statistical_band_mode=served.get("statistical_band_mode"),
        crown_gate=crown_gate_marker(served_crown_gate(served)),
        rank_shares=served_rank_shares(served),
        count=len(pin.entries),
        generated_at=pin.pinned_at,
        stale=stale,
        age_seconds=age,
        burn_share=float(served.get("burn_share", 0.0)),
        track_shares_bps=served_track_shares(served),
        popi_weight_envelope=served_popi_weight_envelope(served),
        continual_retest_cohort_size=int(served.get("continual_retest_cohort_size", 5)),
        ledger_snapshot_id=pin.snapshot_id,
        epoch_index=pin.epoch_index,
        pinned_block=pin.pinned_block,
        pinned_at=pin.pinned_at,
        ledger_digest=pin.ledger_digest,
        crown_mode=served.get("crown_mode"),
        crown_incumbent_agent_id=(
            pin.incumbent_agent_id if served.get("crown_mode") == "incumbent" else None
        ),
        provisional_incumbent=pin_provisional_incumbent(served),
        unpaid_fractions=served_unpaid_fractions(served),
        # Bench v13+ finalized-block anchors are chain facts frozen with the
        # pin; a pin taken before any reign was anchored carries none.
        confirmation_seed_anchors=[
            ConfirmationSeedAnchorPin.model_validate(item)
            for item in served.get("confirmation_seed_anchors", [])
        ],
    )


def _validated_treasury_pin(
    raw: Any,
    *,
    netuid: int,
    epoch_index: int,
    first_block: int,
    pinned_block: int,
    pinned_block_hash: str,
) -> TreasuryPin:
    if isinstance(raw, dict) and raw.get("version") == 2:
        treasury = EnforcingTreasuryPin.model_validate(raw)
        if (
            treasury.policy.netuid != netuid
            or treasury.epoch_index != epoch_index
            or treasury.first_block != first_block
            or treasury.pinned_block != pinned_block
            or treasury.pinned_block_hash != pinned_block_hash
        ):
            raise ValueError("enforcing treasury differs from immutable epoch")
        return treasury
    if isinstance(raw, EnforcingTreasuryPin):
        return _validated_treasury_pin(
            raw.model_dump(mode="json"),
            netuid=netuid,
            epoch_index=epoch_index,
            first_block=first_block,
            pinned_block=pinned_block,
            pinned_block_hash=pinned_block_hash,
        )
    treasury = TreasuryLedgerPin.model_validate(raw)
    treasury.require_epoch(
        netuid=netuid, first_block=first_block, pinned_block=pinned_block
    )
    if (
        treasury.identity.finalized_block == pinned_block
        and treasury.identity.finalized_block_hash != pinned_block_hash
    ):
        raise ValueError("treasury identity block hash differs from ledger pin")
    return treasury


def treasury_pin_from_context(pin: LedgerPin) -> TreasuryPin | None:
    """Replay stored known fields only; malformed treasury evidence is never dropped."""
    if not isinstance(pin.context, dict):
        raise ValueError("stored ledger context must be an object")
    served = pin.context.get("served", {})
    if not isinstance(served, dict):
        raise ValueError("stored served context must be an object")
    if "treasury_pin" not in served:
        return None
    raw = served["treasury_pin"]
    treasury = _validated_treasury_pin(
        raw,
        netuid=pin.netuid,
        epoch_index=pin.epoch_index,
        first_block=pin.last_epoch_block,
        pinned_block=pin.pinned_block,
        pinned_block_hash=pin.pinned_block_hash,
    )
    if ledger_digest(canonical_entries(pin.entries), served) != pin.ledger_digest:
        raise ValueError("treasury ledger digest mismatch")
    return treasury


# Revealed weights are u16-quantized (value / sum), so two folds of the same
# recipients agree to well under a thousandth; a real tail swap moves 3% or more.
PIN_SHARE_TOLERANCE = 0.002
_POPI_BASIS_POINT_SCALE = 10_000


def _apply_popi_envelope_to_shares(
    legacy_shares: dict[str, float] | None,
    envelope: PopiWeightEnvelope | None,
    *,
    registered_hotkeys: Collection[str] | None = None,
    burn_hotkey: str | None = None,
) -> dict[str, float] | None:
    """Apply a pin's frozen ``PopiWeightEnvelope`` onto legacy KOTH shares.

    Mirrors ``ditto.validator.weights.apply_popi_weight_envelope`` and the
    validator worker's ``effective_paid_miner_fraction`` composition so
    :func:`pin_expected_shares` and :func:`pin_expected_treasury_vector` match
    what validators actually submit under PoPI ``enforce``, ``hybrid``,
    ``shadow``, and ``off`` modes.

    Values sum to ``effective_paid_miner_fraction``
    (``legacy_paid_fraction * (1 - popi_burn_fraction)``), preserving the
    convention of :func:`_pin_competitive_shares` for unpaid-share and
    service-first treasury projections.
    """
    if envelope is None or envelope.mode in ("off", "shadow"):
        return legacy_shares

    raw_burn = envelope.burn_fraction
    env_burn = (
        float(raw_burn)
        if isinstance(raw_burn, (int, float))
        and not isinstance(raw_burn, bool)
        and math.isfinite(raw_burn)
        and 0.0 <= float(raw_burn) <= 1.0
        else 0.0
    )
    allowed = set(registered_hotkeys) if registered_hotkeys is not None else None
    popi_clean = {
        str(hk): float(w)
        for hk, w in envelope.weights.items()
        if isinstance(hk, str)
        and hk
        and (allowed is None or hk in allowed)
        and isinstance(w, (int, float))
        and not isinstance(w, bool)
        and math.isfinite(w)
        and w > 0.0
    }
    popi_total = sum(popi_clean.values())
    popi_norm = (
        {hk: w / popi_total for hk, w in popi_clean.items()} if popi_total > 0.0 else {}
    )
    popi_paid_share = 1.0 - env_burn if (popi_total > 0.0 and env_burn < 1.0) else 0.0

    legacy_clean = {
        hk: float(w)
        for hk, w in (legacy_shares or {}).items()
        if isinstance(w, (int, float))
        and not isinstance(w, bool)
        and math.isfinite(w)
        and w > 0.0
    }
    legacy_total = sum(legacy_clean.values())
    legacy_norm = (
        {hk: w / legacy_total for hk, w in legacy_clean.items()}
        if legacy_total > 0.0
        else {}
    )
    legacy_paid_fraction = (
        sum(legacy_shares.values()) if legacy_shares is not None else 1.0
    )

    if envelope.mode == "enforce":
        if not popi_norm or popi_paid_share <= 0.0:
            return {}
        resolved = popi_norm
        popi_burn_fraction = env_burn
    else:
        # mode == "hybrid"
        bps = envelope.hybrid_popi_share_bps
        if (
            not isinstance(bps, int)
            or isinstance(bps, bool)
            or not 0 <= bps <= _POPI_BASIS_POINT_SCALE
        ):
            bps = 5000
        popi_frac = bps / _POPI_BASIS_POINT_SCALE
        legacy_frac = 1.0 - popi_frac
        if not legacy_norm:
            if popi_frac > 0.0 and popi_norm and popi_paid_share > 0.0:
                resolved = popi_norm
                popi_burn_fraction = env_burn
            else:
                return {}
        else:
            popi_paid = popi_frac * popi_paid_share if popi_norm else 0.0
            legacy_paid = legacy_frac
            total_paid = legacy_paid + popi_paid
            if total_paid <= 0.0:
                return {}
            resolved = {}
            for hk in sorted(set(legacy_norm) | set(popi_norm)):
                val = (
                    popi_paid * popi_norm.get(hk, 0.0)
                    + legacy_paid * legacy_norm.get(hk, 0.0)
                ) / total_paid
                if val > 0.0:
                    resolved[hk] = val
            popi_burn_fraction = min(1.0, max(0.0, 1.0 - total_paid))

    effective_paid = legacy_paid_fraction * max(0.0, 1.0 - popi_burn_fraction)
    if effective_paid <= 0.0 or not resolved:
        return {}
    if burn_hotkey is not None and burn_hotkey in resolved:
        # apply_miner_emission_cap and service_first_weights exclude burn_hotkey
        # and renormalize the remaining miners onto effective_paid.
        non_burn = {hk: w for hk, w in resolved.items() if hk != burn_hotkey}
        non_burn_total = sum(non_burn.values())
        if non_burn_total <= 0.0:
            return {}
        resolved = {hk: w / non_burn_total for hk, w in non_burn.items()}
    return {hk: w * effective_paid for hk, w in resolved.items()}


def pin_expected_shares(
    pin: Any,
    *,
    registered_hotkeys: Collection[str] | None = None,
    burn_hotkey: str | None = None,
) -> dict[str, float] | None:
    shares = _pin_competitive_shares(
        pin,
        registered_hotkeys=registered_hotkeys,
        burn_hotkey=burn_hotkey,
    )
    if "treasury_pin" not in (pin.context or {}).get("served", {}):
        return shares
    treasury = treasury_pin_from_context(
        LedgerPin.from_row(pin) if not isinstance(pin, LedgerPin) else pin
    )
    if not isinstance(treasury, EnforcingTreasuryPin):
        return shares
    projected_burn = burn_hotkey or "__burn_projection__"
    vector = pin_expected_treasury_vector(
        pin,
        burn_hotkey=projected_burn,
        registered_hotkeys=registered_hotkeys,
    )
    paid = {key: value for key, value in vector.items() if key != projected_burn}
    total = sum(paid.values())
    if total > 0:
        return {key: value / total for key, value in paid.items()}
    return {} if shares is not None else None


def pin_expected_treasury_vector(
    pin: Any,
    *,
    burn_hotkey: str,
    registered_hotkeys: Collection[str] | None = None,
) -> dict[str, float]:
    """Exact V2 service-first projection, including empty or fully burned pools."""
    from ditto_screening_protocol.treasury_weight_math import service_first_weights

    projection = pin if isinstance(pin, LedgerPin) else LedgerPin.from_row(pin)
    treasury = treasury_pin_from_context(projection)
    if not isinstance(treasury, EnforcingTreasuryPin):
        raise ValueError("service vector requires enforcing treasury pin")
    shares = _pin_competitive_shares(
        pin,
        registered_hotkeys=registered_hotkeys,
        burn_hotkey=burn_hotkey,
    )
    return service_first_weights(
        shares or {},
        service_bps=treasury.service_bps,
        burn_share=pin.context["served"]["burn_share"],
        paid_miner_fraction=sum(shares.values()) if shares else 0,
        collector_hotkey=treasury.policy.collector_hotkey,
        collector_verified=True,
        burn_hotkey=burn_hotkey,
    )


def treasury_vector_matches_pin(
    weights: dict[str, int | float],
    pin: Any,
    *,
    burn_hotkey: str,
    generator_fraction: float = 0.0,
    tolerance: float = PIN_SHARE_TOLERANCE,
    registered_hotkeys: Collection[str] | None = None,
) -> bool:
    """Whether a V2 (enforcing treasury) vector is the one the pin prescribes.

    The memory-only service-first projection must match recipient by
    recipient. With a served generator share (``generator_fraction``, see
    :func:`pin_generator_fraction`) validators fold the generator ledger the
    pin does not freeze, so the exact projection cannot name those
    recipients. The vector then also matches when the collector holds exactly
    the service share, the burn holds exactly the generator-paid residual, and
    the miner part matches the pin's memory shares with the generator slice on
    top, as :func:`classify_vector_against_pins` checks for legacy vectors.
    """
    total = sum(weights.values())
    if total <= 0:
        return False
    normalized = {hotkey: value / total for hotkey, value in weights.items()}
    prescribed = pin_expected_treasury_vector(
        pin,
        burn_hotkey=burn_hotkey,
        registered_hotkeys=registered_hotkeys,
    )
    if all(
        abs(normalized.get(hotkey, 0) - prescribed.get(hotkey, 0)) <= tolerance
        for hotkey in set(normalized) | set(prescribed)
    ):
        return True
    if not 0.0 < generator_fraction < 1.0:
        return False
    projection = pin if isinstance(pin, LedgerPin) else LedgerPin.from_row(pin)
    treasury = treasury_pin_from_context(projection)
    if not isinstance(treasury, EnforcingTreasuryPin):
        return False
    collector = treasury.policy.collector_hotkey
    shares = _pin_competitive_shares(
        pin,
        registered_hotkeys=registered_hotkeys,
        burn_hotkey=burn_hotkey,
    )
    # A treasury role holding a memory share has no generator-paid reading
    # here; only the exact projection above may accept it.
    if not shares or {collector, burn_hotkey} & set(shares):
        return False
    service = treasury.service_bps / 10_000
    burn_share = projection.context["served"]["burn_share"]
    paid = (1.0 - generator_fraction) * sum(shares.values()) + generator_fraction
    miner = (1.0 - service) * (1.0 - burn_share) * paid
    if abs(normalized.get(collector, 0) - service) > tolerance:
        return False
    if abs(normalized.get(burn_hotkey, 0) - (1.0 - service - miner)) > tolerance:
        return False
    miners = {
        hotkey: value for hotkey, value in normalized.items() if hotkey != collector
    }
    return (
        classify_vector_against_pins(
            miners,
            expected_current=shares,
            expected_previous=None,
            burn_hotkey=burn_hotkey,
            tolerance=tolerance,
            generator_current=generator_fraction,
        )
        == "current"
    )


def _pin_competitive_shares(
    pin: Any,
    *,
    registered_hotkeys: Collection[str] | None = None,
    burn_hotkey: str | None = None,
) -> dict[str, float] | None:
    """The miner shares the pin's fold prescribes, keyed by hotkey.

    Re-runs the Platform fold over the pin's stored entries under the pin's
    frozen markers -- including any served ``popi_weight_envelope`` -- and
    returns each recipient's share of the miner pool. ``None`` when the pin
    carries no positive pool and PoPI enforcement is inactive.

    A provisional incumbent folds like any entry but is never paid, so its
    shares are left out and the result sums below one: the remainder is what
    the validator burns (protocol 28). A clean-board fraction (protocol 36)
    pays ``1 - f`` of the recipient's share, and PoPI dynamic burn scales the
    paid pool by ``1 - popi_burn_fraction`` the same way.
    """
    from ditto.api_server.koth import emission_allocation

    entries = [LedgerEntry.model_validate(item) for item in (pin.entries or [])]
    context = pin.context if isinstance(pin.context, dict) else {}
    served = (
        context.get("served", {}) if isinstance(context.get("served"), dict) else {}
    )
    provisional = pin_provisional_incumbent(served)
    fold_entries = koth_entries_from_ledger(
        [*entries, provisional] if provisional is not None else entries
    )
    tie_pooling = served.get("tie_weighting_mode") == "pool"
    clamp = served.get("dethrone_band_mode") == "headroom_capped"
    statistical_cap = served.get("statistical_band_mode") == "capped"
    projection = project_koth(
        fold_entries,
        distinct_hotkeys=tie_pooling,
        ceiling_band_clamp=clamp,
        statistical_band_cap=statistical_cap,
        incumbent_agent_id=(
            pin.incumbent_agent_id if served.get("crown_mode") == "incumbent" else None
        ),
        crown_gate=served_crown_gate(served),
    )
    legacy_shares: dict[str, float] | None = None
    if projection is not None:
        allocation = emission_allocation(
            fold_entries,
            projection,
            tie_pooling=tie_pooling,
            ceiling_band_clamp=clamp,
            statistical_band_cap=statistical_cap,
            rank_shares=served_rank_shares(served),
        )
        total = sum(allocation.shares)
        if total > 0.0:
            unpaid = served_unpaid_fractions(
                served, entry_ids={entry.agent_id for entry in entries}
            )
            legacy_shares = {}
            for member, share in zip(
                allocation.members, allocation.shares, strict=True
            ):
                if provisional is not None and member.agent_id == provisional.agent_id:
                    continue
                paid = 1.0 - unpaid.get(member.agent_id, 0.0)
                if paid <= 0.0:
                    continue
                legacy_shares[member.miner_hotkey] = (
                    legacy_shares.get(member.miner_hotkey, 0.0) + paid * share / total
                )
    return _apply_popi_envelope_to_shares(
        legacy_shares,
        served_popi_weight_envelope(served),
        registered_hotkeys=registered_hotkeys,
        burn_hotkey=burn_hotkey,
    )


def pin_expected_burn(
    burn_share: float,
    expected: dict[str, float] | None,
    *,
    generator_fraction: float = 0.0,
) -> float:
    """The owner-burn fraction a pin's fold puts on chain.

    ``burn_share`` of the vector, plus -- under a provisional incumbent
    (protocol 28) -- every miner-pool share the pin leaves unpaid, which
    :func:`pin_expected_shares` reports as paid shares summing below one. For
    any other pin the paid shares sum to one and this is ``burn_share``.

    ``generator_fraction`` (:func:`pin_generator_fraction`) is the slice of the
    pool a served track split pays generators. Only memory carries an unpaid
    incumbent share, so a paid generator slice shrinks the burned remainder.
    ``0.0`` is the memory-only fold, which is also what validators fold when no
    generator is eligible.
    """
    paid = sum(expected.values()) if expected is not None else 1.0
    paid = (1.0 - generator_fraction) * paid + generator_fraction
    return 1.0 - (1.0 - burn_share) * paid


def classify_vector_against_pins(
    revealed: dict[str, int | float],
    *,
    expected_current: dict[str, float] | None,
    expected_previous: dict[str, float] | None,
    burn_hotkey: str | None,
    tolerance: float = PIN_SHARE_TOLERANCE,
    generator_current: float = 0.0,
    generator_previous: float = 0.0,
) -> str:
    """Whether a revealed on-chain vector matches the current or previous pin.

    The burn destination (the subnet owner hotkey) is removed before comparing,
    because the burn share is operator policy rather than a fold decision and a
    validator on an older burn setting would otherwise read as diverged on
    every miner. Remaining shares are renormalized and compared recipient by
    recipient within ``tolerance``.

    ``generator_current``/``generator_previous`` are each pin's
    :func:`pin_generator_fraction`. The pin does not freeze the generator
    ledger, so with a served generator share a vector also matches when its
    memory recipients hold at least their memory slice (``1 - fraction`` of the
    pin's shares) and everything above that, on them or on other hotkeys, sums
    to the generator slice. A vector that pays memory alone (no eligible
    generator, so the share fell back to memory) still matches exactly.
    """
    if expected_current is None:
        return "unknown"
    miners = {
        hotkey: float(value)
        for hotkey, value in revealed.items()
        if value > 0 and hotkey != burn_hotkey
    }
    total = sum(miners.values())
    if total <= 0.0:
        has_burn = (
            burn_hotkey is not None and float(revealed.get(burn_hotkey, 0) or 0) > 0.0
        )
        if not has_burn:
            return "unknown"
        if not expected_current:
            return "current"
        if expected_previous is not None and not expected_previous:
            return "previous"
        return "unknown"
    actual = {hotkey: value / total for hotkey, value in miners.items()}

    def matches(expected: dict[str, float]) -> bool:
        if not expected or set(expected) != set(actual):
            return False
        # Unpaid incumbent, clean-board, and PoPI dynamic burn shares cause
        # ``expected`` to sum below one; compare the normalized miner ratios.
        paid = sum(expected.values())
        if paid <= 0.0:
            return False
        return all(abs(actual[h] - expected[h] / paid) <= tolerance for h in expected)

    def matches_with_generators(expected: dict[str, float], fraction: float) -> bool:
        if not expected or fraction <= 0.0 or not set(expected) <= set(actual):
            return False
        memory = 1.0 - fraction
        paid = sum(expected.values())
        # Paid fraction of the miner vector: memory's paid slice plus the
        # generator slice (only memory can carry an unpaid incumbent share).
        denominator = memory * paid + fraction
        if denominator <= 0.0:
            return False
        floor = {h: memory * expected[h] / denominator for h in expected}
        if any(actual[h] < floor[h] - tolerance for h in expected):
            return False
        extra = sum(actual.values()) - sum(floor.values())
        return abs(extra - fraction / denominator) <= tolerance * max(1, len(actual))

    if matches(expected_current) or matches_with_generators(
        expected_current, generator_current
    ):
        return "current"
    if expected_previous is not None and (
        matches(expected_previous)
        or matches_with_generators(expected_previous, generator_previous)
    ):
        return "previous"
    return "diverged"


@dataclass(frozen=True)
class LedgerScheduleRead:
    """One fresh schedule read; fixed labels never contain provider messages."""

    schedule: EpochSchedule | None
    failure_kind: (
        Literal["timeout", "connection", "reader_unavailable", "unavailable"] | None
    ) = None


class LedgerPinMaterializer:
    """Single-flight producer of the pin for the chain's current epoch.

    ``ensure`` keys on ``SubnetEpochIndex``: a cached pin for the current
    epoch is returned without touching the database; otherwise one caller
    builds it under the lock while the others wait and re-read. The newest
    pin ever seen by this process is retained so an outage can still serve it
    flagged stale.
    """

    def __init__(
        self, *, schedule_timeout_seconds: float = DEFAULT_SCHEDULE_TIMEOUT_SECONDS
    ) -> None:
        self._timeout = max(1.0, schedule_timeout_seconds)
        self._lock = asyncio.Lock()
        self._current: LedgerPin | None = None
        self._diagnostic = LedgerPinProducerDiagnostic()
        self._started_clock: float | None = None

    def diagnostic(self) -> LedgerPinProducerDiagnostic:
        value = self._diagnostic
        if value.in_progress and self._started_clock is not None:
            return value.model_copy(
                update={"elapsed_seconds": monotonic() - self._started_clock}
            )
        return value

    def _stage(self, stage: LedgerPinStage) -> None:
        self._diagnostic = self._diagnostic.model_copy(update={"stage": stage})

    @property
    def newest_known(self) -> LedgerPin | None:
        """The most recent pin this process has served or built."""
        return self._current

    async def read_schedule(self, app_state: Any) -> EpochSchedule | None:
        """The chain's current epoch position, or ``None`` when unreadable."""
        return (await self.inspect_schedule(app_state)).schedule

    async def inspect_schedule(self, app_state: Any) -> LedgerScheduleRead:
        """Read the exact serving clock with its unchanged deadline and no pin write."""
        started = monotonic()
        chain = getattr(app_state, "chain", None)
        if chain is None:
            record_treasury_read(
                app_state,
                "epoch_schedule",
                elapsed=monotonic() - started,
                failure_kind="unavailable",
                failure_stage="epoch_schedule",
            )
            return LedgerScheduleRead(None, "reader_unavailable")
        netuid = app_state.config.chain.netuid
        try:
            async with asyncio.timeout(self._timeout):
                schedule = await chain.read_epoch_schedule(netuid)
            record_treasury_read(
                app_state, "epoch_schedule", elapsed=monotonic() - started
            )
            return LedgerScheduleRead(schedule)
        except (ChainError, TimeoutError, OSError) as error:
            kind: Literal["timeout", "connection", "unavailable"]
            if isinstance(error, (TimeoutError, ChainTimeoutError)):
                kind = "timeout"
            elif isinstance(error, (ChainConnectionError, ConnectionError)):
                kind = "connection"
            else:
                kind = "unavailable"
            record_treasury_read(
                app_state,
                "epoch_schedule",
                elapsed=monotonic() - started,
                failure_kind=kind,
                failure_stage="epoch_schedule",
            )
            return LedgerScheduleRead(None, kind)

    async def ensure(
        self,
        app_state: Any,
        session_maker: async_sessionmaker,
        *,
        now: datetime,
        schedule: EpochSchedule | None = None,
    ) -> LedgerPin | None:
        """Return the pin for the current chain epoch, building it if needed.

        ``None`` only when the chain schedule could not be read or the build
        failed; neither outcome is cached.
        """
        if schedule is None:
            schedule = await self.read_schedule(app_state)
        if schedule is None:
            return None
        cached = self._current
        if cached is not None and cached.epoch_index == schedule.subnet_epoch_index:
            return cached
        waiting = monotonic()
        async with self._lock:
            cached = self._current
            if cached is not None and cached.epoch_index == schedule.subnet_epoch_index:
                return cached
            self._started_clock = monotonic()
            self._diagnostic = LedgerPinProducerDiagnostic(
                in_progress=True,
                epoch_index=schedule.subnet_epoch_index,
                stage="load_or_build",
                started_at=datetime.now(UTC),
                lock_wait_seconds=self._started_clock - waiting,
                last_success_epoch=self._diagnostic.last_success_epoch,
                last_success_at=self._diagnostic.last_success_at,
            )
            try:
                pin = await self._load_or_build(
                    app_state, session_maker, schedule, now=now
                )
            except SQLAlchemyError as error:
                self._diagnostic = self._diagnostic.model_copy(
                    update={"outcome": "error", "failure": _diagnostic_failure(error)}
                )
                LEDGER_PIN_MATERIALIZATIONS.labels(outcome="db_error").inc()
                logger.exception(
                    "ledger pin for epoch %d could not be read or written",
                    schedule.subnet_epoch_index,
                )
                return None
            except Exception as error:  # noqa: BLE001 - the pin path must never raise upward
                self._diagnostic = self._diagnostic.model_copy(
                    update={"outcome": "error", "failure": _diagnostic_failure(error)}
                )
                LEDGER_PIN_MATERIALIZATIONS.labels(outcome="error").inc()
                logger.exception(
                    "ledger pin for epoch %d failed to materialize",
                    schedule.subnet_epoch_index,
                )
                return None
            except asyncio.CancelledError:
                self._diagnostic = self._diagnostic.model_copy(
                    update={"outcome": "cancelled"}
                )
                raise
            finally:
                self._diagnostic = self._diagnostic.model_copy(
                    update={
                        "in_progress": False,
                        "finished_at": datetime.now(UTC),
                        "elapsed_seconds": monotonic() - self._started_clock,
                    }
                )
            updates: dict[str, Any] = {
                "outcome": "pinned" if pin is not None else "unavailable"
            }
            if pin is not None:
                updates.update(
                    last_success_epoch=pin.epoch_index,
                    last_success_at=self._diagnostic.finished_at,
                )
            self._diagnostic = self._diagnostic.model_copy(update=updates)
            if pin is not None and (
                self._current is None or pin.epoch_index >= self._current.epoch_index
            ):
                self._current = pin
            return pin

    async def latest(
        self, session_maker: async_sessionmaker, *, netuid: int
    ) -> LedgerPin | None:
        """The newest durable pin, refreshing the in-memory copy on success."""
        try:
            async with session_maker() as session:
                row = await latest_pin(session, netuid=netuid)
        except SQLAlchemyError:
            return self._current
        if row is None:
            return self._current
        pin = LedgerPin.from_row(row)
        if self._current is None or pin.epoch_index >= self._current.epoch_index:
            self._current = pin
        return self._current

    async def _load_or_build(
        self,
        app_state: Any,
        session_maker: async_sessionmaker,
        schedule: EpochSchedule,
        *,
        now: datetime,
    ) -> LedgerPin | None:
        netuid = schedule.netuid
        from ditto.api_server.treasury_runtime import (
            lock_runtime,
            pinned_allocations,
            runtime_requires_enforcing_pin,
            treasury_runtime,
        )

        self._stage("runtime")
        async with session_maker() as session:
            runtime = await treasury_runtime(session, app_state.config)
            existing = await get_pin(
                session, netuid=netuid, epoch_index=schedule.subnet_epoch_index
            )
            if existing is not None:
                LEDGER_PIN_MATERIALIZATIONS.labels(outcome="loaded").inc()
                return LedgerPin.from_row(existing)
            previous = await latest_pin(
                session, netuid=netuid, max_epoch_index=schedule.subnet_epoch_index - 1
            )
            previous_pin = (
                LedgerPin.from_row(previous) if previous is not None else None
            )
            previous_owner_root = (
                previous.champion_owner_root if previous is not None else None
            )

        # Imported here: endpoints.scoring imports this module for the serve
        # path, so a module-level import would close a cycle.
        from ditto.api_server.endpoints.scoring import (
            materialize_ledger_snapshot,
            resolve_ledger_context,
        )

        async with session_maker() as session:
            self._stage("ledger_context")
            context = await resolve_ledger_context(app_state, session, now=now)
            self._stage("ledger_snapshot")
            snapshot = await materialize_ledger_snapshot(
                app_state,
                session,
                context=context,
                now=now,
                requesting_validator_hotkey=None,
                incumbent_champion_agent_id=(
                    previous_pin.champion_agent_id if previous_pin is not None else None
                ),
            )
        self._stage("treasury_observation")
        enforcing_epoch = runtime.treasury_weight_enforcement and (
            runtime.activation_epoch is None
            or schedule.subnet_epoch_index >= runtime.activation_epoch
        )
        requires_enforcing = enforcing_epoch and runtime_requires_enforcing_pin(runtime)
        treasury: TreasuryPin | None = None
        try:
            treasury = await observe_shadow_treasury(
                app_state, schedule, runtime=runtime
            )
        except Exception as error:  # noqa: BLE001 - non-enforcing or 0-bps shadow must not block pin
            if requires_enforcing:
                raise
            logger.warning(
                "treasury observation unavailable for epoch %d (%s); "
                "continuing without treasury pin",
                schedule.subnet_epoch_index,
                type(error).__name__,
            )
            treasury = None
        if enforcing_epoch:
            from ditto.api_server.treasury_weights import enforcing_pin_from_observation

            if treasury is None:
                if requires_enforcing:
                    raise ValueError(
                        "enforcing treasury requires finalized observation"
                    )
            else:
                try:
                    async with session_maker() as session:
                        self._stage("treasury_authorization")
                        treasury = await enforcing_pin_from_observation(
                            app_state, session, treasury, schedule, runtime=runtime
                        )
                except SQLAlchemyError:
                    raise
                except Exception as error:  # noqa: BLE001 - 0-bps legacy collector must not block pin
                    if requires_enforcing:
                        raise
                    logger.warning(
                        "enforcing treasury authorization unavailable for epoch %d "
                        "(%s) with 0 bps legacy collector allocation; continuing "
                        "without enforcing treasury pin",
                        schedule.subnet_epoch_index,
                        type(error).__name__,
                    )
                    treasury = None
        if treasury is not None:
            # Preserve the shared snapshot cache; this observation belongs only
            # to the epoch being materialized and is replayed from its stored pin.
            snapshot = replace(snapshot, treasury_pin=treasury)
        collector = (
            treasury.policy.collector_hotkey
            if isinstance(treasury, EnforcingTreasuryPin)
            else (
                runtime.treasury_shadow_policy.collector_hotkey
                if enforcing_epoch and runtime.treasury_shadow_policy is not None
                else None
            )
        )
        if collector is not None and (
            isinstance(treasury, EnforcingTreasuryPin)
            or any(
                e.miner_hotkey == collector
                for e in (
                    *snapshot.entries,
                    *(getattr(snapshot, "withheld_entries", None) or ()),
                )
            )
        ):
            snapshot = replace(
                snapshot,
                entries=[e for e in snapshot.entries if e.miner_hotkey != collector],
                withheld_entries=[
                    e
                    for e in (snapshot.withheld_entries or [])
                    if e.miner_hotkey != collector
                ],
            )
        self._stage("draft")
        draft = build_pin_draft(
            schedule,
            snapshot=snapshot,
            previous_pin=previous_pin,
            previous_champion_owner_root=previous_owner_root,
            now=now,
        )
        self._stage("insert")
        async with session_maker() as session:
            try:
                async with session.begin():
                    await lock_runtime(session)
                    if await treasury_runtime(session, app_state.config) != runtime:
                        raise ValueError(
                            "Gamma control changed during epoch materialization"
                        )
                    if isinstance(
                        treasury, EnforcingTreasuryPin
                    ) and treasury.allocations != await pinned_allocations(
                        session, treasury.policy
                    ):
                        raise ValueError(
                            "Gamma allocation changed during epoch materialization"
                        )
                    if await latest_emission_allocation_number(session) != getattr(
                        context.policy, "allocation_revision", 0
                    ):
                        # Serialized with the allocation writer by the lock
                        # above: the burn share and track map in this draft
                        # must come from the allocation in force at insert.
                        raise ValueError(
                            "emission allocation changed during epoch materialization"
                        )
                    row = await insert_pin(session, draft)
                await session.refresh(row)
                LEDGER_PIN_MATERIALIZATIONS.labels(outcome="pinned").inc()
                logger.info(
                    "pinned validator ledger for epoch %d at block %d: %d miner(s), "
                    "champion=%s incumbent=%s digest=%s",
                    draft.epoch_index,
                    draft.pinned_block,
                    len(draft.entries),
                    draft.champion_agent_id,
                    draft.incumbent_agent_id,
                    draft.ledger_digest[:12],
                )
                return LedgerPin.from_row(row)
            except IntegrityError:
                # Another process pinned this epoch first; its row is the pin.
                await session.rollback()
                winner = await get_pin(
                    session, netuid=netuid, epoch_index=schedule.subnet_epoch_index
                )
                LEDGER_PIN_MATERIALIZATIONS.labels(outcome="raced").inc()
                return LedgerPin.from_row(winner) if winner is not None else None


def pin_champion_hotkey(pin: LedgerPin) -> str | None:
    """The hotkey of the agent ``pin`` crowned, read from the pin's own bytes.

    The champion is either one of the pin's entries or, under protocol 28, the
    crown-only provisional incumbent it froze into ``served``.
    """
    if pin.champion_agent_id is None:
        return None
    candidates: list[LedgerEntry] = list(pin.entries)
    try:
        provisional = pin_provisional_incumbent(pin.context.get("served") or {})
    except (AttributeError, KeyError, TypeError, ValueError):
        provisional = None
    if provisional is not None:
        candidates.append(provisional)
    return next(
        (
            entry.miner_hotkey
            for entry in candidates
            if str(entry.agent_id) == str(pin.champion_agent_id)
        ),
        None,
    )


def pin_row_champion_hotkey(row: LedgerEpochSnapshot) -> str | None:
    """Resolve the crowned champion hotkey from a persisted pin row.

    Falls back to ``None`` when stored pin JSON fails validation so read-only
    projections retain the stored-root fallback instead of raising.
    """
    try:
        return pin_champion_hotkey(LedgerPin.from_row(row))
    except (AttributeError, KeyError, TypeError, ValueError):
        return None


def crown_family_root(
    *,
    stored_root: str | None,
    champion_agent_id: Any | None,
    champion_hotkey: str | None,
    members: Iterable[tuple[Any, str, str | None]],
) -> str | None:
    """The previous champion's owner family as it is named in this read.

    An owner root is not an identity: it is the smallest node of the owner
    component, recomputed on every read, so an owner-link attestation or a
    linked hotkey's first payment can rename the family between two pins
    (#2991). Matching the stored string alone would then drop incumbency and
    open a first-seen walk the champion never lost on score.

    ``members`` is every ``(agent_id, miner_hotkey, current_root)`` the read
    can crown. The champion's family is found, in order, through:

    1. the previous champion agent itself, still present;
    2. any generation uploaded by the previous champion's hotkey -- a hotkey is
       a node of its own owner component, so all its uploads share one root;
    3. the stored root string, for a family the read reaches only by name.

    The first two follow the champion's own identity, so a family split by a
    revoked link keeps the crown on the champion's side even when the stored
    string now names the other half. A legacy pin without a stored root
    returns ``None`` and keeps its exact-agent fallback unchanged.
    """
    if stored_root is None:
        return None
    members = tuple(members)
    if champion_agent_id is not None:
        champion_id = str(champion_agent_id)
        for agent_id, _hotkey, root in members:
            if root is not None and str(agent_id) == champion_id:
                return root
    if champion_hotkey is not None:
        for _agent_id, hotkey, root in members:
            if root is not None and hotkey == champion_hotkey:
                return root
    return stored_root


def build_pin_draft(
    schedule: EpochSchedule,
    *,
    snapshot: Any,
    previous_pin: LedgerPin | None,
    previous_champion_owner_root: str | None,
    now: datetime,
) -> LedgerPinDraft:
    """Freeze one materialized ledger snapshot into the row the pin stores.

    ``snapshot`` is the scoring endpoint's ``_LedgerSnapshot``: the entries and
    the fold markers it would have served live at this instant, plus the
    internal owner roots needed to carry the crown across epochs.
    """
    served = {
        "v9_confirmation_mode": snapshot.v9_confirmation_mode,
        "tie_weighting_mode": snapshot.tie_weighting_mode,
        "dethrone_band_mode": snapshot.dethrone_band_mode,
        "burn_share": snapshot.burn_share,
        "continual_retest_cohort_size": snapshot.continual_retest_cohort_size,
        "crown_mode": snapshot.crown_mode,
    }
    raw_treasury = getattr(snapshot, "treasury_pin", None)
    if raw_treasury is not None:
        treasury = _validated_treasury_pin(
            raw_treasury,
            netuid=schedule.netuid,
            epoch_index=schedule.subnet_epoch_index,
            first_block=schedule.last_epoch_block,
            pinned_block=schedule.block,
            pinned_block_hash=schedule.block_hash,
        )
        served["treasury_pin"] = treasury.model_dump(mode="json")
    if getattr(snapshot, "statistical_band_mode", None) == "capped":
        served["statistical_band_mode"] = "capped"
    # Keyed only when the protocol-34 crown gate is served, so every pin taken
    # without it keeps its digest byte for byte.
    crown_gate = getattr(snapshot, "crown_gate", None)
    if crown_gate is not None:
        served["crown_gate"] = {
            "min_dethrone_confirmations": crown_gate.min_shared_seeds,
            "champion_standing_rank": crown_gate.standing_rank,
        }
        # Keyed only when the protocol-35 title duel rides the gate, so a
        # protocol-34 pin keeps its digest byte for byte.
        if crown_gate.duel_window is not None:
            served["crown_gate"]["duel_window_pairs"] = crown_gate.duel_window
    # Keyed only when a fleet-ready operator curve is served, so every pin taken
    # on the frozen curve keeps its digest byte for byte.
    rank_shares = getattr(snapshot, "rank_shares", None)
    if rank_shares is not None:
        served["rank_shares"] = [float(share) for share in rank_shares]
    # Keyed only when a fleet-ready split is served, so every pin taken without
    # one keeps its digest byte for byte.
    track_shares = getattr(snapshot, "track_shares_bps", None)
    if track_shares:
        served["track_shares_bps"] = {
            str(track): int(bps) for track, bps in track_shares.items()
        }
    # Keyed only when non-None so every pin taken while PoPI is off keeps its
    # digest byte for byte.
    popi_envelope = getattr(snapshot, "popi_weight_envelope", None)
    if popi_envelope is not None:
        served["popi_weight_envelope"] = popi_envelope.model_dump(mode="json")
    # Bench v13+: freeze the pinned confirmation seed anchors with the pin so a
    # validator re-deriving the champion-anchored family from a pin sees the
    # same binding a live read would have served. Keyed only when present, so
    # every pin below the binding floor keeps its pre-v13 digest.
    # Keyed only when the gate is enforcing, so every pin taken with the gate
    # off or in shadow keeps its pre-#2041 digest byte for byte.
    reward_eligibility_mode = getattr(snapshot, "reward_eligibility_mode", None)
    if reward_eligibility_mode is not None:
        served["reward_eligibility_mode"] = reward_eligibility_mode
    # Protocol 36: keyed only when the clean-board burn is served, so every pin
    # taken without it keeps its digest byte for byte.
    unpaid_fractions = getattr(snapshot, "unpaid_fractions", None)
    if unpaid_fractions:
        served["unpaid_fractions"] = {
            str(agent_id): float(fraction)
            for agent_id, fraction in sorted(
                unpaid_fractions.items(), key=lambda item: str(item[0])
            )
        }
    seed_anchors = getattr(snapshot, "confirmation_seed_anchors", None) or ()
    if seed_anchors:
        served["confirmation_seed_anchors"] = [
            anchor.model_dump(mode="json") for anchor in seed_anchors
        ]
    entries_json = canonical_entries(snapshot.entries)
    owner_roots: dict = getattr(snapshot, "owner_roots", None) or {}
    withheld_entries = tuple(getattr(snapshot, "withheld_entries", None) or ())
    champion_root = crown_family_root(
        stored_root=previous_champion_owner_root,
        champion_agent_id=(
            previous_pin.champion_agent_id if previous_pin is not None else None
        ),
        champion_hotkey=(
            pin_champion_hotkey(previous_pin) if previous_pin is not None else None
        ),
        members=(
            (entry.agent_id, entry.miner_hotkey, owner_roots.get(entry.agent_id))
            for entry in (*snapshot.entries, *withheld_entries)
        ),
    )
    incumbent = None
    if champion_root is not None:
        incumbent = next(
            (
                entry.agent_id
                for entry in snapshot.entries
                if owner_roots.get(entry.agent_id) == champion_root
            ),
            None,
        )
    elif previous_pin is not None and previous_pin.champion_agent_id is not None:
        # Legacy pin without an owner root: fall back to the exact agent.
        incumbent = next(
            (
                entry.agent_id
                for entry in snapshot.entries
                if entry.agent_id == previous_pin.champion_agent_id
            ),
            None,
        )
    # Protocol 28: an incumbent whose owner has no payable generation, only a
    # withheld one, keeps the crown as a provisional incumbent. Only its owner's
    # best withheld generation qualifies, and only while the gate is enforcing
    # -- which is only ever served to a protocol-28 fleet.
    provisional = None
    if (
        incumbent is None
        and champion_root is not None
        and snapshot.crown_mode == "incumbent"
        and reward_eligibility_mode == "enforce"
    ):
        provisional = next(
            (
                entry
                for entry in withheld_entries
                if owner_roots.get(entry.agent_id) == champion_root
            ),
            None,
        )
    if provisional is not None:
        incumbent = provisional.agent_id
        served["provisional_incumbent"] = canonical_entries([provisional])[0]
    projection = project_koth(
        koth_entries_from_ledger(
            [*snapshot.entries, provisional]
            if provisional is not None
            else list(snapshot.entries)
        ),
        distinct_hotkeys=snapshot.tie_weighting_mode == "pool",
        ceiling_band_clamp=snapshot.dethrone_band_mode == "headroom_capped",
        statistical_band_cap=getattr(snapshot, "statistical_band_mode", None)
        == "capped",
        incumbent_agent_id=(incumbent if snapshot.crown_mode == "incumbent" else None),
        crown_gate=crown_gate,
    )
    champion_id = projection.champion.agent_id if projection is not None else None
    context = {
        "served": served,
        "active_bench_version": snapshot.active_bench_version,
        "fleet": getattr(snapshot, "fleet_readiness", None) or {},
        "schedule": {
            "tempo": schedule.tempo,
            "pending_epoch_at": schedule.pending_epoch_at,
            "blocks_since_last_step": schedule.blocks_since_last_step,
            "next_epoch_block": schedule.next_epoch_block,
            "block_timestamp": schedule.block_timestamp,
        },
    }
    shadow_fractions = getattr(snapshot, "clean_board_fractions", None)
    if shadow_fractions:
        # The clean-board rehearsal, frozen with the pool for public reads. It
        # is outside the digest: validators fold only ``served``.
        context["clean_board_fractions"] = {
            str(agent_id): float(fraction)
            for agent_id, fraction in sorted(
                shadow_fractions.items(), key=lambda item: str(item[0])
            )
        }
    records = getattr(snapshot, "reward_eligibility_records", None)
    if records is not None:
        # Explanations are frozen with the pool, but do not alter the fold
        # digest: validators consume only entries and the served markers.
        context["reward_eligibility_records"] = [
            record.model_dump(mode="json")
            for _, record in sorted(records.items(), key=lambda item: str(item[0]))
        ]
        context["reward_eligibility_enforcement"] = (
            snapshot.reward_eligibility_enforcement
        )
    return LedgerPinDraft(
        netuid=schedule.netuid,
        epoch_index=schedule.subnet_epoch_index,
        last_epoch_block=schedule.last_epoch_block,
        pinned_block=schedule.block,
        pinned_block_hash=schedule.block_hash,
        pinned_at=now,
        bench_version=snapshot.active_bench_version,
        entries=entries_json,
        context=context,
        ledger_digest=ledger_digest(entries_json, served),
        champion_agent_id=champion_id,
        champion_owner_root=(owner_roots.get(champion_id) if champion_id else None),
        incumbent_agent_id=incumbent,
    )


class LedgerPinLoop:
    """Take the epoch pin at the boundary even when no validator is reading.

    The request path also pins on demand, but a quiet fleet must not delay the
    pin past a validator's commit phase. One loop per platform process role;
    the materializer's lock and the table's unique key make a concurrent
    request-path pin harmless.
    """

    def __init__(
        self,
        *,
        app_state: Any,
        session_maker: async_sessionmaker,
        materializer: LedgerPinMaterializer,
        interval_seconds: float = DEFAULT_LEDGER_PIN_LOOP_INTERVAL_SECONDS,
    ) -> None:
        if interval_seconds <= 0:
            raise ValueError("ledger pin loop interval must be positive")
        self._app_state = app_state
        self._session_maker = session_maker
        self._materializer = materializer
        self._interval_seconds = interval_seconds
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._diagnostic = LedgerPinLoopDiagnostic(task_state="not_started")

    def diagnostic(self) -> LedgerPinLoopDiagnostic:
        task = self._task
        state = (
            "not_started"
            if task is None
            else "cancelled"
            if task.cancelled()
            else "done"
            if task.done()
            else "running"
        )
        return self._diagnostic.model_copy(update={"task_state": state})

    async def start(self) -> None:
        if self._task is not None:
            return
        self._task = asyncio.create_task(self._run(), name="ledger-pin-loop")

    async def aclose(self) -> None:
        self._stop.set()
        task = self._task
        self._task = None
        if task is not None:
            await task

    async def sweep(self, *, now: datetime | None = None) -> LedgerPin | None:
        """Ensure the current epoch's pin exists; exposed for real-DB tests."""
        self._diagnostic = LedgerPinLoopDiagnostic(
            task_state="running",
            in_progress=True,
            stage="settings",
            started_at=datetime.now(UTC),
        )
        try:
            return await self._sweep(now=now)
        except Exception as error:
            self._diagnostic = self._diagnostic.model_copy(
                update={"failure": _diagnostic_failure(error)}
            )
            raise
        finally:
            self._diagnostic = self._diagnostic.model_copy(
                update={"in_progress": False, "finished_at": datetime.now(UTC)}
            )

    async def _sweep(self, *, now: datetime | None = None) -> LedgerPin | None:
        started = monotonic()
        settings = await self._app_state.continual_retest_settings.resolve(
            self._session_maker
        )
        if settings.ledger_pin_mode != "epoch":
            LEDGER_PIN_LOOP_RUNS.labels(outcome="disabled").inc()
            return None
        self._diagnostic = self._diagnostic.model_copy(update={"stage": "materializer"})
        pin = await self._materializer.ensure(
            self._app_state, self._session_maker, now=now or datetime.now(UTC)
        )
        LEDGER_PIN_LOOP_RUNS.labels(outcome="pinned" if pin else "unavailable").inc()
        logger.debug("ledger pin sweep finished in %.2fs", monotonic() - started)
        return pin

    async def _run(self) -> None:
        while not self._stop.is_set():
            try:
                await self.sweep()
            except Exception:
                logger.exception("ledger pin background sweep failed")
            try:
                await asyncio.wait_for(
                    self._stop.wait(), timeout=self._interval_seconds
                )
            except TimeoutError:
                continue


__all__ = [
    "PIN_SHARE_TOLERANCE",
    "DEFAULT_LEDGER_PIN_LOOP_INTERVAL_SECONDS",
    "DEFAULT_SCHEDULE_TIMEOUT_SECONDS",
    "LedgerPin",
    "LedgerPinLoop",
    "LedgerPinMaterializer",
    "build_pin_draft",
    "canonical_entries",
    "classify_vector_against_pins",
    "pin_expected_burn",
    "pin_expected_shares",
    "pin_generator_fraction",
    "pin_provisional_incumbent",
    "served_crown_gate",
    "served_rank_shares",
    "served_unpaid_fractions",
    "clean_board_shadow_fractions",
    "served_track_shares",
    "ledger_digest",
    "response_from_pin",
]
