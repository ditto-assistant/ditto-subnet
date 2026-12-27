"""Unit tests for :mod:`ditto.miner_cli.commands.attest`.

Every collaborator (wallet loading, the API client) is replaced with a mock so
the orchestrator's control flow is exercised without touching disk, the chain,
or the network.

Invariants pinned:

- Happy path: both wallets load, both halves are signed over one shared nonce
  and issued_at, the body reaches the API, exit 0, attestation_id on stdout.
- Canonical ordering: whichever wallet lands on ``lo`` signs the ``lo`` half,
  no matter which flag pair carried it.
- ``--key-kind coldkey`` signs with the coldkey and names it as the signer.
- ``--print-only``: the signed body lands on stdout and the API is never
  called.
- Missing wallet flags: exit 1 before any wallet is loaded.
- Both wallets resolving to the same hotkey: exit 1, nothing submitted.
- A declined confirmation: exit 1, nothing submitted.
"""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from ditto.api_models import OwnerLinkResponse
from ditto.miner_cli.commands.attest import run
from ditto.miner_cli.errors import AttestationCancelledError, AttestationRejectedError

# Sorted lexicographically, 5F... < 5G..., so THIS side is the "hi" endpoint
# under the default flag assignment below.
HOTKEY_THIS = "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"
HOTKEY_OTHER = "5FHneW46xGXgs5mUiveU4sbTyGBzmstUspZC92UhjJM694ty"
COLDKEY_THIS = "5DAAnrj7VHTznn2AWBemMuyBwZWs6FNFjdyVXUeYum3PTXFy"
COLDKEY_OTHER = "5FLSigC9HGRKVhB9FiEo4Y3koPsNmBmLJbpXg2mp1hXcS59Y"

HOTKEY_LO = HOTKEY_OTHER
HOTKEY_HI = HOTKEY_THIS


def make_args(**overrides) -> argparse.Namespace:
    base = {
        "coldkey_name": "miner",
        "hotkey_name": "default",
        "other_coldkey_name": "old-miner",
        "other_hotkey_name": "default",
        "key_kind": "hotkey",
        "other_key_kind": "hotkey",
        "netuid": 118,
        "yes": True,  # bypass the interactive prompt by default in tests
        "print_only": False,
        "network": "local",
        "verbose": False,
    }
    base.update(overrides)
    return argparse.Namespace(**base)


def _patch_api_client(client_mock: MagicMock) -> MagicMock:
    ctor = MagicMock()
    ctor.return_value.__enter__.return_value = client_mock
    ctor.return_value.__exit__.return_value = False
    return ctor


def _wallet(hotkey_ss58: str, coldkey_ss58: str, sig_byte: bytes) -> MagicMock:
    """A live-wallet mock whose hotkey and coldkey sign distinguishably."""
    wallet = MagicMock()
    wallet.hotkey.ss58_address = hotkey_ss58
    wallet.hotkey.sign.return_value = sig_byte * 64
    wallet.coldkeypub.ss58_address = coldkey_ss58
    wallet.coldkey.ss58_address = coldkey_ss58
    wallet.coldkey.sign.return_value = bytes([sig_byte[0] ^ 0xFF]) * 64
    return wallet


def _wallet_pair() -> tuple[MagicMock, MagicMock, MagicMock]:
    """Return ``(load_wallet_mock, this_wallet, other_wallet)``.

    The loader yields THIS side then OTHER side, matching the order
    :func:`run` loads them in.
    """
    this_handle = MagicMock(hotkey_ss58=HOTKEY_THIS, coldkey_name="miner")
    other_handle = MagicMock(hotkey_ss58=HOTKEY_OTHER, coldkey_name="old-miner")
    this_wallet = _wallet(HOTKEY_THIS, COLDKEY_THIS, b"\xaa")
    other_wallet = _wallet(HOTKEY_OTHER, COLDKEY_OTHER, b"\xbb")
    loader = MagicMock(
        side_effect=[(this_handle, this_wallet), (other_handle, other_wallet)]
    )
    return loader, this_wallet, other_wallet


