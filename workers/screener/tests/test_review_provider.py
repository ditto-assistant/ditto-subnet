"""Review-gateway provider selection: OpenRouter conventions stay OpenRouter-only."""

from __future__ import annotations

from ditto_screener.review_provider import (
    DITTO_INFERENCE_BASE_URL,
    OPENROUTER_REVIEW_BASE_URL,
    REVIEW_INFERENCE_PROVIDERS,
    default_review_base_url,
    review_gateway_headers,
)


def test_provider_defaults_and_headers() -> None:
    assert REVIEW_INFERENCE_PROVIDERS == ("openrouter", "ditto")
    assert default_review_base_url("openrouter") == OPENROUTER_REVIEW_BASE_URL
    assert default_review_base_url("ditto") == DITTO_INFERENCE_BASE_URL
    assert default_review_base_url("ditto").endswith("/v1")
    assert review_gateway_headers("openrouter") == {
        "HTTP-Referer": "https://heyditto.ai",
        "X-OpenRouter-Title": "Ditto",
    }
    assert review_gateway_headers("ditto") == {}
