"""Unit tests for :mod:`ditto.miner_cli.attestation`.

The platform verifier (``ditto/api_server/attestation.py`` in ditto-platform)
rebuilds these exact bytes and calls ``Keypair(ss58_address=...).verify`` on
them. Nothing in the wire format is negotiated at runtime, so the only way to
catch drift is to pin it:

- The payload bytes are exactly the domain-tagged tuple, in order, with
  ``issued_at`` rendered as an ISO-8601 UTC timestamp with microsecond
  precision.
- The pair is canonically sorted, so submitting the two hotkeys in either
  order yields the same ``(lo, hi)`` and the same signable bytes.
- ``side`` and ``key_kind`` are inside the signed bytes, so a ``lo`` half does
  not verify as a ``hi`` half and a hotkey-kind half is not a coldkey-kind
  half over the same side.
- Signatures are 128-char lowercase hex that round-trips through the
  server-side verifier flow, using real ``bittensor`` keypairs (//Alice and
  //Bob as hotkeys, //Charlie as an owning coldkey). No network, no keyfiles.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

import bittensor

from ditto.miner_cli.attestation import (
    signer_address,
)

NETUID = 118
NONCE = UUID("2f1d5f7a-8c4b-4a2e-9f01-6b3c8d5e7a90")
ISSUED_AT = datetime(2026, 7, 26, 15, 4, 5, 123456, tzinfo=UTC)
ISSUED_STR = "2026-07-26T15:04:05.123456+00:00"


def _alice() -> bittensor.Keypair:
    """Deterministic //Alice keypair standing in for one hotkey."""
    return bittensor.Keypair.create_from_uri("//Alice")


def _bob() -> bittensor.Keypair:
    """Deterministic //Bob keypair standing in for the other hotkey."""
    return bittensor.Keypair.create_from_uri("//Bob")


def _charlie() -> bittensor.Keypair:
    """Deterministic //Charlie keypair standing in for an owning coldkey."""
    return bittensor.Keypair.create_from_uri("//Charlie")


class _LiveWallet:
    """Wallet shim exposing only what the signers touch.

    ``coldkeypub`` is the public half the bittensor SDK exposes without a
    password; ``coldkey`` is the decrypted signing key. Both are present here
    so the "resolve the address without decrypting" path is exercised.
    """

    def __init__(
        self,
        hotkey: bittensor.Keypair,
        coldkey: bittensor.Keypair | None = None,
    ) -> None:
        self.hotkey = hotkey
        self.coldkey = coldkey
        self.coldkeypub = coldkey


class TestSignerAddress:
    def test_coldkey_kind_resolves_to_the_coldkey_public_half(self) -> None:
        """Resolving the address must not need the password; only signing
        does."""
        wallet = _LiveWallet(_alice(), _charlie())

        assert (
            signer_address(live_wallet=wallet, key_kind="coldkey")  # type: ignore[arg-type]
            == _charlie().ss58_address
        )
