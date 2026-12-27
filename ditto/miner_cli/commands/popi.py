"""``ditto popi``: inspect SN118 Proof of Product Improvement (PoPI / PoBI).

Read-only public observability commands backed by ``/api/v1/public/popi/*``:

* ``leaderboard [--limit N] [--json]``: dynamic burn summary, 4-bucket
  utilization, and ranked time-tapered miner weights.
* ``capabilities [--track agent|generator|mac_runner_security] [--json]``:
  Public Shipped-Capabilities Catalog ("Already Shipped" map) and Mac Runner
  Security & Pentest rubric.
* ``receipts [--track agent|generator|mac_runner_security] [--json]``: active
  receipts with the measured-impact label and any impact override.
* ``status <submission_id> [--json]``: Stage-1 Researchability Gate result,
  Multi-Model Council verdict, structured rejection code, disclosure metadata,
  and cited blog link.
"""

from __future__ import annotations

import argparse
import json
from typing import Any

from ditto.miner_cli.api_client import ApiClient
from ditto.miner_cli.errors import MinerCliError
from ditto.miner_cli.formatting import (
    format_int,
    format_score,
    format_table,
    short_id,
    short_ts,
)
from ditto.miner_cli.network import resolve_network

_BUCKET_ORDER: tuple[tuple[str, str], ...] = (
    ("agent_popi", "Agent PoPI"),
    ("generator_pobi", "Generator PoBI"),
    ("security_popi", "Mac Runner Security"),
    ("gate_slice", "Researchability Gate"),
)

_TRACK_LABELS: dict[str, str] = {
    "agent": "Agent PoPI",
    "generator": "Generator PoBI",
    "mac_runner_security": "Mac Runner Security & Pentest",
}

_SECURITY_RUBRIC_SUMMARY: tuple[tuple[str, str, str], ...] = (
    (
        "T1 (1 credit)",
        "Low/Medium",
        (
            "Hardening PR or defense-in-depth fix in "
            "ditto-assistant/mac-runner (with regression test)."
        ),
    ),
    (
        "T2 (3 credits)",
        "High",
        (
            "High-severity vuln + PoC/fix (sidecar auth/CSRF bypass, "
            "pf leak, host-integrity spoof, 2-VM cap race)."
        ),
    ),
    (
        "T3 (8 credits)",
        "Critical",
        (
            "Critical Tier 2 bypass / VM isolation escape / host-renter "
            "memory boundary break + reproducible PoC + fix."
        ),
    ),
)


def add_subparser(
    subparsers: argparse._SubParsersAction,
    *,
    parents: list[argparse.ArgumentParser] | None = None,
) -> argparse.ArgumentParser:
    sub_parents = parents or []
    parser = subparsers.add_parser(
        "popi",
        help=(
            "Inspect SN118 PoPI leaderboard, shipped capabilities, and "
            "submission verdicts."
        ),
        description=(
            "Read-only observability for SN118 Proof of Product Improvement "
            "(PoPI / PoBI): dynamic burn, shipped capabilities catalog, and "
            "per-submission gate/council evaluations."
        ),
        parents=sub_parents,
    )
    subs = parser.add_subparsers(dest="popi_command", required=True)

    leaderboard = subs.add_parser(
        "leaderboard",
        help="Show PoPI mode, dynamic burn, bucket utilization, and ranked miners.",
        parents=sub_parents,
    )
    leaderboard.add_argument(
        "--limit",
        type=int,
        default=25,
        help="Maximum ranked miners to display (1-200, default: 25).",
    )
    leaderboard.add_argument(
        "--json",
        action="store_true",
        help="Emit the raw JSON response.",
    )
    leaderboard.set_defaults(func=run)

    capabilities = subs.add_parser(
        "capabilities",
        help="List the Public Shipped-Capabilities Catalog ('Already Shipped' map).",
        parents=sub_parents,
    )
    capabilities.add_argument(
        "--track",
        choices=("agent", "generator", "mac_runner_security"),
        default=None,
        help=(
            "Filter shipped capabilities by track "
            "(agent, generator, or mac_runner_security)."
        ),
    )
    capabilities.add_argument(
        "--limit",
        type=int,
        default=100,
        help="Maximum capabilities to fetch (1-200, default: 100).",
    )
    capabilities.add_argument(
        "--json",
        action="store_true",
        help="Emit the raw JSON response.",
    )
    capabilities.set_defaults(func=run)

    receipts = subs.add_parser(
        "receipts",
        help="List active receipts with their measured-impact label.",
        parents=sub_parents,
    )
    receipts.add_argument(
        "--track",
        choices=("agent", "generator", "mac_runner_security"),
        default=None,
        help="Filter receipts by track (agent, generator, or mac_runner_security).",
    )
    receipts.add_argument(
        "--limit",
        type=int,
        default=100,
        help="Maximum receipts to fetch (1-200, default: 100).",
    )
    receipts.add_argument(
        "--json",
        action="store_true",
        help="Emit the raw JSON response.",
    )
    receipts.set_defaults(func=run)

    status = subs.add_parser(
        "status",
        help=(
            "Inspect Stage-1 gate status, council verdict, or rejection code "
            "for a submission."
        ),
        parents=sub_parents,
    )
    status.add_argument(
        "submission_id",
        help="Submission ID to inspect.",
    )
    status.add_argument(
        "--json",
        action="store_true",
        help="Emit the raw JSON response.",
    )
    status.set_defaults(func=run)

    return parser


