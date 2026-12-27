"""HTTP client for the Ditto API server.

Synchronous wrapper around ``httpx.Client`` exposing one method per
endpoint the CLI consumes. The CLI is short-lived and runs single
requests, so the synchronous client keeps the orchestrator readable
without spinning up an event loop.

Error mapping:
- 2xx → parsed response model (via :mod:`ditto.api_models`)
- 4xx / 5xx with an ``error_code`` envelope → mapped to a typed
  exception so the CLI can map exit codes; full envelope body is
  attached to the exception for verbose logging
- 404 on ``/retrieval/agent/{id}/status`` → :class:`AgentNotFoundError`
- 404 on ``/retrieval/agent-by-hotkey`` → :class:`HotkeyAgentNotFoundError`
- Transport-level failures (connection refused, timeout, DNS, TLS) →
  :class:`ApiResponseError` with a friendly message naming the
  base URL, so miners do not see raw ``httpx`` tracebacks when the
  API is down or unreachable.
"""

from __future__ import annotations

import logging
from typing import IO, Any
from urllib.parse import quote
from uuid import UUID

import httpx

from ditto.api_models import (
    AgentResponse,
    AgentStatusResponse,
    EvalPricingResponse,
    MinerAvatarClearRequest,
    MinerAvatarResponse,
    MinerAvatarSetRequest,
    MinerDevicePublicResponse,
    MinerDeviceStartRequest,
    MinerDeviceStartResponse,
    MinerDeviceStatusResponse,
    MinerLoginApproveRequest,
    NameClaimListResponse,
    NameClaimRequest,
    NameClaimResponse,
    NameEndorseRequest,
    NameWithdrawRequest,
    OwnerLinkRequest,
    OwnerLinkResponse,
    UploadAgentResponse,
    UploadCheckRequest,
    UploadCheckResponse,
)
from ditto.api_models.bounty import (
    BountyAppealRequest,
    BountyBoardPage,
    BountyClaimRequest,
    BountyClaimView,
    BountyConfirmRequest,
    BountyDetail,
    BountySubmitRequest,
    BountyWithdrawRequest,
)
from ditto.api_models.contributor_identity import (
    ClaSignatureView,
    ClaSignRequest,
    ClaStatus,
    ClaVersionView,
    GithubLinkAttemptStatus,
    GithubLinkRequest,
    GithubLinkStart,
    GithubLinkStatus,
    GithubLinkView,
    GithubUnlinkRequest,
)
from ditto.api_models.miner_ditto_link import (
    ColdkeyDittoLinkConfirmRequest,
    ColdkeyDittoLinkResponse,
    ColdkeyDittoLinkSignedRequest,
    ColdkeyDittoLinkStartRequest,
    ColdkeyDittoLinkStartResponse,
    MinerDittoLinkAttemptResponse,
    MinerDittoLinkResponse,
    MinerDittoLinkStartRequest,
    MinerDittoLinkStartResponse,
)
from ditto.api_models.miner_logs import (
    MinerHarnessLogsResponse,
)
from ditto.api_models.miner_seed_billing import (
    MinerSeedBillingResponse,
    MinerSeedBillingUpdateRequest,
)
from ditto.api_models.upload_credits import (
    UploadCreditsRequest,
    UploadCreditsResponse,
)
from ditto.miner_cli.errors import (
    AgentNotFoundError,
    ApiResponseError,
    AttestationRejectedError,
    AvatarRejectedError,
    GeneratorPaymentRejectedError,
    HotkeyAgentNotFoundError,
    LoginRejectedError,
    LoginRequiredError,
    NameClaimRejectedError,
    PaymentAmountMismatchError,
    PaymentRecoveryExpiredError,
    PaymentReplayedError,
    PreCheckRejectedError,
    ReadmissionPaymentRejectedError,
    ReadmissionUnavailableError,
    SubmissionCooldownError,
    TransientApiError,
    UploadAgentRejectedError,
)
from ditto.miner_cli.models import PaymentReceipt

logger = logging.getLogger(__name__)

# Default per-request timeout for short control-plane calls.
DEFAULT_TIMEOUT_S = 60.0

# Paid uploads stream the archive and then perform several chain, storage, and
# fingerprint operations. Give that endpoint substantially more room without
# making every CLI request wait this long during an outage.
UPLOAD_TIMEOUT_S = 180.0

# Envelope error codes from ditto.api_server.middleware.error_envelope.
# Imported by literal value so the CLI does not depend on api_server at
# import time. If the API renumbers a code, the matching test in
# api_models contract tests (next PR after this one) will catch it.
_ERROR_CODE_AGENT_NOT_FOUND = 1200
_ERROR_CODE_HOTKEY_AGENT_NOT_FOUND = 1201
_ERROR_CODE_SUBMISSION_COOLDOWN = 1105
_ERROR_CODE_PAYMENT_AMOUNT_MISMATCH = 3203
_ERROR_CODE_PAYMENT_RECOVERY_EXPIRED = 3208
_ERROR_CODE_PAYMENT_REPLAYED = 3207
# Generator fee refusals the same proof can never overcome. 3201 (extrinsic not
# found) is left out: an archive node that has not caught up yet reports it.
_DEFINITIVE_GENERATOR_PAYMENT_CODES = frozenset(
    {3202, 3203, 3204, 3205, 3206, 3207, 3208}
)

# Safe post-payment retry set. These statuses conventionally represent a
# transient request, capacity, gateway, or service failure. Other 4xx responses
# are definitive upload/payment rejections and must surface immediately.
_RETRYABLE_UPLOAD_STATUS_CODES = frozenset({408, 429, 500, 502, 503, 504})


