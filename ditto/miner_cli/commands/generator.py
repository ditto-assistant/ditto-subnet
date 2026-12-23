"""``ditto generator``: the DittoBench generator competition.

The counterbalance to the agent competition. A generator miner writes a
CPU-only Go program that turns a seed into a **challenge pack** (a memory
haystack plus cases with deterministic gold answers), rehearses it locally
exactly as the scorer runs it, and uploads its source signed by their hotkey.
The scorer builds the source offline, runs it in a no-network sandbox on fresh
secret seeds, and runs the packs against the top agents; generators earn
credit for cases strong agents split on.

* ``rehearse DIR``: build and run the generator as the scorer does
  (``challenge rehearse``; ``--sandbox docker`` uses the scorer's images).
* ``package DIR``: write the deterministic, vendored source archive.
* ``upload [ARCHIVE | --dir DIR]``: check, pay the upload fee when Platform
  requires one, sign ``ditto-generator-v1``, upload.
* ``status [SUBMISSION_ID]``: inspect one generator or list your hotkey's
  generators, including live challenger queue position and round scores.
* ``queue [SUBMISSION_ID]``: show the live challenger queue order and aging.
* ``rounds [ROUND_INDEX]``: list recent generator rounds or inspect one round.
* ``board``: the generator ledger.

See ``research/dittobench-datagen/docs/generator-competition.md`` and
``miners/dittobench-generator-starter-kit``.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import bittensor

from ditto.miner_cli.api_client import ApiClient
from ditto.miner_cli.commands.upload import _recovery_receipt_from_args
from ditto.miner_cli.confirm import confirm_payment
from ditto.miner_cli.errors import (
    ApiResponseError,
    GeneratorPaymentRejectedError,
    MinerCliError,
)
from ditto.miner_cli.formatting import (
    format_int,
    format_score,
    format_table,
    short_id,
    short_ts,
)
from ditto.miner_cli.models import PaymentReceipt, WalletHandle
from ditto.miner_cli.network import resolve_network
from ditto.miner_cli.payment import preflight_payment_signer, submit_eval_payment
from ditto.miner_cli.preferences import (
    GENERATOR_PAYMENTS_BUCKET,
    clear_pending_payment,
    load_pending_payment,
    save_pending_payment,
)
from ditto.miner_cli.submission_terms import show_submission_terms
from ditto.miner_cli.wallet import add_wallet_flags, load_wallet, resolve_wallet_names

MAX_ARCHIVE_BYTES = 4 << 20
SIGNATURE_DOMAIN = "ditto-generator-v1"
# Local key for a saved generator fee proof (kept apart from agent proofs).
PENDING_PAYMENT_NAME = "generator"
GENERATOR_COMPETITION = "generator"
_DATAGEN_DIR = Path(__file__).resolve().parents[3] / "research" / "dittobench-datagen"


class GeneratorToolError(MinerCliError):
    """The local generator tooling failed or rejected the generator."""


def build_source_payload(
    *, hotkey_ss58: str, source_sha256: str, signature_timestamp: int, nonce: str
) -> bytes:
    """The exact bytes signed for an upload; Platform verifies the same."""
    return (
        f"{SIGNATURE_DOMAIN}:{hotkey_ss58}:{source_sha256}:{signature_timestamp}:{nonce}"
    ).encode("ascii")


def add_subparser(
    subparsers: argparse._SubParsersAction,
    *,
    parents: list[argparse.ArgumentParser] | None = None,
) -> argparse.ArgumentParser:
    sub_parents = parents or []
    parser = subparsers.add_parser(
        "generator",
        help="Generator competition: rehearse, package, upload, and inspect.",
        description=(
            "Submit DittoBench case generators: CPU-only programs scored on "
            "secret seeds by how sharply their cases split the top agents."
        ),
        parents=sub_parents,
    )
    subs = parser.add_subparsers(dest="generator_command", required=True)

    rehearse = subs.add_parser(
        "rehearse",
        help="Build and run a generator exactly as the scorer does.",
        parents=sub_parents,
    )
    rehearse.add_argument("dir", type=Path)
    rehearse.add_argument("--ss58", dest="ss58", help="Hotkey the packs bind to.")
    rehearse.add_argument("--seeds", type=int, default=3)
    rehearse.add_argument(
        "--cases",
        type=int,
        default=80,
        help=(
            "Cases per pack. Platform's cases_per_seed can be raised to 80 "
            "between rounds, and a generator that cannot fill it is rejected, "
            "so rehearse at the cap (the default)."
        ),
    )
    rehearse.add_argument(
        "--sandbox",
        choices=("local", "docker"),
        default="local",
        help="docker runs the scorer's pinned no-network sandbox.",
    )
    rehearse.add_argument("--out-dir", type=Path, help="Write each seed's pack here.")
    _tool_flag(rehearse)
    add_wallet_flags(rehearse, include_yes=True)
    rehearse.set_defaults(func=run)

    package = subs.add_parser(
        "package", help="Write the upload archive.", parents=sub_parents
    )
    package.add_argument("dir", type=Path)
    package.add_argument(
        "-o", "--out", type=Path, default=Path("generator.tar.gz"), dest="out"
    )
    _tool_flag(package)
    package.set_defaults(func=run)

    upload = subs.add_parser(
        "upload",
        help="Check, pay the fee if required, sign, and upload generator source.",
        parents=sub_parents,
    )
    upload.add_argument("archive", type=Path, nargs="?")
    upload.add_argument("--dir", type=Path, help="Package this directory first.")
    upload.add_argument(
        "--name",
        help=(
            "Display name for this generator on dittobench.ai/generators "
            f"(1-{MAX_GENERATOR_NAME_LENGTH} characters). Shown with your miner "
            "profile picture. Unnamed generators show a short submission id."
        ),
    )
    _tool_flag(upload)
    add_wallet_flags(upload, include_yes=True)
    recovery = upload.add_argument_group(
        "payment recovery",
        "Reuse a finalized fee payment after an upload failed or its response "
        "was lost. All three are required together; no new transfer is sent.",
    )
    recovery.add_argument("--payment-block-hash")
    recovery.add_argument("--payment-block-number", type=int)
    recovery.add_argument("--payment-extrinsic-index", type=int)
    upload.set_defaults(func=run)

    status = subs.add_parser(
        "status",
        help="Inspect a generator by ID or list a hotkey's generators.",
        parents=sub_parents,
    )
    status.add_argument(
        "submission_id",
        nargs="?",
        type=UUID,
        default=None,
        help="Optional generator submission UUID to inspect in detail.",
    )
    status.add_argument("--ss58", dest="ss58", help="Hotkey address to list.")
    status.add_argument(
        "--json",
        action="store_true",
        help="Emit raw JSON instead of the human-readable summary.",
    )
    add_wallet_flags(status, include_yes=True)
    status.set_defaults(func=run)

    queue = subs.add_parser(
        "queue",
        help="Show the live generator challenger queue order and aging.",
        parents=sub_parents,
    )
    queue.add_argument(
        "submission_id",
        nargs="?",
        default=None,
        help="Optional submission UUID (or unique hex prefix) to highlight/filter.",
    )
    queue.add_argument(
        "--ss58", dest="ss58", help="Filter the queue to this hotkey address."
    )
    queue.add_argument(
        "--mine",
        action="store_true",
        help="Filter the queue to your configured wallet hotkey.",
    )
    queue.add_argument(
        "--json",
        action="store_true",
        help="Emit raw JSON instead of the human-readable table.",
    )
    add_wallet_flags(queue, include_yes=True)
    queue.set_defaults(func=run)

    rounds = subs.add_parser(
        "rounds",
        help="List recent generator rounds or inspect one round's details.",
        parents=sub_parents,
    )
    rounds.add_argument(
        "round_index",
        nargs="?",
        type=int,
        default=None,
        help="Optional round index to inspect in detail.",
    )
    rounds.add_argument(
        "--limit",
        type=int,
        default=10,
        help="Maximum recent rounds to list (1-50, default 10).",
    )
    rounds.add_argument(
        "--json",
        action="store_true",
        help="Emit raw JSON instead of the human-readable table.",
    )
    rounds.set_defaults(func=run)

    board = subs.add_parser(
        "board", help="Show the generator ledger.", parents=sub_parents
    )
    board.add_argument(
        "--json",
        action="store_true",
        help="Emit raw JSON instead of the human-readable table.",
    )
    board.set_defaults(func=run)
    return parser


def _tool_flag(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--challenge-bin",
        dest="challenge_bin",
        default=os.environ.get("DITTO_CHALLENGE_BIN"),
        help=(
            "Path to the `challenge` tool. Default: `challenge` on PATH, else "
            "`go run ./cmd/challenge` from this checkout."
        ),
    )


def _tool_command(explicit: str | None) -> tuple[list[str], Path | None]:
    if explicit:
        return [explicit], None
    found = shutil.which("challenge")
    if found:
        return [found], None
    if shutil.which("go") and (_DATAGEN_DIR / "cmd" / "challenge").is_dir():
        return ["go", "run", "./cmd/challenge"], _DATAGEN_DIR
    raise GeneratorToolError(
        "no generator tool found: install Go and run from a ditto-subnet "
        "checkout, or pass --challenge-bin /path/to/challenge"
    )


def run_tool(
    args: list[str], *, explicit: str | None, capture: bool = False
) -> subprocess.CompletedProcess[str]:
    """Run the datagen ``challenge`` tool; paths in ``args`` must be absolute."""
    argv, cwd = _tool_command(explicit)
    return subprocess.run(
        [*argv, *args], cwd=cwd, capture_output=capture, text=True, check=False
    )


def inspect_archive(path: Path, *, explicit: str | None) -> dict:
    """Run the contract's archive check and return its identity JSON."""
    proc = run_tool(["inspect", str(path.resolve())], explicit=explicit, capture=True)
    if proc.returncode != 0:
        raise GeneratorToolError(
            f"archive rejected: {(proc.stderr or proc.stdout).strip()[:600]}"
        )
    info = json.loads(proc.stdout)
    if not isinstance(info, dict):
        raise GeneratorToolError("archive check returned a non-object")
    return info


