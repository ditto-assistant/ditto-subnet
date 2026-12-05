"""``ditto seed-billing``: inspect and cap miner-billed POST /seed spend (SN-508).

Subcommands:

- ``seed-billing`` / ``seed-billing status``: show mode, caps, spend, and recent runs
- ``seed-billing set``: set per-run cap ($0 pauses) and optional 24h daily cap
"""

from __future__ import annotations

import argparse
import json
import math
import sys

from ditto.api_models.miner_seed_billing import (
    MinerSeedBillingResponse,
    MinerSeedBillingUpdateRequest,
)
from ditto.miner_cli.api_client import ApiClient
from ditto.miner_cli.errors import ApiResponseError, LoginRequiredError
from ditto.miner_cli.network import resolve_network
from ditto.miner_cli.preferences import load_miner_session


def add_subparser(
    subparsers: argparse._SubParsersAction,
    *,
    parents: list[argparse.ArgumentParser] | None = None,
) -> argparse.ArgumentParser:
    parser = subparsers.add_parser(
        "seed-billing",
        help="View POST /seed costs and configure per-run / daily spend caps.",
        description=(
            "Inspect miner-billed POST /seed eligibility, per-run costs across "
            "initial quorum, continual retests, and generator/dueling rounds, "
            "and set per-run ($0 pauses paid seeding) or rolling 24h daily caps."
        ),
        parents=parents or [],
    )
    parser.set_defaults(func=run, seed_billing_command="status")
    parser.add_argument("--json", action="store_true", help="Print the result as JSON.")
    subs = parser.add_subparsers(dest="seed_billing_command")

    status = subs.add_parser(
        "status",
        help="Show POST /seed billing posture, caps, 24h/30d spend, and recent runs.",
        parents=parents or [],
    )
    status.set_defaults(func=run, seed_billing_command="status")
    status.add_argument("--json", action="store_true", help="Print the result as JSON.")

    setter = subs.add_parser(
        "set",
        help="Set per-run and optional 24h daily POST /seed spend caps (in USD).",
        parents=parents or [],
    )
    setter.set_defaults(func=run, seed_billing_command="set")
    setter.add_argument(
        "--per-run-cap",
        type=float,
        default=None,
        help="Per-run POST /seed cap in USD (e.g. 0.50; 0 pauses paid seeding).",
    )
    setter.add_argument(
        "--daily-cap",
        type=float,
        default=None,
        help="Optional rolling 24h daily cap in USD across all hotkeys/retests.",
    )
    setter.add_argument(
        "--clear-daily-cap",
        action="store_true",
        help="Remove the rolling 24h daily cap (keep per-run cap and account balance).",
    )
    setter.add_argument("--json", action="store_true", help="Print the result as JSON.")
    return parser


def _format_usd(microusd: int) -> str:
    usd = microusd / 1_000_000
    return f"${usd:.2f}" if (usd >= 0.01 or usd == 0) else f"${usd:.4f}"


def _usd_to_microusd(value: float, *, flag: str) -> int:
    if not math.isfinite(value) or value < 0:
        raise ValueError(f"{flag} must be a non-negative number")
    return round(value * 1_000_000)


def _session_token(args: argparse.Namespace) -> str | None:
    network = resolve_network(args.network).name
    saved = load_miner_session(network=network)
    if saved is None:
        print(
            "not signed in: run `ditto login` first",
            file=sys.stderr,
        )
        return None
    return str(saved["token"])


