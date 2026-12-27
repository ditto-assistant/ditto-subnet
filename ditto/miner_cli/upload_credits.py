"""Find the miner's free upload credits and offer one before any payment.

``ditto upload`` calls :func:`offer_upload_credit` before it asks for TAO, and
``ditto credits`` prints :func:`describe_credits`. Neither shows a miner a hash:
the credit's proof goes from Platform to the upload request.

The rule the code keeps: a miner is charged only after Platform said there is no
credit, or after the miner chose to pay.
"""

from __future__ import annotations

import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING
from uuid import uuid4

from ditto.api_models.upload_credits import (
    UploadCreditsRequest,
    UploadCreditsResponse,
    UploadCreditView,
)
from ditto.miner_cli.confirm import prompt_input
from ditto.miner_cli.errors import (
    ApiResponseError,
    MinerCliError,
    PaymentCancelledError,
    TransientApiError,
)
from ditto.miner_cli.models import PaymentReceipt, WalletHandle
from ditto.miner_cli.signing import build_upload_credits_payload

if TYPE_CHECKING:
    import bittensor

    from ditto.miner_cli.api_client import ApiClient

_LOOKUP_RETRY_DELAYS_S = (1.0, 3.0)

OTHER_COLDKEY_HINT = (
    "A credit belongs to the coldkey that made the original upload. If you expected "
    "one, use a hotkey of that coldkey."
)
NO_OWNER_HINT = (
    "This hotkey has no owner on the chain yet, so Ditto cannot look up credits "
    "for it. Register the hotkey with the coldkey that made the original upload, "
    "then try again."
)


@dataclass(frozen=True)
class CreditOffer:
    """What the miner decided about their free credits."""

    receipt: PaymentReceipt | None = None
    """The proof of the credit to use, or ``None`` to pay."""

    pay_without_credit: bool = False
    """The miner chose to pay although a credit may exist."""

    lookup_failed: bool = False
    """Platform did not answer, so nobody knows whether a credit exists."""

    owner_known: bool = True
    """``False`` until the hotkey is registered once: look again after that."""


def fetch_upload_credits(
    client: ApiClient, *, handle: WalletHandle, live_wallet: bittensor.Wallet
) -> UploadCreditsResponse:
    """Ask Platform for this owner's credits, retrying a short outage."""
    for delay in (*_LOOKUP_RETRY_DELAYS_S, None):
        timestamp = int(time.time())
        nonce = uuid4()
        payload = build_upload_credits_payload(
            hotkey_ss58=handle.hotkey_ss58,
            signature_timestamp=timestamp,
            signature_nonce=nonce,
        )
        try:
            return client.post_upload_credits(
                UploadCreditsRequest(
                    hotkey=handle.hotkey_ss58,
                    signature=live_wallet.hotkey.sign(payload).hex(),
                    signature_timestamp=timestamp,
                    signature_nonce=nonce,
                )
            )
        except TransientApiError:
            if delay is None:
                raise
            time.sleep(delay)
    raise AssertionError("unreachable credit lookup loop")


def format_day(moment: datetime) -> str:
    day = moment.astimezone(UTC)
    return f"{day:%B} {day.day}, {day.year}"


def _upload_label(name: str, version: int | None) -> str:
    return name if version is None else f"{name} v{version}"


def _origin(credit: UploadCreditView) -> str:
    return _upload_label(credit.original_agent_name, credit.original_agent_version)


def _unspent(response: UploadCreditsResponse) -> list[UploadCreditView]:
    usable = [
        credit
        for credit in response.credits
        if credit.state == "unspent" and credit.proof is not None
    ]
    return sorted(usable, key=lambda credit: credit.expires_at)


def _ask_to_use(credits: list[UploadCreditView]) -> bool:
    first = credits[0]
    detail = f"from {_origin(first)}, expires {format_day(first.expires_at)}"
    question = (
        f"You have a free upload credit ({detail}). Use it? [Y/n]: "
        if len(credits) == 1
        else f"You have {len(credits)} free upload credits. Use the one that "
        f"expires first ({detail})? [Y/n]: "
    )
    while True:
        try:
            answer = prompt_input(question).strip().lower()
        except EOFError as error:
            raise PaymentCancelledError(
                "you have a free upload credit, but nobody answered if it should be "
                "used. Nothing was charged. In a script, add --use-credit or "
                "--no-credit"
            ) from error
        if answer in {"", "y", "yes"}:
            return True
        if answer in {"n", "no"}:
            return False