def package_dir(directory: Path, out: Path, *, explicit: str | None) -> None:
    proc = run_tool(
        ["pack", "-dir", str(directory.resolve()), "-out", str(out.resolve())],
        explicit=explicit,
    )
    if proc.returncode != 0:
        raise GeneratorToolError(f"packaging {directory} failed")


def _resolve_hotkey(args: argparse.Namespace) -> str:
    if getattr(args, "ss58", None):
        return str(args.ss58)
    coldkey_name, hotkey_name = resolve_wallet_names(
        coldkey_name=args.coldkey_name,
        hotkey_name=args.hotkey_name,
        interactive=sys.stdin.isatty() and not args.yes,
    )
    handle, _ = load_wallet(coldkey_name=coldkey_name, hotkey_name=hotkey_name)
    return str(handle.hotkey_ss58)


def _pay_fee(
    *,
    args: argparse.Namespace,
    terms: dict[str, Any],
    handle: WalletHandle,
    wallet: bittensor.Wallet,
    coldkey_name: str,
    subtensor_network: str,
) -> PaymentReceipt:
    """Pay the generator competition's quoted fee.

    Each competition has its own price, so the amount comes only from these
    generator terms, never from the agent-upload quote, and terms that name
    another competition are refused before anything is sent. A Platform that
    predates per-competition fees omits ``competition``; its terms are the
    generator's.
    """
    competition = terms.get("competition", GENERATOR_COMPETITION)
    if competition != GENERATOR_COMPETITION:
        raise MinerCliError(
            f"platform quoted the {competition!r} competition's fee for a "
            "generator upload; no payment was sent"
        )
    amount_rao = terms.get("payment_amount_rao")
    send_address = terms.get("payment_send_address")
    if (
        not isinstance(amount_rao, int)
        or isinstance(amount_rao, bool)
        or amount_rao <= 0
        or not isinstance(send_address, str)
    ):
        raise MinerCliError("platform requires a fee but did not quote one")
    source = terms.get("payment_amount_source")
    purpose = "generator competition upload fee" + (
        " (generator price)"
        if source == "override"
        else " (default submission fee)"
        if source == "default"
        else ""
    )
    hotkey_ss58 = handle.hotkey_ss58
    chain_endpoint = getattr(args, "chain_endpoint", None) or None
    preflight_payment_signer(
        live_wallet=wallet,
        hotkey_ss58=hotkey_ss58,
        subtensor_network=subtensor_network,
        chain_endpoint=chain_endpoint,
    )
    confirm_payment(
        amount_rao=amount_rao,
        dest_address=send_address,
        hotkey_ss58=hotkey_ss58,
        coldkey_name=coldkey_name,
        skip=args.yes,
        purpose=purpose,
    )
    print(f"submitting payment on subtensor={subtensor_network}...", file=sys.stderr)
    receipt = submit_eval_payment(
        live_wallet=wallet,
        subtensor_network=subtensor_network,
        amount_rao=amount_rao,
        dest_address=send_address,
        chain_endpoint=chain_endpoint,
    )
    print(
        # The whole proof, so the recovery flags can be rebuilt from this line
        # alone even if saving it locally fails and the process then dies.
        f"payment finalised: block_hash={receipt.block_hash} "
        f"block={receipt.block_number} ext_idx={receipt.extrinsic_index}",
        file=sys.stderr,
    )
    return receipt


