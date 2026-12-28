"""Sign the domain-separated, short-lived upload payload with the hotkey.

The server verifies the same v2 payload in its upload endpoints. Any drift in
the payload format on either side breaks every upload.

This module exists as its own seam so signing has one canonical
implementation that is trivial to unit-test (round-trip verify against
``bittensor.Keypair.verify``).
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import UUID

from ditto.miner_cli.models import WalletHandle

if TYPE_CHECKING:
    import bittensor


def build_upload_payload(
    *,
    hotkey_ss58: str,
    sha256_hex: str,
    signature_timestamp: int,
    signature_nonce: UUID,
) -> bytes:
    """Return the exact UTF-8 bytes the CLI signs + the server verifies.

    Kept as a separate function so tests pin the wire format without
    pulling in the full signing path.
    """
    return (
        f"ditto-upload-v2:{hotkey_ss58}:{sha256_hex}:"
        f"{signature_timestamp}:{signature_nonce}"
    ).encode("ascii")


def build_upload_credits_payload(
    *, hotkey_ss58: str, signature_timestamp: int, signature_nonce: UUID
) -> bytes:
    """The exact bytes signed to read this owner's free upload credits.

    A separate domain from uploads: this signature can read credits and nothing
    else. Platform's ``upload_credits_payload`` verifies the same bytes.
    """
    return (
        f"ditto-upload-credits-v1:{hotkey_ss58}:{signature_timestamp}:{signature_nonce}"
    ).encode("ascii")


READMISSION_SIGNATURE_DOMAIN = "ditto-readmit-v1"
READMISSION_OPERATIONS = ("check", "reserve", "commit")


def build_readmission_payload(
    *,
    operation: str,
    hotkey_ss58: str,
    agent_id: UUID,
    bench_version: int,
    signature_timestamp: int,
    signature_nonce: UUID,
) -> bytes:
    """The exact bytes ``ditto readmit`` signs and Platform verifies (SN-485).

    A separate domain from uploads that names the ``operation`` (``check``,
    ``reserve`` for a check with ``reserve_slot``, or ``commit``) and binds the
    agent and the benchmark era, so an upload signature can never stand in for
    a readmission, nor one operation's signature for another. Pinned literally
    here and in Platform's readmission tests.
    """
    if operation not in READMISSION_OPERATIONS:
        raise ValueError(f"unknown readmission operation {operation!r}")
    return (
        f"{READMISSION_SIGNATURE_DOMAIN}:{operation}:{hotkey_ss58}:{agent_id}:"
        f"{bench_version}:{signature_timestamp}:{signature_nonce}"
    ).encode("ascii")


def sign_upload_payload(
    *,
    handle: WalletHandle,
    live_wallet: bittensor.Wallet,
    sha256_hex: str,
    signature_timestamp: int,
    signature_nonce: UUID,
) -> str:
    """Sign one upload request with the hotkey, return hex.

    Args:
        handle: Frozen identifying record for the loaded wallet. The
            ``hotkey_ss58`` field is the authoritative source for the
            payload's first field.
        live_wallet: Live bittensor wallet object holding the hotkey
            keypair. Passed separately from ``handle`` to keep
            :class:`WalletHandle` frozen-safe.
        sha256_hex: Lowercase hex SHA-256 of the tarball.
        signature_timestamp: Current Unix timestamp in seconds.
        signature_nonce: Fresh UUID4 for this request.

    Returns:
        The 128-hex sr25519 signature, lowercase. Server validates the
        format with ``_SIGNATURE_HEX_PATTERN`` in
        :mod:`ditto.api_models.upload`.
    """
    payload = build_upload_payload(
        hotkey_ss58=handle.hotkey_ss58,
        sha256_hex=sha256_hex,
        signature_timestamp=signature_timestamp,
        signature_nonce=signature_nonce,
    )
    signature_bytes = live_wallet.hotkey.sign(payload)
    return signature_bytes.hex()
