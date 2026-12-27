from __future__ import annotations

import argparse
import io
import json
from datetime import UTC, datetime
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from ditto.api_models.miner_ditto_link import (
    ColdkeyDittoLinkResponse,
    ColdkeyDittoLinkStartResponse,
    ColdkeyDittoLinkView,
    MinerDittoLinkAttemptResponse,
    MinerDittoLinkResponse,
    MinerDittoLinkStartResponse,
    MinerDittoLinkView,
)
from ditto.miner_cli.__main__ import _build_parser
from ditto.miner_cli.commands.link_ditto import run
from ditto.miner_cli.errors import LoginRequiredError

HOTKEY = "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"
SESSION = {"token": "ditto_ms_abc", "hotkey": HOTKEY, "scopes": ["read", "profile"]}


def _args(**overrides: object) -> argparse.Namespace:
    base: dict[str, object] = {
        "link_command": "link",
        "no_browser": True,
        "wait_seconds": 30,
        "json": False,
        "yes": False,
        "network": "local",
        "chain_endpoint": None,
        "verbose": False,
        "wallet_name": "miner",
        "hotkey_name": "default",
        "expect_github_id": None,
    }
    base.update(overrides)
    return argparse.Namespace(**base)


def _view() -> MinerDittoLinkView:
    now = datetime(2026, 9, 12, 12, 0, tzinfo=UTC)
    return MinerDittoLinkView(
        miner_hotkey=HOTKEY,
        ditto_user_id="ditto-user-1",
        ditto_email="miner@example.com",
        linked_via="cli",
        created_at=now,
        updated_at=now,
    )


def _authenticated(attempt_id, *, who: str = "miner@example.com"):
    return MinerDittoLinkAttemptResponse(
        attempt_id=attempt_id,
        status="authenticated",
        ditto_user_id="ditto-user-1",
        ditto_email=who,
        miner_hotkey=HOTKEY,
    )


def _client(attempt_id, *, statuses):
    client = MagicMock()
    client.__enter__.return_value = client
    client.start_ditto_link.return_value = MinerDittoLinkStartResponse(
        attempt_id=attempt_id,
        authorize_url="https://api.heyditto.ai/authorize?client_id=dittobench&state=s",
        expires_in=600,
    )
    client.get_ditto_link_attempt.side_effect = statuses
    client.confirm_ditto_link.return_value = MinerDittoLinkAttemptResponse(
        attempt_id=attempt_id, status="linked", link=_view()
    )
    return client


def test_link_requires_a_saved_session(capsys) -> None:
    with patch(
        "ditto.miner_cli.commands.link_ditto.load_miner_session", return_value=None
    ):
        assert run(_args()) == 1
    assert "not signed in" in capsys.readouterr().err


def test_expected_github_id_uses_the_signed_proof_validator() -> None:
    parser = _build_parser()
    for value in (1, 2**53 - 1):
        assert (
            parser.parse_args(
                ["link-ditto", "--expect-github-id", str(value)]
            ).expect_github_id
            == value
        )
    for invalid_value in ("0", "-1", "octocat", str(2**53)):
        with pytest.raises(SystemExit):
            parser.parse_args(["link-ditto", "--expect-github-id", invalid_value])


def test_interactive_json_keeps_confirmation_prompt_on_stderr(capsys) -> None:
    attempt_id = uuid4()
    client = _client(attempt_id, statuses=[_authenticated(attempt_id)])
    # Exercise real input(): a mocked input() would hide its stdout prompt.
    with (
        patch(
            "ditto.miner_cli.commands.link_ditto.load_miner_session",
            return_value=SESSION,
        ),
        patch("ditto.miner_cli.commands.link_ditto.ApiClient", return_value=client),
        patch("sys.stdin", io.StringIO("y\n")),
        patch("sys.stdin.isatty", return_value=True),
    ):
        assert run(_args(json=True)) == 0
    output = capsys.readouterr()
    assert json.loads(output.out)["ditto_user_id"] == "ditto-user-1"
    assert "Link hotkey" in output.err