class ApiClient:
    """Thin synchronous wrapper around the Ditto API.

    One ``ApiClient`` per CLI invocation. The underlying ``httpx.Client``
    is closed via context manager so connections release promptly.
    """

    def __init__(
        self,
        *,
        base_url: str = "",
        timeout_s: float = DEFAULT_TIMEOUT_S,
        client: httpx.Client | None = None,
    ) -> None:
        """Build an ApiClient.

        Args:
            base_url: Base URL for the API. Used only when ``client`` is
                None (the production path).
            timeout_s: Per-request timeout. Used only when ``client`` is
                None.
            client: Pre-built ``httpx.Client``. When supplied, the
                ApiClient reuses it verbatim and ``base_url`` /
                ``timeout_s`` are ignored. Integration tests inject a
                :class:`fastapi.testclient.TestClient` here so requests
                hit the ASGI app via anyio instead of the network.
        """
        if client is not None:
            self._client = client
            self._base_url = str(client.base_url).rstrip("/")
        else:
            self._base_url = base_url.rstrip("/")
            self._client = httpx.Client(base_url=self._base_url, timeout=timeout_s)

    def __enter__(self) -> ApiClient:
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()

    def close(self) -> None:
        """Release the underlying ``httpx.Client`` connection pool.

        Idempotent: safe to call multiple times. ``__exit__`` calls
        this automatically when the client is used as a context
        manager.
        """
        self._client.close()

    # ---- transport-level wrapper ----------------------------------------

    def _request(
        self,
        method: str,
        path: str,
        *,
        max_body_bytes: int | None = None,
        **kwargs: Any,
    ) -> httpx.Response:
        """Issue an HTTP request, translating transport faults to typed errors.

        ``httpx.ConnectError``, ``httpx.TimeoutException``, and any other
        :class:`httpx.RequestError` subclass surface as
        :class:`ApiResponseError` with a friendly message naming the
        base URL so miners see something they can act on instead of a
        raw traceback. Response-level errors (non-2xx status) are NOT
        mapped here; each caller maps them based on endpoint semantics.
        """
        try:
            if max_body_bytes is not None:
                request = self._client.build_request(method, path, **kwargs)
                response = self._client.send(request, stream=True)
                try:
                    content = bytearray()
                    for chunk in response.iter_bytes(chunk_size=8192):
                        if len(content) + len(chunk) > max_body_bytes:
                            raise ApiResponseError(
                                "API response exceeds the size limit "
                                f"(HTTP {response.status_code})"
                            )
                        content.extend(chunk)
                    headers = httpx.Headers(response.headers)
                    # iter_bytes yields decoded content; do not decode it twice.
                    for header in ("content-encoding", "content-length"):
                        headers.pop(header, None)
                    return httpx.Response(
                        response.status_code,
                        headers=headers,
                        content=bytes(content),
                        request=response.request,
                        extensions=response.extensions,
                    )
                finally:
                    response.close()
            return self._client.request(method, path, **kwargs)
        except httpx.ConnectError as e:
            raise TransientApiError(
                f"api unreachable at {self._base_url}: {e}. "
                f"Hint: confirm the API is running and --network matches "
                f"your deployment."
            ) from e
        except httpx.TimeoutException as e:
            raise TransientApiError(
                f"api request timed out at {self._base_url}: {e}"
            ) from e
        except httpx.RequestError as e:
            # Catch-all for other transport faults (DNS, TLS, etc.).
            raise TransientApiError(
                f"api request failed at {self._base_url}: {e}"
            ) from e

    # ---- /upload/eval-pricing -------------------------------------------

    def get_eval_pricing(self) -> EvalPricingResponse:
        """Fetch the current upload fee + send address."""
        response = self._request("GET", "/api/v1/upload/eval-pricing")
        if response.status_code != 200:
            raise ApiResponseError(_format_error(response, prefix="eval-pricing"))
        return EvalPricingResponse.model_validate(response.json())

    # ---- /public/submission-terms ----------------------------------------

    def get_submission_terms(self, competition: str) -> dict[str, Any] | None:
        """One competition's deliverable, cooldown and fee, or ``None`` on a
        Platform that predates per-competition submission terms."""
        response = self._request(
            "GET", f"/api/v1/public/submission-terms/{competition}"
        )
        if response.status_code == 404:
            return None
        if response.status_code != 200:
            raise ApiResponseError(_format_error(response, prefix="submission terms"))
        result: dict[str, Any] = response.json()
        return result

    # ---- /upload/credits ------------------------------------------------

    def post_upload_credits(self, body: UploadCreditsRequest) -> UploadCreditsResponse:
        """List the free upload credits of the coldkey that owns this hotkey.

        Any other answer than 200 raises, a 404 from an older Platform included:
        the caller must never read a failure as "no credits".
        """
        response = self._request(
            "POST", "/api/v1/upload/credits", json=body.model_dump(mode="json")
        )
        if response.status_code in _RETRYABLE_UPLOAD_STATUS_CODES:
            raise TransientApiError(_format_error(response, prefix="upload-credits"))
        if response.status_code != 200:
            raise ApiResponseError(_format_error(response, prefix="upload-credits"))
        return UploadCreditsResponse.model_validate(response.json())

    # ---- /upload/check --------------------------------------------------

    def post_upload_check(self, body: UploadCheckRequest) -> UploadCheckResponse:
        """Run pre-payment validation. Returns the raw response body.

        A response with ``ok=False`` is NOT raised here: the server
        intentionally returns 200 with parallel ``error_codes`` +
        ``messages`` so the CLI can show every rejection at once.
        Callers decide whether to bail on a non-empty error_codes list.

        Non-2xx HTTP responses (server-side failures, validation errors)
        still raise :class:`ApiResponseError`.
        """
        response = self._request(
            "POST",
            "/api/v1/upload/check",
            json=body.model_dump(mode="json", exclude_none=True),
        )
        envelope = _safe_envelope(response)
        if (
            response.status_code == 402
            and envelope.get("error_code") == _ERROR_CODE_PAYMENT_AMOUNT_MISMATCH
        ):
            raise PaymentAmountMismatchError(
                _format_error(response, prefix="upload-check")
            )
        if (
            response.status_code == 402
            and envelope.get("error_code") == _ERROR_CODE_PAYMENT_RECOVERY_EXPIRED
        ):
            raise PaymentRecoveryExpiredError(
                _format_error(response, prefix="upload-check")
            )
        if (
            response.status_code == 402
            and envelope.get("error_code") == _ERROR_CODE_PAYMENT_REPLAYED
        ):
            raise PaymentReplayedError(_format_error(response, prefix="upload-check"))
        if response.status_code != 200:
            raise PreCheckRejectedError(_format_error(response, prefix="upload-check"))
        return UploadCheckResponse.model_validate(response.json())

    # ---- /upload/agent --------------------------------------------------

    def post_upload_agent(
        self,
        *,
        agent_tar: IO[bytes],
        agent_tar_filename: str,
        hotkey: str,
        sha256: str,
        name: str,
        signature: str,
        signature_timestamp: int,
        signature_nonce: UUID,
        payment: PaymentReceipt,
        admission_token: UUID,
        allow_identical_rescore: bool = False,
    ) -> UploadAgentResponse:
        """Submit the tarball + payment proof.

        Multipart shape mirrors ``upload_agent`` in
        ``apps/platform/ditto/api_server/endpoints/upload.py`` exactly. Any
        drift here breaks every upload.
        """
        files = {
            "agent_tar": (
                agent_tar_filename,
                agent_tar,
                "application/gzip",
            ),
        }
        data = {
            "hotkey": hotkey,
            "sha256": sha256,
            "name": name,
            "signature": signature,
            "signature_timestamp": str(signature_timestamp),
            "signature_nonce": str(signature_nonce),
            "payment_block_hash": payment.block_hash,
            "payment_block_number": str(payment.block_number),
            "payment_extrinsic_index": str(payment.extrinsic_index),
            "admission_token": str(admission_token),
            # FastAPI's Form(bool) parses the lowercase JSON spelling.
            "allow_identical_rescore": "true" if allow_identical_rescore else "false",
        }
        response = self._request(
            "POST",
            "/api/v1/upload/agent",
            files=files,
            data=data,
            timeout=UPLOAD_TIMEOUT_S,
        )
        envelope = _safe_envelope(response)
        if (
            response.status_code == 429
            and envelope.get("error_code") == _ERROR_CODE_SUBMISSION_COOLDOWN
        ):
            retry_after_raw = response.headers.get("Retry-After")
            try:
                retry_after = (
                    int(retry_after_raw) if retry_after_raw is not None else None
                )
            except ValueError:
                retry_after = None
            raise SubmissionCooldownError(
                _format_error(response, prefix="upload-agent"),
                retry_after_seconds=retry_after,
            )
        if response.status_code in _RETRYABLE_UPLOAD_STATUS_CODES:
            raise TransientApiError(_format_error(response, prefix="upload-agent"))
        if response.status_code != 200:
            raise UploadAgentRejectedError(
                _format_error(response, prefix="upload-agent")
            )
        return UploadAgentResponse.model_validate(response.json())

    # ---- /attestations/owner-link ---------------------------------------

    def post_owner_link(self, body: OwnerLinkRequest) -> OwnerLinkResponse:
        """Record a signed owner link between two hotkeys. Returns the row.

        The endpoint is all-or-nothing: it verifies both proofs, the netuid,
        the freshness window, and the nonce before it writes, so any non-2xx
        response means nothing was recorded and the same two hotkeys can mint
        a fresh attestation immediately.

        Args:
            body: Fully-signed request. Both proofs must be over the same
                ``nonce`` / ``issued_at`` pair; see
                :mod:`ditto.miner_cli.attestation`.

        Returns:
            Parsed :class:`OwnerLinkResponse` describing the recorded link,
            including its ``evidence_grade``, its ``scope``, and the
            always-false ``grants_additional_emission_slot``.

        Raises:
            AttestationRejectedError: When the API returns any status other
                than 200 / 201.
        """
        response = self._request(
            "POST",
            "/api/v1/attestations/owner-link",
            json=body.model_dump(mode="json"),
        )
        if response.status_code not in (200, 201):
            raise AttestationRejectedError(_format_error(response, prefix="owner-link"))
        return OwnerLinkResponse.model_validate(response.json())

    # ---- /readmission (SN-485) ------------------------------------------

    def post_readmission_check(self, body: dict[str, Any]) -> dict[str, Any]:
        """Pre-payment readmission check; ``ok=False`` is returned, not raised.

        Raises :class:`ReadmissionUnavailableError` on a Platform without the
        endpoint, so nothing is ever paid against one.
        """
        response = self._request("POST", "/api/v1/readmission/check", json=body)
        if response.status_code == 404:
            raise ReadmissionUnavailableError(
                "this Platform does not offer readmission yet; no payment was sent"
            )
        if response.status_code in _RETRYABLE_UPLOAD_STATUS_CODES:
            raise TransientApiError(_format_error(response, prefix="readmission check"))
        if response.status_code != 200:
            raise ApiResponseError(_format_error(response, prefix="readmission check"))
        result: dict[str, Any] = response.json()
        return result

    def post_readmission_commit(self, body: dict[str, Any]) -> dict[str, Any]:
        """Commit a paid readmission: admitted, or credited when refused after
        payment. A definitive proof refusal raises
        :class:`ReadmissionPaymentRejectedError`."""
        response = self._request(
            "POST",
            "/api/v1/readmission/commit",
            json=body,
            timeout=UPLOAD_TIMEOUT_S,
        )
        if response.status_code != 200:
            message = _format_error(response, prefix="readmission")
            if (
                response.status_code == 402
                and _safe_envelope(response).get("error_code")
                in _DEFINITIVE_GENERATOR_PAYMENT_CODES
            ):
                raise ReadmissionPaymentRejectedError(message)
            if response.status_code in _RETRYABLE_UPLOAD_STATUS_CODES:
                raise TransientApiError(message)
            raise ApiResponseError(message)
        result: dict[str, Any] = response.json()
        return result

    # ---- /generator (generator competition) -----------------------------

    def post_generator_submission(self, body: dict[str, Any]) -> dict[str, Any]:
        response = self._request("POST", "/api/v1/generator/submissions", json=body)
        if response.status_code != 200:
            message = _format_error(response, prefix="generator upload")
            if (
                response.status_code == 402
                and _safe_envelope(response).get("error_code")
                in _DEFINITIVE_GENERATOR_PAYMENT_CODES
            ):
                raise GeneratorPaymentRejectedError(message)
            raise ApiResponseError(message)
        result: dict[str, Any] = response.json()
        return result

    def get_generator_upload_terms(
        self, *, hotkey: str, source_sha256: str, name: str | None = None
    ) -> dict[str, Any] | None:
        """What a generator upload needs now, or ``None`` on an older Platform.

        A Platform without the endpoint predates generator upload fees, so it
        never requires one. ``name`` asks Platform whether that display name
        would be refused (a handle reserved to another miner family) before
        anything is paid.
        """
        params = {"hotkey": hotkey, "source_sha256": source_sha256}
        if name is not None:
            params["name"] = name
        response = self._request("GET", "/api/v1/generator/upload-terms", params=params)
        if response.status_code == 404:
            return None
        if response.status_code != 200:
            raise ApiResponseError(
                _format_error(response, prefix="generator upload terms")
            )
        result: dict[str, Any] = response.json()
        return result

    def list_generator_submissions(
        self, *, hotkey: str, limit: int = 25
    ) -> dict[str, Any]:
        response = self._request(
            "GET",
            "/api/v1/generator/submissions",
            params={"hotkey": hotkey, "limit": limit},
        )
        if response.status_code != 200:
            raise ApiResponseError(
                _format_error(response, prefix="generator submissions")
            )
        result: dict[str, Any] = response.json()
        return result

    def get_generator_board(self) -> dict[str, Any]:
        response = self._request("GET", "/api/v1/generator/board")
        if response.status_code != 200:
            raise ApiResponseError(_format_error(response, prefix="generator board"))
        result: dict[str, Any] = response.json()
        return result

    def get_generator_submission(self, *, submission_id: str) -> dict[str, Any]:
        response = self._request(
            "GET", f"/api/v1/generator/submissions/{submission_id}"
        )
        if response.status_code != 200:
            raise ApiResponseError(
                _format_error(response, prefix="generator submission")
            )
        result: dict[str, Any] = response.json()
        return result

    def get_generator_queue(self) -> dict[str, Any]:
        response = self._request("GET", "/api/v1/generator/queue")
        if response.status_code != 200:
            raise ApiResponseError(_format_error(response, prefix="generator queue"))
        result: dict[str, Any] = response.json()
        return result

    def list_generator_rounds(
        self, *, limit: int = 10, offset: int = 0
    ) -> dict[str, Any]:
        response = self._request(
            "GET",
            "/api/v1/generator/rounds",
            params={"limit": limit, "offset": offset},
        )
        if response.status_code != 200:
            raise ApiResponseError(_format_error(response, prefix="generator rounds"))
        result: dict[str, Any] = response.json()
        return result

    def get_generator_round(self, *, round_index: int) -> dict[str, Any]:
        response = self._request("GET", f"/api/v1/generator/rounds/{round_index}")
        if response.status_code != 200:
            raise ApiResponseError(_format_error(response, prefix="generator round"))
        result: dict[str, Any] = response.json()
        return result

    # ---- /public/popi (Proof of Product Improvement) ---------------------

    def get_popi_leaderboard(self, *, limit: int = 100) -> dict[str, Any]:
        """Fetch the public PoPI/PoBI leaderboard and dynamic burn summary."""
        response = self._request(
            "GET",
            "/api/v1/public/popi/leaderboard",
            params={"limit": limit},
        )
        if response.status_code != 200:
            raise ApiResponseError(_format_error(response, prefix="popi leaderboard"))
        result: dict[str, Any] = response.json()
        return result

    def get_popi_capabilities(
        self,
        *,
        track: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Fetch shipped features and rewarded ones that are not live yet."""
        params: dict[str, Any] = {
            "limit": limit,
            "offset": offset,
            "include_unshipped": "true",
        }
        if track is not None:
            params["track"] = track
        response = self._request(
            "GET",
            "/api/v1/public/popi/capabilities",
            params=params,
        )
        if response.status_code != 200:
            raise ApiResponseError(_format_error(response, prefix="popi capabilities"))
        result: dict[str, Any] = response.json()
        return result

    def get_popi_receipts(
        self,
        *,
        track: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Fetch active public PoPI receipts with their impact labels."""
        params: dict[str, Any] = {"limit": limit, "offset": offset}
        if track is not None:
            params["track"] = track
        response = self._request("GET", "/api/v1/public/popi/receipts", params=params)
        if response.status_code != 200:
            raise ApiResponseError(_format_error(response, prefix="popi receipts"))
        result: dict[str, Any] = response.json()
        return result

    def get_popi_evaluations(
        self,
        *,
        submission_id: str,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Fetch public PoPI evaluation and rejection records for a submission."""
        encoded = quote(submission_id, safe="")
        response = self._request(
            "GET",
            f"/api/v1/public/popi/evaluations/{encoded}",
            params={"limit": limit, "offset": offset},
        )
        if response.status_code != 200:
            raise ApiResponseError(_format_error(response, prefix="popi evaluations"))
        result: dict[str, Any] = response.json()
        return result

    # ---- /model-context (CPM competition, shadow) ------------------------

    def get_model_context_upload_terms(
        self, *, hotkey: str | None = None
    ) -> dict[str, Any]:
        params = {"hotkey": hotkey} if hotkey is not None else None
        response = self._request(
            "GET", "/api/v1/model-context/upload-terms", params=params
        )
        if response.status_code != 200:
            raise ApiResponseError(
                _format_error(response, prefix="model-context upload terms")
            )
        result: dict[str, Any] = response.json()
        return result

    def post_model_context_submission(self, body: dict[str, Any]) -> dict[str, Any]:
        response = self._request("POST", "/api/v1/model-context/submissions", json=body)
        if response.status_code != 200:
            message = _format_error(response, prefix="model-context submit")
            if response.status_code in _RETRYABLE_UPLOAD_STATUS_CODES:
                raise TransientApiError(message)
            raise ApiResponseError(message)
        result: dict[str, Any] = response.json()
        return result

    def list_model_context_submissions(
        self, *, hotkey: str, limit: int = 25
    ) -> dict[str, Any]:
        response = self._request(
            "GET",
            "/api/v1/model-context/submissions",
            params={"hotkey": hotkey, "limit": limit},
        )
        if response.status_code != 200:
            raise ApiResponseError(
                _format_error(response, prefix="model-context submissions")
            )
        result: dict[str, Any] = response.json()
        return result

    def get_model_context_board(self) -> dict[str, Any]:
        response = self._request("GET", "/api/v1/model-context/board")
        if response.status_code != 200:
            raise ApiResponseError(
                _format_error(response, prefix="model-context board")
            )
        result: dict[str, Any] = response.json()
        return result

    # ---- /model-training (Data + Methodology + Weights, shadow) ----------

    def get_model_training_upload_terms(self) -> dict[str, Any]:
        response = self._request("GET", "/api/v1/model-training/upload-terms")
        if response.status_code != 200:
            raise ApiResponseError(
                _format_error(response, prefix="model-training upload terms")
            )
        result: dict[str, Any] = response.json()
        return result

    def post_model_training_submission(self, body: dict[str, Any]) -> dict[str, Any]:
        response = self._request(
            "POST", "/api/v1/model-training/submissions", json=body
        )
        if response.status_code not in (200, 201):
            message = _format_error(response, prefix="model-training submit")
            if response.status_code in _RETRYABLE_UPLOAD_STATUS_CODES:
                raise TransientApiError(message)
            raise ApiResponseError(message)
        result: dict[str, Any] = response.json()
        return result

    def list_model_training_submissions(
        self, *, hotkey: str, limit: int = 25
    ) -> dict[str, Any]:
        response = self._request(
            "GET",
            "/api/v1/model-training/submissions",
            params={"hotkey": hotkey, "limit": limit},
        )
        if response.status_code != 200:
            raise ApiResponseError(
                _format_error(response, prefix="model-training submissions")
            )
        result: dict[str, Any] = response.json()
        return result

    def get_model_training_board(self) -> dict[str, Any]:
        response = self._request("GET", "/api/v1/model-training/board")
        if response.status_code != 200:
            raise ApiResponseError(
                _format_error(response, prefix="model-training board")
            )
        result: dict[str, Any] = response.json()
        return result

    def list_model_training_releases(self, *, limit: int = 25) -> dict[str, Any]:
        response = self._request(
            "GET", "/api/v1/model-training/releases", params={"limit": limit}
        )
        if response.status_code != 200:
            raise ApiResponseError(
                _format_error(response, prefix="model-training releases")
            )
        result: dict[str, Any] = response.json()
        return result

    # ---- /name-claims ---------------------------------------------------

    def list_name_claims(self) -> NameClaimListResponse:
        response = self._request("GET", "/api/v1/name-claims")
        if response.status_code != 200:
            raise NameClaimRejectedError(_format_error(response, prefix="name-claims"))
        return NameClaimListResponse.model_validate(response.json())

    def get_name_claim(self, claim_id: UUID) -> NameClaimResponse:
        response = self._request("GET", f"/api/v1/name-claims/{claim_id}")
        if response.status_code != 200:
            raise NameClaimRejectedError(_format_error(response, prefix="name-claim"))
        return NameClaimResponse.model_validate(response.json())

    def post_name_claim(self, body: NameClaimRequest) -> NameClaimResponse:
        response = self._request(
            "POST",
            "/api/v1/name-claims",
            json=body.model_dump(mode="json"),
        )
        if response.status_code not in (200, 201):
            raise NameClaimRejectedError(_format_error(response, prefix="name-claim"))
        return NameClaimResponse.model_validate(response.json())

    def post_name_endorsement(
        self, claim_id: UUID, body: NameEndorseRequest
    ) -> NameClaimResponse:
        response = self._request(
            "POST",
            f"/api/v1/name-claims/{claim_id}/endorsements",
            json=body.model_dump(mode="json"),
        )
        if response.status_code not in (200, 201):
            raise NameClaimRejectedError(_format_error(response, prefix="name-endorse"))
        return NameClaimResponse.model_validate(response.json())

    def post_name_withdraw(
        self, claim_id: UUID, body: NameWithdrawRequest
    ) -> NameClaimResponse:
        response = self._request(
            "POST",
            f"/api/v1/name-claims/{claim_id}/withdraw",
            json=body.model_dump(mode="json"),
        )
        if response.status_code not in (200, 201):
            raise NameClaimRejectedError(
                _format_error(response, prefix="name-withdraw")
            )
        return NameClaimResponse.model_validate(response.json())

    # ---- /miner-avatars -------------------------------------------------

    def post_miner_avatar(
        self,
        *,
        body: MinerAvatarSetRequest,
        image: bytes,
        filename: str,
    ) -> MinerAvatarResponse:
        response = self._request(
            "POST",
            "/api/v1/miner-avatars",
            data={"payload": body.model_dump_json()},
            files={"file": (filename, image)},
        )
        if response.status_code not in (200, 201):
            raise AvatarRejectedError(_format_error(response, prefix="avatar-set"))
        return MinerAvatarResponse.model_validate(response.json())

    def start_miner_device(
        self, body: MinerDeviceStartRequest
    ) -> MinerDeviceStartResponse:
        response = self._request(
            "POST",
            "/api/v1/miner-auth/device",
            json=body.model_dump(mode="json"),
        )
        if response.status_code not in (200, 201):
            raise LoginRejectedError(_format_error(response, prefix="miner-login"))
        return MinerDeviceStartResponse.model_validate(response.json())

    def get_miner_device(self, user_code: str) -> MinerDevicePublicResponse:
        response = self._request("GET", f"/api/v1/miner-auth/device/{user_code}")
        if response.status_code != 200:
            raise LoginRejectedError(_format_error(response, prefix="miner-login"))
        return MinerDevicePublicResponse.model_validate(response.json())

    def approve_miner_device(
        self, user_code: str, body: MinerLoginApproveRequest
    ) -> MinerDeviceStatusResponse:
        response = self._request(
            "POST",
            f"/api/v1/miner-auth/device/{user_code}/approve",
            json=body.model_dump(mode="json"),
        )
        if response.status_code not in (200, 201):
            raise LoginRejectedError(_format_error(response, prefix="miner-login"))
        return MinerDeviceStatusResponse.model_validate(response.json())

    def revoke_miner_session(self, token: str) -> None:
        response = self._request(
            "POST",
            "/api/v1/miner-auth/session/revoke",
            headers={"authorization": f"Bearer {token}"},
        )
        if response.status_code == 401:
            # The server resolves the session before revoking it, so 401 means
            # it is already invalid, expired, or revoked: nothing left to revoke.
            raise LoginRequiredError("miner session is invalid or expired")
        if response.status_code not in (200, 204):
            raise LoginRejectedError(_format_error(response, prefix="miner-logout"))

    # ---- /me/ditto-link (Sign in with Ditto) -----------------------------

    def _ditto_link_error(self, response: httpx.Response) -> ApiResponseError:
        if response.status_code == 401:
            return LoginRequiredError("miner session is invalid or expired")
        return ApiResponseError(_format_error(response, prefix="ditto-link"))

    def get_ditto_link(self, *, token: str) -> MinerDittoLinkResponse:
        response = self._request(
            "GET", "/api/v1/me/ditto-link", headers={"authorization": f"Bearer {token}"}
        )
        if response.status_code != 200:
            raise self._ditto_link_error(response)
        return MinerDittoLinkResponse.model_validate(response.json())

    def start_ditto_link(
        self, *, token: str, body: MinerDittoLinkStartRequest
    ) -> MinerDittoLinkStartResponse:
        response = self._request(
            "POST",
            "/api/v1/me/ditto-link/start",
            headers={"authorization": f"Bearer {token}"},
            json=body.model_dump(mode="json"),
        )
        if response.status_code != 200:
            raise self._ditto_link_error(response)
        return MinerDittoLinkStartResponse.model_validate(response.json())

    def get_ditto_link_attempt(
        self, *, token: str, attempt_id: UUID
    ) -> MinerDittoLinkAttemptResponse:
        response = self._request(
            "GET",
            f"/api/v1/me/ditto-link/attempts/{attempt_id}",
            headers={"authorization": f"Bearer {token}"},
        )
        if response.status_code != 200:
            raise self._ditto_link_error(response)
        return MinerDittoLinkAttemptResponse.model_validate(response.json())

    def confirm_ditto_link(
        self, *, token: str, attempt_id: UUID
    ) -> MinerDittoLinkAttemptResponse:
        response = self._request(
            "POST",
            f"/api/v1/me/ditto-link/attempts/{attempt_id}/confirm",
            headers={"authorization": f"Bearer {token}"},
        )
        if response.status_code != 200:
            raise self._ditto_link_error(response)
        return MinerDittoLinkAttemptResponse.model_validate(response.json())

    def delete_ditto_link(self, *, token: str) -> None:
        response = self._request(
            "DELETE",
            "/api/v1/me/ditto-link",
            headers={"authorization": f"Bearer {token}"},
        )
        if response.status_code not in (200, 204):
            raise self._ditto_link_error(response)

    # ---- /me/seed-billing (miner-billed POST /seed controls) -------------

    def _seed_billing_error(self, response: httpx.Response) -> ApiResponseError:
        if response.status_code == 401:
            return LoginRequiredError("miner session is invalid or expired")
        return ApiResponseError(_format_error(response, prefix="seed-billing"))

    def get_seed_billing(self, *, token: str) -> MinerSeedBillingResponse:
        response = self._request(
            "GET",
            "/api/v1/me/seed-billing",
            headers={"authorization": f"Bearer {token}"},
        )
        if response.status_code != 200:
            raise self._seed_billing_error(response)
        return MinerSeedBillingResponse.model_validate(response.json())

    def update_seed_billing(
        self, *, token: str, body: MinerSeedBillingUpdateRequest
    ) -> MinerSeedBillingResponse:
        response = self._request(
            "PUT",
            "/api/v1/me/seed-billing",
            headers={"authorization": f"Bearer {token}"},
            json=body.model_dump(mode="json", exclude_unset=True),
        )
        if response.status_code != 200:
            raise self._seed_billing_error(response)
        return MinerSeedBillingResponse.model_validate(response.json())

    # ---- /coldkey/ditto-link (coldkey-signed Sign in with Ditto) ---------

    def get_coldkey_ditto_link(
        self, *, body: ColdkeyDittoLinkSignedRequest
    ) -> ColdkeyDittoLinkResponse:
        response = self._request(
            "POST",
            "/api/v1/coldkey/ditto-link/status",
            json=body.model_dump(mode="json"),
        )
        if response.status_code != 200:
            raise self._ditto_link_error(response)
        return ColdkeyDittoLinkResponse.model_validate(response.json())

    def start_coldkey_ditto_link(
        self, *, body: ColdkeyDittoLinkStartRequest
    ) -> ColdkeyDittoLinkStartResponse:
        response = self._request(
            "POST",
            "/api/v1/coldkey/ditto-link/start",
            json=body.model_dump(mode="json"),
        )
        if response.status_code != 200:
            raise self._ditto_link_error(response)
        return ColdkeyDittoLinkStartResponse.model_validate(response.json())

    def get_coldkey_ditto_link_attempt(
        self, *, poll_token: str, attempt_id: UUID
    ) -> MinerDittoLinkAttemptResponse:
        response = self._request(
            "GET",
            f"/api/v1/coldkey/ditto-link/attempts/{attempt_id}",
            headers={"authorization": f"Bearer {poll_token}"},
        )
        if response.status_code != 200:
            raise self._ditto_link_error(response)
        return MinerDittoLinkAttemptResponse.model_validate(response.json())

    def confirm_coldkey_ditto_link(
        self, *, attempt_id: UUID, body: ColdkeyDittoLinkConfirmRequest
    ) -> MinerDittoLinkAttemptResponse:
        response = self._request(
            "POST",
            f"/api/v1/coldkey/ditto-link/attempts/{attempt_id}/confirm",
            json=body.model_dump(mode="json"),
        )
        if response.status_code != 200:
            raise self._ditto_link_error(response)
        return MinerDittoLinkAttemptResponse.model_validate(response.json())

    def delete_coldkey_ditto_link(self, *, body: ColdkeyDittoLinkSignedRequest) -> None:
        response = self._request(
            "POST",
            "/api/v1/coldkey/ditto-link/unlink",
            json=body.model_dump(mode="json"),
        )
        if response.status_code not in (200, 204):
            raise self._ditto_link_error(response)

    def _contributor_response(
        self,
        method: str,
        path: str,
        *,
        token: str | None = None,
        body: Any = None,
        max_body_bytes: int | None = None,
        retryable: bool = False,
    ) -> httpx.Response:
        kwargs: dict[str, Any] = {}
        if token is not None:
            kwargs["headers"] = {"authorization": f"Bearer {token}"}
        if body is not None:
            kwargs["json"] = body.model_dump(mode="json")
        response = self._request(method, path, max_body_bytes=max_body_bytes, **kwargs)
        if not response.is_success:
            if retryable and response.status_code in (429, 500, 502, 503, 504):
                raise TransientApiError(_format_error(response, prefix="contributor"))
            if response.status_code == 401 and token is not None:
                raise LoginRequiredError(
                    "miner session is invalid or expired; run `ditto login`"
                )
            if response.status_code == 404 and path in (
                "/api/v1/me/github-link",
                "/api/v1/me/github-link/start",
            ):
                envelope = _safe_envelope(response)
                message = envelope.get("message", envelope.get("detail"))
                if message == "Not Found" or not response.content:
                    raise ApiResponseError(
                        "GitHub linking is unavailable on this Platform server "
                        "(HTTP 404). Ask the operator to upgrade Platform to a "
                        "release that supports `ditto link-github`."
                    )
            raise ApiResponseError(_format_error(response, prefix="contributor"))
        return response

    def get_github_link(
        self, *, token: str, retryable: bool = False
    ) -> GithubLinkStatus:
        return GithubLinkStatus.model_validate(
            self._contributor_response(
                "GET", "/api/v1/me/github-link", token=token, retryable=retryable
            ).json()
        )

    def start_github_link(self, *, token: str) -> GithubLinkStart:
        return GithubLinkStart.model_validate(
            self._contributor_response(
                "POST", "/api/v1/me/github-link/start", token=token
            ).json()
        )

    def get_github_link_attempt(
        self, *, token: str, attempt_id: UUID
    ) -> GithubLinkAttemptStatus:
        return GithubLinkAttemptStatus.model_validate(
            self._contributor_response(
                "GET",
                f"/api/v1/me/github-link/attempts/{attempt_id}",
                token=token,
                retryable=True,
            ).json()
        )

    def confirm_github_link(
        self, *, token: str, body: GithubLinkRequest
    ) -> GithubLinkView:
        return GithubLinkView.model_validate(
            self._contributor_response(
                "POST", "/api/v1/me/github-link/confirm", token=token, body=body
            ).json()
        )

    def unlink_github(self, *, token: str, body: GithubUnlinkRequest) -> None:
        self._contributor_response(
            "POST", "/api/v1/me/github-link/unlink", token=token, body=body
        )

    def get_cla_status(self, *, hotkey: str | None = None) -> ClaStatus | None:
        if hotkey == "":
            # An empty path segment would 404 and read as a pre-gate server.
            raise ValueError("hotkey must be a non-empty SS58 address")
        path = (
            f"/api/v1/public/cla/status/{hotkey}"
            if hotkey is not None
            else "/api/v1/public/cla"
        )
        response = self._request("GET", path)
        if response.status_code == 404:
            # Rolling upgrade to a server that predates the default-off gate.
            return None
        if not response.is_success:
            raise ApiResponseError(_format_error(response, prefix="cla"))
        return ClaStatus.model_validate(response.json())

    def get_cla_version(self, *, version: int) -> ClaVersionView:
        return ClaVersionView.model_validate(
            self._contributor_response(
                "GET", f"/api/v1/public/cla/versions/{version}"
            ).json()
        )

    def get_cla_text(self, *, version: int) -> bytes:
        response = self._contributor_response(
            "GET",
            f"/api/v1/public/cla/versions/{version}/text",
            max_body_bytes=262144,
        )
        return response.content

    def sign_cla(self, body: ClaSignRequest) -> ClaSignatureView:
        return ClaSignatureView.model_validate(
            self._contributor_response("POST", "/api/v1/cla/sign", body=body).json()
        )

    # ---- build bounties -------------------------------------------------

    def list_bounties(
        self,
        *,
        repo: str | None = None,
        issue: int | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> BountyBoardPage:
        params: dict[str, Any] = {"limit": limit, "offset": offset}
        if repo is not None:
            params["repo"] = repo
        if issue is not None:
            params["issue"] = issue
        response = self._request("GET", "/api/v1/public/bounties", params=params)
        if not response.is_success:
            raise ApiResponseError(_format_error(response, prefix="bounties"))
        return BountyBoardPage.model_validate(response.json())

    def get_bounty(self, bounty_id: UUID) -> BountyDetail:
        response = self._request("GET", f"/api/v1/public/bounties/{bounty_id}")
        if not response.is_success:
            raise ApiResponseError(_format_error(response, prefix="bounty"))
        return BountyDetail.model_validate(response.json())

    def hold_bounty_claim(self, body: BountyClaimRequest) -> BountyClaimView:
        """Send a signed claim; resending the same body returns the same hold."""
        return BountyClaimView.model_validate(
            self._bounty_response(
                "POST", "/api/v1/bounties/claims", body.model_dump(mode="json")
            ).json()
        )

    def confirm_bounty_claim(
        self, claim_id: UUID, body: BountyConfirmRequest
    ) -> BountyClaimView:
        """Send a fee receipt; resending it returns the recorded outcome."""
        return BountyClaimView.model_validate(
            self._bounty_response(
                "POST",
                f"/api/v1/bounties/claims/{claim_id}/confirm",
                body.model_dump(mode="json"),
            ).json()
        )

    def submit_bounty_work(
        self, claim_id: UUID, body: BountySubmitRequest
    ) -> BountyClaimView:
        return self._bounty_action(claim_id, "submissions", body)

    def withdraw_bounty_claim(
        self, claim_id: UUID, body: BountyWithdrawRequest
    ) -> BountyClaimView:
        return self._bounty_action(claim_id, "withdraw", body)

    def appeal_bounty_decision(
        self, claim_id: UUID, body: BountyAppealRequest
    ) -> BountyClaimView:
        return self._bounty_action(claim_id, "appeals", body)

    def _bounty_action(self, claim_id: UUID, action: str, body: Any) -> BountyClaimView:
        """A signed action on one claim; resending it returns the same outcome."""
        return BountyClaimView.model_validate(
            self._bounty_response(
                "POST",
                f"/api/v1/bounties/claims/{claim_id}/{action}",
                body.model_dump(mode="json"),
            ).json()
        )

    def get_bounty_claim(self, claim_id: UUID) -> BountyClaimView:
        return BountyClaimView.model_validate(
            self._bounty_response("GET", f"/api/v1/bounties/claims/{claim_id}").json()
        )

    def _bounty_response(
        self, method: str, path: str, body: Any = None
    ) -> httpx.Response:
        response = self._request(
            method, path, **({"json": body} if body is not None else {})
        )
        if response.is_success:
            return response
        if response.status_code in (429, 500, 502, 503, 504):
            # Every bounty write is an exact retry: resending is always safe.
            raise TransientApiError(_format_error(response, prefix="bounty claim"))
        raise ApiResponseError(_format_error(response, prefix="bounty claim"))

    def clear_miner_avatar(self, body: MinerAvatarClearRequest) -> MinerAvatarResponse:
        response = self._request(
            "POST",
            "/api/v1/miner-avatars/clear",
            json=body.model_dump(mode="json"),
        )
        if response.status_code not in (200, 201):
            raise AvatarRejectedError(_format_error(response, prefix="avatar-clear"))
        return MinerAvatarResponse.model_validate(response.json())

    def get_harness_logs(
        self, *, agent_id: UUID, token: str
    ) -> MinerHarnessLogsResponse:
        """Fetch this signed-in miner's harness diagnostics for one agent.

        Args:
            agent_id: Agent the current miner session claims to own.
            token: Bearer token from ``ditto login``.

        Returns:
            Parsed :class:`MinerHarnessLogsResponse`, tickets newest first.

        Raises:
            LoginRequiredError: On 401 (missing, invalid, or expired session).
            AgentNotFoundError: On 404. Unknown agent and another miner's
                agent are indistinguishable.
            ApiResponseError: On any other non-200.
        """
        response = self._request(
            "GET",
            f"/api/v1/me/agents/{agent_id}/harness-logs",
            headers={"authorization": f"Bearer {token}"},
        )
        if response.status_code == 401:
            raise LoginRequiredError("miner session is invalid or expired")
        if response.status_code == 404:
            raise AgentNotFoundError(f"no agent {agent_id} for this signed-in hotkey")
        if response.status_code != 200:
            raise ApiResponseError(_format_error(response, prefix="harness-logs"))
        return MinerHarnessLogsResponse.model_validate(response.json())

    # ---- /retrieval/agent/{id}/status -----------------------------------

    def get_agent_status(self, *, agent_id: UUID) -> AgentStatusResponse:
        """Fetch the lifecycle status for ``agent_id``.

        Args:
            agent_id: UUID returned by a prior ``/upload/agent`` call.

        Returns:
            Parsed :class:`AgentStatusResponse` describing the current
            state machine position of the agent.

        Raises:
            AgentNotFoundError: When the API returns 404 with the
                agent-not-found envelope code.
            ApiResponseError: When any other non-2xx status is returned.
        """
        response = self._request("GET", f"/api/v1/retrieval/agent/{agent_id}/status")
        if response.status_code == 404:
            envelope = _safe_envelope(response)
            if envelope.get("error_code") == _ERROR_CODE_AGENT_NOT_FOUND:
                raise AgentNotFoundError(f"agent {agent_id} not found")
        if response.status_code != 200:
            raise ApiResponseError(_format_error(response, prefix="agent-status"))
        return AgentStatusResponse.model_validate(response.json())

    # ---- /retrieval/agent-by-hotkey -------------------------------------

    def get_agent_by_hotkey(self, *, miner_hotkey: str) -> AgentResponse:
        """Fetch the latest agent uploaded by ``miner_hotkey``.

        Args:
            miner_hotkey: SS58-encoded miner hotkey.

        Returns:
            Parsed :class:`AgentResponse` describing the most recent
            agent associated with the hotkey.

        Raises:
            HotkeyAgentNotFoundError: When the API returns 404 with the
                hotkey-agent-not-found envelope code.
            ApiResponseError: When any other non-2xx status is returned.
        """
        response = self._request(
            "GET",
            "/api/v1/retrieval/agent-by-hotkey",
            params={"miner_hotkey": miner_hotkey},
        )
        if response.status_code == 404:
            envelope = _safe_envelope(response)
            if envelope.get("error_code") == _ERROR_CODE_HOTKEY_AGENT_NOT_FOUND:
                raise HotkeyAgentNotFoundError(
                    f"no agent found for hotkey {miner_hotkey}"
                )
        if response.status_code != 200:
            raise ApiResponseError(_format_error(response, prefix="agent-by-hotkey"))
        return AgentResponse.model_validate(response.json())


def _safe_envelope(response: httpx.Response) -> dict[str, Any]:
    """Decode the JSON envelope; tolerate non-JSON bodies for diagnostics."""
    try:
        body = response.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def _format_error(response: httpx.Response, *, prefix: str) -> str:
    """Build a human-readable error string from a failed response."""
    envelope = _safe_envelope(response)
    code = envelope.get("error_code", "?")
    message = envelope.get("message", response.text[:200])
    return f"{prefix} failed: HTTP {response.status_code} code={code} {message}"
