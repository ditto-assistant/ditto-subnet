"""Upload-flow endpoints.

This module ships the pre-payment surface a miner CLI hits before
spending TAO (``/upload/eval-pricing`` + ``/upload/check``) and the
post-payment orchestrator (``/upload/agent``) that re-verifies the
proof on chain, stores the tarball in S3, and writes the matching
``agents`` + ``evaluation_payments`` rows in a single transaction.

Deferred validations (added when their dependencies land):
- declared file/entrypoint manifest (needs the harness-interface spec)
- import / dependency allowlist (needs the allowlist file)
- schema diff against ``schema/initial_harness.sql`` (needs the file)

Gzip magic, tar member safety, and a root ``Dockerfile`` are enforced on
``/upload/agent`` before payment verification or object storage.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import logging
import os
import time
import uuid
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Annotated, Literal

import bittensor
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from pydantic import UUID4
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models import (
    EvalPricingResponse,
    UploadAgentResponse,
    UploadCheckRequest,
    UploadCheckResponse,
)
from ditto.api_models.upload import (
    _BLOCK_HASH_PATTERN,
    _SHA256_PATTERN,
    _SIGNATURE_HEX_PATTERN,
    _SS58_PATTERN,
)
from ditto.api_models.upload_credits import (
    UploadCreditsRequest,
    UploadCreditsResponse,
)
from ditto.api_server.cla import (
    CLA_REQUIRED_ERROR_CODE,
    ClaConsentRequired,
    evaluate_cla_gate,
    record_shadow_upload,
)
from ditto.api_server.contributor_identity import (
    ContributorProofRejected,
    finalized_owner,
)
from ditto.api_server.dependencies import (
    get_chain_client,
    get_embedder,
    get_payment_verifier,
    get_session,
    get_storage_client,
)
from ditto.api_server.distinctive_content import extract_items
from ditto.api_server.embedding import Embedder
from ditto.api_server.fingerprint import (
    _excluded_from_fingerprints,
    compute_content_fingerprint,
    compute_embedding_input,
    compute_normalized_source_hash,
    compute_prompt_fingerprint,
)
from ditto.api_server.first_seen_authority import compute_agent_tree_sha256
from ditto.api_server.no_store import no_store
from ditto.api_server.payment_verifier import (
    PaymentProof,
    PaymentRecoveryExpired,
    PaymentReplayedError,
    PaymentVerifier,
    UploadCreditExpired,
    UploadCreditRefused,
)
from ditto.api_server.source_inspect import (
    SourceInspectError,
    validate_upload_archive,
)
from ditto.api_server.storage import S3StorageClient
from ditto.api_server.structural_fingerprint import compute_structural_fingerprint
from ditto.api_server.upload_credits import (
    CREDIT_EXISTS_MESSAGE,
    has_unspent_credit,
    load_upload_credits,
    upload_credits_payload,
)
from ditto.api_server.upload_feedback import (
    hotkey_not_registered_message,
    submission_cooldown_message,
)
from ditto.chain import ChainError
from ditto.db.models import Agent, AgentClaBinding, AgentStatus
from ditto.db.queries.agents import (
    SubmissionCooldownError,
    insert_agent,
    submission_cooldown_decision,
)
from ditto.db.queries.bans import is_hotkey_banned
from ditto.db.queries.contributor_identity import lock_identity_writes
from ditto.db.queries.first_seen_log import append_first_seen_entry
from ditto.db.queries.name_claims import upload_name_is_reserved
from ditto.db.queries.payments import (
    GRANTED_CREDIT_OTHER_OWNER,
    GRANTED_CREDIT_USED,
    consume_evaluation_credit,
    credit_expired,
    credit_expires_at,
    credit_ttl,
    get_agent_for_payment_proof,
    get_evaluation_payment_for_proof,
    get_generator_payment_for_proof,
    get_readmission_payment_for_proof,
    get_same_owner_agent_by_sha,
    insert_evaluation_payment,
    is_granted_credit,
)
from ditto.db.queries.readmission import (
    classify_upload_readmission,
    get_upload_readmission,
    record_upload_readmission,
)
from ditto.db.queries.readmission_gate import (
    announcement_in_effect,
    current_readmission_activation,
)
from ditto.db.queries.scores import emission_owner
from ditto.db.queries.submission_settings import (
    UPLOAD_ADMISSION_TTL,
    consume_or_enforce_upload_admission,
    effective_submission_settings,
    get_upload_admission,
    get_upload_admission_for_coldkey,
    lock_upload_admission_coldkey,
    release_upload_admission_for_exact_retry,
    reserve_upload_admission,
)
from ditto.db.queries.unreleased_copy import store_items as store_distinctive_items

if TYPE_CHECKING:
    from ditto.chain import ChainClient
    from ditto.db.models import EvaluationPayment, UploadReadmission

logger = logging.getLogger(__name__)

_UPLOAD_ARCHIVE_DETAILS = {
    "archive-not-gzip": "archive is not a gzip-compressed tar",
    "archive-unreadable": "archive is not a readable gzip-compressed tar",
    "artifact-too-many-members": "archive contains too many members",
    "artifact-too-large": "archive expands beyond the safety limit",
    "archive-unsafe-path": "archive contains an unsafe path",
    "archive-duplicate-path": "archive contains a duplicate path",
    "archive-special-file": "archive contains a link or special file",
    "archive-missing-dockerfile": "Dockerfile is missing from the archive root",
    "archive-dockerfile-unreadable": "Dockerfile is not valid UTF-8 text",
}

router = APIRouter(prefix="/upload", tags=["upload"])

UPLOAD_SIGNATURE_MAX_SKEW_SECONDS = 300

# `/upload/check` + `/upload/agent` failure codes live in the 1xxx
# agent-side range per CODE-REVIEW-CHECKLIST.md. New codes added here
# go in 110x.
ERROR_CODE_BAD_SIGNATURE = 1100
ERROR_CODE_HOTKEY_NOT_REGISTERED = 1101
ERROR_CODE_TARBALL_TOO_LARGE = 1102
ERROR_CODE_HOTKEY_BANNED = 1103
ERROR_CODE_IDENTICAL_SUBMISSION = 1104
ERROR_CODE_SUBMISSION_COOLDOWN = 1105
# 1106 is CLA_REQUIRED_ERROR_CODE (ditto.api_server.cla).
ERROR_CODE_UPLOAD_CREDIT_AVAILABLE = 1107

DEFAULT_MAX_TARBALL_SIZE_BYTES = 20 * 1024 * 1024


def _tarball_size_cap_from_env() -> int:
    """Return upload cap, keeping the competition default explicit.

    Rust starter-kit submissions with bundled model fixtures are expected to
    stay below the launch cap. Operators may still override it explicitly for
    local/dev runs or emergency changes.
    """
    raw = os.environ.get("DITTO_MAX_TARBALL_SIZE_BYTES", "").strip()
    if not raw:
        return DEFAULT_MAX_TARBALL_SIZE_BYTES
    try:
        value = int(raw)
    except ValueError:
        logger.warning(
            "invalid DITTO_MAX_TARBALL_SIZE_BYTES=%r; falling back to 20 MiB",
            raw,
        )
        return DEFAULT_MAX_TARBALL_SIZE_BYTES
    if value <= 0:
        logger.warning(
            "non-positive DITTO_MAX_TARBALL_SIZE_BYTES=%r; falling back to 20 MiB",
            raw,
        )
        return DEFAULT_MAX_TARBALL_SIZE_BYTES
    return value


# Hard cap shared with /upload/check. Tarballs above this size are
# rejected; /upload/check enforces it from the miner-reported header,
# /upload/agent enforces it from the actual streamed bytes.
MAX_TARBALL_SIZE_BYTES = _tarball_size_cap_from_env()

# Streaming read chunk size. 256 KiB keeps memory bounded while letting
# size + sha256 update incrementally without re-reading the body.
_CHUNK_SIZE_BYTES = 256 * 1024


def _as_utc(timestamp: datetime) -> datetime:
    return timestamp.replace(tzinfo=UTC) if timestamp.tzinfo is None else timestamp


def _payment_recovery_expired(block_timestamp: datetime) -> bool:
    return _as_utc(block_timestamp) + UPLOAD_ADMISSION_TTL <= datetime.now(UTC)


def _ensure_payment_recovery_fresh(block_timestamp: datetime) -> None:
    if _payment_recovery_expired(block_timestamp):
        raise PaymentRecoveryExpired(
            f"payment at {_as_utc(block_timestamp).isoformat()} is outside the "
            "24-hour window"
        )


def _ensure_credit_fresh(credit: EvaluationPayment) -> None:
    """A credit expires on its own clock: 24 h, 30 days for a credit a refused
    readmission banked (SN-485), or 90 days for one an operator granted."""
    if credit_expired(credit):
        if is_granted_credit(credit):
            expired_at = credit_expires_at(credit)
            raise UploadCreditExpired(
                "This free upload credit expired on "
                f"{expired_at:%B} {expired_at.day}, {expired_at.year}. Nothing was "
                "charged. Run `ditto credits` to see if you have another."
            )
        window = credit_ttl(credit)
        span = "24-hour" if window <= timedelta(hours=24) else f"{window.days}-day"
        raise PaymentRecoveryExpired(
            f"payment credit from {_as_utc(credit.timestamp).isoformat()} is outside "
            f"the {span} window"
        )


async def _ensure_granted_credit_owner(
    chain: ChainClient, *, hotkey: str, granted_to: str
) -> None:
    """Refuse a granted credit unless its owner owns ``hotkey`` on chain now.

    A granted credit belongs to a coldkey, so any registered hotkey of that owner
    can spend it. The owner is read from chain storage at the finalized head, not
    from the metagraph cache or from anything the uploader sent.
    """
    try:
        owner = (await finalized_owner(chain, hotkey)).coldkey
    except ContributorProofRejected:
        owner = None
    except ChainError as e:
        logger.warning(f"chain unreachable during credit owner check: {e}")
        raise HTTPException(
            status_code=503, detail="chain unavailable; retry shortly"
        ) from e
    if owner != granted_to:
        raise UploadCreditRefused(GRANTED_CREDIT_OTHER_OWNER)


async def _spent_proof(
    session: AsyncSession,
    chain: ChainClient,
    *,
    hotkey: str,
    payment: EvaluationPayment | None,
    detail: str,
) -> Exception:
    """The refusal for a proof that already funded another upload.

    A granted credit's reference can be computed from a public agent ID, so only
    its owner is told what became of it.
    """
    if payment is None or not is_granted_credit(payment):
        return PaymentReplayedError(detail)
    granted_to = payment.miner_coldkey
    await _release_connection(session)
    await _ensure_granted_credit_owner(chain, hotkey=hotkey, granted_to=granted_to)
    return UploadCreditRefused(GRANTED_CREDIT_USED)


async def _release_connection(session: AsyncSession) -> None:
    """End the read transaction so no pooled connection waits on the chain."""
    if session.in_transaction():
        rollback_result = session.rollback()
        if inspect.isawaitable(rollback_result):
            await rollback_result


async def _ensure_granted_credit_usable(
    session: AsyncSession,
    chain: ChainClient,
    *,
    hotkey: str,
    credit: EvaluationPayment,
) -> None:
    """Refuse another owner first, and only then an expired credit."""
    granted_to = credit.miner_coldkey
    expired: Exception | None = None
    try:
        _ensure_credit_fresh(credit)
    except UploadCreditExpired as error:
        expired = error
    await _release_connection(session)
    await _ensure_granted_credit_owner(chain, hotkey=hotkey, granted_to=granted_to)
    if expired is not None:
        raise expired


async def _readmission_lane_replay(
    session: AsyncSession, *, block_hash: str, extrinsic_index: int
) -> None:
    """Refuse a proof the readmission lane holds (it never funds an upload).

    A credited readmission also banks an ``evaluation_payments`` credit, which
    the caller looks up first; only a proof that is in the readmission lane
    alone reaches this check.
    """
    if await get_readmission_payment_for_proof(
        session, block_hash=block_hash, extrinsic_index=extrinsic_index
    ):
        raise PaymentReplayedError("payment proof already paid a readmission")


ChainDep = Annotated["ChainClient", Depends(get_chain_client)]
PaymentVerifierDep = Annotated[PaymentVerifier, Depends(get_payment_verifier)]
StorageDep = Annotated[S3StorageClient, Depends(get_storage_client)]
EmbedderDep = Annotated[Embedder, Depends(get_embedder)]
SessionDep = Annotated[AsyncSession, Depends(get_session)]


@router.get("/eval-pricing", response_model=EvalPricingResponse)
async def eval_pricing(request: Request, session: SessionDep) -> EvalPricingResponse:
    """Quote the operator-controlled, TAO-denominated upload fee."""
    config = request.app.state.config
    settings = await effective_submission_settings(
        session, default_payment_address=config.upload_payment_address
    )

    return EvalPricingResponse(
        amount_rao=settings.fee_amount_rao,
        send_address=settings.payment_address,
    )


@router.post(
    "/credits",
    response_model=UploadCreditsResponse,
    dependencies=[Depends(no_store)],
)
async def upload_credits(
    request: Request, body: UploadCreditsRequest, chain: ChainDep, session: SessionDep
) -> UploadCreditsResponse:
    """The free upload credits of the coldkey that owns the signing hotkey.

    Reading this uses nothing. A credit is used by sending its ``proof`` with an
    upload, and ``/upload/agent`` reads the owner from the chain again then.
    """
    if not _signature_is_fresh(
        body.signature_timestamp, body.signature_nonce
    ) or not _verify_signature(
        body.hotkey,
        upload_credits_payload(
            hotkey=body.hotkey,
            signature_timestamp=body.signature_timestamp,
            signature_nonce=body.signature_nonce,
        ),
        body.signature,
    ):
        raise HTTPException(400, "signature did not verify against the hotkey")
    return await load_upload_credits(
        session,
        chain,
        hotkey=body.hotkey,
        netuid=request.app.state.config.chain.netuid,
        with_proof=True,
    )


async def _cla_check_message(
    session: AsyncSession,
    *,
    body: UploadCheckRequest,
    netuid: int,
    block_hash: str | None = None,
) -> str | None:
    cla = await evaluate_cla_gate(session, netuid=netuid, hotkey=body.hotkey)
    if cla.allowed:
        return None
    effective_block_hash = (
        block_hash if block_hash is not None else body.payment_block_hash
    )
    if effective_block_hash is None or body.payment_extrinsic_index is None:
        return cla.message
    # Mirror the multipart commit, which settles the proof itself before its
    # CLA gate: an exact retry returns the original artifact, while another
    # upload's proof or another hotkey's credit is a 3207 replay, and an
    # expired credit is a payment-recovery-expired refusal; signing cannot fix
    # either. The proof check below reports those, so consent is never the
    # answer for such a proof.
    if await get_agent_for_payment_proof(
        session,
        block_hash=effective_block_hash,
        extrinsic_index=body.payment_extrinsic_index,
    ):
        return None
    credit = await get_evaluation_payment_for_proof(
        session,
        block_hash=effective_block_hash,
        extrinsic_index=body.payment_extrinsic_index,
    )
    if credit and (
        credit.agent_id is not None
        or (credit.miner_hotkey != body.hotkey and not is_granted_credit(credit))
        or credit_expired(credit)
    ):
        return None
    if credit is None and await get_readmission_payment_for_proof(
        session,
        block_hash=effective_block_hash,
        extrinsic_index=body.payment_extrinsic_index,
    ):
        return None
    return cla.message


@router.post("/check", response_model=UploadCheckResponse)
async def check(
    request: Request,
    body: UploadCheckRequest,
    chain: ChainDep,
    verifier: PaymentVerifierDep,
    session: SessionDep,
) -> UploadCheckResponse:
    """Pre-payment dry-run validation.

    Aggregates every failed check into ``error_codes`` + ``messages`` so
    the miner CLI sees every reason in one round trip. ``file_size_bytes``
    is miner-reported and unverified at this endpoint; the next-PR
    ``/upload/agent`` re-derives it from the actual tarball bytes.
    """
    chain_config = request.app.state.config.chain
    netuid = chain_config.netuid
    codes: list[int] = []
    messages: list[str] = []

    # 1. Verify the short-lived, request-specific hotkey signature.
    signature_valid = _verify_upload_signature(
        body.hotkey,
        body.sha256,
        body.signature,
        body.signature_timestamp,
        body.signature_nonce,
    )
    if not signature_valid:
        codes.append(ERROR_CODE_BAD_SIGNATURE)
        messages.append("signature did not verify against the hotkey")

    # 2. Hotkey registered. On a chain outage we return 503 instead of a
    #    silent false-pass or a false 1101, either of which lies to miners.
    #    A metagraph-cache miss is re-read from chain storage before it
    #    becomes a 1101, but only for a signed request: an unauthenticated
    #    hotkey gets the cache's answer, labelled as such.
    try:
        registration = await chain.get_hotkey_registration(
            body.hotkey, netuid=netuid, confirm_absence=signature_valid
        )
    except ChainError as e:
        logger.warning(f"chain unreachable during /upload/check: {e}")
        raise HTTPException(
            status_code=503, detail="chain unavailable; retry shortly"
        ) from e
    owner_coldkey = registration.coldkey
    if not registration.registered:
        codes.append(ERROR_CODE_HOTKEY_NOT_REGISTERED)
        messages.append(hotkey_not_registered_message(registration))

    # 3. Tarball size cap.
    if body.file_size_bytes > MAX_TARBALL_SIZE_BYTES:
        codes.append(ERROR_CODE_TARBALL_TOO_LARGE)
        messages.append(f"tarball exceeds {MAX_TARBALL_SIZE_BYTES} bytes")

    # 4. Hotkey-level ban. Reported here (dry run) so a banned miner learns it
    #    before spending TAO; /upload/agent enforces it as a hard 403.
    banned = await is_hotkey_banned(session, hotkey=body.hotkey)
    if banned:
        codes.append(ERROR_CODE_HOTKEY_BANNED)
        messages.append("hotkey is banned from submitting")

    # Consent is checked before admission or a new payment. An exact retry of
    # an already accepted artifact is not a new contribution. The optional name
    # is a dry-run hint for newer clients; reservations bind hotkey/SHA, and
    # the multipart commit always rechecks the exact stored name.
    if signature_valid and not banned:
        cla_message = await _cla_check_message(session, body=body, netuid=netuid)
        if cla_message is not None:
            codes.append(CLA_REQUIRED_ERROR_CODE)
            messages.append(cla_message)

    # 5. Stop the common accidental duplicate before the miner pays. A second
    # independently seeded run remains available, but it must be explicit.
    duplicate = None
    if (
        signature_valid
        and owner_coldkey is not None
        and not banned
        and not body.allow_identical_rescore
        and body.payment_block_hash is None
    ):
        duplicate = await get_same_owner_agent_by_sha(
            session, miner_coldkey=owner_coldkey, sha256=body.sha256
        )
        if duplicate:
            codes.append(ERROR_CODE_IDENTICAL_SUBMISSION)
            messages.append(
                "The previous submission cannot be resubmitted. "
                "Please try again after updating."
            )

    # 6. Never quote a payment to an owner who has a free upload credit, unless
    # the miner chose to pay. A current CLI has already offered the credit; one
    # that predates credits stops here before it can send TAO. Only the hotkey's
    # holder is told, and the owner is the finalized one, as in the lookup.
    if (
        signature_valid
        and owner_coldkey is not None
        and not banned
        and duplicate is None
        and body.payment_block_hash is None
        and not body.pay_without_credit
    ):
        await _release_connection(session)
        credit_exists = await has_unspent_credit(session, chain, hotkey=body.hotkey)
    else:
        credit_exists = False
    if credit_exists:
        codes.append(ERROR_CODE_UPLOAD_CREDIT_AVAILABLE)
        messages.append(CREDIT_EXISTS_MESSAGE)

    settings = await effective_submission_settings(
        session,
        default_payment_address=request.app.state.config.upload_payment_address,
    )
    # SN-485: once the readmission fee is active, an explicit identical
    # rescore of the owner's own agent is a readmission. Same fee, same
    # cooldown; the label tells the miner before they pay.
    readmission_of = None
    if (
        signature_valid
        and owner_coldkey is not None
        and not banned
        and body.allow_identical_rescore
        and announcement_in_effect(settings)
        and (
            # A proof that already funded an exact committed upload recovers
            # that upload; an unused proof or credit labels like a new one.
            body.payment_block_hash is None
            or (
                body.payment_extrinsic_index is not None
                and await get_agent_for_payment_proof(
                    session,
                    block_hash=body.payment_block_hash,
                    extrinsic_index=body.payment_extrinsic_index,
                )
                is None
            )
        )
        and (await current_readmission_activation(session, settings=settings)).active
    ):
        # Label against the owner the commit will use: an unused credit of this
        # hotkey commits under its payment-time coldkey, not the hotkey's
        # current chain owner, so the preview must match that lineage.
        credit = (
            await get_evaluation_payment_for_proof(
                session,
                block_hash=body.payment_block_hash,
                extrinsic_index=body.payment_extrinsic_index,
            )
            if body.payment_block_hash is not None
            and body.payment_extrinsic_index is not None
            else None
        )
        label_coldkey = (
            credit.miner_coldkey
            if credit is not None
            and credit.agent_id is None
            # A granted credit needs its owner to be the chain owner, so it adds
            # nothing here and must not label against anyone else.
            and not is_granted_credit(credit)
            and credit.miner_hotkey == body.hotkey
            and credit.miner_coldkey is not None
            else owner_coldkey
        )
        lineage = await get_same_owner_agent_by_sha(
            session, miner_coldkey=label_coldkey, sha256=body.sha256
        )
        readmission_of = lineage.agent_id if lineage is not None else None
    reserved_admission = (
        await get_upload_admission_for_coldkey(session, miner_coldkey=owner_coldkey)
        if owner_coldkey is not None
        else None
    )
    if reserved_admission is not None and _as_utc(
        reserved_admission.expires_at
    ) <= datetime.now(UTC):
        reserved_admission = None
    expected_recovery_amount_rao = (
        reserved_admission.fee_amount_rao
        if reserved_admission is not None
        else settings.fee_amount_rao
    )
    recovery_legacy_amount_cutoff_at = (
        reserved_admission.legacy_payment_cutoff_at
        if reserved_admission is not None
        else None
    )
    recovery_payment_send_address = (
        reserved_admission.payment_send_address
        if reserved_admission is not None
        and reserved_admission.payment_send_address is not None
        else settings.payment_address
    )
    recovery_payment_verified = False
    verified_block_hash: str | None = None
    if (
        not codes
        and body.payment_block_hash is not None
        and body.payment_block_number is not None
        and body.payment_extrinsic_index is not None
    ):
        payment_record = await get_evaluation_payment_for_proof(
            session,
            block_hash=body.payment_block_hash,
            extrinsic_index=body.payment_extrinsic_index,
        )
        if payment_record is not None:
            if payment_record.agent_id is not None:
                existing = await get_agent_for_payment_proof(
                    session,
                    block_hash=body.payment_block_hash,
                    extrinsic_index=body.payment_extrinsic_index,
                )
                # Pre-CLA clients omit the optional name; the multipart commit
                # still compares the stored one.
                if not (
                    existing is not None
                    and existing.miner_hotkey == body.hotkey
                    and existing.sha256 == body.sha256
                    and (body.name is None or existing.name == body.name)
                ):
                    raise await _spent_proof(
                        session,
                        chain,
                        hotkey=body.hotkey,
                        payment=payment_record,
                        detail="payment proof already used",
                    )
                recovery_payment_verified = True
            elif is_granted_credit(payment_record):
                await _ensure_granted_credit_usable(
                    session, chain, hotkey=body.hotkey, credit=payment_record
                )
                recovery_payment_verified = True
            elif payment_record.miner_hotkey != body.hotkey:
                raise PaymentReplayedError(
                    "payment credit belongs to a different hotkey"
                )
            else:
                _ensure_credit_fresh(payment_record)
                recovery_payment_verified = True
        else:
            if await get_generator_payment_for_proof(
                session,
                block_hash=body.payment_block_hash,
                extrinsic_index=body.payment_extrinsic_index,
            ):
                raise PaymentReplayedError(
                    "payment proof already funded a generator upload"
                )
            await _readmission_lane_replay(
                session,
                block_hash=body.payment_block_hash,
                extrinsic_index=body.payment_extrinsic_index,
            )
            # The replay lookup autobegins a read transaction. Do not hold a
            # pooled connection across the recovery proof's chain reads.
            if session.in_transaction():
                rollback_result = session.rollback()
                if inspect.isawaitable(rollback_result):
                    await rollback_result
            try:
                verified = await verifier.verify_payment(
                    PaymentProof(
                        block_hash=body.payment_block_hash,
                        block_number=body.payment_block_number,
                        extrinsic_index=body.payment_extrinsic_index,
                    ),
                    expected_hotkey=body.hotkey,
                    expected_amount_rao=expected_recovery_amount_rao,
                    legacy_amount_cutoff_at=recovery_legacy_amount_cutoff_at,
                    expected_send_address=recovery_payment_send_address,
                )
            except ChainError as e:
                logger.warning(f"chain unreachable during /upload/check recovery: {e}")
                raise HTTPException(
                    status_code=503, detail="chain unavailable; retry shortly"
                ) from e
            _ensure_payment_recovery_fresh(verified.block_timestamp)
            verified_block_hash = verified.block_hash.lower()
            recovery_payment_verified = True
            if verified.miner_coldkey != owner_coldkey:
                raise PaymentReplayedError(
                    "payment owner no longer matches this admission reservation"
                )

    retry_at = None
    if (
        duplicate is None
        and owner_coldkey is not None
        and not recovery_payment_verified
    ):
        decision = await submission_cooldown_decision(
            session,
            miner_coldkey=owner_coldkey,
            miner_hotkey=body.hotkey,
            cooldown=timedelta(seconds=settings.cooldown_seconds),
        )
        if decision is not None:
            retry_at = decision.retry_at
            codes.append(ERROR_CODE_SUBMISSION_COOLDOWN)
            messages.append(
                submission_cooldown_message(
                    retry_at, owner_override=decision.owner_override
                )
            )

    admission = None
    if not codes and body.reserve_submission_slot:
        assert owner_coldkey is not None
        if session.in_transaction():
            rollback_result = session.rollback()
            if inspect.isawaitable(rollback_result):
                await rollback_result
        try:
            async with session.begin():
                await lock_identity_writes(session, namespace="cla-policy", shared=True)
                # Evaluate consent after the coldkey wait: an agreement that took
                # effect while this check waited applies to it.
                await lock_upload_admission_coldkey(session, owner_coldkey)
                cla_message = await _cla_check_message(
                    session,
                    body=body,
                    netuid=netuid,
                    block_hash=verified_block_hash,
                )
                if cla_message is not None:
                    raise ClaConsentRequired(cla_message)
                settings = await effective_submission_settings(
                    session,
                    default_payment_address=request.app.state.config.upload_payment_address,
                )
                admission = await reserve_upload_admission(
                    session,
                    miner_coldkey=owner_coldkey,
                    miner_hotkey=body.hotkey,
                    sha256=body.sha256,
                    settings=settings,
                    replace_existing=recovery_payment_verified,
                )
        except ClaConsentRequired as exc:
            codes.append(CLA_REQUIRED_ERROR_CODE)
            messages.append(str(exc))
        except SubmissionCooldownError as exc:
            retry_at = exc.retry_at
            codes.append(ERROR_CODE_SUBMISSION_COOLDOWN)
            messages.append(
                submission_cooldown_message(retry_at, owner_override=exc.owner_override)
            )

    payment_required = not codes and not recovery_payment_verified
    return UploadCheckResponse(
        ok=not codes,
        error_codes=codes,
        messages=messages,
        payment_required=payment_required,
        identical_agent_id=duplicate.agent_id if duplicate else None,
        identical_agent_status=duplicate.status if duplicate else None,
        readmission_kind="identical_rescore" if readmission_of else None,
        readmission_of_agent_id=readmission_of,
        retry_at=retry_at,
        admission_token=admission.token if admission else None,
        admission_expires_at=admission.expires_at if admission else None,
        cooldown_seconds=settings.cooldown_seconds,
        payment_amount_rao=(
            admission.fee_amount_rao
            if admission is not None and payment_required
            else None
        ),
        payment_send_address=(
            admission.payment_send_address
            if admission is not None and payment_required
            else None
        ),
        # Always reported, not only alongside 1101. A client that acts on
        # chain must bind to the deployment's own target rather than to its
        # local configuration; the disagreement it guards against is
        # invisible when the hotkey is unregistered on both subnets.
        netuid=netuid,
        subtensor_network=chain_config.subtensor_network,
    )


@router.post(
    "/agent",
    response_model=UploadAgentResponse,
    response_model_exclude_defaults=True,
    status_code=200,
)
async def upload_agent(
    request: Request,
    agent_tar: Annotated[UploadFile, File(description="gzipped tarball, <=20 MB")],
    hotkey: Annotated[str, Form(pattern=_SS58_PATTERN)],
    sha256: Annotated[str, Form(pattern=_SHA256_PATTERN)],
    # The 64-character cap is a chosen value rather than a spec mandate;
    # ``agents.name`` is TEXT in the schema and the cap is the only
    # defense against pathological values polluting logs / dashboards.
    name: Annotated[str, Form(min_length=1, max_length=64)],
    signature: Annotated[str, Form(pattern=_SIGNATURE_HEX_PATTERN)],
    signature_timestamp: Annotated[int, Form(ge=1, le=2**63 - 1)],
    signature_nonce: Annotated[UUID4, Form()],
    payment_block_hash: Annotated[str, Form(pattern=_BLOCK_HASH_PATTERN)],
    payment_block_number: Annotated[int, Form(ge=1)],
    payment_extrinsic_index: Annotated[int, Form(ge=0)],
    chain: ChainDep,
    verifier: PaymentVerifierDep,
    storage: StorageDep,
    embedder: EmbedderDep,
    session: SessionDep,
    allow_identical_rescore: Annotated[bool, Form()] = False,
    admission_token: Annotated[uuid.UUID | None, Form()] = None,
) -> UploadAgentResponse:
    """Full upload submission with proof of payment.

    Ordering is cheap-before-expensive so a rejection costs the API the
    minimum work, and every mutation happens after every validation has
    passed:

    1. Form fields auto-validated by FastAPI regex (already done by
       the time this body runs; malformed input returns 422).
    2. Fresh domain-separated upload signature (CPU only, no I/O; 400).
    3. Hotkey registered on the configured netuid (the cached metagraph,
       plus one chain-storage read when the cache lacks the hotkey; 400 if
       absent, 503 if chain unreachable).
    4. Stream tar bytes: size cap (413) + sha256 re-verify (400).
    5. Resolve the proof as an idempotent retry or an available duplicate-upload
       credit. Reusing an assigned proof for different upload data remains a
       3207 replay rejection.
    6. For a fresh proof, run ``PaymentVerifier.verify_payment`` (5 chain calls;
       3201-3206 on payment rejection, 503 if chain unreachable).
    7. Detect byte-identical source under the immutable payment-time coldkey.
       Unless explicitly opted into another seed, preserve the fresh proof as a
       reusable credit and return the original agent without storing a new one.
    8. ``agent_id = uuid4()`` and ``storage.put_object`` (an orphan blob is cheap
       on DB failure;
       orphan agent rows would break the state machine), then compute the
       content fingerprint (best-effort; ``None`` on an unreadable tarball).
    9. Atomic DB tx: insert the agent and either assign a fresh proof or consume
       the locked credit (3207 surfaces if another request won the proof race).
    10. Return ``UploadAgentResponse``.
    """
    netuid = request.app.state.config.chain.netuid

    # 2. Signature verify against the claimed hotkey, sha, time, and nonce.
    if not _verify_upload_signature(
        hotkey, sha256, signature, signature_timestamp, signature_nonce
    ):
        raise HTTPException(
            status_code=400, detail="signature did not verify against the hotkey"
        )

    # 2b. Hotkey-level ban. Checked right after the (CPU-only) signature proves
    #     the caller owns the hotkey and before any chain/payment/storage work,
    #     so a banned miner is rejected as cheaply as possible.
    if await is_hotkey_banned(session, hotkey=hotkey):
        raise HTTPException(status_code=403, detail="hotkey is banned from submitting")

    # The ban check autobegan a transaction on the pooled session. End it NOW:
    # nothing until the atomic insert (step 8) touches the database, and holding
    # a checked-out connection across the slow middle — streaming the tarball
    # from a possibly-slow miner, chain payment verification, the storage write,
    # and the CPU-bound fingerprint computes — starves the pool under concurrent
    # uploads (the 2026-07-16 outage: idle-in-transaction sessions pinned every
    # slot while requests queued 30s for a connection).
    if session.in_transaction():
        rollback_result = session.rollback()
        if inspect.isawaitable(rollback_result):
            await rollback_result

    # 3. Hotkey must be registered on this subnet. Chain outage surfaces
    # as 503; falling through would silently accept off-subnet hotkeys. A
    # metagraph-cache miss is re-read from chain storage before refusing.
    try:
        registration = await chain.get_hotkey_registration(hotkey, netuid=netuid)
    except ChainError as e:
        logger.warning(f"chain unreachable during /upload/agent: {e}")
        raise HTTPException(
            status_code=503, detail="chain unavailable; retry shortly"
        ) from e
    if not registration.registered:
        raise HTTPException(
            status_code=400, detail=hotkey_not_registered_message(registration)
        )

    # 4. Stream the tar; enforce size cap + recompute sha256 on bytes.
    tar_bytes, actual_sha = await _read_tar_capped_with_sha(
        agent_tar, MAX_TARBALL_SIZE_BYTES
    )
    if actual_sha != sha256:
        raise HTTPException(
            status_code=400, detail="sha256 of received tarball does not match claim"
        )

    # 5. An upstream/proxy failure can hide the 200 after the original atomic
    # commit. Authenticate and re-hash first, then recover only an *exact* retry.
    # The payment proof remains non-transferable: changing hotkey, name, or bytes
    # keeps the existing 3207 replay rejection.
    retry_identity = _RetryIdentity(
        payment_block_hash=payment_block_hash,
        payment_extrinsic_index=payment_extrinsic_index,
        hotkey=hotkey,
        name=name,
        sha256=sha256,
        admission_token=admission_token,
    )
    existing = await get_agent_for_payment_proof(
        session,
        block_hash=payment_block_hash,
        extrinsic_index=payment_extrinsic_index,
    )
    if existing:
        recovered = await _exact_retry_of_accepted_upload(
            session, retry_identity, existing=existing
        )
        if recovered is not None:
            return recovered
        raise await _spent_proof(
            session,
            chain,
            hotkey=hotkey,
            payment=await get_evaluation_payment_for_proof(
                session,
                block_hash=payment_block_hash,
                extrinsic_index=payment_extrinsic_index,
            ),
            detail="payment proof already used by a different upload",
        )

    # From here on, a concurrent identical request that commits first can
    # cause a refusal (consent, the proof, the admission). Every such refusal
    # goes through the exact-retry check so the loser reports the original.
    # Refusals about the proof itself come before consent: signing the CLA
    # cannot make another upload's proof, another hotkey's credit or an expired
    # credit usable, so the caller must learn that first (the 3207 replay
    # contract).
    payment_record = await get_evaluation_payment_for_proof(
        session,
        block_hash=payment_block_hash,
        extrinsic_index=payment_extrinsic_index,
    )
    if payment_record and payment_record.agent_id is not None:
        recovered = await _exact_retry_of_accepted_upload(session, retry_identity)
        if recovered is not None:
            return recovered
        raise await _spent_proof(
            session,
            chain,
            hotkey=hotkey,
            payment=payment_record,
            detail="payment proof already used by a different upload",
        )
    if payment_record is None and await get_generator_payment_for_proof(
        session,
        block_hash=payment_block_hash,
        extrinsic_index=payment_extrinsic_index,
    ):
        raise PaymentReplayedError("payment proof already funded a generator upload")
    if payment_record is None:
        await _readmission_lane_replay(
            session,
            block_hash=payment_block_hash,
            extrinsic_index=payment_extrinsic_index,
        )
    granted_credit = bool(payment_record and is_granted_credit(payment_record))
    if payment_record and not granted_credit and payment_record.miner_hotkey != hotkey:
        raise PaymentReplayedError("payment credit belongs to a different hotkey")
    if payment_record:
        try:
            if granted_credit:
                await _ensure_granted_credit_usable(
                    session, chain, hotkey=hotkey, credit=payment_record
                )
                # The chain read ended the transaction; read the row again.
                await session.refresh(payment_record)
            else:
                _ensure_credit_fresh(payment_record)
        except PaymentRecoveryExpired as exc:
            return await _refuse_unless_exact_retry(session, exc, retry_identity)
    cla = await evaluate_cla_gate(session, netuid=netuid, hotkey=hotkey)
    if not cla.allowed:
        return await _refuse_unless_exact_retry(
            session, ClaConsentRequired(cla.message), retry_identity
        )
    using_credit = bool(payment_record)
    credit_owner_coldkey = payment_record.miner_coldkey if payment_record else None
    admission = (
        await get_upload_admission(session, token=admission_token)
        if admission_token is not None
        else None
    )
    if admission is not None and (
        admission.miner_hotkey != hotkey or admission.sha256 != sha256
    ):
        admission = None
    if admission is not None:
        expected_amount_rao = admission.fee_amount_rao
        legacy_payment_cutoff_at = admission.legacy_payment_cutoff_at
        expected_send_address = (
            admission.payment_send_address
            or request.app.state.config.upload_payment_address
        )
    else:
        settings = await effective_submission_settings(
            session,
            default_payment_address=request.app.state.config.upload_payment_address,
        )
        expected_amount_rao = settings.fee_amount_rao
        legacy_payment_cutoff_at = None
        expected_send_address = settings.payment_address

    # The replay lookup autobegan a read transaction. Release that pooled
    # connection before the slow chain/storage/fingerprint work below.
    if session.in_transaction():
        rollback_result = session.rollback()
        if inspect.isawaitable(rollback_result):
            await rollback_result

    # Structural checks run before chain payment verification and storage, so a
    # junk or hostile archive never occupies a screener slot or an object.
    # Exact retries of an already accepted upload returned above.
    try:
        await asyncio.to_thread(validate_upload_archive, tar_bytes)
    except SourceInspectError as exc:
        # A per-file limit names the miner's own file and the fix; every other
        # archive code keeps its fixed public sentence.
        detail = (
            str(exc)
            if exc.code == "source-file-limit"
            else _UPLOAD_ARCHIVE_DETAILS.get(exc.code, exc.code)
        )
        raise HTTPException(status_code=400, detail=detail) from exc

    # 6. Chain-side verification. Typed PaymentVerifierError subclasses
    # are mapped to 3201-3206 by the envelope handler; we re-raise them
    # unchanged. A bare ChainError surfaces when one of the verifier's
    # five chain reads cannot reach the configured backends, which we treat as
    # a 503 to match the shipped /upload/check pattern around
    # chain.get_hotkey_registration.
    verified = None
    effective_block_hash = payment_block_hash.lower()
    if using_credit:
        assert credit_owner_coldkey is not None
        owner_coldkey = credit_owner_coldkey
        if granted_credit:
            await _ensure_granted_credit_owner(
                chain, hotkey=hotkey, granted_to=owner_coldkey
            )
    else:
        try:
            verified = await verifier.verify_payment(
                PaymentProof(
                    block_hash=payment_block_hash,
                    block_number=payment_block_number,
                    extrinsic_index=payment_extrinsic_index,
                ),
                expected_hotkey=hotkey,
                expected_amount_rao=expected_amount_rao,
                legacy_amount_cutoff_at=legacy_payment_cutoff_at,
                expected_send_address=expected_send_address,
            )
        except ChainError as e:
            logger.warning(f"chain unreachable during /upload/agent verify: {e}")
            raise HTTPException(
                status_code=503, detail="chain unavailable; retry shortly"
            ) from e
        _ensure_payment_recovery_fresh(verified.block_timestamp)
        owner_coldkey = verified.miner_coldkey
        effective_block_hash = verified.block_hash.lower()
        retry_identity = replace(
            retry_identity, payment_block_hash=effective_block_hash
        )

    duplicate = await get_same_owner_agent_by_sha(
        session, miner_coldkey=owner_coldkey, sha256=sha256
    )
    # Read before a rollback expires the row: an explicit identical rescore
    # is the readmission lineage (SN-485).
    identical_lineage_id = duplicate.agent_id if duplicate is not None else None
    if duplicate and not allow_identical_rescore:
        assert duplicate.version is not None
        duplicate_agent_id = duplicate.agent_id
        duplicate_version = duplicate.version
        duplicate_status = duplicate.status
        if not using_credit:
            assert verified is not None
            if session.in_transaction():
                rollback_result = session.rollback()
                if inspect.isawaitable(rollback_result):
                    await rollback_result
            try:
                async with session.begin():
                    await insert_evaluation_payment(
                        session,
                        verified=verified,
                        credit_for_agent_id=duplicate_agent_id,
                    )
            except PaymentReplayedError:
                recovered = await _exact_retry_of_accepted_upload(
                    session, retry_identity
                )
                if recovered is not None:
                    return recovered
                raced = await get_evaluation_payment_for_proof(
                    session,
                    block_hash=effective_block_hash,
                    extrinsic_index=payment_extrinsic_index,
                )
                if not (
                    raced and raced.agent_id is None and raced.miner_hotkey == hotkey
                ):
                    raise
        # The existing agent's own readmission label, as an exact retry reports.
        duplicate_label = await get_upload_readmission(
            session, agent_id=duplicate_agent_id
        )
        return UploadAgentResponse(
            agent_id=duplicate_agent_id,
            version=duplicate_version,
            status=duplicate_status,
            payment_disposition="reusable_credit",
            credit_for_agent_id=duplicate_agent_id,
            readmission_kind=_label_kind(duplicate_label),
            readmission_of_agent_id=(
                duplicate_label.lineage_agent_id if duplicate_label else None
            ),
        )

    # The duplicate lookup autobegan a read transaction. Do not pin a pooled
    # connection while uploading to storage and computing fingerprints.
    if session.in_transaction():
        rollback_result = session.rollback()
        if inspect.isawaitable(rollback_result):
            await rollback_result

    # 7. Server-generated identity. The CLI cannot pre-supply it.
    agent_id = uuid.uuid4()

    # 8. S3 first: orphan blobs are cheap + invisible to the state
    # machine. Orphan agent rows would surface as undownloadable agents
    # in the validator polling flow.
    await storage.put_object(
        key=f"{agent_id}/agent.tar.gz",
        body=tar_bytes,
        content_type="application/gzip",
    )

    # 7b. Content fingerprint for the anti-copy gate's content-level signal.
    # Computed only now, on an upload that has passed every check, so a rejected
    # submission never pays the unpack cost. Offloaded to a worker thread because
    # it is CPU-bound (gunzip + shingle-hash the whole tree) and would otherwise
    # block the event loop for every concurrent request. Best-effort: an
    # unreadable/empty tarball yields None (the gate then relies on sha256 + size),
    # never a 500.
    content_fingerprint = await asyncio.to_thread(
        compute_content_fingerprint, tar_bytes
    )
    # 7c. exact-repack hash: the canonicalized-source equality signal for the
    # gate (comments/whitespace stripped, files sorted). Same CPU-bound offload +
    # best-effort None contract as the lexical fingerprint above.
    normalized_source_hash = await asyncio.to_thread(
        compute_normalized_source_hash, tar_bytes
    )
    # 7d. prompt-surface sketch (shadow mode): stored for every agent for
    # calibration/retroactive analysis; not yet a hold trigger. Same offload +
    # best-effort None contract.
    prompt_fingerprint = await asyncio.to_thread(compute_prompt_fingerprint, tar_bytes)
    # 7d'. structural (AST-shape) sketch for the anti-copy gate. Platform owns
    # this so validators never need the source tarball; same offload +
    # best-effort None contract.
    structural_fingerprint = await asyncio.to_thread(
        compute_structural_fingerprint, tar_bytes
    )
    # 7e. code embedding (shadow mode): build the canonical input (CPU-bound,
    # offloaded) then embed via the self-hosted service. Disabled by default
    # (null embedder -> None) and best-effort: a slow/unreachable embedder yields a
    # null vector rather than failing the upload. The provenance tag is stored so a
    # model change can drive a re-embed sweep and the gate compares only same-model
    # vectors.
    embed_input = await asyncio.to_thread(compute_embedding_input, tar_bytes)
    code_embedding = await embedder.embed(embed_input) if embed_input else None
    code_embed_model = embedder.model_tag if code_embedding is not None else None
    # 7f. distinctive-item index for the unreleased-copy signal (shadow): the
    # language-agnostic literal/identifier items a cross-language port keeps.
    # Best-effort like the channels above: on failure the row is simply absent
    # and the sentinel indexes the artifact from storage on its next tick.
    try:
        distinctive_items = await asyncio.to_thread(
            extract_items, tar_bytes, excluded=_excluded_from_fingerprints
        )
    except Exception:
        logger.exception("distinctive-item extraction failed")
        distinctive_items = None
    first_seen_config = request.app.state.config.first_seen_log
    agent_tree_sha256 = (
        await asyncio.to_thread(compute_agent_tree_sha256, tar_bytes)
        if first_seen_config.enabled
        else None
    )

    if session.in_transaction():
        rollback_result = session.rollback()
        if inspect.isawaitable(rollback_result):
            await rollback_result

    # 9. Atomic DB tx: agent + payment commit together or roll back
    # together. A replayed payment proof surfaces as PaymentReplayedError
    # (3207) and the envelope handler maps it to HTTP 402.
    try:
        async with session.begin():
            # Match Python/Go reservation order: policy before the coldkey lock
            # acquired by admission consumption. Hold both through commit.
            await lock_identity_writes(session, namespace="cla-policy", shared=True)
            settings = await effective_submission_settings(
                session,
                default_payment_address=request.app.state.config.upload_payment_address,
            )
            await consume_or_enforce_upload_admission(
                session,
                miner_coldkey=owner_coldkey,
                miner_hotkey=hotkey,
                sha256=sha256,
                admission_token=admission_token,
                settings=settings,
            )
            reserved = await upload_name_is_reserved(
                session,
                netuid=netuid,
                agent_name=name,
                miner_hotkey=hotkey,
                miner_coldkey=owner_coldkey,
            )
            if reserved is not None:
                raise HTTPException(status_code=409, detail=reserved)
            # SN-485: whether this upload can be a readmission, resolved once
            # in this transaction and reused by the label below.
            activation = (
                await current_readmission_activation(session, settings=settings)
                if announcement_in_effect(settings)
                else None
            )
            readmission_live = activation is not None and activation.active
            # An identical upload committed by a concurrent request after the
            # lookup above is this rescore's lineage. Re-read it under the
            # coldkey lock, before this agent exists, so the readmission label
            # below is never lost to the race.
            if (
                identical_lineage_id is None
                and allow_identical_rescore
                and readmission_live
            ):
                lineage = await get_same_owner_agent_by_sha(
                    session, miner_coldkey=owner_coldkey, sha256=sha256
                )
                identical_lineage_id = lineage.agent_id if lineage else None
            version = await insert_agent(
                session,
                agent_id=agent_id,
                miner_hotkey=hotkey,
                name=name,
                sha256=sha256,
                size_bytes=len(tar_bytes),
                content_fingerprint=content_fingerprint,
                normalized_source_hash=normalized_source_hash,
                prompt_fingerprint=prompt_fingerprint,
                structural_fingerprint=structural_fingerprint,
                code_embedding=code_embedding,
                code_embed_model=code_embed_model,
            )
            if distinctive_items is not None:
                try:
                    async with session.begin_nested():
                        await store_distinctive_items(
                            session, agent_id=agent_id, extracted=distinctive_items
                        )
                except SQLAlchemyError:
                    logger.exception("distinctive-item index write failed")
            if using_credit:
                locked_credit = await get_evaluation_payment_for_proof(
                    session,
                    block_hash=effective_block_hash,
                    extrinsic_index=payment_extrinsic_index,
                    for_update=True,
                )
                if locked_credit is None:
                    raise PaymentReplayedError("payment credit disappeared")
                await consume_evaluation_credit(
                    session,
                    payment=locked_credit,
                    agent_id=agent_id,
                    miner_hotkey=hotkey,
                    chain_owner=owner_coldkey if granted_credit else None,
                )
            else:
                assert verified is not None
                await insert_evaluation_payment(
                    session, verified=verified, agent_id=agent_id
                )
            # SN-485: label a readmission of the owner's own lineage, only
            # while the fee is active (never retroactively). Same fee and
            # cooldown as any upload; the row is accounting and rules only.
            readmission = None
            if activation is not None and readmission_live:
                readmission = await classify_upload_readmission(
                    session,
                    miner_coldkey=owner_coldkey,
                    sha256=sha256,
                    normalized_source_hash=normalized_source_hash,
                    identical_agent_id=identical_lineage_id,
                )
                if readmission is not None:
                    await record_upload_readmission(
                        session,
                        agent_id=agent_id,
                        label=readmission,
                        bench_version=activation.active_bench_version,
                        miner_coldkey=owner_coldkey,
                    )
            # Decide consent last, after every write that can wait on a lock
            # (the series lock, the credit row, the payment key), so a version
            # that becomes effective during those waits is not missed. The
            # shared policy lock held since the start blocks policy writes, and
            # a refusal rolls every write above back.
            final_cla = await evaluate_cla_gate(session, netuid=netuid, hotkey=hotkey)
            if not final_cla.allowed:
                raise ClaConsentRequired(final_cla.message)
            # Only shadow and enforce return a signature, so an upload while
            # the gate is off binds nothing and stays deletable.
            if final_cla.signature_id is not None:
                session.add(
                    AgentClaBinding(
                        agent_id=agent_id, signature_id=final_cla.signature_id
                    )
                )
                await session.flush()
            # Shadow observations count accepted unsigned artifacts only, so they
            # commit or roll back with this upload.
            await record_shadow_upload(
                session, netuid=netuid, hotkey=hotkey, decision=final_cla
            )
            if first_seen_config.enabled:
                first_seen_signer = first_seen_config.build_signer()
                if first_seen_signer is None:
                    raise RuntimeError(
                        "first-seen commitment log is enabled without a signing key"
                    )
                agent_row = await session.get(Agent, agent_id)
                uploaded_at = (
                    agent_row.created_at if agent_row is not None else datetime.now(UTC)
                )
                await append_first_seen_entry(
                    session,
                    signer=first_seen_signer,
                    artifact_id=agent_id,
                    lane="agent",
                    source_sha256=sha256,
                    tree_sha256=agent_tree_sha256,
                    owner_key=emission_owner(
                        miner_hotkey=hotkey, miner_coldkey=owner_coldkey
                    ),
                    uploaded_at=uploaded_at,
                )
    except (PaymentReplayedError, SubmissionCooldownError, ClaConsentRequired):
        # A concurrent identical retry may have passed the first lookup before
        # the winning request committed; the winner then also consumed the
        # admission (cooldown) or a policy change landed in between. The
        # transaction rolled this request back, so report the original upload
        # if this request is its exact retry.
        recovered = await _exact_retry_of_accepted_upload(session, retry_identity)
        if recovered is not None:
            return recovered
        raise

    logger.info(
        f"upload accepted hotkey={hotkey} agent_id={agent_id} version={version} "
        f"payment={'credit' if using_credit else 'fresh'} "
        f"block_hash={effective_block_hash}"
    )
    return UploadAgentResponse(
        agent_id=agent_id,
        version=version,
        status=AgentStatus.UPLOADED,
        payment_disposition="credit_consumed" if using_credit else "consumed",
        readmission_kind=readmission.kind if readmission is not None else None,
        readmission_of_agent_id=(
            readmission.lineage_agent_id if readmission is not None else None
        ),
    )


def _label_kind(
    label: UploadReadmission | None,
) -> Literal["identical_rescore", "near_duplicate"] | None:
    """The wire kind of a recorded readmission label."""
    if label is None:
        return None
    return (
        "identical_rescore" if label.kind == "identical_rescore" else "near_duplicate"
    )


@dataclass(frozen=True)
class _RetryIdentity:
    """What makes a request an exact retry of an accepted upload."""

    payment_block_hash: str
    payment_extrinsic_index: int
    hotkey: str
    name: str
    sha256: str
    # The temporary reservation a recovery check issued for this retry.
    admission_token: uuid.UUID | None


async def _refuse_unless_exact_retry(
    session: AsyncSession, refusal: Exception, identity: _RetryIdentity
) -> UploadAgentResponse:
    """Report the original upload if this request repeats it, else refuse."""
    recovered = await _exact_retry_of_accepted_upload(session, identity)
    if recovered is not None:
        return recovered
    raise refusal


async def _exact_retry_of_accepted_upload(
    session: AsyncSession, identity: _RetryIdentity, *, existing: Agent | None = None
) -> UploadAgentResponse | None:
    """The original agent when this request exactly repeats an accepted upload.

    The proof stays non-transferable: a different hotkey, name or SHA is not a
    retry. Used by the first proof lookup and after any refusal that a
    concurrent identical request can cause by committing first (the proof, its
    admission or a policy change), so every recovery behaves the same: it
    releases the reservation the retry carried, so that never blocks the next
    upload, and reports the original upload instead of the refusal.
    """
    if existing is None:
        existing = await get_agent_for_payment_proof(
            session,
            block_hash=identity.payment_block_hash,
            extrinsic_index=identity.payment_extrinsic_index,
        )
    if not existing or (existing.miner_hotkey, existing.name, existing.sha256) != (
        identity.hotkey,
        identity.name,
        identity.sha256,
    ):
        return None
    assert existing.version is not None
    # The readmission label recorded with the original upload (SN-485), so an
    # exact retry reports what the first response did.
    label = await get_upload_readmission(session, agent_id=existing.agent_id)
    # Read the row before a commit expires it.
    recovered = UploadAgentResponse(
        agent_id=existing.agent_id,
        version=existing.version,
        status=existing.status,
        readmission_kind=_label_kind(label),
        readmission_of_agent_id=label.lineage_agent_id if label else None,
    )
    if identity.admission_token is not None:
        await release_upload_admission_for_exact_retry(
            session,
            token=identity.admission_token,
            miner_hotkey=identity.hotkey,
            sha256=identity.sha256,
        )
        await session.commit()
    logger.info(
        "upload retry recovered hotkey=%s agent_id=%s version=%s block_hash=%s",
        identity.hotkey,
        recovered.agent_id,
        recovered.version,
        identity.payment_block_hash,
    )
    return recovered


def _signature_is_fresh(timestamp: int, nonce: uuid.UUID) -> bool:
    return (
        nonce.version == 4
        and abs(time.time() - timestamp) <= UPLOAD_SIGNATURE_MAX_SKEW_SECONDS
    )


def _verify_upload_signature(
    hotkey: str,
    sha256: str,
    signature_hex: str,
    signature_timestamp: int,
    signature_nonce: uuid.UUID,
) -> bool:
    """Reject stale or future upload proofs before verifying their signature."""
    if not _signature_is_fresh(signature_timestamp, signature_nonce):
        return False
    payload = (
        f"ditto-upload-v2:{hotkey}:{sha256}:{signature_timestamp}:{signature_nonce}"
    ).encode("ascii")
    return _verify_signature(hotkey, payload, signature_hex)


def _verify_signature(hotkey: str, payload: bytes, signature_hex: str) -> bool:
    """Return True iff the signature is a valid sr25519 sig over ``payload``.

    Narrow exception catch on purpose: ``ValueError`` covers malformed
    hex + malformed SS58, ``TypeError`` covers wrong-shape inputs from
    the wallet library. Other exception types are programming bugs that
    should crash the handler so the envelope catch-all returns a 500
    instead of silently reporting "signature did not verify".
    """
    try:
        keypair = bittensor.Keypair(ss58_address=hotkey)
        return bool(keypair.verify(payload, bytes.fromhex(signature_hex)))
    except (ValueError, TypeError):
        return False


async def _read_tar_capped_with_sha(
    upload: UploadFile, max_bytes: int
) -> tuple[bytes, str]:
    """Stream the upload chunk-by-chunk, enforcing size cap + computing sha256.

    Returns the bytes plus the lowercase-hex sha256 of those bytes. The
    accumulating buffer is bounded at ``max_bytes`` so an attacker
    cannot exhaust memory by streaming forever; the cap also keeps the
    happy-path footprint at the documented 2 MB ceiling.

    Raises:
        HTTPException: ``413`` when the streamed body exceeds the cap
            (mapped to ERROR_CODE_TARBALL_TOO_LARGE upstream of this
            function in the route).
    """
    sha = hashlib.sha256()
    chunks: list[bytes] = []
    size = 0
    while True:
        chunk = await upload.read(_CHUNK_SIZE_BYTES)
        if not chunk:
            break
        size += len(chunk)
        if size > max_bytes:
            raise HTTPException(
                status_code=413, detail=f"tarball exceeds {max_bytes} bytes"
            )
        sha.update(chunk)
        chunks.append(chunk)
    return b"".join(chunks), sha.hexdigest()
