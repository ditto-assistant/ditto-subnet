"""``ditto link-ditto``: attach your Ditto account to a miner hotkey or coldkey.

Signing in with Ditto happens in a browser on dittobench.ai's OpenID flow:
- Default (hotkey mode): uses the live miner session ``ditto login`` created. If
  Platform verified a GitHub account through Ditto, it also signs that hotkey's
  GitHub proof locally.
- ``--coldkey`` mode: signs domain-tagged, nonce-protected sr25519 messages
  directly with your coldkey (no hotkey session required), aligned with
  Sign in with Bittensor and Pay with TAO.
- ``--enable-payments``: opts into requesting ``credits:spend`` so Ditto Router
  and platform services can bill your linked Ditto account under your daily cap.

Subcommands:

- ``link-ditto``          start a link and wait for the browser round trip
- ``link-ditto status``   show the current link (hotkey or ``--coldkey``)
- ``link-ditto unlink``   revoke the link (hotkey or ``--coldkey``)

Exit codes: 0 linked / shown / revoked; 1 not signed in, refused, or timed out.
A saved Ditto link returns 0 even if its optional GitHub proof is incomplete;
the warning gives a retry command and existing signed proofs stay in place.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import shlex
import sys
import time
import webbrowser
from datetime import UTC, datetime
from uuid import UUID, uuid4

from ditto.api_models.miner_ditto_link import (
    ColdkeyDittoLinkConfirmRequest,
    ColdkeyDittoLinkSignedRequest,
    ColdkeyDittoLinkStartRequest,
    ColdkeyDittoLinkView,
    MinerDittoLinkStartRequest,
    MinerDittoLinkView,
    coldkey_ditto_link_confirm_message,
    coldkey_ditto_link_start_message,
    coldkey_ditto_link_status_message,
    coldkey_ditto_link_unlink_message,
)
from ditto.miner_cli.api_client import ApiClient
from ditto.miner_cli.commands.link_github import _github_user_id
from ditto.miner_cli.errors import ApiResponseError, LoginRequiredError
from ditto.miner_cli.network import resolve_network
from ditto.miner_cli.preferences import load_miner_session

POLL_SECONDS = 2.0
DEFAULT_WAIT_SECONDS = 600


def _add_coldkey_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--coldkey",
        action="store_true",
        help="Link/inspect/unlink a miner coldkey directly using a coldkey signature.",
    )
    parser.add_argument(
        "--wallet.name",
        dest="wallet_name",
        help=(
            "Bittensor wallet name. --coldkey mode falls back to 'default'; "
            "otherwise it signs the GitHub miner proof."
        ),
    )
    parser.add_argument(
        "--wallet.path",
        dest="wallet_path",
        default="~/.bittensor/wallets",
        help="Bittensor wallets directory for --coldkey mode.",
    )
    parser.add_argument(
        "--netuid",
        dest="netuid",
        type=int,
        default=118,
        help="Subnet netuid bound into coldkey signatures (default: 118).",
    )


def add_subparser(
    subparsers: argparse._SubParsersAction,
    *,
    parents: list[argparse.ArgumentParser] | None = None,
) -> argparse.ArgumentParser:
    parser = subparsers.add_parser(
        "link-ditto",
        help="Link your Ditto account to a hotkey or coldkey with Sign in with Ditto.",
        description=(
            "Start a Sign in with Ditto round trip for your hotkey session or "
            "coldkey (--coldkey), open the consent page in a browser, and confirm "
            "the verified pairing on Platform. A hotkey link can also reuse your "
            "Ditto GitHub connection and sign its miner proof locally."
        ),
        parents=parents or [],
    )
    parser.set_defaults(func=run, link_command="link")
    _add_coldkey_flags(parser)
    parser.add_argument(
        "--enable-payments",
        action="store_true",
        help=(
            "Request credits:spend OAuth scope to pay for Ditto Router / "
            "platform usage."
        ),
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Print the sign-in URL instead of opening a browser.",
    )
    parser.add_argument(
        "--wait",
        dest="wait_seconds",
        type=int,
        default=DEFAULT_WAIT_SECONDS,
        help=(
            "Seconds to wait for the browser round trip "
            f"(default {DEFAULT_WAIT_SECONDS})."
        ),
    )
    parser.add_argument("--json", action="store_true", help="Print the result as JSON.")
    parser.add_argument(
        "--wallet.hotkey",
        "--hotkey",
        dest="hotkey_name",
        default=os.environ.get("HOTKEY_NAME"),
        help="Bittensor hotkey name for the GitHub miner proof.",
    )
    parser.add_argument(
        "--expect-github-id",
        type=_github_user_id,
        help="Expected numeric GitHub id; required with --yes for the signed proof.",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="Confirm the pairing without asking once Ditto has signed you in.",
    )
    subs = parser.add_subparsers(dest="link_command")
    status = subs.add_parser(
        "status", help="Show the Ditto account linked to this hotkey or coldkey."
    )
    status.set_defaults(func=run, link_command="status")
    _add_coldkey_flags(status)
    status.add_argument("--json", action="store_true", help="Print the link as JSON.")
    unlink = subs.add_parser(
        "unlink", help="Revoke the Ditto account link for this hotkey or coldkey."
    )
    unlink.set_defaults(func=run, link_command="unlink")
    _add_coldkey_flags(unlink)
    return parser


def _session_token(args: argparse.Namespace) -> tuple[str, str] | None:
    network = resolve_network(args.network).name
    saved = load_miner_session(network=network)
    if saved is None:
        print(
            "not signed in: run `ditto login` first (the session proves the hotkey), "
            "or pass `--coldkey --wallet.name <wallet>` to link a coldkey directly",
            file=sys.stderr,
        )
        return None
    return str(saved["token"]), str(saved["hotkey"])


def _load_coldkey_keypair(args: argparse.Namespace):
    import bittensor

    wallet = bittensor.Wallet(
        name=getattr(args, "wallet_name", None) or "default",
        path=getattr(args, "wallet_path", "~/.bittensor/wallets"),
    )
    return wallet.coldkey


def _sign_hex(keypair, payload: bytes) -> str:
    sig = keypair.sign(payload)
    return "0x" + (
        sig.hex() if isinstance(sig, (bytes, bytearray)) else bytes(sig).hex()
    )


def _print_link(
    link: MinerDittoLinkView | ColdkeyDittoLinkView | None,
    *,
    as_json: bool,
    subject_label: str = "hotkey",
) -> None:
    if as_json:
        print(
            json.dumps(
                link.model_dump(mode="json") if link else None, indent=2, sort_keys=True
            )
        )
        return
    if link is None:
        print(f"no Ditto account is linked to this {subject_label}")
        return
    who = link.ditto_email or link.ditto_user_id
    addr = (
        link.miner_coldkey
        if isinstance(link, ColdkeyDittoLinkView)
        else link.miner_hotkey
    )
    spend = " [credits:spend enabled]" if link.credits_spend_enabled else ""
    print(f"{addr} is linked to Ditto account {who} (via {link.linked_via}){spend}")


def _confirm_pairing(
    *,
    subject_label: str,
    address: str,
    who: str,
    credits_spend_enabled: bool,
    skip: bool,
    as_json: bool = False,
) -> bool:
    """Ask before writing the link. ``--yes`` skips the question; a non-TTY
    without ``--yes`` refuses, because silence must never mean consent."""
    spend_note = (
        " with credits:spend payment permission" if credits_spend_enabled else ""
    )
    print(
        f"Ditto signed in as {who}{spend_note}.",
        file=sys.stderr if as_json else sys.stdout,
    )
    if skip:
        return True
    if not sys.stdin.isatty():
        print(
            "refusing to link without confirmation on a non-interactive terminal; "
            "re-run with --yes if this is the account you just signed in with",
            file=sys.stderr,
        )
        return False
    try:
        with contextlib.redirect_stdout(sys.stderr if as_json else sys.stdout):
            answer = (
                input(f"Link {subject_label} {address} to {who}{spend_note}? [y/N] ")
                .strip()
                .lower()
            )
    except EOFError:
        return False
    return answer in ("y", "yes")


def _proof_incomplete(args: argparse.Namespace) -> None:
    retry = ["ditto", "--network", args.network, "link-ditto"]
    for option, value in (
        ("--wallet.name", args.wallet_name),
        ("--wallet.hotkey", args.hotkey_name),
        ("--expect-github-id", args.expect_github_id),
    ):
        if value is not None:
            retry.extend((option, str(value)))
    print(
        "Your Ditto account is linked. The GitHub miner proof is incomplete; "
        "existing signed proofs are retained. Retry the connection with: "
        + shlex.join(retry),
        file=sys.stderr,
    )


def _finish_github_proof(
    client: ApiClient,
    args: argparse.Namespace,
    *,
    token: str,
    hotkey: str,
    attempt_id: UUID,
) -> None:
    """A proof failure must not undo or misreport the saved Ditto link."""
    from ditto.miner_cli.commands import link_github

    try:
        proof = client.get_github_link_attempt(token=token, attempt_id=attempt_id)
        existing = client.get_github_link(token=token).link
        if existing is not None and (
            existing.github_user_id,
            existing.github_login,
        ) == (proof.github_user_id, proof.github_login):
            print("Your matching signed GitHub proof is retained.", file=sys.stderr)
            return
        if proof.github_user_id is not None:
            assigned = client.get_github_account_link(
                token=token, github_user_id=proof.github_user_id
            ).link
            if assigned is not None and assigned.hotkey != hotkey:
                print(
                    "Ditto is linked for Router attribution. Your GitHub "
                    f"bounty identity remains on {assigned.hotkey}; "
                    "its existing proof is retained.",
                    file=sys.stderr,
                )
                return
        if proof.status in ("failed", "expired"):
            _proof_incomplete(args)
            return
        with contextlib.redirect_stdout(sys.stderr if args.json else sys.stdout):
            result = link_github.run(
                argparse.Namespace(
                    network=args.network,
                    github_command="link",
                    ditto_attempt=attempt_id,
                    coldkey_name=args.wallet_name or os.environ.get("WALLET_NAME"),
                    hotkey_name=args.hotkey_name,
                    key_kind="hotkey",
                    no_browser=True,
                    wait=600,
                    yes=args.yes,
                    expect_github_id=args.expect_github_id,
                    json=False,
                )
            )
    except (LoginRequiredError, ApiResponseError, ValueError) as exc:
        print(f"GitHub miner proof could not be completed: {exc}", file=sys.stderr)
        if isinstance(exc, LoginRequiredError):
            print("Run `ditto login` again before retrying the proof.", file=sys.stderr)
        _proof_incomplete(args)
        return
    if result != 0:
        # The proof can expire between this command's read and the signer's read.
        _proof_incomplete(args)


def _run_coldkey(args: argparse.Namespace, *, command: str, as_json: bool) -> int:
    network = resolve_network(args.network)
    netuid = int(getattr(args, "netuid", 118))
    coldkey = _load_coldkey_keypair(args)
    address = coldkey.ss58_address
    with ApiClient(base_url=network.api_url) as client:
        if command == "status":
            nonce = uuid4()
            issued_at = datetime.now(UTC)
            sig = _sign_hex(
                coldkey,
                coldkey_ditto_link_status_message(
                    netuid=netuid,
                    miner_coldkey=address,
                    nonce=nonce,
                    issued_at=issued_at,
                ),
            )
            current = client.get_coldkey_ditto_link(
                body=ColdkeyDittoLinkSignedRequest(
                    miner_coldkey=address,
                    nonce=nonce,
                    issued_at=issued_at,
                    signature=sig,
                )
            )
            _print_link(current.link, as_json=as_json, subject_label="coldkey")
            if not current.enabled and current.link is None:
                print(
                    "Ditto account linking is not enabled on this deployment",
                    file=sys.stderr,
                )
            return 0
        if command == "unlink":
            nonce = uuid4()
            issued_at = datetime.now(UTC)
            sig = _sign_hex(
                coldkey,
                coldkey_ditto_link_unlink_message(
                    netuid=netuid,
                    miner_coldkey=address,
                    nonce=nonce,
                    issued_at=issued_at,
                ),
            )
            client.delete_coldkey_ditto_link(
                body=ColdkeyDittoLinkSignedRequest(
                    miner_coldkey=address,
                    nonce=nonce,
                    issued_at=issued_at,
                    signature=sig,
                )
            )
            print(f"unlinked the Ditto account from coldkey {address}")
            return 0
        enable_payments = bool(getattr(args, "enable_payments", False))
        nonce = uuid4()
        issued_at = datetime.now(UTC)
        sig = _sign_hex(
            coldkey,
            coldkey_ditto_link_start_message(
                netuid=netuid,
                miner_coldkey=address,
                client="cli",
                enable_payments=enable_payments,
                nonce=nonce,
                issued_at=issued_at,
            ),
        )
        started = client.start_coldkey_ditto_link(
            body=ColdkeyDittoLinkStartRequest(
                miner_coldkey=address,
                client="cli",
                enable_payments=enable_payments,
                nonce=nonce,
                issued_at=issued_at,
                signature=sig,
            )
        )
        print(f"Sign in with Ditto to link coldkey {address}:")
        print(started.authorize_url)
        if not args.no_browser:
            with contextlib.suppress(Exception):
                webbrowser.open(started.authorize_url, new=2)
        deadline = time.monotonic() + max(5, min(args.wait_seconds, started.expires_in))
        told_accept = False
        while time.monotonic() < deadline:
            attempt = client.get_coldkey_ditto_link_attempt(
                poll_token=started.poll_token, attempt_id=started.attempt_id
            )
            if attempt.status == "identity_verified" and not told_accept:
                print(
                    "Ditto verified the sign-in. In the browser, approve linking "
                    f"coldkey {address} to your Ditto account, then return here."
                )
                told_accept = True
            if attempt.status == "authenticated":
                who = attempt.ditto_email or attempt.ditto_user_id or "unknown account"
                if not _confirm_pairing(
                    subject_label="coldkey",
                    address=address,
                    who=who,
                    credits_spend_enabled=attempt.credits_spend_enabled,
                    skip=args.yes,
                ):
                    print(
                        "not linked (the sign-in expires on its own)",
                        file=sys.stderr,
                    )
                    return 1
                c_nonce = uuid4()
                c_issued = datetime.now(UTC)
                c_sig = _sign_hex(
                    coldkey,
                    coldkey_ditto_link_confirm_message(
                        netuid=netuid,
                        attempt_id=started.attempt_id,
                        miner_coldkey=address,
                        nonce=c_nonce,
                        issued_at=c_issued,
                    ),
                )
                attempt = client.confirm_coldkey_ditto_link(
                    attempt_id=started.attempt_id,
                    body=ColdkeyDittoLinkConfirmRequest(
                        miner_coldkey=address,
                        nonce=c_nonce,
                        issued_at=c_issued,
                        signature=c_sig,
                    ),
                )
            if attempt.status == "linked":
                _print_link(
                    attempt.coldkey_link, as_json=as_json, subject_label="coldkey"
                )
                return 0
            if attempt.status in ("failed", "expired"):
                print(
                    f"link {attempt.status}: {attempt.error or 'no detail'}",
                    file=sys.stderr,
                )
                return 1
            time.sleep(POLL_SECONDS)
        print("timed out waiting for the browser sign-in", file=sys.stderr)
        return 1


def run(args: argparse.Namespace) -> int:
    command = getattr(args, "link_command", "link") or "link"
    as_json = bool(getattr(args, "json", False))
    try:
        if getattr(args, "coldkey", False):
            return _run_coldkey(args, command=command, as_json=as_json)
        found = _session_token(args)
        if found is None:
            return 1
        token, hotkey = found
        network = resolve_network(args.network)
        with ApiClient(base_url=network.api_url) as client:
            if command == "status":
                current = client.get_ditto_link(token=token)
                _print_link(current.link, as_json=as_json)
                if not as_json and current.coldkey_link is not None:
                    _print_link(
                        current.coldkey_link, as_json=False, subject_label="coldkey"
                    )
                if not current.enabled and current.link is None:
                    print(
                        "Ditto account linking is not enabled on this deployment",
                        file=sys.stderr,
                    )
                return 0
            if command == "unlink":
                client.delete_ditto_link(token=token)
                print(f"unlinked the Ditto account from {hotkey}")
                return 0
            enable_payments = bool(getattr(args, "enable_payments", False))
            started = client.start_ditto_link(
                token=token,
                body=MinerDittoLinkStartRequest(
                    client="cli", enable_payments=enable_payments
                ),
            )
            output = sys.stderr if as_json else sys.stdout
            print(f"Sign in with Ditto to link {hotkey}:", file=output)
            print(started.authorize_url, file=output)
            if not args.no_browser:
                with contextlib.suppress(Exception):
                    webbrowser.open(started.authorize_url, new=2)
            deadline = time.monotonic() + max(
                5, min(args.wait_seconds, started.expires_in)
            )
            told_accept = False
            while time.monotonic() < deadline:
                attempt = client.get_ditto_link_attempt(
                    token=token, attempt_id=started.attempt_id
                )
                if attempt.status == "identity_verified" and not told_accept:
                    print(
                        "Ditto verified the sign-in. In the browser, approve linking "
                        f"hotkey {hotkey} to your Ditto account, then return here.",
                        file=output,
                    )
                    told_accept = True
                if attempt.status == "authenticated":
                    who = (
                        attempt.ditto_email
                        or attempt.ditto_user_id
                        or "unknown account"
                    )
                    if not _confirm_pairing(
                        subject_label="hotkey",
                        address=hotkey,
                        who=who,
                        credits_spend_enabled=attempt.credits_spend_enabled,
                        skip=args.yes,
                        as_json=as_json,
                    ):
                        print(
                            "not linked (the sign-in expires on its own)",
                            file=sys.stderr,
                        )
                        return 1
                    attempt = client.confirm_ditto_link(
                        token=token, attempt_id=started.attempt_id
                    )
                if attempt.status == "linked":
                    _print_link(attempt.link, as_json=as_json)
                    if attempt.github_proof_attempt_id is not None:
                        _finish_github_proof(
                            client,
                            args,
                            token=token,
                            hotkey=hotkey,
                            attempt_id=attempt.github_proof_attempt_id,
                        )
                    return 0
                if attempt.status in ("failed", "expired"):
                    print(
                        f"link {attempt.status}: {attempt.error or 'no detail'}",
                        file=sys.stderr,
                    )
                    return 1
                time.sleep(POLL_SECONDS)
            print("timed out waiting for the browser sign-in", file=sys.stderr)
            return 1
    except LoginRequiredError as exc:
        print(f"{exc} — run `ditto login` again", file=sys.stderr)
        return 1
    except ApiResponseError as exc:
        print(str(exc), file=sys.stderr)
        return 1