def _recovery_flags(receipt: PaymentReceipt) -> str:
    return (
        f"--payment-block-hash {receipt.block_hash} "
        f"--payment-block-number {receipt.block_number} "
        f"--payment-extrinsic-index {receipt.extrinsic_index}"
    )


def _recovery_hint(receipt: PaymentReceipt) -> str:
    return (
        "\nupload could not be confirmed after payment. The fee is not spent "
        "until an upload is accepted. Within 24 hours, rerunning upload with the "
        "same archive reuses the saved proof; for another archive, or if the "
        "saved proof is gone, rerun with:\n"
        f"  {_recovery_flags(receipt)}\n"
        "and no new transfer is sent."
    )


MAX_GENERATOR_NAME_LENGTH = 64
# Platform refuses these too (``normalize_generator_name``): control, format,
# surrogate, private-use and unassigned code points, and line separators.
_FORBIDDEN_NAME_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"})


def normalize_generator_name(value: str) -> str:
    """The name Platform will store, or :class:`MinerCliError` before paying."""
    name = unicodedata.normalize("NFC", value).strip()
    if not 1 <= len(name) <= MAX_GENERATOR_NAME_LENGTH:
        raise MinerCliError(
            f"--name must be 1-{MAX_GENERATOR_NAME_LENGTH} characters after trimming"
        )
    if any(unicodedata.category(char) in _FORBIDDEN_NAME_CATEGORIES for char in name):
        raise MinerCliError("--name contains a control or invisible character")
    return name


