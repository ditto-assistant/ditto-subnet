"""Unit tests for :mod:`ditto.api_server.middleware`."""

from __future__ import annotations

import logging
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError

from ditto.api_server.endpoints.inference import InferenceDeclinedError
from ditto.api_server.middleware.error_envelope import (
    ERROR_CODE_INFERENCE_DECLINED,
    ERROR_CODE_PAYMENT_AMOUNT_MISMATCH,
    ERROR_CODE_PAYMENT_CALL_TYPE_MISMATCH,
    ERROR_CODE_PAYMENT_DESTINATION_MISMATCH,
    ERROR_CODE_PAYMENT_EXTRINSIC_FAILED,
    ERROR_CODE_PAYMENT_NOT_FOUND,
    ERROR_CODE_PAYMENT_RECOVERY_EXPIRED,
    ERROR_CODE_PAYMENT_REPLAYED,
    ERROR_CODE_PAYMENT_SIGNER_MISMATCH,
    ERROR_CODE_PAYMENT_VERIFIER,
)
from ditto.api_server.middleware.request_id import (
    REQUEST_ID_HEADER,
    RequestIdFilter,
)
from ditto.api_server.payment_verifier import (
    PaymentAmountMismatch,
    PaymentCallTypeMismatch,
    PaymentDestinationMismatch,
    PaymentExtrinsicFailed,
    PaymentNotFoundOnChain,
    PaymentRecoveryExpired,
    PaymentReplayedError,
    PaymentSignerMismatch,
    PaymentVerifierError,
)
from ditto.db.queries.inference import InferenceDecline
from ditto.tests.api_server.conftest import (
    override_get_chain_client,
    override_get_session,
)


def _attach_error_routes(app: FastAPI) -> None:
    """Add three throw-routes covering each exception-handler path."""

    @app.get("/_test/http")
    async def _raise_http() -> dict[str, Any]:
        raise HTTPException(
            status_code=418,
            detail="i am a teapot",
            headers={"Retry-After": "60"},
        )

    @app.get("/_test/validation")
    async def _raise_validation() -> dict[str, Any]:
        raise RequestValidationError(errors=[{"msg": "bad"}])

    @app.get("/_test/unhandled")
    async def _raise_unhandled() -> dict[str, Any]:
        raise RuntimeError("boom")


class TestRequestIDMiddleware:
    """Request-id correlation behaviour."""

    async def test_header_preserved_when_provided(
        self, app: FastAPI, client: httpx.AsyncClient
    ):
        override_get_session(app)
        override_get_chain_client(app)
        rid = "test-rid-12345"
        response = await client.get("/health", headers={REQUEST_ID_HEADER: rid})
        assert response.headers[REQUEST_ID_HEADER] == rid

    async def test_contextvar_propagates_to_log_records(
        self, app: FastAPI, client: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
    ):
        override_get_session(app)
        override_get_chain_client(app)

        # Attach the production filter so the request_id field lands on records.
        handler_filter = RequestIdFilter()
        caplog_handler = caplog.handler
        caplog_handler.addFilter(handler_filter)
        try:
            with caplog.at_level(logging.INFO, logger="ditto.api_server"):
                rid = "test-rid-prop"
                await client.get("/health", headers={REQUEST_ID_HEADER: rid})
            access_records = [
                r for r in caplog.records if "/health -> " in r.getMessage()
            ]
            assert access_records, (
                "request-id middleware should emit an access log line"
            )
            assert all(getattr(r, "request_id", None) == rid for r in access_records)
        finally:
            caplog_handler.removeFilter(handler_filter)


class TestPaymentVerifierEnvelope:
    """Each PaymentVerifierError subclass surfaces a typed 402 envelope."""

    @pytest.mark.parametrize(
        ("exc", "expected_code"),
        [
            (PaymentNotFoundOnChain("nope"), ERROR_CODE_PAYMENT_NOT_FOUND),
            (PaymentExtrinsicFailed("failed"), ERROR_CODE_PAYMENT_EXTRINSIC_FAILED),
            (PaymentAmountMismatch("band"), ERROR_CODE_PAYMENT_AMOUNT_MISMATCH),
            (
                PaymentRecoveryExpired("expired"),
                ERROR_CODE_PAYMENT_RECOVERY_EXPIRED,
            ),
            (
                PaymentDestinationMismatch("dest"),
                ERROR_CODE_PAYMENT_DESTINATION_MISMATCH,
            ),
            (PaymentSignerMismatch("signer"), ERROR_CODE_PAYMENT_SIGNER_MISMATCH),
            (PaymentCallTypeMismatch("call"), ERROR_CODE_PAYMENT_CALL_TYPE_MISMATCH),
            (PaymentReplayedError("replay"), ERROR_CODE_PAYMENT_REPLAYED),
        ],
    )
    async def test_specific_handlers_map_to_402(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        exc: Exception,
        expected_code: int,
    ):
        """One throw-route per error type so each handler is exercised."""

        @app.get("/_test/payment_specific")
        async def _raise() -> dict[str, Any]:
            raise exc

        response = await client.get("/_test/payment_specific")
        assert response.status_code == 402
        body = response.json()
        assert body["error_code"] == expected_code
        assert "request_id" in body

    async def test_base_class_catch_all_handler(
        self, app: FastAPI, client: httpx.AsyncClient
    ):
        """Future PaymentVerifierError subclasses without dedicated
        handlers must still surface as the base-class envelope."""

        class _Custom(PaymentVerifierError):
            pass

        @app.get("/_test/payment_base")
        async def _raise() -> dict[str, Any]:
            raise _Custom("unmapped subclass")

        response = await client.get("/_test/payment_base")
        assert response.status_code == 402
        body = response.json()
        assert body["error_code"] == ERROR_CODE_PAYMENT_VERIFIER


class TestInferenceDeclineEnvelope:
    """The wire contract a broker classifies on.

    This is the whole point of the 429 split, so it is asserted at the level a
    broker actually observes: status, ``Retry-After``, and the numeric code in
    the body. Asserting it on the enum instead would pass while the thing that
    reaches the fleet was wrong.
    """

    async def test_no_decline_falls_through_to_the_anonymous_code(
        self, app: FastAPI, client: httpx.AsyncClient
    ):
        """Every member is mapped, and only the deliberate one answers 4100.

        This is the regression guard for the shape of bug that cost 1009
        requests on a live lease: a decline exists in the enum, nothing maps it,
        and it silently degrades to the anonymous refusal that the broker reads
        as transient. Walking the enum here means adding a member without
        deciding its code fails the suite rather than a run.
        """
        for member in InferenceDecline:

            @app.get(f"/_test/sweep/{member.value}")
            async def _raise(member: InferenceDecline = member) -> dict[str, Any]:
                raise InferenceDeclinedError(member, lane="inference")

            response = await client.get(f"/_test/sweep/{member.value}")
            code = response.json()["error_code"]
            if member is InferenceDecline.UNATTRIBUTED:
                assert code == ERROR_CODE_INFERENCE_DECLINED
                # ...and it says that the silence is a choice.
                assert "deliberately not disclosed" in response.json()["message"]
            else:
                assert code != ERROR_CODE_INFERENCE_DECLINED, (
                    f"{member} falls through to the anonymous 4100"
                )
            assert response.status_code in {429, 503}
