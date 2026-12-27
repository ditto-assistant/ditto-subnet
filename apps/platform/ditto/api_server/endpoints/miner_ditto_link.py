"""Link a miner hotkey or coldkey to a Ditto account with Sign in with Ditto.

- Hotkey flow: ``/me/ditto-link/*`` needs a live miner session (the hotkey proof).
- Coldkey flow: ``/coldkey/ditto-link/*`` verifies a fresh, domain-tagged,
  nonce-protected sr25519 signature from the miner's coldkey directly (aligned
  with Sign in with Bittensor / Pay with TAO).
- Public OIDC callback: ``/miner-auth/ditto/callback`` is bound to its attempt
  only by the hashed ``state``. The Ditto user id and granted scopes come only
  from the verified token/id_token exchange and nowhere else.
"""

from __future__ import annotations

import asyncio
import hashlib
import html
import logging
import secrets
from datetime import UTC, datetime, timedelta
from typing import Annotated
from urllib.parse import urlsplit
from uuid import UUID

import bittensor
from fastapi import APIRouter, Depends, Form, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.miner_ditto_link import (
    ColdkeyDittoLinkConfirmRequest,
    ColdkeyDittoLinkResponse,
    ColdkeyDittoLinkSignedRequest,
    ColdkeyDittoLinkStartRequest,
    ColdkeyDittoLinkStartResponse,
    ColdkeyDittoLinkView,
    MinerDittoLinkAttemptResponse,
    MinerDittoLinkResponse,
    MinerDittoLinkStartRequest,
    MinerDittoLinkStartResponse,
    MinerDittoLinkView,
    coldkey_ditto_link_confirm_message,
    coldkey_ditto_link_start_message,
    coldkey_ditto_link_status_message,
    coldkey_ditto_link_unlink_message,
)
from ditto.api_server.dependencies import get_session
from ditto.api_server.ditto_link import (
    ATTEMPT_TTL_SECONDS,
    SPEND_SCOPE,
    DittoLinkClient,
    DittoLinkRejected,
    code_challenge_s256,
    format_scopes,
    hash_state,
    new_code_verifier,
    new_nonce,
    new_state,
    parse_scopes,
    safe_return_to,
    with_result,
)
from ditto.api_server.endpoints.miner_auth import (
    require_scope,
    resolve_miner_session,
)
from ditto.api_server.no_store import no_store
from ditto.chain.errors import ChainError, ExtrinsicNotFoundError
from ditto.db.models import (
    ColdkeyDittoLink,
    MinerDittoLink,
    MinerDittoLinkAttempt,
    MinerGithubLinkAttempt,
)
from ditto.db.queries.attestation import get_bound_coldkey_for_hotkey
from ditto.db.queries.miner_ditto_links import (
    create_attempt,
    expire_stale_attempt,
    get_active_coldkey_link,
    get_active_link,
    get_attempt,
    get_attempt_by_state,
    is_hotkey_link_coldkey_mismatch,
    record_coldkey_link_nonce,
    revoke_coldkey_link,
    revoke_link,
    upsert_coldkey_link,
    upsert_link,
)

logger = logging.getLogger(__name__)
router = APIRouter(tags=["miner-ditto-link"], dependencies=[Depends(no_store)])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
_coldkey_poll_bearer = HTTPBearer(
    scheme_name="ColdkeyPollBearer",
    description=(
        "Single-attempt Bearer poll_token returned by "
        "POST /api/v1/coldkey/ditto-link/start."
    ),
    auto_error=False,
)


# How long the signed-in Ditto browser has to accept the key after the
# callback verified who they are.
ACCEPT_TTL_SECONDS = 600
BINDING_COOKIE_PREFIX = "ditto_link_"
MAX_CLOCK_SKEW = timedelta(minutes=5)
MAX_SIGNATURE_AGE = timedelta(hours=24)


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _binding_cookie_name(attempt_id: UUID) -> str:
    return BINDING_COOKIE_PREFIX + attempt_id.hex


def _accept_url(config_redirect_url: str) -> str:
    base = config_redirect_url
    if base.endswith("/callback"):
        base = base[: -len("/callback")]
    return base + "/accept"


def _netuid(request: Request) -> int:
    cfg = getattr(request.app.state, "config", None)
    chain_cfg = getattr(cfg, "chain", None)
    return int(getattr(chain_cfg, "netuid", 118))


def _client(request: Request) -> DittoLinkClient:
    client = getattr(request.app.state, "ditto_link", None)
    if client is None or not client.enabled:
        raise HTTPException(
            status_code=503,
            detail="Ditto account linking is not configured on this deployment",
        )
    return client


