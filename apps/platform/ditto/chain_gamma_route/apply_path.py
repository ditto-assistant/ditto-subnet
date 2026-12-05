"""The typed boundary between a routing decision and a signed extrinsic.

Platform never signs. A decision that would change the share becomes a
:class:`SigningRequest`: the exact unsigned call, the split it restates, the
chain facts it was computed against, and the preconditions a signer must
re-check. Only a :class:`ProtectedApplyPath` may turn it into a transaction,
and the only implementation in this repository is :class:`RefusingApplyPath`.

Who can sign (subtensor runtime 498):

* the SN118 owner **coldkey** (``SubnetOwner``), or
* a delegate holding the owner coldkey's ``Owner`` proxy (or a broader one).

There is no proxy type limited to emission weights: ``Owner`` also covers
every other owner hyperparameter (tempo, burn, mechanisms, identity...). The
SN118 owner hotkey cannot sign it.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from typing import Protocol

from ditto.chain_gamma_route.split import EmissionSplit, parts_to_bps, route_split

CALL_MODULE = "AdminUtils"
CALL_FUNCTION = "sudo_set_subnet_emission_weights_v2"
CALL_INDEX = 120
"""``call_index(120)`` in ``pallets/admin-utils/src/lib.rs`` (runtime 498)."""


class ApplyPathUnavailable(RuntimeError):
    """No signer is wired. Raised by :class:`RefusingApplyPath` on every call."""


@dataclass(frozen=True)
class SigningRequest:
    """An unsigned ``sudo_set_subnet_emission_weights_v2`` call for a human."""

    source_netuid: int
    target_netuid: int
    current_bps: int
    target_bps: int
    computed_at_block: int
    computed_at_block_hash: str
    spec_version: int
    owner_coldkey: str
    owner_hotkey: str
    current_split: EmissionSplit
    proposed_split: EmissionSplit
    earliest_block: int | None
    preconditions: tuple[str, ...]

    @property
    def call(self) -> dict:
        return {
            "module": CALL_MODULE,
            "function": CALL_FUNCTION,
            "call_index": CALL_INDEX,
            "params": {
                "netuid": self.source_netuid,
                "split": [
                    [slot, str(parts)]
                    for slot, parts in self.proposed_split.as_call_split()
                ],
            },
        }

    @property
    def btcli_hint(self) -> str:
        """Human cross-check only. Sign the exact call above, not this."""
        percent = f"{self.target_bps / 100:.2f}%"
        gamma_flags = " ".join(
            f"--gamma {netuid}={parts_to_bps(parts) / 10_000:.4f}"
            for netuid, parts in self.proposed_split.gamma
        )
        if not gamma_flags:
            gamma_flags = f"--gamma {self.target_netuid}=0.0000"
        return (
            f"btcli subnets emission set --netuid {self.source_netuid} "
            f"--owner {parts_to_bps(self.proposed_split.owner) / 10_000:.4f} "
            f"--validator {parts_to_bps(self.proposed_split.validator) / 10_000:.4f} "
            f"--miner {parts_to_bps(self.proposed_split.miner) / 10_000:.4f} "
            f"{gamma_flags}"
            f"  # SN{self.target_netuid} gamma {percent}; "
            "verify the exact u64 split before signing"
        )

    @property
    def digest(self) -> str:
        """sha256 of the canonical call, so a signer can match bytes to the record."""
        encoded = json.dumps(self.call, sort_keys=True, separators=(",", ":")).encode()
        return hashlib.sha256(encoded).hexdigest()

    def to_json(self) -> dict:
        body = asdict(self)
        for key in ("current_split", "proposed_split"):
            split = body[key]
            body[key] = {
                name: (str(value) if isinstance(value, int) else value)
                for name, value in split.items()
            }
            body[key]["gamma"] = [
                [netuid, str(parts)] for netuid, parts in getattr(self, key).gamma
            ]
        body["preconditions"] = list(self.preconditions)
        body["call"] = self.call
        body["digest"] = self.digest
        body["btcli_hint"] = self.btcli_hint
        return body


def build_signing_request(
    *,
    source_netuid: int,
    target_netuid: int,
    current_split: EmissionSplit,
    target_bps: int,
    block: int,
    block_hash: str,
    spec_version: int,
    owner_coldkey: str,
    owner_hotkey: str,
    earliest_block: int | None,
    freeze_window_blocks: int,
    max_total_gamma_bps: int | None = None,
) -> SigningRequest:
    proposed = route_split(
        current_split,
        target=target_netuid,
        share_bps=target_bps,
        max_total_gamma_bps=max_total_gamma_bps,
    )
    preconditions = (
        f"sign with the SN118 owner coldkey {owner_coldkey} or its Owner proxy",
        f"runtime spec_version is still {spec_version}",
        "the chain split still equals current_split (else re-run the controller)",
        f"SN{target_netuid} is still whitelisted for gamma emission and gamma-enabled",
        "SN118 is not leased and its validator slot still clears root's baseline",
        (
            f"submit outside the last {freeze_window_blocks} blocks of the SN118 "
            "tempo (AdminActionProhibitedDuringWeightsWindow)"
        ),
        (
            "at or after earliest_block (TxRateLimitExceeded otherwise)"
            if earliest_block
            else "the chain rate limit for EmissionWeights has elapsed"
        ),
    )
    return SigningRequest(
        source_netuid=source_netuid,
        target_netuid=target_netuid,
        current_bps=parts_to_bps(current_split.gamma_parts(target_netuid)),
        target_bps=target_bps,
        computed_at_block=block,
        computed_at_block_hash=block_hash,
        spec_version=spec_version,
        owner_coldkey=owner_coldkey,
        owner_hotkey=owner_hotkey,
        current_split=current_split,
        proposed_split=proposed,
        earliest_block=earliest_block,
        preconditions=preconditions,
    )


class ProtectedApplyPath(Protocol):
    """What a real signer must implement. None exists in this repository.

    An implementation must: re-read the chain split and refuse on drift,
    re-check every precondition, sign only the exact ``request.call`` whose
    ``digest`` an operator approved, and return the finalized extrinsic hash.
    It must live outside Platform, behind the existing protected signing path
    (offline owner coldkey or a dedicated ``Owner`` proxy delegate).
    """

    async def submit(self, request: SigningRequest, *, approved_digest: str) -> str: ...


class RefusingApplyPath:
    """The only apply path wired today: it refuses, by design."""

    async def submit(self, request: SigningRequest, *, approved_digest: str) -> str:
        del approved_digest  # never compared: nothing is ever submitted
        raise ApplyPathUnavailable(
            "no signer is wired for gamma routing; a human signs the "
            f"signing request {request.digest} offline (see the runbook)"
        )