def _fmt_pct(value: object) -> str:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return f"{float(value) * 100:.1f}%"
    return "-"


def _fmt_bps_pct(bps: object) -> str:
    if isinstance(bps, (int, float)) and not isinstance(bps, bool):
        return f"{float(bps) / 100:.1f}%"
    return "-"


def _fmt_num(value: object) -> str:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        num = float(value)
        return f"{num:g}"
    return "-"


def _bounded_limit(raw: int) -> int:
    return max(1, min(200, int(raw)))


def _run_leaderboard(args: argparse.Namespace) -> int:
    network = resolve_network(args.network)
    limit = _bounded_limit(args.limit)
    with ApiClient(base_url=network.api_url) as client:
        data = client.get_popi_leaderboard(limit=limit)
    if args.json:
        print(json.dumps(data, indent=2))
        return 0

    mode = str(data.get("mode") or "unknown")
    burn_bps = data.get("effective_burn_bps")
    print(
        f"PoPI Leaderboard: mode={mode}, "
        f"effective_burn={_fmt_bps_pct(burn_bps)} ({format_int(burn_bps)} bps), "
        f"active_receipts={format_int(data.get('total_active_receipts'))}, "
        f"capabilities={format_int(data.get('total_capabilities'))}, "
        f"as_of={short_ts(data.get('as_of'))}"
    )
    if mode == "off":
        print(
            "Note: PoPI is currently in preview / migration prep (mode=off); "
            "emissions are not yet routed through PoPI."
        )

    shares: dict[str, Any] = data.get("bucket_shares_bps") or {}
    utilization: dict[str, Any] = data.get("bucket_utilization") or {}
    bucket_rows: list[list[str]] = []
    for key, label in _BUCKET_ORDER:
        u = utilization.get(key) or {}
        load_str = (
            f"{_fmt_num(u.get('active_load'))}/{_fmt_num(u.get('target'))}"
            if u
            else "-"
        )
        bucket_rows.append(
            [
                label,
                _fmt_bps_pct(shares.get(key)),
                load_str,
                _fmt_pct(u.get("utilization")),
                _fmt_bps_pct(u.get("paid_bps")),
                _fmt_bps_pct(u.get("burned_bps")),
            ]
        )
    print("")
    print(
        format_table(
            ["BUCKET", "POOL", "LOAD/TARGET", "UTIL", "PAID", "BURNED"],
            bucket_rows,
        )
    )

    entries: list[dict[str, Any]] = data.get("entries") or []
    print("")
    if not entries:
        print("(no active PoPI entries)")
        return 0

    rows: list[list[str]] = []
    for idx, entry in enumerate(entries, start=1):
        hotkey = str(entry.get("miner_hotkey") or "-")
        hotkey_short = f"{hotkey[:8]}...{hotkey[-6:]}" if len(hotkey) > 18 else hotkey
        sec_count = entry.get("active_security_receipts") or 0
        sec_part = f"{format_int(sec_count)}S/" if sec_count else ""
        receipts = (
            f"{format_int(entry.get('active_agent_receipts'))}A/"
            f"{format_int(entry.get('active_generator_receipts'))}G/"
            f"{sec_part}"
            f"{format_int(entry.get('gate_slice_submissions'))}gate"
        )
        rows.append(
            [
                str(idx),
                hotkey_short,
                _fmt_pct(entry.get("total_weight")),
                _fmt_pct(entry.get("agent_popi_weight")),
                _fmt_pct(entry.get("generator_pobi_weight")),
                _fmt_pct(entry.get("security_popi_weight")),
                _fmt_pct(entry.get("gate_slice_weight")),
                receipts,
            ]
        )
    print(
        format_table(
            ["RANK", "HOTKEY", "SHARE", "AGENT", "GEN", "SEC", "GATE", "RECEIPTS"],
            rows,
        )
    )
    return 0


