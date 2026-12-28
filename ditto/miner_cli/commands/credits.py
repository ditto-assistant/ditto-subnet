"""``ditto credits``: show the free uploads this wallet can use.

Signs one request with the hotkey. Sends no TAO and uses no credit.

Exit codes: 0 when Platform answered (with or without credits), 1 otherwise.
"""

from __future__ import annotations

import argparse
import sys

from ditto.miner_cli.api_client import ApiClient
from ditto.miner_cli.network import resolve_network
from ditto.miner_cli.upload_credits import describe_credits, fetch_upload_credits
from ditto.miner_cli.wallet import add_wallet_flags, load_wallet, resolve_wallet_names


def add_subparser(
    subparsers: argparse._SubParsersAction,
    *,
    parents: list[argparse.ArgumentParser] | None = None,
) -> argparse.ArgumentParser:
    """Register the ``credits`` subparser."""
    parser = subparsers.add_parser(
        "credits",
        help="Show your free upload credits.",
        description=(
            "Show the free upload credits of the coldkey that owns this hotkey, and "
            "when they expire. `ditto upload` uses them for you. Signs one request; "
            "sends no TAO."
        ),
        parents=parents or [],
    )
    add_wallet_flags(parser)
    parser.set_defaults(func=run)
    return parser


def run(args: argparse.Namespace) -> int:
    network = resolve_network(args.network)
    coldkey_name, hotkey_name = resolve_wallet_names(
        coldkey_name=args.coldkey_name,
        hotkey_name=args.hotkey_name,
        interactive=sys.stdin.isatty(),
    )
    handle, live_wallet = load_wallet(
        coldkey_name=coldkey_name, hotkey_name=hotkey_name
    )
    with ApiClient(base_url=network.api_url) as client:
        response = fetch_upload_credits(client, handle=handle, live_wallet=live_wallet)
    print(describe_credits(response))
    return 0