def _upload(args: argparse.Namespace, archive: Path) -> int:
    raw_name = getattr(args, "name", None)
    name = None if raw_name is None else normalize_generator_name(raw_name)
    recovery = _recovery_receipt_from_args(args)
    with archive.open("rb") as source:
        raw = source.read(MAX_ARCHIVE_BYTES + 1)
    if not raw or len(raw) > MAX_ARCHIVE_BYTES:
        raise GeneratorToolError(f"source archive must be 1..{MAX_ARCHIVE_BYTES} bytes")
    info = inspect_archive(archive, explicit=args.challenge_bin)
    digest = hashlib.sha256(raw).hexdigest()
    if info.get("sha256") != digest:
        raise GeneratorToolError("archive check reported a different digest")
    coldkey_name, hotkey_name = resolve_wallet_names(
        coldkey_name=args.coldkey_name,
        hotkey_name=args.hotkey_name,
        interactive=sys.stdin.isatty() and not args.yes,
    )
    handle, wallet = load_wallet(coldkey_name=coldkey_name, hotkey_name=hotkey_name)
    network = resolve_network(args.network)
    pending = {
        "network": network.name,
        "hotkey": handle.hotkey_ss58,
        "name": PENDING_PAYMENT_NAME,
        "sha256": digest,
        "bucket": GENERATOR_PAYMENTS_BUCKET,
    }
    with ApiClient(base_url=network.api_url) as client:
        # The deliverable and the generator competition's own fee, shown
        # before anything is paid. Informational; Platform enforces it.
        show_submission_terms(client, GENERATOR_COMPETITION)
        receipt = recovery
        if receipt is None:
            # A finalized fee saved by an earlier attempt at this exact archive
            # is reused instead of paying again (a lost response returns the
            # submission that proof already funded).
            receipt = load_pending_payment(**pending)
            if receipt is not None:
                print(
                    "found a saved finalized payment for this exact archive; "
                    "no new transfer will be sent",
                    file=sys.stderr,
                )
        if receipt is None:
            # Read the terms before paying anything. An older Platform has no
            # terms endpoint and never charges for generator uploads.
            terms = client.get_generator_upload_terms(
                hotkey=handle.hotkey_ss58, source_sha256=digest, name=name
            )
            if terms is not None:
                blockers = terms.get("blockers") or []
                if blockers:
                    raise MinerCliError(
                        "platform would refuse this upload"
                        + (
                            " (no payment was sent)"
                            if terms.get("payment_required")
                            else ""
                        )
                        + ": "
                        + "; ".join(str(b) for b in blockers)
                    )
                if terms.get("payment_required"):
                    receipt = _pay_fee(
                        args=args,
                        terms=terms,
                        handle=handle,
                        wallet=wallet,
                        coldkey_name=coldkey_name,
                        subtensor_network=network.subtensor_network,
                    )
                    # Saved before any upload attempt, so a crash or a lost
                    # response never strands the proof.
                    if not save_pending_payment(**pending, payment=receipt):
                        print(
                            "warning: could not save the finalized payment proof "
                            "locally; keep the printed proof if upload fails",
                            file=sys.stderr,
                        )
        nonce = str(uuid4())
        timestamp = int(time.time())
        signature = wallet.hotkey.sign(
            build_source_payload(
                hotkey_ss58=handle.hotkey_ss58,
                source_sha256=digest,
                signature_timestamp=timestamp,
                nonce=nonce,
            )
        ).hex()
        body: dict[str, object] = {
            "hotkey": handle.hotkey_ss58,
            "source_sha256": digest,
            "source_base64": base64.b64encode(raw).decode("ascii"),
            "signature": signature,
            "signature_timestamp": timestamp,
            "signature_nonce": nonce,
        }
        if name is not None:
            body["name"] = name
        if receipt is not None:
            body.update(
                payment_block_hash=receipt.block_hash,
                payment_block_number=receipt.block_number,
                payment_extrinsic_index=receipt.extrinsic_index,
            )
        try:
            result = client.post_generator_submission(body)
            submission_id = result["submission_id"]
            status = result["status"]
            source_sha256 = result["source_sha256"]
        except GeneratorPaymentRejectedError:
            # This proof can never fund the upload. Forget the saved copy so a
            # rerun reads current terms and pays again instead of resending it.
            if receipt is not None and recovery is None:
                clear_pending_payment(**pending, payment=receipt)
                print(
                    "\nplatform refused the payment proof; it was removed from "
                    "local storage. Rerunning upload reads the current fee and "
                    "asks before paying again.",
                    file=sys.stderr,
                )
            raise
        except BaseException:
            # Any other failure after paying (transport, server error, a
            # malformed response, an interrupt) keeps the proof for a retry.
            if receipt is not None:
                print(_recovery_hint(receipt), file=sys.stderr)
            raise
    print(submission_id)
    superseded = result.get("superseded") or []
    stored_name = result.get("name")
    if name is not None and stored_name is None:
        # A Platform without generator names accepted the upload unnamed.
        print(
            "note: this Platform does not store generator names yet; the "
            "generator was uploaded unnamed",
            file=sys.stderr,
        )
    print(
        (f"generator {stored_name!r} " if stored_name else "generator ")
        + f"{status}: {info.get('files')} files, module "
        f"{info.get('module')}, sha256 {source_sha256}"
        + (
            f"; superseded {len(superseded)} earlier generator(s)" if superseded else ""
        ),
        file=sys.stderr,
    )
    # This archive is uploaded, so nothing saved for it is needed any more.
    # A different saved proof (recovery flags used another one) may be unspent:
    # say so instead of dropping it silently.
    saved = load_pending_payment(**pending)
    if saved is not None:
        clear_pending_payment(**pending, payment=saved)
        if saved != receipt:
            print(
                "note: removed a different saved payment proof for this archive. "
                "It may be unspent; within 24 hours of payment you can use it for "
                "another archive with:\n  " + _recovery_flags(saved),
                file=sys.stderr,
            )
    return 0