def _run_capabilities(args: argparse.Namespace) -> int:
    network = resolve_network(args.network)
    limit = _bounded_limit(args.limit)
    with ApiClient(base_url=network.api_url) as client:
        data = client.get_popi_capabilities(track=args.track, limit=limit)
    if args.json:
        print(json.dumps(data, indent=2))
        return 0

    items: list[dict[str, Any]] = data.get("items") or []
    count = data.get("count", len(items))
    track_note = f" (track={args.track})" if args.track else ""
    print(f"PoPI Capabilities{track_note}: {format_int(count)} total")
    if args.track in (None, "mac_runner_security"):
        print("")
        print(
            "Mac Runner Security & Pentest Track (mac_runner_security) — "
            "target: ditto-assistant/mac-runner | "
            "channel: private_advisory_or_encrypted_submission (PoC required)"
        )
        print(
            format_table(
                ["TIER", "SEVERITY", "RUBRIC"],
                [[tier, sev, desc] for tier, sev, desc in _SECURITY_RUBRIC_SUMMARY],
            )
        )
        print("")
    if not items:
        print("(no capabilities found)")
        return 0

    rows = [
        [
            str(item.get("track") or "-"),
            str(item.get("slug") or "-"),
            str(item.get("title") or "-"),
            str(item.get("state_label") or "Live"),
            short_ts(item.get("shipped_at")),
            str(item.get("blog_post_url") or "-"),
        ]
        for item in items
    ]
    print(format_table(["TRACK", "SLUG", "TITLE", "STATE", "SHIPPED", "BLOG"], rows))
    return 0


def _run_receipts(args: argparse.Namespace) -> int:
    network = resolve_network(args.network)
    limit = _bounded_limit(args.limit)
    with ApiClient(base_url=network.api_url) as client:
        data = client.get_popi_receipts(track=args.track, limit=limit)
    if args.json:
        print(json.dumps(data, indent=2))
        return 0

    items: list[dict[str, Any]] = data.get("items") or []
    track_note = f" (track={args.track})" if args.track else ""
    print(
        f"PoPI Receipts{track_note}: {format_int(data.get('count', len(items)))} active"
    )
    if not items:
        print("(no active receipts found)")
        return 0
    rows = []
    for item in items:
        # Only agent receipts carry an impact label.
        impact = item.get("impact") or {}
        label = str(impact.get("label") or "-")
        if item.get("impact_override"):
            label += " (override)"
        rows.append(
            [
                str(item.get("track") or "-"),
                str(item.get("feature_slug") or "-"),
                str(item.get("impact_tier") or "-"),
                _fmt_num(item.get("current_effective_credit")),
                label,
                str(item.get("state_label") or "Live"),
                short_ts(item.get("shipped_at")),
            ]
        )
    print(
        format_table(
            ["TRACK", "FEATURE", "TIER", "CREDIT", "IMPACT", "STATE", "SHIPPED"], rows
        )
    )
    for item in items:
        if item.get("impact_override_reason"):
            print(
                f"Override for {item.get('feature_slug')}: "
                f"{item['impact_override_reason']}"
            )
    if any(
        (item.get("impact") or {}).get("outcome") == "not_measured" for item in items
    ):
        print(
            '"Impact not measured" means there is no on/off result yet, or too little '
            "data to tell."
        )
    return 0