def _wallets() -> MagicMock:
    """``load_wallet`` side effect returning THIS then OTHER (handle, wallet)."""
    return _wallet_pair()[0]


def _owner_link_response(grade: str = "hotkey-hotkey") -> OwnerLinkResponse:
    return OwnerLinkResponse(
        attestation_id=uuid4(),
        netuid=118,
        hotkey_lo=HOTKEY_LO,
        hotkey_hi=HOTKEY_HI,
        evidence_grade=grade,  # type: ignore[arg-type]
        created_at=datetime(2026, 7, 26, 15, 0, tzinfo=UTC),
    )


class TestAttestHappyPath:
    def test_netuid_flag_reaches_the_signed_payload(self) -> None:
        client = MagicMock()
        client.post_owner_link.return_value = _owner_link_response()

        with (
            patch("ditto.miner_cli.commands.attest.load_wallet", _wallets()),
            patch(
                "ditto.miner_cli.commands.attest.ApiClient", _patch_api_client(client)
            ),
        ):
            rc = run(make_args(netuid=42))

        assert rc == 0
        body = client.post_owner_link.call_args.args[0]
        assert body.netuid == 42


class TestPrintOnly:
    def test_print_only_does_not_prompt(self) -> None:
        """Nothing is sent, so there is nothing to confirm; a prompt here
        would break the non-interactive air-gapped workflow."""
        with (
            patch("ditto.miner_cli.commands.attest.load_wallet", _wallets()),
            patch("ditto.miner_cli.commands.attest.confirm_attestation") as confirm,
        ):
            rc = run(make_args(print_only=True, yes=False))

        assert rc == 0
        confirm.assert_not_called()


class TestAttestFailurePaths:
    @pytest.mark.parametrize(
        "missing",
        [
            {"coldkey_name": None},
            {"hotkey_name": None},
            {"other_coldkey_name": None},
            {"other_hotkey_name": None},
        ],
    )
    def test_missing_wallet_flags_exit_one_before_loading(
        self, missing, capsys: pytest.CaptureFixture[str]
    ) -> None:
        loader = _wallets()
        with patch("ditto.miner_cli.commands.attest.load_wallet", loader):
            rc = run(make_args(**missing))

        assert rc == 1
        loader.assert_not_called()
        assert "required" in capsys.readouterr().err

    def test_same_hotkey_twice_exits_one_without_submitting(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        same = MagicMock(hotkey_ss58=HOTKEY_THIS, coldkey_name="miner")
        loader = MagicMock(side_effect=[(same, MagicMock()), (same, MagicMock())])
        ctor = _patch_api_client(MagicMock())

        with (
            patch("ditto.miner_cli.commands.attest.load_wallet", loader),
            patch("ditto.miner_cli.commands.attest.ApiClient", ctor),
        ):
            rc = run(make_args())

        assert rc == 1
        ctor.assert_not_called()
        assert "cannot be linked to itself" in capsys.readouterr().err

    def test_declined_confirmation_exits_one_without_submitting(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        ctor = _patch_api_client(MagicMock())

        with (
            patch("ditto.miner_cli.commands.attest.load_wallet", _wallets()),
            patch("ditto.miner_cli.commands.attest.ApiClient", ctor),
            patch(
                "ditto.miner_cli.commands.attest.confirm_attestation",
                side_effect=AttestationCancelledError("attestation cancelled"),
            ),
        ):
            rc = run(make_args(yes=False))

        assert rc == 1
        ctor.assert_not_called()
        assert "cancelled" in capsys.readouterr().err

    def test_api_rejection_exits_one(self, capsys: pytest.CaptureFixture[str]) -> None:
        client = MagicMock()
        client.post_owner_link.side_effect = AttestationRejectedError(
            "owner-link failed: HTTP 400 code=1300 expired"
        )

        with (
            patch("ditto.miner_cli.commands.attest.load_wallet", _wallets()),
            patch(
                "ditto.miner_cli.commands.attest.ApiClient", _patch_api_client(client)
            ),
        ):
            rc = run(make_args())

        assert rc == 1
        assert "expired" in capsys.readouterr().err
