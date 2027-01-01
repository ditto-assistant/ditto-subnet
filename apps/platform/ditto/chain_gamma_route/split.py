"""SN118 emission split math for a gamma share, mirroring subtensor runtime 498.

Source: ``pallets/subtensor/src/subnets/emission_weights.rs``. Every slot is a
``u64`` part of ``u64::MAX``; the five fixed slots plus every gamma share must
sum to exactly ``u64::MAX``. ``sudo_set_subnet_emission_weights_v2`` replaces
the *whole* split, so a gamma change must restate every slot.

The gamma share is taken from, and returned to, the **owner** slot only. On
SN118 today the miner slot sits at its 33% floor and the validator slot is not
ours to cut, while the owner slot (18%) is exactly the emission whose gamma
already lands at the owner hotkey. So routing converts part of the owner cut
into SN117 gamma and leaves miners and validators untouched.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace

EMISSION_WEIGHT_ONE = (1 << 64) - 1
"""``u64::MAX``: the denominator of every emission weight."""

BPS_ONE = 10_000


def _fraction(num: int, den: int) -> int:
    """``emission_fraction(num, den)`` from the runtime: floor(ONE * num / den)."""
    return EMISSION_WEIGHT_ONE * num // den


MAX_OWNER_PARTS = _fraction(33, 100)
MAX_BURN_RECYCLE_PARTS = _fraction(33, 100)
MAX_VALIDATOR_PARTS = _fraction(50, 100)
MIN_MINER_PARTS = _fraction(33, 100)
MAX_GAMMA_PARTS = _fraction(10, 100)
MAX_GAMMA_SHARE_BPS = 1_000
"""10% of emission per gamma share (``MAX_GAMMA_EMISSION``)."""
MAX_GAMMA_SHARES = 16


class SplitError(ValueError):
    """The requested split would be refused by the chain."""


def bps_to_parts(bps: int) -> int:
    if not 0 <= bps <= BPS_ONE:
        raise SplitError(f"share {bps} bps is outside 0..10000")
    return _fraction(bps, BPS_ONE)


def parts_to_bps(parts: int) -> int:
    """Nearest whole basis point of a part count (display and control only)."""
    return round(parts * BPS_ONE / EMISSION_WEIGHT_ONE)


@dataclass(frozen=True)
class EmissionSplit:
    """A subnet's whole emission split as stored on chain."""

    burn: int
    recycle: int
    owner: int
    validator: int
    miner: int
    gamma: tuple[tuple[int, int], ...] = ()
    """``(target netuid, parts)`` in ascending target order, zero shares omitted."""

    @classmethod
    def from_chain(
        cls, weights: list[int] | tuple[int, ...], gamma: list | tuple
    ) -> EmissionSplit:
        """Build from ``SubnetEmissionWeights`` and ``SubnetGammaEmission`` values."""
        if len(weights) != 5:
            raise SplitError(f"expected 5 emission slots, got {len(weights)}")
        shares = tuple(sorted((int(target), int(parts)) for target, parts in gamma))
        burn, recycle, owner, validator, miner = (int(value) for value in weights)
        return cls(burn, recycle, owner, validator, miner, shares)

    def gamma_parts(self, target: int) -> int:
        return next((parts for netuid, parts in self.gamma if netuid == target), 0)

    def total(self) -> int:
        return (
            self.burn
            + self.recycle
            + self.owner
            + self.validator
            + self.miner
            + sum(parts for _, parts in self.gamma)
        )

    def validate(self) -> None:
        """The chain-side rules this module can check offline.

        Not checked here (live chain state): the validator slot must exceed
        root's baseline share, the subnet must not be leased, and each target
        must be whitelisted with gamma enabled. The collector reads the last
        two; the validator slot is never changed by :func:`route_split`.
        """
        if self.burn + self.recycle > MAX_BURN_RECYCLE_PARTS:
            raise SplitError("burn + recycle above 33%")
        if self.owner > MAX_OWNER_PARTS:
            raise SplitError("owner above 33%")
        if self.validator > MAX_VALIDATOR_PARTS:
            raise SplitError("validator above 50%")
        if self.miner < MIN_MINER_PARTS:
            raise SplitError("miner below 33%")
        if len(self.gamma) > MAX_GAMMA_SHARES:
            raise SplitError("more than 16 gamma shares")
        targets = [netuid for netuid, _ in self.gamma]
        if targets != sorted(set(targets)):
            raise SplitError("gamma targets must be unique and ascending")
        for netuid, parts in self.gamma:
            if parts <= 0 or parts > MAX_GAMMA_PARTS:
                raise SplitError(f"gamma share to {netuid} outside (0, 10%]")
        if self.total() != EMISSION_WEIGHT_ONE:
            raise SplitError("split does not sum to exactly u64::MAX")

    def as_call_split(self) -> list[tuple[object, int]]:
        """The ``split`` argument of ``sudo_set_subnet_emission_weights_v2``.

        Slots in strictly ascending ``EmissionSlot`` order; zero fixed slots
        are listed explicitly (harmless, and makes the intent unambiguous).
        """
        out: list[tuple[object, int]] = [
            ("Burn", self.burn),
            ("Recycle", self.recycle),
            ("Owner", self.owner),
            ("Validator", self.validator),
            ("Miner", self.miner),
        ]
        out.extend(
            ({"Gamma": {"netuid": netuid}}, parts) for netuid, parts in self.gamma
        )
        return out