def _run_status(args: argparse.Namespace) -> int:
    submission_id = str(args.submission_id).strip()
    if not submission_id:
        raise MinerCliError("submission_id must not be empty")
    network = resolve_network(args.network)
    with ApiClient(base_url=network.api_url) as client:
        data = client.get_popi_evaluations(submission_id=submission_id)
    if args.json:
        print(json.dumps(data, indent=2))
        return 0

    items: list[dict[str, Any]] = data.get("items") or []
    print(f"PoPI Evaluation Status for {submission_id}: {len(items)} record(s)")
    if not items:
        print(f"(no PoPI evaluations found for {submission_id})")
        return 0

    for idx, ev in enumerate(items):
        if idx > 0:
            print("")
        gate = "PASSED" if ev.get("stage1_gate_passed") else "FAILED"
        gate_score = format_score(ev.get("stage1_score"))
        gate_slice = "yes" if ev.get("gate_slice_eligible") else "no"
        council = str(ev.get("council_status") or "-")
        tier = str(ev.get("recommended_tier") or "-")
        raw_track = str(ev.get("track") or "-")
        track_label = (
            f"{raw_track} ({_TRACK_LABELS[raw_track]})"
            if raw_track == "mac_runner_security"
            else raw_track
        )
        print(
            f"- Track: {track_label} | "
            f"Evaluated: {short_ts(ev.get('evaluated_at'))} | "
            f"Source: {short_id(ev.get('source_sha256'))}"
        )
        if raw_track == "mac_runner_security" or ev.get("disclosure_channel"):
            channel = (
                ev.get("disclosure_channel")
                or "private_advisory_or_encrypted_submission"
            )
            repo = ev.get("target_repo") or "ditto-assistant/mac-runner"
            poc_req = "yes" if ev.get("reproducible_poc_required", True) else "no"
            fix_merged = "yes" if ev.get("fix_merged") else "no (private until patched)"
            print(
                f"  Responsible Disclosure: channel={channel}, "
                f"target_repo={repo}, reproducible_poc_required={poc_req}, "
                f"fix_merged={fix_merged}"
            )
            if ev.get("redacted_for_responsible_disclosure"):
                print(
                    "  Note: Technical rationale is withheld until a fix merges "
                    "to prevent 0-day exposure."
                )
        print(
            f"  Stage-1 Gate: {gate} "
            f"(score={gate_score}, gate_slice_eligible={gate_slice})"
        )
        print(f"  Council Verdict: {council} (recommended_tier={tier})")
        if raw_track == "agent" and (council == "accepted" or ev.get("impact")):
            labels = [str(i.get("label") or "-") for i in ev.get("impact") or []]
            print(f"  Impact: {'; '.join(labels) or 'Impact not measured'}")
        for decline in ev.get("not_rewarded") or []:
            print(f"  {decline.get('label')}: {decline.get('public_reason')}")
        if ev.get("rejection_code"):
            print(f"  Rejection Code: {ev['rejection_code']}")
        if ev.get("public_rationale"):
            print(f"  Rationale: {ev['public_rationale']}")
        if ev.get("cited_blog_url"):
            print(f"  Cited Blog: {ev['cited_blog_url']}")
        if ev.get("cited_submission_id"):
            print(f"  Cited Submission: {ev['cited_submission_id']}")

        votes: list[dict[str, Any]] = ev.get("council_votes") or []
        if votes:
            vote_rows = [
                [
                    str(v.get("model_family") or "-"),
                    str(v.get("model_id") or "-"),
                    str(v.get("verdict") or "-"),
                    format_int(v.get("novelty")),
                    format_int(v.get("generalizability")),
                    format_int(v.get("product_fit")),
                    str(v.get("impact_tier") or "-"),
                ]
                for v in votes
            ]
            print("")
            print(
                format_table(
                    ["FAMILY", "MODEL", "VERDICT", "NOV", "GEN", "FIT", "TIER"],
                    vote_rows,
                )
            )
    return 0


def run(args: argparse.Namespace) -> int:
    command = args.popi_command
    if command == "leaderboard":
        return _run_leaderboard(args)
    if command == "capabilities":
        return _run_capabilities(args)
    if command == "receipts":
        return _run_receipts(args)
    if command == "status":
        return _run_status(args)
    raise MinerCliError(f"unknown popi command {command!r}")