def offer_upload_credit(
    client: ApiClient,
    *,
    handle: WalletHandle,
    live_wallet: bittensor.Wallet,
    use_credit: bool,
    no_credit: bool,
    assume_yes: bool,
) -> CreditOffer:
    """Look for a free credit and let the miner use it.

    ``use_credit`` takes it without a question and never pays. ``no_credit``
    does not look. ``assume_yes`` (``--yes``) takes a credit when there is one,
    and refuses to pay when Platform could not say.

    Raises:
        MinerCliError: ``use_credit`` and there is no credit to use, or
            ``use_credit`` / ``assume_yes`` and the lookup failed.
        PaymentCancelledError: Nobody answered the question.
    """
    if no_credit:
        return CreditOffer(pay_without_credit=True)
    try:
        response = fetch_upload_credits(client, handle=handle, live_wallet=live_wallet)
    except (ApiResponseError, ValueError) as error:
        problem = f"could not check if you have a free upload credit ({error})"
        if use_credit:
            raise MinerCliError(
                f"{problem}. Nothing was charged. Try again in a minute"
            ) from error
        if assume_yes:
            raise MinerCliError(
                f"{problem}. Nothing was charged. Try again in a minute, or add "
                "--no-credit to pay the fee without checking"
            ) from error
        print(f"warning: {problem}.", file=sys.stderr)
        return CreditOffer(lookup_failed=True)

    credits = _unspent(response)
    if not credits:
        if use_credit:
            hint = OTHER_COLDKEY_HINT if response.owner_known else NO_OWNER_HINT
            raise MinerCliError(
                f"you have no unused free upload credit. Nothing was charged. {hint}"
            )
        return CreditOffer(owner_known=response.owner_known)
    if not (use_credit or assume_yes) and not _ask_to_use(credits):
        print(
            "keeping your free upload credit; you will be asked to pay the fee.",
            file=sys.stderr,
        )
        return CreditOffer(pay_without_credit=True)

    chosen = credits[0]
    proof = chosen.proof
    assert proof is not None
    left = len(credits) - 1
    print(
        f"using your free upload credit from {_origin(chosen)}; no TAO will be sent."
        + (f" {left} more left after this one." if left else ""),
        file=sys.stderr,
    )
    return CreditOffer(
        receipt=PaymentReceipt(
            block_hash=proof.block_hash,
            block_number=proof.block_number,
            extrinsic_index=proof.extrinsic_index,
        )
    )


def describe_credits(response: UploadCreditsResponse) -> str:
    """The plain-text answer of ``ditto credits``."""
    if not response.owner_known:
        return NO_OWNER_HINT
    unspent = _unspent(response)
    lines: list[str] = []
    if unspent:
        noun = "credit" if len(unspent) == 1 else "credits"
        lines.append(f"You have {len(unspent)} free upload {noun}:")
        lines += [
            f"  - from {_origin(credit)}, expires {format_day(credit.expires_at)}"
            for credit in unspent
        ]
        lines.append(
            "Run `ditto upload` as usual. It uses the credit that expires first."
            if response.hotkey_registered
            else "This hotkey is not registered on the subnet. Register it, or use a "
            "registered hotkey of the same coldkey, then run `ditto upload`."
        )
    else:
        lines.append(f"You have no unused free upload credit. {OTHER_COLDKEY_HINT}")
    past = [credit for credit in response.credits if credit.state != "unspent"]
    if past:
        lines.append("Earlier credits:")
    for credit in past:
        if credit.state == "expired":
            outcome = f"expired {format_day(credit.expires_at)}"
        elif credit.used_by_agent_name:
            used_by = _upload_label(
                credit.used_by_agent_name, credit.used_by_agent_version
            )
            outcome = f"used for {used_by}"
        else:
            outcome = "used"
        lines.append(f"  - from {_origin(credit)}, {outcome}")
    return "\n".join(lines)