def route_split(
    current: EmissionSplit,
    *,
    target: int,
    share_bps: int,
    max_total_gamma_bps: int | None = None,
) -> EmissionSplit:
    """Restate ``current`` with the gamma share to ``target`` set to ``share_bps``.

    The difference comes out of (or goes back into) the owner slot, so the
    burn, recycle, validator and miner slots and every other gamma share stay
    byte-identical. Raises :class:`SplitError` when the owner slot cannot
    cover the increase, the aggregate gamma cap is exceeded, or the result
    breaks a chain rule.
    """
    return route_splits(
        current,
        {target: share_bps},
        max_total_gamma_bps=max_total_gamma_bps,
    )


def route_splits(
    current: EmissionSplit,
    targets: Mapping[int, int],
    *,
    max_total_gamma_bps: int | None = None,
    min_owner_bps: int = 0,
) -> EmissionSplit:
    """Restate ``current`` setting multiple gamma targets atomically from owner.

    Supports coordinating SN117 (EveryFrame), SN94 (Cathedral), SN75 (Hippius),
    or any future whitelisted subnet in a single ``sudo_set_subnet_emission_weights_v2``
    split while enforcing per-target caps (<= 10%), an optional combined gamma
    cap (``max_total_gamma_bps``), and an optional owner-slot floor
    (``min_owner_bps``).
    """
    if max_total_gamma_bps is not None and not 0 <= max_total_gamma_bps <= BPS_ONE:
        raise SplitError(
            f"max_total_gamma_bps {max_total_gamma_bps} outside 0..{BPS_ONE}"
        )
    if not 0 <= min_owner_bps <= BPS_ONE:
        raise SplitError(f"min_owner_bps {min_owner_bps} outside 0..{BPS_ONE}")

    updated: dict[int, int] = dict(current.gamma)
    owner = current.owner
    for target, share_bps in sorted(targets.items()):
        if target < 1:
            raise SplitError(f"gamma target netuid {target} must be positive")
        if not 0 <= share_bps <= MAX_GAMMA_SHARE_BPS:
            raise SplitError(
                f"gamma share {share_bps} bps for SN{target} outside "
                f"0..{MAX_GAMMA_SHARE_BPS}"
            )
        old_parts = updated.get(target, 0)
        new_parts = bps_to_parts(share_bps)
        owner = owner + old_parts - new_parts
        if new_parts:
            updated[target] = new_parts
        else:
            updated.pop(target, None)

    if owner < 0:
        raise SplitError(
            "owner slot cannot fund requested gamma shares "
            f"(owner {parts_to_bps(current.owner)} bps available)"
        )
    if min_owner_bps > 0 and owner < bps_to_parts(min_owner_bps):
        raise SplitError(
            f"owner slot would drop to {parts_to_bps(owner)} bps, "
            f"below floor {min_owner_bps} bps"
        )
    if max_total_gamma_bps is not None:
        total_gamma_parts = sum(updated.values())
        if total_gamma_parts > bps_to_parts(max_total_gamma_bps):
            raise SplitError(
                f"combined gamma shares {parts_to_bps(total_gamma_parts)} bps "
                f"exceed aggregate cap {max_total_gamma_bps} bps"
            )

    gamma = tuple(sorted(updated.items()))
    routed = replace(current, owner=owner, gamma=gamma)
    routed.validate()
    return routed