def test_link_prints_the_consent_url_then_confirms_the_pairing(capsys) -> None:
    attempt_id = uuid4()
    client = _client(
        attempt_id,
        statuses=[
            MinerDittoLinkAttemptResponse(attempt_id=attempt_id, status="pending"),
            _authenticated(attempt_id),
        ],
    )
    with (
        patch(
            "ditto.miner_cli.commands.link_ditto.load_miner_session",
            return_value=SESSION,
        ),
        patch("ditto.miner_cli.commands.link_ditto.ApiClient", return_value=client),
        patch("ditto.miner_cli.commands.link_ditto.time.sleep"),
        patch("ditto.miner_cli.commands.link_ditto.webbrowser.open") as opened,
        patch("builtins.input", return_value="y"),
        patch("sys.stdin.isatty", return_value=True),
    ):
        assert run(_args()) == 0
    out = capsys.readouterr().out
    assert "https://api.heyditto.ai/authorize?client_id=dittobench" in out
    assert "Ditto signed in as miner@example.com" in out
    assert "linked to Ditto account miner@example.com" in out
    opened.assert_not_called()
    # The CLI only ever sends the saved session token; it never names a user,
    # and the link is written only after the confirmation.
    kwargs = client.start_ditto_link.call_args.kwargs
    assert kwargs["token"] == "ditto_ms_abc"
    assert kwargs["body"].client == "cli"
    client.confirm_ditto_link.assert_called_once_with(
        token="ditto_ms_abc", attempt_id=attempt_id
    )


def test_link_refuses_to_pair_without_confirmation(capsys) -> None:
    attempt_id = uuid4()
    client = _client(
        attempt_id,
        statuses=[_authenticated(attempt_id, who="someone-else@example.com")],
    )
    with (
        patch(
            "ditto.miner_cli.commands.link_ditto.load_miner_session",
            return_value=SESSION,
        ),
        patch("ditto.miner_cli.commands.link_ditto.ApiClient", return_value=client),
        patch("builtins.input", return_value="n"),
        patch("sys.stdin.isatty", return_value=True),
    ):
        assert run(_args()) == 1
    client.confirm_ditto_link.assert_not_called()
    assert "not linked" in capsys.readouterr().err

    # A non-interactive terminal without --yes never links either.
    client = _client(attempt_id, statuses=[_authenticated(attempt_id)])
    with (
        patch(
            "ditto.miner_cli.commands.link_ditto.load_miner_session",
            return_value=SESSION,
        ),
        patch("ditto.miner_cli.commands.link_ditto.ApiClient", return_value=client),
        patch("sys.stdin.isatty", return_value=False),
    ):
        assert run(_args()) == 1
    client.confirm_ditto_link.assert_not_called()

    # --yes confirms without a prompt.
    client = _client(attempt_id, statuses=[_authenticated(attempt_id)])
    with (
        patch(
            "ditto.miner_cli.commands.link_ditto.load_miner_session",
            return_value=SESSION,
        ),
        patch("ditto.miner_cli.commands.link_ditto.ApiClient", return_value=client),
        patch("sys.stdin.isatty", return_value=False),
    ):
        assert run(_args(yes=True)) == 0
    client.confirm_ditto_link.assert_called_once()


def test_link_reports_a_declined_consent(capsys) -> None:
    attempt_id = uuid4()
    client = _client(
        attempt_id,
        statuses=[
            MinerDittoLinkAttemptResponse(
                attempt_id=attempt_id, status="failed", error="user declined"
            )
        ],
    )
    with (
        patch(
            "ditto.miner_cli.commands.link_ditto.load_miner_session",
            return_value=SESSION,
        ),
        patch("ditto.miner_cli.commands.link_ditto.ApiClient", return_value=client),
    ):
        assert run(_args()) == 1
    assert "link failed: user declined" in capsys.readouterr().err