def _label(entry: dict[str, Any]) -> str:
    name = entry.get("name")
    version = entry.get("version")
    if isinstance(name, str) and name:
        return f"{name} v{version}" if isinstance(version, int) else name
    return short_id(entry.get("submission_id"))


def _format_queue_badge(entry: dict[str, Any], waiting_count: int) -> str:
    if entry.get("in_flight_round") is not None:
        return f"in_flight (R{entry['in_flight_round']})"
    pos = entry.get("queue_position")
    status = entry.get("status", "waiting")
    if pos is not None:
        return f"#{pos}/{waiting_count} ({status})"
    return str(status)


def _best_effort_queue_index(
    client: ApiClient,
) -> tuple[dict[str, dict[str, Any]], int] | None:
    """Fetch the live challenger queue; return ``None`` on an older Platform (404)."""
    try:
        queue = client.get_generator_queue()
    except ApiResponseError as err:
        if "HTTP 404" not in str(err):
            raise
        return None
    entries = queue.get("entries") or []
    waiting_count = int(queue.get("waiting_count") or 0)
    by_id = {
        str(entry["submission_id"]): entry
        for entry in entries
        if isinstance(entry, dict) and entry.get("submission_id")
    }
    return by_id, waiting_count


def _format_schedule_line(schedule: dict[str, Any]) -> str:
    parts = [f"mode={schedule.get('mode', '?')}"]
    if schedule.get("current_round") is not None:
        parts.append(f"current_round={schedule['current_round']}")
    if schedule.get("epochs_per_round") is not None:
        parts.append(f"epochs_per_round={schedule['epochs_per_round']}")
    if schedule.get("next_round_epoch") is not None:
        parts.append(f"next_round_epoch={schedule['next_round_epoch']}")
    return ", ".join(parts)


def _run_board(args: argparse.Namespace) -> int:
    network = resolve_network(args.network)
    with ApiClient(base_url=network.api_url) as client:
        data = client.get_generator_board()
    if args.json:
        print(json.dumps(data, indent=2))
        return 0
    entries = data.get("entries") or []
    print(
        f"Generator board: mode={data.get('mode', '?')}, "
        f"window={data.get('window_days', '?')}d, entries={len(entries)}"
    )
    if not entries:
        print("(no scored generators in the current window)")
        return 0
    rows = []
    for idx, entry in enumerate(entries, start=1):
        rows.append(
            [
                str(idx),
                short_id(entry.get("submission_id")),
                _label(entry),
                format_score(entry.get("score")),
                format_int(entry.get("discriminating_cases")),
                format_int(entry.get("rounds_in_window")),
                "yes" if entry.get("weight_eligible") else "no",
                str(entry.get("miner_hotkey") or "-")[:12],
            ]
        )
    print(
        format_table(
            [
                "RANK",
                "SUBMISSION",
                "NAME",
                "SCORE",
                "DISC",
                "ROUNDS",
                "ELIGIBLE",
                "HOTKEY",
            ],
            rows,
        )
    )
    return 0


