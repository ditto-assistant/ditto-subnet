"""Named L2 failure codes must stay attached to every static ValueError."""

from __future__ import annotations

import httpx
import pytest

from ditto_screener import l2_review as l2_review_module


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (ValueError("L2 analyzer timed out"), "l2-analyzer-timeout"),
        (
            ValueError("L2 analyzer exited with code 125"),
            "l2-analyzer-exited-125",
        ),
        (
            ValueError("L2 did not analyze every L1 evidence file"),
            "l2-l1-evidence-unanalyzed",
        ),
        (
            ValueError("L2 result has unexpected fields"),
            "l2-inconsistent-verdict",
        ),
        (
            ValueError("L2 model exceeded token or cost budget raw_input=1"),
            "l2-model-budget-exhausted",
        ),
        (ValueError("L2 cached input exceeds raw input"), "l2-model-response-invalid"),
        (ValueError("brand new unmapped failure"), "l2-valueerror"),
        (OSError("docker missing"), "l2-oserror"),
    ],
)
def test_l2_failure_codes_name_the_cause(error: Exception, expected: str) -> None:
    assert l2_review_module._error_code("l2", error) == expected


def test_l3_prefix_reuses_the_same_classification() -> None:
    assert (
        l2_review_module._error_code(
            "l3-critic", ValueError("L2 analyzer exited with code 127")
        )
        == "l3-critic-analyzer-exited-127"
    )


def test_http_status_codes_stay_provider_specific() -> None:
    request = httpx.Request("POST", "https://openrouter.example/api")
    response = httpx.Response(429, request=request, json={"error": {}})
    error = httpx.HTTPStatusError("rate limited", request=request, response=response)
    assert l2_review_module._error_code("l2", error) == "l2-http-429"


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (
            {"error": {"metadata": {"provider_error_code": "context_length_exceeded"}}},
            "l2-http-400-context-limit",
        ),
        (
            {
                "error": {
                    "code": "invalid_request_error",
                    "message": "This model's maximum context length is 128000 tokens",
                }
            },
            "l2-http-400-context-limit",
        ),
        (
            {"error": {"message": "Unsupported parameter: tool_choice"}},
            "l2-http-400-unsupported-parameter",
        ),
        (
            {"error": {"code": "bad/request", "message": "Source text: secret-value"}},
            "l2-http-400-unclassified-json",
        ),
        ({"error": "bad shape"}, "l2-http-400-unclassified-json"),
        (
            {"error": {"message": "Input exceeds context limit"}},
            "l2-http-400-context-limit",
        ),
    ],
)
def test_http_400_exposes_only_a_bounded_error_class(
    body: dict[str, object], expected: str
) -> None:
    request = httpx.Request("POST", "https://openrouter.example/api")
    response = httpx.Response(400, request=request, json=body)
    error = httpx.HTTPStatusError("bad request", request=request, response=response)
    assert l2_review_module._error_code("l2", error) == expected


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (b"", "l2-http-400-body-empty"),
        (b"not json and private-source-marker", "l2-http-400-body-non-json"),
        (b"[]", "l2-http-400-body-non-object"),
        (b"x" * 16_385, "l2-http-400-body-oversize"),
    ],
)
def test_http_400_reports_only_body_shape(body: bytes, expected: str) -> None:
    request = httpx.Request("POST", "https://openrouter.example/api")
    response = httpx.Response(400, request=request, content=body)
    error = httpx.HTTPStatusError("bad request", request=request, response=response)
    assert l2_review_module._error_code("l2", error) == expected
