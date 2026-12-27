"""Read-only admin visibility into Ditto account ↔ miner hotkey/coldkey links."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.admin_ditto_links import (
    AdminColdkeyDittoLinkRow,
    AdminDittoLinkConfigStatus,
    AdminDittoLinkCounts,
    AdminDittoLinksResponse,
    AdminMinerDittoLinkRow,
)
from ditto.api_server.dependencies import get_session
from ditto.api_server.ditto_link import DittoLinkClient, DittoLinkConfig, parse_scopes
from ditto.api_server.endpoints.admin_quarantine import require_admin
from ditto.api_server.no_store import no_store
from ditto.db.models import ColdkeyDittoLink, MinerDittoLink
from ditto.db.queries.miner_ditto_links import (
    get_admin_ditto_link_counts,
    list_admin_ditto_links,
)

router = APIRouter(
    prefix="/admin/ditto-account-links",
    tags=["admin"],
    dependencies=[Depends(no_store)],
)
SessionDep = Annotated[AsyncSession, Depends(get_session)]
AdminDep = Annotated[None, Depends(require_admin)]


def _config_status(request: Request) -> AdminDittoLinkConfigStatus:
    client = getattr(request.app.state, "ditto_link", None)
    cfg: DittoLinkConfig | None = (
        client.config if isinstance(client, DittoLinkClient) else None
    )
    if cfg is None:
        app_cfg = getattr(request.app.state, "config", None)
        cfg = getattr(app_cfg, "ditto_link", None)
    if cfg is None:
        return AdminDittoLinkConfigStatus(
            enabled=False,
            issuer="",
            redirect_url="",
            return_url="",
            allow_spend_scope=False,
            client_id_configured=False,
            client_secret_configured=False,
            callback_challenge_configured=False,
        )
    effective_enabled = bool(
        client.enabled
        if isinstance(client, DittoLinkClient)
        else (cfg.enabled and cfg.client_id and cfg.client_secret)
    )
    return AdminDittoLinkConfigStatus(
        enabled=effective_enabled,
        issuer=cfg.issuer,
        redirect_url=cfg.redirect_url,
        return_url=cfg.return_url,
        allow_spend_scope=bool(cfg.allow_spend_scope),
        client_id_configured=bool(cfg.client_id),
        client_secret_configured=bool(cfg.client_secret),
        callback_challenge_configured=bool(cfg.callback_challenge_token),
    )


def _hotkey_row(row: MinerDittoLink) -> AdminMinerDittoLinkRow:
    return AdminMinerDittoLinkRow(
        miner_hotkey=row.miner_hotkey,
        ditto_user_id=row.ditto_user_id,
        granted_scopes=list(parse_scopes(row.granted_scopes)),
        credits_spend_enabled=bool(row.credits_spend_enabled),
        bound_coldkey=row.miner_coldkey,
        linked_via=row.linked_via,  # type: ignore[arg-type]
        linked_at=row.created_at,
        updated_at=row.updated_at,
    )


def _coldkey_row(row: ColdkeyDittoLink) -> AdminColdkeyDittoLinkRow:
    return AdminColdkeyDittoLinkRow(
        miner_coldkey=row.miner_coldkey,
        ditto_user_id=row.ditto_user_id,
        granted_scopes=list(parse_scopes(row.granted_scopes)),
        credits_spend_enabled=bool(row.credits_spend_enabled),
        linked_via=row.linked_via,  # type: ignore[arg-type]
        linked_at=row.created_at,
        updated_at=row.updated_at,
    )


@router.get("", response_model=AdminDittoLinksResponse)
async def get_admin_ditto_account_links(
    request: Request,
    _admin: AdminDep,
    session: SessionDep,
    hotkey: Annotated[str | None, Query(min_length=1, max_length=128)] = None,
    coldkey: Annotated[str | None, Query(min_length=1, max_length=128)] = None,
    ditto_user_id: Annotated[str | None, Query(min_length=1, max_length=128)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
) -> AdminDittoLinksResponse:
    """Inspect live ``DITTO_LINK_*`` posture, aggregate counts, and active links.

    Optional exact filters narrow returned active ``miner_ditto_links`` and
    ``coldkey_ditto_links`` rows. Secrets, challenge tokens, and email addresses
    are never returned.
    """
    now = datetime.now(UTC)
    counts = await get_admin_ditto_link_counts(session, now=now)
    (
        hotkey_rows,
        hotkey_truncated,
        coldkey_rows,
        coldkey_truncated,
    ) = await list_admin_ditto_links(
        session,
        hotkey=hotkey,
        coldkey=coldkey,
        ditto_user_id=ditto_user_id,
        limit=limit,
    )
    return AdminDittoLinksResponse(
        config=_config_status(request),
        counts=AdminDittoLinkCounts(
            miner_hotkey_links_active=counts.miner_hotkey_links_active,
            coldkey_links_active=counts.coldkey_links_active,
            credits_spend_enabled_count=counts.credits_spend_enabled_count,
            pending_attempts=counts.pending_attempts,
        ),
        limit=limit,
        miner_ditto_links=[_hotkey_row(row) for row in hotkey_rows],
        coldkey_ditto_links=[_coldkey_row(row) for row in coldkey_rows],
        miner_ditto_links_truncated=hotkey_truncated,
        coldkey_ditto_links_truncated=coldkey_truncated,
    )