def _run_queue(args: argparse.Namespace) -> int:
    network = resolve_network(args.network)
    hotkey_filter: str | None = None
    if args.mine:
        hotkey_filter = _resolve_hotkey(args)
    elif args.ss58:
        hotkey_filter = str(args.ss58)
    sub_filter = args.submission_id.strip().lower() if args.submission_id else None

    with ApiClient(base_url=network.api_url) as client:
        data = client.get_generator_queue()
        entries: list[dict[str, Any]] = list(data.get("entries") or [])
        filtered = entries
        if hotkey_filter is not None:
            filtered = [
                e for e in filtered if str(e.get("miner_hotkey") or "") == hotkey_filter
            ]
        if sub_filter is not None:
            filtered = [
                e
                for e in filtered
                if str(e.get("submission_id") or "").lower().startswith(sub_filter)
            ]

        if args.json:
            payload = (
                data
                if hotkey_filter is None and sub_filter is None
                else {**data, "entries": filtered}
            )
            print(json.dumps(payload, indent=2))
            return 0

        waiting_count = int(data.get("waiting_count") or 0)
        in_flight_count = int(data.get("in_flight_count") or 0)
        awaiting = int(data.get("awaiting_qualification") or 0)
        schedule = data.get("schedule") or {}
        print(
            f"Challenger queue: {waiting_count} waiting, {in_flight_count} in flight, "
            f"{awaiting} awaiting qualification"
        )
        print(
            f"Schedule: {_format_schedule_line(schedule)}, "
            f"challenger_columns={data.get('challenger_columns', '?')}, "
            f"aging=1 step/{data.get('aging_interval_hours', '?')}h"
        )
        if data.get("rounds_paused_reason"):
            print(
                f"Rounds paused ({data['rounds_paused_reason']}): no new round is "
                "scheduled, so there is no wait estimate."
            )

        if (hotkey_filter is not None or sub_filter is not None) and filtered:
            for entry in filtered:
                sid = entry.get("submission_id")
                lbl = _label(entry)
                if entry.get("in_flight_round") is not None:
                    print(
                        f"Match: {sid} ({lbl}) — in_flight in Round "
                        f"{entry['in_flight_round']}"
                    )
                elif entry.get("queue_position") is None:
                    print(
                        f"Match: {sid} ({lbl}) — status={entry.get('status')} "
                        f"(family_pos={format_int(entry.get('family_position'))}, "
                        f"age_steps={format_int(entry.get('age_steps'))}, "
                        f"qualified={short_ts(entry.get('qualified_at'))})"
                    )
                else:
                    print(
                        f"Match: {sid} ({lbl}) — #{entry.get('queue_position')} of "
                        f"{waiting_count} waiting (status={entry.get('status')}, "
                        f"family_pos={format_int(entry.get('family_position'))}, "
                        f"age_steps={format_int(entry.get('age_steps'))}, "
                        f"eff_pos={format_int(entry.get('effective_position'))}, "
                        f"qualified={short_ts(entry.get('qualified_at'))})"
                    )
        elif sub_filter is not None and not filtered:
            # If the user passed a full UUID that is not in the queue, look up
            # the submission so we can tell them why (e.g. already scored or
            # still qualifying).
            try:
                UUID(sub_filter)
            except ValueError:
                print(f"No challenger queue entry matching '{args.submission_id}'.")
                return 0
            try:
                detail = client.get_generator_submission(submission_id=sub_filter)
                sub = detail.get("submission") or {}
                rounds = detail.get("rounds") or []
                reason_parts = [f"status={sub.get('status', '?')}"]
                if sub.get("qualified_at") is None:
                    reason_parts.append("not yet qualified")
                elif rounds:
                    latest = rounds[0]
                    reason_parts.append(
                        f"already scored (Round {latest.get('round_index')}, "
                        f"score={format_score(latest.get('score'))})"
                    )
                print(
                    f"Submission {sub.get('submission_id', sub_filter)} "
                    f"({_label(sub)}) is not in the challenger queue "
                    f"({', '.join(reason_parts)})."
                )
            except ApiResponseError:
                print(f"No challenger queue entry matching '{args.submission_id}'.")
            return 0
        elif hotkey_filter is not None and not filtered:
            print(f"No challenger queue entries for hotkey {hotkey_filter}.")
            return 0

        if not filtered:
            print("(challenger queue is empty)")
            return 0

        rows = []
        for entry in filtered:
            pos = (
                f"#{entry['queue_position']}"
                if entry.get("queue_position") is not None
                else "-"
            )
            eff = (
                str(entry["effective_position"])
                if entry.get("effective_position") is not None
                else "-"
            )
            note = (
                f"Round {entry['in_flight_round']}"
                if entry.get("in_flight_round") is not None
                else ""
            )
            rows.append(
                [
                    pos,
                    str(entry.get("status") or "-"),
                    short_id(entry.get("submission_id")),
                    _label(entry),
                    format_int(entry.get("family_position")),
                    format_int(entry.get("age_steps")),
                    eff,
                    short_ts(entry.get("qualified_at")),
                    note,
                ]
            )
        print(
            format_table(
                [
                    "POS",
                    "STATUS",
                    "SUBMISSION",
                    "NAME",
                    "FAM_POS",
                    "AGE",
                    "EFF",
                    "QUALIFIED",
                    "ROUND",
                ],
                rows,
            )
        )
        return 0


