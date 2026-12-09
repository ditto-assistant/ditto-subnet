"""Ditto credits payout resolution and idempotent credit-grant executor (SN-518).

Resolves a bounty payee's verified Ditto account fail-closed:
1. Prefer an active ``ColdkeyDittoLink`` for ``payee_coldkey``.
2. Otherwise fall back to an active ``MinerDittoLink`` for the claim's hotkey
   ONLY when finalized chain state confirms ``Owner(hotkey) == payee_coldkey``
   (never trusting an unverified hotkey claim or stale ``bound_coldkey``).
3. If no verified linked account exists, return ``None`` so settlement holds the
   payout cleanly with ``payee_ditto_account_unlinked`` without failing or
   losing approvals.

``DittoCreditsBountyTransferExecutor`` dispatches approved ``ditto_credits``
obligations through Ditto's idempotent credit-grant HTTP endpoint using a
deterministic per-round idempotency key persisted before any network call.
Ambiguous transport or upstream outcomes stay ``uncertain`` for reconciliation.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import quote
from uuid import UUID

import httpx
from fastapi import HTTPException
from sqlalchemy import select

from ditto.api_models.bounty import (
    BountyDittoLinkSource,
    BountyFeeReceipt,
)
from ditto.db.models import ColdkeyDittoLink, MinerDittoLink
from ditto.db.queries.miner_ditto_links import (
    get_active_coldkey_link,
    get_active_link,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from ditto.db.models import BountyObligation

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class TransferOutcome:
    """What an executor reports: a settled state, or ``uncertain``."""

    state: str
    block_hash: str | None = None
    block_number: int | None = None
    extrinsic_index: int | None = None
    scanned_through_block: int | None = None
    external_receipt: str | None = None
    error_detail: str | None = None


_ERROR_DETAIL_LIMIT = 500
_RECEIPT_MAX_LEN = 256
_CONFIRMED_STATUSES = frozenset({"confirmed", "settled", "completed", "granted"})
_FAILED_STATUSES = frozenset({"failed", "rejected"})
_PENDING_STATUSES = frozenset({"pending", "processing", "uncertain"})


@dataclass(frozen=True)
class DittoBountyCreditsConfig:
    """Configuration for live Ditto credits bounty payouts (off by default)."""

    enabled: bool = False
    grant_url: str | None = None
    api_token: str | None = None
    timeout_seconds: float = 10.0

    @property
    def configured(self) -> bool:
        """True only when enabled with both a grant URL and API credential."""
        return bool(self.enabled and self.grant_url and self.api_token)


@dataclass(frozen=True)
class ResolvedBountyDittoAccount:
    """Verified Ditto account bound to a bounty payee."""

    ditto_user_id: str
    source: BountyDittoLinkSource


async def resolve_bounty_ditto_account(
    session: AsyncSession,
    *,
    payee_coldkey: str,
    claim_hotkey: str,
    finalized_owner_coldkey: str | None,
) -> ResolvedBountyDittoAccount | None:
    """Resolve the verified Ditto account for a ``ditto_credits`` payout.

    Prefers an active ``ColdkeyDittoLink`` for ``payee_coldkey``. Falls back to
    an active ``MinerDittoLink`` for ``claim_hotkey`` ONLY when finalized chain
    state confirms ``Owner(claim_hotkey) == payee_coldkey``. Never trusts an
    unverified hotkey claim or a stale ``miner_ditto_links.miner_coldkey``.
    """
    ck_link = await get_active_coldkey_link(session, coldkey=payee_coldkey)
    if ck_link is not None:
        return ResolvedBountyDittoAccount(
            ditto_user_id=ck_link.ditto_user_id, source="coldkey"
        )
    if finalized_owner_coldkey is None or finalized_owner_coldkey != payee_coldkey:
        return None
    hk_link = await get_active_link(session, hotkey=claim_hotkey)
    if hk_link is not None:
        return ResolvedBountyDittoAccount(
            ditto_user_id=hk_link.ditto_user_id, source="hotkey"
        )
    return None


async def resolve_bounty_ditto_accounts_batch(
    session: AsyncSession,
    *,
    pairs: list[tuple[str, str]],
) -> dict[tuple[str, str], ResolvedBountyDittoAccount]:
    """Batch-resolve advisory active Ditto links for read views (at most 2 queries).

    ``pairs`` is a list of ``(payee_coldkey, claim_hotkey)`` tuples. Read views
    use this to surface operator- and miner-visible readiness / hold status
    without per-row queries or chain RPCs; dispatch always re-verifies finalized
    chain ownership via :func:`resolve_bounty_ditto_account`.
    """
    if not pairs:
        return {}
    coldkeys = sorted({coldkey for coldkey, _hotkey in pairs})
    coldkey_links = {
        row.miner_coldkey: row.ditto_user_id
        for row in await session.scalars(
            select(ColdkeyDittoLink).where(
                ColdkeyDittoLink.miner_coldkey.in_(coldkeys),
                ColdkeyDittoLink.revoked_at.is_(None),
            )
        )
    }
    unresolved_hotkeys = sorted(
        {hotkey for coldkey, hotkey in pairs if coldkey not in coldkey_links}
    )
    hotkey_links: dict[str, str] = {}
    if unresolved_hotkeys:
        hotkey_links = {
            row.miner_hotkey: row.ditto_user_id
            for row in await session.scalars(
                select(MinerDittoLink).where(
                    MinerDittoLink.miner_hotkey.in_(unresolved_hotkeys),
                    MinerDittoLink.revoked_at.is_(None),
                )
            )
        }
    resolved: dict[tuple[str, str], ResolvedBountyDittoAccount] = {}
    for coldkey, hotkey in pairs:
        if coldkey in coldkey_links:
            resolved[(coldkey, hotkey)] = ResolvedBountyDittoAccount(
                ditto_user_id=coldkey_links[coldkey], source="coldkey"
            )
        elif hotkey in hotkey_links:
            resolved[(coldkey, hotkey)] = ResolvedBountyDittoAccount(
                ditto_user_id=hotkey_links[hotkey], source="hotkey"
            )
    return resolved


def _truncate(text: str | None) -> str | None:
    if not text:
        return None
    cleaned = " ".join(text.split())
    return cleaned[:_ERROR_DETAIL_LIMIT] if cleaned else None


def _extract_receipt(payload: dict[str, Any]) -> str | None:
    for key in ("receipt_id", "grant_id", "transaction_id", "id"):
        value = payload.get(key)
        if isinstance(value, str):
            stripped = value.strip()
            if 1 <= len(stripped) <= _RECEIPT_MAX_LEN:
                return stripped
    return None


def _extract_error(response: httpx.Response) -> str:
    try:
        data = response.json()
    except ValueError:
        data = None
    if isinstance(data, dict):
        for key in ("message", "error", "detail"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return _truncate(value) or f"HTTP {response.status_code}"
    return _truncate(response.text) or f"HTTP {response.status_code}"


def _classify_grant_payload(
    payload: object, *, allow_implicit_confirmed: bool
) -> TransferOutcome:
    if not isinstance(payload, dict):
        return TransferOutcome(
            "uncertain", error_detail="credit grant response was not a JSON object"
        )
    raw_status = payload.get("status")
    status = raw_status.strip().lower() if isinstance(raw_status, str) else None
    receipt = _extract_receipt(payload)
    err = None
    for key in ("message", "error", "detail"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            err = _truncate(val)
            break

    if status in _PENDING_STATUSES:
        return TransferOutcome(
            "uncertain", error_detail=err or f"credit grant status is {status}"
        )
    if status in _FAILED_STATUSES:
        return TransferOutcome(
            "failed", error_detail=err or f"credit grant status is {status}"
        )
    if status == "expired":
        return TransferOutcome("expired", error_detail=err or "credit grant expired")
    if status in _CONFIRMED_STATUSES or (status is None and allow_implicit_confirmed):
        if receipt is not None:
            return TransferOutcome("confirmed", external_receipt=receipt)
        return TransferOutcome(
            "uncertain",
            error_detail="credit grant response missing receipt identifier",
        )
    return TransferOutcome(
        "uncertain",
        error_detail=f"unrecognized credit grant status: {status!r}",
    )


class DittoCreditsBountyTransferExecutor:
    """Live Ditto credits bounty transfer executor (idempotent HTTP credit grant).

    Fails closed when ``DITTO_BOUNTY_CREDITS_ENABLED``,
    ``DITTO_BOUNTY_CREDITS_GRANT_URL``, or ``DITTO_BOUNTY_CREDITS_API_TOKEN`` is
    missing so an unconfigured deployment refuses dispatch cleanly instead of
    crashing or recording a stuck transfer.
    """

    name = "ditto_credits"
    simulated = False

    def __init__(
        self,
        config: DittoBountyCreditsConfig,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._config = config
        self._client = httpx.AsyncClient(
            timeout=config.timeout_seconds,
            transport=transport,
        )

    @property
    def configured(self) -> bool:
        return self._config.configured

    def check_configured(self) -> None:
        if not self._config.configured:
            raise HTTPException(
                503,
                "Ditto credits bounty payouts are not configured "
                "(set DITTO_BOUNTY_CREDITS_ENABLED, DITTO_BOUNTY_CREDITS_GRANT_URL, "
                "and DITTO_BOUNTY_CREDITS_API_TOKEN)",
            )

    async def aclose(self) -> None:
        await self._client.aclose()

    def _headers(self, *, idempotency_key: str | None = None) -> dict[str, str]:
        assert self._config.api_token is not None
        headers = {
            "Authorization": f"Bearer {self._config.api_token}",
            "Accept": "application/json",
        }
        if idempotency_key is not None:
            headers["Idempotency-Key"] = idempotency_key
            headers["Content-Type"] = "application/json"
        return headers

    def _lookup_url(self, idempotency_key: str) -> str:
        assert self._config.grant_url is not None
        base = self._config.grant_url.rstrip("/")
        return f"{base}/{quote(idempotency_key, safe='')}"

    async def execute(
        self,
        transfer_id: UUID,
        obligation: BountyObligation,
        /,
        *,
        rehearsal: str | None,
        payee_ditto_user_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> TransferOutcome:
        if rehearsal is not None:
            raise ValueError("a live executor does not accept a rehearsal outcome")
        self.check_configured()
        if obligation.asset != "ditto_credits" or not obligation.amount_credits:
            raise HTTPException(
                409,
                "DittoCreditsBountyTransferExecutor handles ditto_credits "
                "obligations only",
            )
        if not payee_ditto_user_id or not idempotency_key:
            raise HTTPException(
                409,
                "ditto_credits dispatch requires payee_ditto_user_id and "
                "idempotency_key",
            )
        assert self._config.grant_url is not None
        body = {
            "idempotency_key": idempotency_key,
            "user_id": payee_ditto_user_id,
            "amount_credits": int(obligation.amount_credits),
            "unit": "credit",
            "source": "sn118_bounty",
            "reference": {
                "bounty_id": str(obligation.bounty_id),
                "claim_id": str(obligation.claim_id),
                "obligation_id": str(obligation.obligation_id),
                "transfer_id": str(transfer_id),
                "payee_coldkey": obligation.payee_coldkey,
            },
        }
        try:
            response = await self._client.post(
                self._config.grant_url,
                headers=self._headers(idempotency_key=idempotency_key),
                json=body,
            )
        except httpx.HTTPError as exc:
            logger.warning(
                "ditto_credits bounty transfer %s HTTP error; uncertain: %s",
                transfer_id,
                type(exc).__name__,
            )
            return TransferOutcome(
                "uncertain", error_detail=_truncate(f"{type(exc).__name__}: {exc}")
            )
        if response.status_code in (200, 201):
            try:
                payload = response.json()
            except ValueError:
                return TransferOutcome(
                    "uncertain",
                    error_detail="credit grant API returned non-JSON 2xx response",
                )
            return _classify_grant_payload(payload, allow_implicit_confirmed=True)
        err = _extract_error(response)
        if response.status_code in (400, 404, 422):
            return TransferOutcome(
                "failed", error_detail=_truncate(f"HTTP {response.status_code}: {err}")
            )
        return TransferOutcome(
            "uncertain",
            error_detail=_truncate(f"HTTP {response.status_code}: {err}"),
        )

    async def lookup(
        self,
        transfer_id: UUID,
        obligation: BountyObligation,
        /,
        *,
        rehearsal: str | None,
        receipt: BountyFeeReceipt | None = None,
        manual_outcome: str | None = None,
        fee_escrow_coldkey: str | None = None,
        dispatched_block_number: int | None = None,
        scanned_through_block: int | None = None,
        used_receipts: frozenset[tuple[str, int]] = frozenset(),
        payee_ditto_user_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> TransferOutcome:
        del (
            obligation,
            fee_escrow_coldkey,
            dispatched_block_number,
            scanned_through_block,
            used_receipts,
            payee_ditto_user_id,
        )
        if rehearsal is not None:
            raise ValueError("a live executor does not accept a rehearsal outcome")
        if receipt is not None:
            raise HTTPException(
                400, "a ditto_credits transfer does not accept a chain receipt"
            )
        if manual_outcome is not None and manual_outcome not in ("failed", "expired"):
            raise HTTPException(400, "manual_outcome must be 'failed' or 'expired'")
        self.check_configured()
        if not idempotency_key:
            raise HTTPException(
                409, "ditto_credits transfer is missing its idempotency_key"
            )
        url = self._lookup_url(idempotency_key)
        try:
            response = await self._client.get(url, headers=self._headers())
        except httpx.HTTPError as exc:
            logger.warning(
                "ditto_credits bounty transfer %s lookup HTTP error: %s",
                transfer_id,
                type(exc).__name__,
            )
            if manual_outcome is not None:
                raise HTTPException(
                    503, "Ditto credit grant verification unavailable; retry"
                ) from None
            return TransferOutcome(
                "uncertain", error_detail=_truncate(f"{type(exc).__name__}: {exc}")
            )

        if response.status_code == 404:
            if manual_outcome is not None:
                return TransferOutcome(
                    manual_outcome,
                    error_detail="abandoned after credit grant API confirmed 404",
                )
            return TransferOutcome(
                "uncertain",
                error_detail=(
                    "credit grant not found (404); verify and abandon with "
                    "manual_outcome if confirmed not sent"
                ),
            )

        if response.status_code != 200:
            err = _extract_error(response)
            if manual_outcome is not None:
                raise HTTPException(
                    503,
                    f"Ditto credit grant verification unavailable "
                    f"(HTTP {response.status_code}); retry",
                )
            return TransferOutcome(
                "uncertain",
                error_detail=_truncate(f"HTTP {response.status_code}: {err}"),
            )

        try:
            payload = response.json()
        except ValueError:
            if manual_outcome is not None:
                raise HTTPException(
                    503,
                    "Ditto credit grant verification returned invalid JSON; retry",
                ) from None
            return TransferOutcome(
                "uncertain",
                error_detail="credit grant lookup returned non-JSON 200 response",
            )

        classified = _classify_grant_payload(payload, allow_implicit_confirmed=True)
        if manual_outcome is not None:
            if classified.state == "confirmed":
                raise HTTPException(
                    409,
                    "cannot abandon transfer: Ditto credit grant already confirmed "
                    f"({classified.external_receipt}); reconcile without "
                    "manual_outcome instead",
                )
            if classified.state in ("failed", "expired"):
                return TransferOutcome(
                    manual_outcome, error_detail=classified.error_detail
                )
            raise HTTPException(
                409,
                "cannot abandon transfer: Ditto credit grant status is still "
                "pending or uncertain",
            )
        return classified
