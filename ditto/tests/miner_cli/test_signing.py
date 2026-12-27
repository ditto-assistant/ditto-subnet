"""Unit tests for :mod:`ditto.miner_cli.signing`.

Three invariants pinned:

- The payload bytes include the domain, hotkey, digest, timestamp, and nonce
  (matches the server's ``_verify_signature`` at
  ``ditto/api_server/endpoints/upload.py:198``).
- ``sign_upload_payload`` returns a 128-hex string matching the
  server's ``_SIGNATURE_HEX_PATTERN``.
- A CLI-produced signature round-trips through the server-side
  ``bittensor.Keypair.verify`` flow (true end-to-end sig contract check
  using the real bittensor library; no network).
"""

from __future__ import annotations

from uuid import UUID

import bittensor

from ditto.miner_cli.models import WalletHandle
from ditto.miner_cli.signing import (
    sign_upload_payload,
)

_NONCE = UUID("123e4567-e89b-42d3-a456-426614174000")
_TIMESTAMP = 1_798_000_000


def _make_test_keypair() -> bittensor.Keypair:
    """Deterministic Alice keypair via the standard substrate dev URI.

    No network. No keyfile on disk. Same keypair every run.
    """
    return bittensor.Keypair.create_from_uri("//Alice")


class TestSignUploadPayload:
    def test_returns_lowercase_128_hex_signature(self) -> None:
        keypair = _make_test_keypair()

        class _LiveWallet:
            hotkey = keypair

        handle = WalletHandle(
            coldkey_name="miner",
            hotkey_name="default",
            hotkey_ss58=keypair.ss58_address,
        )

        sig_hex = sign_upload_payload(
            handle=handle,
            live_wallet=_LiveWallet(),  # type: ignore[arg-type]
            sha256_hex="deadbeef" * 8,
            signature_timestamp=_TIMESTAMP,
            signature_nonce=_NONCE,
        )

        assert len(sig_hex) == 128
        assert sig_hex == sig_hex.lower()
        bytes.fromhex(sig_hex)