def _run_status(args: argparse.Namespace) -> int:
    network = resolve_network(args.network)
    if args.submission_id is not None:
        sid = str(args.submission_id)
        with ApiClient(base_url=network.api_url) as client:
            detail = client.get_generator_submission(submission_id=sid)
            queue_info = _best_effort_queue_index(client)
        queue_entry = queue_info[0].get(sid) if queue_info is not None else None
        waiting_count = queue_info[1] if queue_info is not None else 0
        if args.json:
            payload = (
                {**detail, "queue": queue_entry} if queue_entry is not None else detail
            )
            print(json.dumps(payload, indent=2))
            return 0
        sub = detail.get("submission") or {}
        rounds = detail.get("rounds") or []
        print(f"Submission: {sub.get('submission_id', sid)}")
        print(f"Name:       {_label(sub)}")
        print(f"Hotkey:     {sub.get('miner_hotkey', '-')}")
        print(f"Status:     {sub.get('status', '-')}")
        print(f"Submitted:  {short_ts(sub.get('submitted_at'))}")
        print(f"Qualified:  {short_ts(sub.get('qualified_at'))}")
        if queue_entry is not None:
            if queue_entry.get("in_flight_round") is not None:
                print(
                    f"Queue:      in_flight in Round {queue_entry['in_flight_round']}"
                )
            elif queue_entry.get("queue_position") is None:
                print(
                    f"Queue:      status={queue_entry.get('status')} "
                    f"(family_pos={format_int(queue_entry.get('family_position'))}, "
                    f"age_steps={format_int(queue_entry.get('age_steps'))})"
                )
            else:
                print(
                    f"Queue:      #{queue_entry.get('queue_position')} of "
                    f"{waiting_count} waiting (status={queue_entry.get('status')}, "
                    f"family_pos={format_int(queue_entry.get('family_position'))}, "
                    f"age_steps={format_int(queue_entry.get('age_steps'))}, "
                    f"eff_pos={format_int(queue_entry.get('effective_position'))})"
                )
        elif sub.get("qualified_at") is None and sub.get("status") == "active":
            print("Queue:      awaiting qualification")
        if sub.get("round_score") is not None:
            print(f"Score:      {format_score(sub.get('round_score'))}")
        if rounds:
            print("")
            rows = [
                [
                    format_int(r.get("round_index")),
                    "counted" if r.get("counted") else "challenger",
                    format_score(r.get("score")),
                    f"{format_int(r.get('rank'))}/{format_int(r.get('columns'))}",
                    format_int(r.get("discriminating")),
                    format_int(r.get("trivial")),
                    format_int(r.get("unsolved")),
                    short_ts(r.get("scored_at")),
                ]
                for r in rounds
            ]
            print(
                format_table(
                    [
                        "ROUND",
                        "ROLE",
                        "SCORE",
                        "RANK",
                        "DISC",
                        "TRIV",
                        "UNSOLV",
                        "SCORED",
                    ],
                    rows,
                )
            )
        return 0

    hotkey = _resolve_hotkey(args)
    with ApiClient(base_url=network.api_url) as client:
        data = client.list_generator_submissions(hotkey=hotkey)
        queue_info = _best_effort_queue_index(client)
    if args.json:
        print(json.dumps(data, indent=2))
        return 0
    submissions = data.get("submissions") or []
    print(f"Generators for {hotkey}: {len(submissions)} submission(s)")
    if not submissions:
        print("(no generator submissions found)")
        return 0
    by_id, waiting_count = queue_info if queue_info is not None else ({}, 0)
    rows = []
    for sub in submissions:
        sid = str(sub.get("submission_id") or "")
        q_entry = by_id.get(sid)
        if q_entry is not None:
            queue_col = _format_queue_badge(q_entry, waiting_count)
        elif sub.get("status") == "active" and sub.get("qualified_at") is None:
            queue_col = "qualifying"
        elif sub.get("round_score") is not None:
            queue_col = "scored"
        else:
            queue_col = "-"
        rows.append(
            [
                short_id(sid),
                _label(sub),
                str(sub.get("status") or "-"),
                short_ts(sub.get("qualified_at")),
                queue_col,
                format_score(sub.get("round_score")),
            ]
        )
    print(
        format_table(
            ["SUBMISSION", "NAME", "STATUS", "QUALIFIED", "QUEUE", "SCORE"],
            rows,
        )
    )
    return 0