def _print_status(data: MinerSeedBillingResponse, *, as_json: bool) -> None:
    if as_json:
        print(json.dumps(data.model_dump(mode="json"), indent=2, sort_keys=True))
        return
    mode_label = (
        "miner Ditto credits"
        if data.billing_mode == "miner_ditto_balance"
        else "platform-funded"
    )
    print(f"POST /seed billing mode: {mode_label}")
    print(
        f"Model: {data.seed_model or 'disabled'} "
        f"(platform max {_format_usd(data.platform_max_per_run_cap_microusd)}/run)"
    )
    if data.linked:
        who = data.ditto_email or data.ditto_user_id
        consent = (
            "credits:spend enabled"
            if data.credits_spend_enabled
            else "credits:spend NOT enabled"
        )
        print(f"Ditto link: {who} (via {data.link_source}, {consent})")
    else:
        print(
            "Ditto link: none (paid POST /seed LLM is $0/disabled; "
            "normal mining unaffected)"
        )
    if data.balance_paused:
        print(
            "WARNING: paid seeding paused after HTTP 402 (Ditto balance exhausted). "
            "Top up your Ditto credits to resume paid POST /seed runs."
        )
    if not data.paid_seeding_eligible and data.ineligible_reason:
        print(f"Status: paid seeding inactive ({data.ineligible_reason})")
    daily_str = (
        _format_usd(data.daily_cap_microusd)
        if data.daily_cap_microusd is not None
        else "none"
    )
    print(
        f"Caps: per-run {_format_usd(data.per_run_cap_microusd)} | "
        f"rolling 24h daily {daily_str}"
    )
    print(
        f"Spend: 24h {_format_usd(data.spent_24h_microusd)} ({data.runs_24h} runs) | "
        f"30d {_format_usd(data.spent_30d_microusd)} ({data.runs_30d} runs)"
    )
    print(f"Note: {data.ongoing_spend_notice}")
    if data.recent_runs:
        print("Recent POST /seed runs:")
        for r in data.recent_runs[:10]:
            label = r.agent_name or str(r.agent_id)
            flag = " [402 balance exhausted]" if r.balance_exhausted else ""
            print(
                f"  - {label} | {r.run_kind} | {r.seed_requests} req | "
                f"{_format_usd(r.seed_cost_microusd)} / "
                f"{_format_usd(r.seed_cost_ceiling_microusd)}{flag}"
            )


def run(args: argparse.Namespace) -> int:
    command = getattr(args, "seed_billing_command", "status") or "status"
    as_json = bool(getattr(args, "json", False))
    token = _session_token(args)
    if token is None:
        return 1
    network = resolve_network(args.network)
    try:
        with ApiClient(base_url=network.api_url) as client:
            if command == "status":
                data = client.get_seed_billing(token=token)
                _print_status(data, as_json=as_json)
                return 0
            if command == "set":
                per_run_arg = getattr(args, "per_run_cap", None)
                daily_arg = getattr(args, "daily_cap", None)
                clear_daily = bool(getattr(args, "clear_daily_cap", False))
                if daily_arg is not None and clear_daily:
                    print(
                        "cannot combine --daily-cap with --clear-daily-cap",
                        file=sys.stderr,
                    )
                    return 2
                if per_run_arg is None and daily_arg is None and not clear_daily:
                    print(
                        "specify --per-run-cap, --daily-cap, or --clear-daily-cap",
                        file=sys.stderr,
                    )
                    return 2
                current = client.get_seed_billing(token=token)
                try:
                    per_run_microusd = (
                        _usd_to_microusd(per_run_arg, flag="--per-run-cap")
                        if per_run_arg is not None
                        else current.per_run_cap_microusd
                    )
                    if clear_daily:
                        daily_microusd = None
                    elif daily_arg is not None:
                        daily_microusd = _usd_to_microusd(daily_arg, flag="--daily-cap")
                    else:
                        daily_microusd = current.daily_cap_microusd
                except ValueError as exc:
                    print(str(exc), file=sys.stderr)
                    return 2
                updated = client.update_seed_billing(
                    token=token,
                    body=MinerSeedBillingUpdateRequest(
                        per_run_cap_microusd=per_run_microusd,
                        daily_cap_microusd=daily_microusd,
                    ),
                )
                _print_status(updated, as_json=as_json)
                return 0
    except LoginRequiredError as exc:
        print(f"{exc} — run `ditto login` again", file=sys.stderr)
        return 1
    except ApiResponseError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 1