def _verify_coldkey_signature_sync(
    *,
    coldkey: str,
    payload: bytes,
    signature: str,
) -> bool:
    raw_sig = signature[2:] if signature.startswith(("0x", "0X")) else signature
    try:
        sig_bytes = bytes.fromhex(raw_sig)
        keypair = bittensor.Keypair(ss58_address=coldkey)
        return bool(keypair.verify(payload, sig_bytes))
    except Exception:
        return False


async def _verify_coldkey_signature(
    *,
    coldkey: str,
    payload: bytes,
    signature: str,
    issued_at: datetime,
    now: datetime,
) -> None:
    issued = issued_at.astimezone(UTC)
    if issued > now + MAX_CLOCK_SKEW:
        raise HTTPException(
            status_code=400, detail="coldkey signature timestamp is in the future"
        )
    if now - issued > MAX_SIGNATURE_AGE:
        raise HTTPException(status_code=400, detail="coldkey signature has expired")
    valid = await asyncio.to_thread(
        _verify_coldkey_signature_sync,
        coldkey=coldkey,
        payload=payload,
        signature=signature,
    )
    if not valid:
        raise HTTPException(
            status_code=403, detail="coldkey signature verification failed"
        )


def _link_view(row: MinerDittoLink) -> MinerDittoLinkView:
    return MinerDittoLinkView(
        miner_hotkey=row.miner_hotkey,
        ditto_user_id=row.ditto_user_id,
        ditto_email=row.ditto_email,
        miner_coldkey=row.miner_coldkey,
        granted_scopes=list(parse_scopes(row.granted_scopes)),
        credits_spend_enabled=bool(row.credits_spend_enabled),
        linked_via=row.linked_via,  # type: ignore[arg-type]
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _coldkey_link_view(row: ColdkeyDittoLink) -> ColdkeyDittoLinkView:
    return ColdkeyDittoLinkView(
        miner_coldkey=row.miner_coldkey,
        ditto_user_id=row.ditto_user_id,
        ditto_email=row.ditto_email,
        granted_scopes=list(parse_scopes(row.granted_scopes)),
        credits_spend_enabled=bool(row.credits_spend_enabled),
        linked_via=row.linked_via,  # type: ignore[arg-type]
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


async def _resolve_hotkey_coldkey(
    request: Request, session: AsyncSession, *, hotkey: str
) -> str | None:
    coldkey = await get_bound_coldkey_for_hotkey(session, hotkey=hotkey)
    if coldkey:
        return coldkey
    chain = getattr(request.app.state, "chain", None)
    if chain is None:
        return None
    try:
        head = await chain.get_finalized_block()
        return await chain.get_coldkey_for_hotkey(hotkey, head.hash)
    except (ChainError, ExtrinsicNotFoundError, AttributeError):
        return None
    except Exception:
        logger.debug(
            "finalized owner lookup failed for hotkey=%s", hotkey, exc_info=True
        )
        return None


async def _github_proof_id(
    session: AsyncSession, attempt: MinerDittoLinkAttempt
) -> UUID | None:
    """The paired GitHub proof attempt, once the account holder approved it."""
    if attempt.status not in ("authenticated", "linked"):
        return None
    github = await session.get(MinerGithubLinkAttempt, attempt.attempt_id)
    if github is None or github.status not in ("accepted", "linked"):
        return None
    return github.attempt_id


def _attempt_view(
    attempt: MinerDittoLinkAttempt,
    link: MinerDittoLink | None = None,
    coldkey_link: ColdkeyDittoLink | None = None,
    github_proof_id: UUID | None = None,
) -> MinerDittoLinkAttemptResponse:
    authenticated = attempt.status in ("authenticated", "linked")
    return MinerDittoLinkAttemptResponse(
        attempt_id=attempt.attempt_id,
        subject_kind=attempt.subject_kind,  # type: ignore[arg-type]
        status=attempt.status,  # type: ignore[arg-type]
        error=attempt.error,
        ditto_user_id=attempt.ditto_user_id if authenticated else None,
        ditto_email=attempt.ditto_email if authenticated else None,
        miner_hotkey=attempt.miner_hotkey,
        miner_coldkey=attempt.miner_coldkey,
        requested_scopes=list(parse_scopes(attempt.requested_scopes)),
        granted_scopes=(
            list(parse_scopes(attempt.granted_scopes)) if authenticated else []
        ),
        credits_spend_enabled=(
            bool(attempt.credits_spend_enabled) if authenticated else False
        ),
        link=_link_view(link) if link else None,
        coldkey_link=_coldkey_link_view(coldkey_link) if coldkey_link else None,
        github_proof_attempt_id=github_proof_id,
    )


# ---------------------------------------------------------------------------
# Hotkey-session Sign in with Ditto (/api/v1/me/ditto-link*)
# ---------------------------------------------------------------------------


@router.get("/me/ditto-link", response_model=MinerDittoLinkResponse)
async def current_link(request: Request, session: SessionDep) -> MinerDittoLinkResponse:
    client = getattr(request.app.state, "ditto_link", None)
    async with session.begin():
        row, _token = await resolve_miner_session(request, session)
        require_scope(row, "read")
        link = await get_active_link(session, hotkey=row.miner_hotkey)
        bound_coldkey = await get_bound_coldkey_for_hotkey(
            session, hotkey=row.miner_hotkey
        )
        if link is not None and is_hotkey_link_coldkey_mismatch(link, bound_coldkey):
            link = None
        coldkey = bound_coldkey or (link.miner_coldkey if link is not None else None)
        ck_link = (
            await get_active_coldkey_link(session, coldkey=coldkey) if coldkey else None
        )
    return MinerDittoLinkResponse(
        enabled=bool(client is not None and client.enabled),
        allow_spend_scope=bool(client is not None and client.config.allow_spend_scope),
        link=_link_view(link) if link else None,
        coldkey_link=_coldkey_link_view(ck_link) if ck_link else None,
    )


@router.post("/me/ditto-link/start", response_model=MinerDittoLinkStartResponse)
async def start_link(
    request: Request,
    response: Response,
    session: SessionDep,
    body: MinerDittoLinkStartRequest | None = None,
) -> MinerDittoLinkStartResponse:
    client = _client(request)
    payload = body or MinerDittoLinkStartRequest()
    try:
        scopes = client.resolve_requested_scopes(
            enable_payments=payload.enable_payments
        )
    except DittoLinkRejected as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    scope_str = format_scopes(scopes)
    now = datetime.now(UTC)
    state = new_state()
    nonce = new_nonce()
    verifier = new_code_verifier()
    return_to = safe_return_to(client.config, payload.return_to)
    # A dashboard attempt is bound to the browser that started it: the public
    # callback must present this HttpOnly cookie, so an authorize URL handed
    # to someone else cannot complete a dashboard-started attempt at all.
    binding = secrets.token_urlsafe(32) if payload.client == "dashboard" else None
    async with session.begin():
        row, _token = await resolve_miner_session(request, session)
        require_scope(row, "profile")
        attempt = await create_attempt(
            session,
            subject_kind="hotkey",
            miner_hotkey=row.miner_hotkey,
            session_id=row.session_id,
            state_hash=hash_state(state),
            nonce=nonce,
            code_verifier=verifier,
            client=payload.client,
            return_to=return_to,
            requested_scopes=scope_str,
            now=now,
            expires_at=now + timedelta(seconds=ATTEMPT_TTL_SECONDS),
        )
        if binding is not None:
            attempt.browser_binding_hash = _sha256(binding)
            await session.flush()
        attempt_id = attempt.attempt_id
    if binding is not None:
        response.set_cookie(
            _binding_cookie_name(attempt_id),
            binding,
            max_age=ATTEMPT_TTL_SECONDS,
            httponly=True,
            secure=urlsplit(client.config.redirect_url).scheme == "https",
            samesite="lax",
            path="/api/v1/miner-auth/ditto",
        )
    return MinerDittoLinkStartResponse(
        attempt_id=attempt_id,
        authorize_url=client.authorize_url(
            state=state,
            nonce=nonce,
            code_challenge=code_challenge_s256(verifier),
            scopes=scope_str,
        ),
        expires_in=ATTEMPT_TTL_SECONDS,
        requested_scopes=list(scopes),
    )


@router.get(
    "/me/ditto-link/attempts/{attempt_id}",
    response_model=MinerDittoLinkAttemptResponse,
)
async def link_attempt(
    attempt_id: UUID, request: Request, session: SessionDep
) -> MinerDittoLinkAttemptResponse:
    now = datetime.now(UTC)
    async with session.begin():
        row, _token = await resolve_miner_session(request, session)
        require_scope(row, "read")
        attempt = await get_attempt(session, attempt_id=attempt_id)
        if (
            attempt is None
            or attempt.subject_kind != "hotkey"
            or attempt.miner_hotkey != row.miner_hotkey
        ):
            raise HTTPException(status_code=404, detail="unknown link attempt")
        attempt = await expire_stale_attempt(session, attempt=attempt, now=now)
        link = (
            await get_active_link(session, hotkey=row.miner_hotkey)
            if attempt.status == "linked"
            else None
        )
        github_proof_id = await _github_proof_id(session, attempt)
    return _attempt_view(attempt, link=link, github_proof_id=github_proof_id)


@router.post(
    "/me/ditto-link/attempts/{attempt_id}/confirm",
    response_model=MinerDittoLinkAttemptResponse,
)
async def confirm_link(
    attempt_id: UUID, request: Request, session: SessionDep
) -> MinerDittoLinkAttemptResponse:
    """Write the hotkey link after Ditto-side acceptance and miner confirmation."""
    now = datetime.now(UTC)
    async with session.begin():
        row, _token = await resolve_miner_session(request, session)
        require_scope(row, "profile")
        attempt = await get_attempt(session, attempt_id=attempt_id, lock=True)
        if (
            attempt is None
            or attempt.subject_kind != "hotkey"
            or attempt.miner_hotkey != row.miner_hotkey
        ):
            raise HTTPException(status_code=404, detail="unknown link attempt")
        attempt = await expire_stale_attempt(session, attempt=attempt, now=now)
        if attempt.status == "linked":
            link = await get_active_link(session, hotkey=row.miner_hotkey)
            return _attempt_view(
                attempt,
                link=link,
                github_proof_id=await _github_proof_id(session, attempt),
            )
        if attempt.status != "authenticated" or not attempt.ditto_user_id:
            raise HTTPException(
                status_code=409,
                detail=f"link attempt is {attempt.status}, not awaiting confirmation",
            )
        if attempt.expires_at <= now:
            attempt.status = "expired"
            attempt.completed_at = now
            raise HTTPException(status_code=409, detail="link attempt has expired")
        coldkey = await _resolve_hotkey_coldkey(
            request, session, hotkey=row.miner_hotkey
        )
        granted = attempt.granted_scopes or attempt.requested_scopes or "openid email"
        link = await upsert_link(
            session,
            hotkey=row.miner_hotkey,
            ditto_user_id=attempt.ditto_user_id,
            ditto_email=attempt.ditto_email,
            miner_coldkey=coldkey,
            granted_scopes=granted,
            credits_spend_enabled=bool(attempt.credits_spend_enabled),
            linked_via=attempt.client,
            session_id=row.session_id,
            now=now,
        )
        attempt.status = "linked"
        attempt.error = None
        attempt.completed_at = now
        await session.flush()
        view = _attempt_view(
            attempt,
            link=link,
            github_proof_id=await _github_proof_id(session, attempt),
        )
    return view


@router.delete("/me/ditto-link", status_code=204)
async def unlink(request: Request, session: SessionDep) -> None:
    now = datetime.now(UTC)
    async with session.begin():
        row, _token = await resolve_miner_session(request, session)
        require_scope(row, "profile")
        await revoke_link(session, hotkey=row.miner_hotkey, now=now)


# ---------------------------------------------------------------------------
# Coldkey-signed Sign in with Ditto (/api/v1/coldkey/ditto-link*)
# ---------------------------------------------------------------------------


@router.post("/coldkey/ditto-link/status", response_model=ColdkeyDittoLinkResponse)
async def coldkey_link_status(
    body: ColdkeyDittoLinkSignedRequest, request: Request, session: SessionDep
) -> ColdkeyDittoLinkResponse:
    """Return the active Ditto link for a coldkey after verifying its signature."""
    now = datetime.now(UTC)
    await _verify_coldkey_signature(
        coldkey=body.miner_coldkey,
        payload=coldkey_ditto_link_status_message(
            netuid=_netuid(request),
            miner_coldkey=body.miner_coldkey,
            nonce=body.nonce,
            issued_at=body.issued_at,
        ),
        signature=body.signature,
        issued_at=body.issued_at,
        now=now,
    )
    client = getattr(request.app.state, "ditto_link", None)
    async with session.begin():
        if not await record_coldkey_link_nonce(
            session,
            nonce=body.nonce,
            coldkey=body.miner_coldkey,
            action="status",
            now=now,
        ):
            raise HTTPException(
                status_code=409, detail="coldkey link nonce already used"
            )
        link = await get_active_coldkey_link(session, coldkey=body.miner_coldkey)
    return ColdkeyDittoLinkResponse(
        enabled=bool(client is not None and client.enabled),
        allow_spend_scope=bool(client is not None and client.config.allow_spend_scope),
        link=_coldkey_link_view(link) if link else None,
    )


@router.post("/coldkey/ditto-link/start", response_model=ColdkeyDittoLinkStartResponse)
async def start_coldkey_link(
    body: ColdkeyDittoLinkStartRequest,
    request: Request,
    response: Response,
    session: SessionDep,
) -> ColdkeyDittoLinkStartResponse:
    """Begin a two-sided OAuth link proving coldkey control via sr25519 signature."""
    client = _client(request)
    now = datetime.now(UTC)
    await _verify_coldkey_signature(
        coldkey=body.miner_coldkey,
        payload=coldkey_ditto_link_start_message(
            netuid=_netuid(request),
            miner_coldkey=body.miner_coldkey,
            client=body.client,
            enable_payments=body.enable_payments,
            nonce=body.nonce,
            issued_at=body.issued_at,
        ),
        signature=body.signature,
        issued_at=body.issued_at,
        now=now,
    )
    try:
        # A GitHub proof is signed by a hotkey, so a coldkey link never asks for it.
        scopes = client.resolve_requested_scopes(
            enable_payments=body.enable_payments, connect_github=False
        )
    except DittoLinkRejected as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    scope_str = format_scopes(scopes)
    state = new_state()
    oidc_nonce = new_nonce()
    verifier = new_code_verifier()
    poll_token = secrets.token_urlsafe(32)
    return_to = safe_return_to(client.config, body.return_to)
    binding = secrets.token_urlsafe(32) if body.client == "dashboard" else None
    async with session.begin():
        if not await record_coldkey_link_nonce(
            session,
            nonce=body.nonce,
            coldkey=body.miner_coldkey,
            action="start",
            now=now,
        ):
            raise HTTPException(
                status_code=409, detail="coldkey link nonce already used"
            )
        attempt = await create_attempt(
            session,
            subject_kind="coldkey",
            miner_coldkey=body.miner_coldkey,
            state_hash=hash_state(state),
            nonce=oidc_nonce,
            code_verifier=verifier,
            client=body.client,
            return_to=return_to,
            requested_scopes=scope_str,
            confirm_token_hash=_sha256(poll_token),
            now=now,
            expires_at=now + timedelta(seconds=ATTEMPT_TTL_SECONDS),
        )
        if binding is not None:
            attempt.browser_binding_hash = _sha256(binding)
            await session.flush()
        attempt_id = attempt.attempt_id
    if binding is not None:
        response.set_cookie(
            _binding_cookie_name(attempt_id),
            binding,
            max_age=ATTEMPT_TTL_SECONDS,
            httponly=True,
            secure=urlsplit(client.config.redirect_url).scheme == "https",
            samesite="lax",
            path="/api/v1/miner-auth/ditto",
        )
    return ColdkeyDittoLinkStartResponse(
        attempt_id=attempt_id,
        authorize_url=client.authorize_url(
            state=state,
            nonce=oidc_nonce,
            code_challenge=code_challenge_s256(verifier),
            scopes=scope_str,
        ),
        expires_in=ATTEMPT_TTL_SECONDS,
        requested_scopes=list(scopes),
        poll_token=poll_token,
    )


def _bearer_token(authorization: str | None) -> str:
    header = authorization or ""
    if not header.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="attempt poll token required")
    token = header[7:].strip()
    if not token:
        raise HTTPException(status_code=401, detail="attempt poll token required")
    return token


@router.get(
    "/coldkey/ditto-link/attempts/{attempt_id}",
    response_model=MinerDittoLinkAttemptResponse,
    responses={401: {"description": "Missing or malformed Bearer poll_token"}},
)
async def coldkey_link_attempt(
    attempt_id: UUID,
    request: Request,
    session: SessionDep,
    _credentials: Annotated[
        HTTPAuthorizationCredentials | None, Depends(_coldkey_poll_bearer)
    ],
) -> MinerDittoLinkAttemptResponse:
    """Poll a coldkey link attempt using the poll_token returned by /start."""
    token = _bearer_token(request.headers.get("authorization"))
    now = datetime.now(UTC)
    async with session.begin():
        attempt = await get_attempt(session, attempt_id=attempt_id)
        if (
            attempt is None
            or attempt.subject_kind != "coldkey"
            or attempt.confirm_token_hash is None
            or not secrets.compare_digest(_sha256(token), attempt.confirm_token_hash)
        ):
            raise HTTPException(status_code=404, detail="unknown link attempt")
        attempt = await expire_stale_attempt(session, attempt=attempt, now=now)
        ck_link = (
            await get_active_coldkey_link(session, coldkey=attempt.miner_coldkey)
            if attempt.status == "linked" and attempt.miner_coldkey
            else None
        )
    return _attempt_view(attempt, coldkey_link=ck_link)


@router.post(
    "/coldkey/ditto-link/attempts/{attempt_id}/confirm",
    response_model=MinerDittoLinkAttemptResponse,
)
async def confirm_coldkey_link(
    attempt_id: UUID,
    body: ColdkeyDittoLinkConfirmRequest,
    request: Request,
    session: SessionDep,
) -> MinerDittoLinkAttemptResponse:
    """Finalize a coldkey ↔ Ditto link with a fresh coldkey confirmation signature."""
    now = datetime.now(UTC)
    await _verify_coldkey_signature(
        coldkey=body.miner_coldkey,
        payload=coldkey_ditto_link_confirm_message(
            netuid=_netuid(request),
            attempt_id=attempt_id,
            miner_coldkey=body.miner_coldkey,
            nonce=body.nonce,
            issued_at=body.issued_at,
        ),
        signature=body.signature,
        issued_at=body.issued_at,
        now=now,
    )
    async with session.begin():
        if not await record_coldkey_link_nonce(
            session,
            nonce=body.nonce,
            coldkey=body.miner_coldkey,
            action="confirm",
            now=now,
        ):
            raise HTTPException(
                status_code=409, detail="coldkey link nonce already used"
            )
        attempt = await get_attempt(session, attempt_id=attempt_id, lock=True)
        if (
            attempt is None
            or attempt.subject_kind != "coldkey"
            or attempt.miner_coldkey != body.miner_coldkey
        ):
            raise HTTPException(status_code=404, detail="unknown link attempt")
        attempt = await expire_stale_attempt(session, attempt=attempt, now=now)
        if attempt.status == "linked":
            ck_link = await get_active_coldkey_link(session, coldkey=body.miner_coldkey)
            return _attempt_view(attempt, coldkey_link=ck_link)
        if attempt.status != "authenticated" or not attempt.ditto_user_id:
            raise HTTPException(
                status_code=409,
                detail=f"link attempt is {attempt.status}, not awaiting confirmation",
            )
        if attempt.expires_at <= now:
            attempt.status = "expired"
            attempt.completed_at = now
            raise HTTPException(status_code=409, detail="link attempt has expired")
        granted = attempt.granted_scopes or attempt.requested_scopes or "openid email"
        ck_link = await upsert_coldkey_link(
            session,
            coldkey=body.miner_coldkey,
            ditto_user_id=attempt.ditto_user_id,
            ditto_email=attempt.ditto_email,
            granted_scopes=granted,
            credits_spend_enabled=bool(attempt.credits_spend_enabled),
            linked_via=attempt.client,
            now=now,
        )
        attempt.status = "linked"
        attempt.error = None
        attempt.completed_at = now
        await session.flush()
        view = _attempt_view(attempt, coldkey_link=ck_link)
    return view


@router.post("/coldkey/ditto-link/unlink", status_code=204)
async def unlink_coldkey(
    body: ColdkeyDittoLinkSignedRequest, request: Request, session: SessionDep
) -> None:
    """Revoke a coldkey's Ditto account link with a coldkey signature."""
    now = datetime.now(UTC)
    await _verify_coldkey_signature(
        coldkey=body.miner_coldkey,
        payload=coldkey_ditto_link_unlink_message(
            netuid=_netuid(request),
            miner_coldkey=body.miner_coldkey,
            nonce=body.nonce,
            issued_at=body.issued_at,
        ),
        signature=body.signature,
        issued_at=body.issued_at,
        now=now,
    )
    async with session.begin():
        if not await record_coldkey_link_nonce(
            session,
            nonce=body.nonce,
            coldkey=body.miner_coldkey,
            action="unlink",
            now=now,
        ):
            raise HTTPException(
                status_code=409, detail="coldkey link nonce already used"
            )
        await revoke_coldkey_link(session, coldkey=body.miner_coldkey, now=now)


# ---------------------------------------------------------------------------
# Public OIDC callback & two-sided Ditto-holder acceptance page
# ---------------------------------------------------------------------------


@router.get("/miner-auth/ditto/callback", include_in_schema=False)
async def oidc_callback(
    request: Request,
    session: SessionDep,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    error_description: str | None = None,
) -> RedirectResponse:
    """Finish the authorization-code flow and send the browser to the accept page."""
    client = getattr(request.app.state, "ditto_link", None)
    fallback = client.config.return_url if client is not None else "/"
    if client is None or not client.enabled:
        return RedirectResponse(
            with_result(fallback, outcome="error", reason="linking is not configured"),
            status_code=302,
        )
    if not state:
        return RedirectResponse(
            with_result(fallback, outcome="error", reason="missing state"),
            status_code=302,
        )
    now = datetime.now(UTC)
    async with session.begin():
        attempt = await get_attempt_by_state(
            session, state_hash=hash_state(state), lock=True
        )
        if attempt is None:
            return RedirectResponse(
                with_result(fallback, outcome="error", reason="unknown link attempt"),
                status_code=302,
            )
        attempt = await expire_stale_attempt(session, attempt=attempt, now=now)
        return_to = attempt.return_to or fallback
        if attempt.status != "pending":
            return RedirectResponse(
                with_result(
                    return_to,
                    outcome="error",
                    reason=f"link attempt is {attempt.status}",
                ),
                status_code=302,
            )
        if error or not code:
            _fail(
                attempt,
                now,
                (error_description or error or "no authorization code")[:200],
            )
            return RedirectResponse(
                with_result(return_to, outcome="error", reason=attempt.error),
                status_code=302,
            )
        if attempt.browser_binding_hash is not None:
            presented = request.cookies.get(_binding_cookie_name(attempt.attempt_id))
            if presented is None or not secrets.compare_digest(
                _sha256(presented), attempt.browser_binding_hash
            ):
                _fail(attempt, now, "this sign-in was started in a different browser")
                return RedirectResponse(
                    with_result(return_to, outcome="error", reason=attempt.error),
                    status_code=302,
                )
        # Consume the attempt before the network call so a replayed callback
        # with the same state can never redeem twice.
        attempt.status = "failed"
        attempt.error = "in progress"
        attempt.completed_at = now
        code_verifier = attempt.code_verifier
        attempt_nonce = attempt.nonce
        requested_scopes = attempt.requested_scopes
        await session.flush()

    try:
        identity = await client.exchange_code(
            code=code,
            code_verifier=code_verifier,
            nonce=attempt_nonce,
            requested_scopes=requested_scopes,
        )
    except DittoLinkRejected as exc:
        async with session.begin():
            fresh = await get_attempt(session, attempt_id=attempt.attempt_id)
            if fresh is not None:
                _fail(fresh, now, str(exc)[:200])
        return RedirectResponse(
            with_result(return_to, outcome="error", reason=str(exc)),
            status_code=302,
        )

    async with session.begin():
        fresh = await get_attempt(session, attempt_id=attempt.attempt_id)
        if fresh is None:
            return RedirectResponse(
                with_result(return_to, outcome="error", reason="link attempt vanished"),
                status_code=302,
            )
        fresh.status = "identity_verified"
        fresh.error = None
        fresh.ditto_user_id = identity.user_id
        fresh.ditto_email = identity.email if identity.email_verified else None
        fresh.granted_scopes = format_scopes(identity.granted_scopes)
        fresh.credits_spend_enabled = identity.credits_spend_enabled
        # Matching server-generated ids record the Ditto provenance without
        # changing a single historical signed GitHub proof or its wire format.
        # A proof belongs to a hotkey; coldkey attempts have none.
        if (
            fresh.miner_hotkey is not None
            and identity.github_user_id is not None
            and identity.github_login is not None
        ):
            session.add(
                MinerGithubLinkAttempt(
                    attempt_id=fresh.attempt_id,
                    netuid=request.app.state.config.chain.netuid,
                    hotkey=fresh.miner_hotkey,
                    session_id=fresh.session_id,
                    launch_hash=hash_state(secrets.token_urlsafe(32)),
                    status="identity_verified",
                    github_user_id=identity.github_user_id,
                    github_login=identity.github_login,
                    created_at=now,
                    expires_at=fresh.expires_at,
                )
            )
        fresh.completed_at = None
        accept_token = secrets.token_urlsafe(32)
        fresh.accept_token_hash = _sha256(accept_token)
        fresh.accept_expires_at = now + timedelta(seconds=ACCEPT_TTL_SECONDS)
        attempt_id = fresh.attempt_id
    accept_url = (
        f"{_accept_url(client.config.redirect_url)}"
        f"?attempt={attempt_id}&t={accept_token}"
    )
    return RedirectResponse(accept_url, status_code=302)


async def _load_acceptable_attempt(
    session: AsyncSession, *, attempt_id: UUID, token: str, now: datetime
) -> MinerDittoLinkAttempt | None:
    attempt = await get_attempt(session, attempt_id=attempt_id, lock=True)
    if attempt is None:
        return None
    attempt = await expire_stale_attempt(session, attempt=attempt, now=now)
    if attempt.status != "identity_verified" or attempt.accept_token_hash is None:
        return None
    if not secrets.compare_digest(_sha256(token), attempt.accept_token_hash):
        return None
    return attempt


def _accept_page(
    *,
    attempt: MinerDittoLinkAttempt,
    github: MinerGithubLinkAttempt | None,
    coldkey: str | None,
    token: str,
    accept_base: str,
) -> str:
    who = html.escape(
        attempt.ditto_email or attempt.ditto_user_id or "your Ditto account"
    )
    is_coldkey = attempt.subject_kind == "coldkey"
    if is_coldkey:
        title = "Link this miner coldkey to your Ditto account?"
        ck_esc = html.escape(attempt.miner_coldkey or "unknown")
        key_summary = f"<p>Coldkey: <code>{ck_esc}</code></p>"
        subject_label = "their coldkey"
        button_label = "Yes, link my Ditto account to this coldkey"
    else:
        title = "Link this hotkey to your Ditto account?"
        hotkey = html.escape(attempt.miner_hotkey or "unknown")
        cold = html.escape(coldkey) if coldkey else "unknown"
        key_summary = (
            f"<p>Hotkey: <code>{hotkey}</code><br>Coldkey: <code>{cold}</code></p>"
        )
        subject_label = "their hotkey"
        button_label = "Yes, link my Ditto account to this hotkey"
    spend_notice = ""
    if attempt.credits_spend_enabled or SPEND_SCOPE in parse_scopes(
        attempt.granted_scopes
    ):
        spend_notice = (
            '<p class="warn"><strong>Payment scope granted '
            "(<code>credits:spend</code>):</strong> "
            "This link authorizes DittoBench Router and platform services to "
            "spend Ditto credits from your account under the daily cap you "
            "approved on Ditto.</p>"
        )
    github_notice = ""
    if github is not None:
        login = html.escape(github.github_login or "unknown")
        github_notice = (
            f'<p class="warn">This also approves your GitHub account '
            f"<strong>@{login}</strong> (account ID {github.github_user_id}) for "
            "this hotkey. It records a public contributor identity link: this "
            "hotkey will be able to claim GitHub bounty credit as "
            f"<strong>@{login}</strong>. It does not grant access to "
            "repositories.</p>"
        )
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<title>{title}</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<style>body{{font:16px/1.5 system-ui,sans-serif;max-width:40rem;margin:3rem auto;
padding:0 1rem;color:#111}}code{{font-size:.9em;word-break:break-all}}
.warn{{background:#fff4d6;padding:.75rem 1rem;border-radius:.5rem}}
button{{font:inherit;padding:.6rem 1.2rem;border-radius:.5rem;border:1px solid #333;
cursor:pointer}}.ok{{background:#111;color:#fff}}.no{{background:#fff}}</style></head>
<body>
<h1>{title}</h1>
<p>You just signed in to Ditto as <strong>{who}</strong>. A DittoBench miner asked to
attach <strong>{subject_label}</strong> to that account:</p>
{key_summary}
{github_notice}
{spend_notice}
<p class="warn">Only continue if <strong>you</strong> started this from your own
DittoBench console or <code>ditto link-ditto</code> for a key you control. If
someone sent you this sign-in link, choose <em>Not me</em>: linking would let their
miner attribute Router inference and Feedback Track credit to your account and, once
user billing is enabled, spend your Ditto credits.</p>
<form method="post" action="{accept_base}?attempt={attempt.attempt_id}">
<input type="hidden" name="t" value="{html.escape(token)}">
<button class="ok" type="submit" name="decision" value="accept">{button_label}</button>
<button class="no" type="submit" name="decision" value="decline"
 style="margin-left:.75rem">Not me</button></form>
<p><small>Nothing is linked until you choose. After you accept, the miner still has to
confirm the pairing with their own key.</small></p>
</body></html>"""


@router.get("/miner-auth/ditto/accept", response_class=HTMLResponse)
async def accept_link_page(
    request: Request, session: SessionDep, attempt: UUID, t: str
) -> HTMLResponse:
    """The Ditto-side half of the pairing: show WHICH key wants this account."""
    client = _client(request)
    now = datetime.now(UTC)
    async with session.begin():
        row = await _load_acceptable_attempt(
            session, attempt_id=attempt, token=t, now=now
        )
        if row is None:
            return HTMLResponse(
                "<!doctype html><title>Link request not available</title>"
                "<p>This link request is not available: it was already answered, "
                "expired, or the link is invalid.</p>",
                status_code=404,
                headers={"Cache-Control": "no-store"},
            )
        coldkey = (
            row.miner_coldkey
            if row.subject_kind == "coldkey"
            else (
                await get_bound_coldkey_for_hotkey(session, hotkey=row.miner_hotkey)
                if row.miner_hotkey
                else None
            )
        )
        page = _accept_page(
            attempt=row,
            github=await session.get(MinerGithubLinkAttempt, row.attempt_id),
            coldkey=coldkey,
            token=t,
            accept_base=_accept_url(client.config.redirect_url),
        )
    return HTMLResponse(page, headers={"Cache-Control": "no-store"})


@router.post("/miner-auth/ditto/accept")
async def accept_link_decide(
    request: Request,
    session: SessionDep,
    attempt: UUID,
    t: Annotated[str, Form()],
    decision: Annotated[str, Form()],
) -> RedirectResponse:
    """Consume the single-use accept token: accept → authenticated, else failed."""
    client = _client(request)
    now = datetime.now(UTC)
    async with session.begin():
        row = await _load_acceptable_attempt(
            session, attempt_id=attempt, token=t, now=now
        )
        if row is None:
            raise HTTPException(status_code=404, detail="link request not available")
        return_to = row.return_to or client.config.return_url
        row.accept_token_hash = None
        if decision == "accept":
            row.status = "authenticated"
            row.user_accepted_at = now
            github_attempt = await session.get(
                MinerGithubLinkAttempt, row.attempt_id, with_for_update=True
            )
            if github_attempt is not None:
                github_attempt.status = "accepted"
            outcome = with_result(
                return_to, outcome="confirm", attempt=str(row.attempt_id)
            )
        else:
            _fail(row, now, "declined by the Ditto account holder")
            github_attempt = await session.get(
                MinerGithubLinkAttempt, row.attempt_id, with_for_update=True
            )
            if github_attempt is not None:
                github_attempt.status = "failed"
            outcome = with_result(return_to, outcome="error", reason=row.error)
        await session.flush()
    return RedirectResponse(outcome, status_code=303)


def _fail(attempt: MinerDittoLinkAttempt, now: datetime, reason: str) -> None:
    attempt.status = "failed"
    attempt.error = reason
    attempt.completed_at = now