def _run_rounds(args: argparse.Namespace) -> int:
    network = resolve_network(args.network)
    if args.round_index is not None:
        with ApiClient(base_url=network.api_url) as client:
            detail = client.get_generator_round(round_index=args.round_index)
        if args.json:
            print(json.dumps(detail, indent=2))
            return 0
        summary = detail.get("summary") or {}
        columns = detail.get("columns") or []
        standings = detail.get("standings") or []
        print(
            f"Round {summary.get('round_index', args.round_index)}: "
            f"status={summary.get('status', '?')}, "
            f"columns={summary.get('column_count', len(columns))}, "
            f"panel={summary.get('panel_size', '?')}, "
            f"results={summary.get('answered_results', 0)}/{summary.get('results', 0)}"
        )
        print(
            f"Opened: {short_ts(summary.get('opened_at'))}, "
            f"Scored: {short_ts(summary.get('scored_at'))}"
            + (
                f", Void: {summary.get('void_reason')}"
                if summary.get("void_reason")
                else ""
            )
        )
        if columns:
            print("")
            col_rows = [
                [
                    str(c.get("column_id") or "-"),
                    "counted" if c.get("counted") else "challenger",
                    short_id(c.get("submission_id")),
                    "public-default" if c.get("public_default") else _label(c),
                    format_score(c.get("score")),
                    format_int(c.get("discriminating")),
                    format_int(c.get("trivial")),
                    format_int(c.get("unsolved")),
                    format_int(c.get("duplicate")),
                ]
                for c in columns
            ]
            print(
                format_table(
                    [
                        "COL",
                        "ROLE",
                        "SUBMISSION",
                        "NAME",
                        "SCORE",
                        "DISC",
                        "TRIV",
                        "UNSOLV",
                        "DUP",
                    ],
                    col_rows,
                )
            )
        if standings:
            print("")
            st_rows = [
                [
                    format_int(s.get("rank")),
                    str(s.get("agent_name") or short_id(s.get("agent_id"))),
                    format_score(s.get("pairwise_score")),
                    f"{s.get('wins', 0)}-{s.get('ties', 0)}-{s.get('losses', 0)}",
                    format_score(s.get("common_mean")),
                ]
                for s in standings
            ]
            print(
                format_table(
                    ["RANK", "AGENT", "PAIRWISE", "W-T-L", "MEAN"],
                    st_rows,
                )
            )
        return 0

    limit = max(1, min(50, int(args.limit)))
    with ApiClient(base_url=network.api_url) as client:
        data = client.list_generator_rounds(limit=limit)
    if args.json:
        print(json.dumps(data, indent=2))
        return 0
    schedule = data.get("schedule") or {}
    rounds = data.get("rounds") or []
    print(f"Generator rounds ({_format_schedule_line(schedule)}):")
    if not rounds:
        print("(no rounds found)")
        return 0
    rows = [
        [
            format_int(r.get("round_index")),
            str(r.get("status") or "-"),
            format_int(r.get("column_count")),
            format_int(r.get("panel_size")),
            f"{r.get('answered_results', 0)}/{r.get('results', 0)}",
            short_ts(r.get("opened_at")),
            short_ts(r.get("scored_at")),
        ]
        for r in rounds
    ]
    print(
        format_table(
            ["ROUND", "STATUS", "COLS", "PANEL", "RESULTS", "OPENED", "SCORED"],
            rows,
        )
    )
    return 0


def run(args: argparse.Namespace) -> int:
    command = args.generator_command

    if command == "board":
        return _run_board(args)

    if command == "queue":
        return _run_queue(args)

    if command == "rounds":
        return _run_rounds(args)

    if command == "status":
        return _run_status(args)

    if command == "rehearse":
        hotkey = _resolve_hotkey(args)
        tool_args = [
            "rehearse",
            "-dir",
            str(args.dir.resolve()),
            "-hotkey",
            hotkey,
            "-seeds",
            str(args.seeds),
            "-cases",
            str(args.cases),
            "-sandbox",
            args.sandbox,
        ]
        if args.out_dir:
            tool_args += ["-out-dir", str(args.out_dir.resolve())]
        return run_tool(tool_args, explicit=args.challenge_bin).returncode

    if command == "package":
        package_dir(args.dir, args.out, explicit=args.challenge_bin)
        return 0

    if command == "upload":
        if (args.archive is None) == (args.dir is None):
            raise GeneratorToolError("pass exactly one of ARCHIVE or --dir DIR")
        if args.dir is None:
            return _upload(args, args.archive)
        with tempfile.TemporaryDirectory(prefix="ditto-generator-") as tmp:
            archive = Path(tmp) / "generator.tar.gz"
            package_dir(args.dir, archive, explicit=args.challenge_bin)
            return _upload(args, archive)

    raise MinerCliError(f"unknown generator command {command!r}")