def test_status_and_unlink(capsys) -> None:
    client = MagicMock()
    client.__enter__.return_value = client
    client.get_ditto_link.return_value = MinerDittoLinkResponse(
        enabled=True, link=_view()
    )
    with (
        patch(
            "ditto.miner_cli.commands.link_ditto.load_miner_session",
            return_value=SESSION,
        ),
        patch("ditto.miner_cli.commands.link_ditto.ApiClient", return_value=client),
    ):
        assert run(_args(link_command="status", json=True)) == 0
        assert run(_args(link_command="unlink")) == 0
    out = capsys.readouterr().out
    assert '"ditto_user_id": "ditto-user-1"' in out
    assert "unlinked the Ditto account" in out
    client.delete_ditto_link.assert_called_once_with(token="ditto_ms_abc")


def test_expired_session_asks_for_login_again(capsys) -> None:
    client = MagicMock()
    client.__enter__.return_value = client
    client.get_ditto_link.side_effect = LoginRequiredError(
        "miner session is invalid or expired"
    )
    with (
        patch(
            "ditto.miner_cli.commands.link_ditto.load_miner_session",
            return_value=SESSION,
        ),
        patch("ditto.miner_cli.commands.link_ditto.ApiClient", return_value=client),
    ):
        assert run(_args(link_command="status")) == 1
    assert "run `ditto login` again" in capsys.readouterr().err


def test_coldkey_link_with_enable_payments_and_status_unlink(capsys) -> None:
    import bittensor

    coldkey = bittensor.Keypair.create_from_uri("//CliColdkey")
    attempt_id = uuid4()
    now = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
    ck_view = ColdkeyDittoLinkView(
        miner_coldkey=coldkey.ss58_address,
        ditto_user_id="ditto-user-99",
        ditto_email="cold@example.com",
        granted_scopes=["openid", "email", "credits:spend"],
        credits_spend_enabled=True,
        linked_via="cli",
        created_at=now,
        updated_at=now,
    )
    client = MagicMock()
    client.__enter__.return_value = client
    client.start_coldkey_ditto_link.return_value = ColdkeyDittoLinkStartResponse(
        attempt_id=attempt_id,
        authorize_url="https://api.heyditto.ai/authorize?client_id=dittobench&scope=openid+email+credits%3Aspend",
        expires_in=600,
        requested_scopes=["openid", "email", "credits:spend"],
        poll_token="poll-tok",
    )
    client.get_coldkey_ditto_link_attempt.side_effect = [
        MinerDittoLinkAttemptResponse(
            attempt_id=attempt_id,
            subject_kind="coldkey",
            status="authenticated",
            ditto_user_id="ditto-user-99",
            ditto_email="cold@example.com",
            miner_coldkey=coldkey.ss58_address,
            granted_scopes=["openid", "email", "credits:spend"],
            credits_spend_enabled=True,
        )
    ]
    client.confirm_coldkey_ditto_link.return_value = MinerDittoLinkAttemptResponse(
        attempt_id=attempt_id,
        subject_kind="coldkey",
        status="linked",
        miner_coldkey=coldkey.ss58_address,
        credits_spend_enabled=True,
        coldkey_link=ck_view,
    )
    client.get_coldkey_ditto_link.return_value = ColdkeyDittoLinkResponse(
        enabled=True, allow_spend_scope=True, link=ck_view
    )
    with (
        patch(
            "ditto.miner_cli.commands.link_ditto._load_coldkey_keypair",
            return_value=coldkey,
        ),
        patch("ditto.miner_cli.commands.link_ditto.ApiClient", return_value=client),
        patch("sys.stdin.isatty", return_value=False),
    ):
        assert run(_args(coldkey=True, enable_payments=True, yes=True)) == 0
        assert run(_args(link_command="status", coldkey=True)) == 0
        assert run(_args(link_command="unlink", coldkey=True)) == 0
    out = capsys.readouterr().out
    assert "[credits:spend enabled]" in out
    assert f"unlinked the Ditto account from coldkey {coldkey.ss58_address}" in out
    start_body = client.start_coldkey_ditto_link.call_args.kwargs["body"]
    assert start_body.miner_coldkey == coldkey.ss58_address
    assert start_body.enable_payments is True
    client.confirm_coldkey_ditto_link.assert_called_once()
    client.delete_coldkey_ditto_link.assert_called_once()
