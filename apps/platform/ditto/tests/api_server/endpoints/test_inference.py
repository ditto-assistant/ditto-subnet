import base64
import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock
from uuid import uuid4

import bittensor
import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import HTTPException

from ditto.api_models.inference import (
    InferenceExchangeRequest,
)
from ditto.api_server.config import InferenceProxyConfig
from ditto.api_server.endpoints import inference as inference_endpoint
from ditto.api_server.endpoints.inference import (
    _HISTORICAL_CHAT_REQUEST_BODY_BYTES,
    _attach_platform_middle_out,
    _bounded_provider_cost,
    _ChatProviderExhausted,
    _complete_chat_with_recovery,
    _effective_scored_provider_routing,
    _exchange_message,
    _locked_confirmation_chat_payload,
    _locked_grant_model,
    _locked_upstream_payload,
    _openrouter_attempt_count,
    _openrouter_headers,
    _openrouter_last_attempted_provider,
    _output_token_limit,
    _perplexity_embedding_response,
    _post_embedding_provider,
    _post_provider_with_retry,
    _provider_context_length_exceeded,
    _provider_preferences,
    _provider_retry_after_seconds,
    _ProviderCallError,
    _public_embedding_response,
    _public_provider_response,
    _reliability_provider_preferences,
    _upstream_provider,
    _validate_request_schema,
    _validated_embedding_payload,
)
from ditto.api_server.endpoints.validator import _verify_signature


def _embedding_config(**overrides: Any) -> SimpleNamespace:
    values = {
        "embedding_upstream_url": "https://openrouter.ai/api/v1/embeddings",
        "embedding_fallback_url": "https://api.perplexity.ai/v1/embeddings",
        "embedding_model": "perplexity/pplx-embed-v1-0.6b",
        "embedding_provider": "Perplexity",
        "embedding_dimensions": 768,
        "openrouter_api_key": "openrouter-test-key",
        "perplexity_api_key": "perplexity-test-key",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


@pytest.mark.asyncio
async def test_embedding_gateway_does_not_fallback_on_direct_request_error() -> None:
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(400, request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await _post_embedding_provider(
            client, config=_embedding_config(), inputs=["private input"]
        )
    assert result.direct
    assert result.response.status_code == 400
    assert len(requests) == 1


def test_direct_perplexity_int8_conversion_matches_openrouter_float_contract() -> None:
    signed = [-128, -1, 0, 1, 127]
    encoded = base64.b64encode(bytes(value & 0xFF for value in signed)).decode()
    converted = _perplexity_embedding_response(
        {
            "model": "pplx-embed-v1-0.6b",
            "data": [{"object": "embedding", "index": 0, "embedding": encoded}],
            "usage": {"prompt_tokens": 5, "total_tokens": 5},
        }
    )
    assert converted["data"][0]["embedding"] == [value / 128 for value in signed]


@pytest.mark.parametrize("encoded", ["not base64!", base64.b64encode(b"").decode()])
def test_direct_perplexity_conversion_fails_closed_on_invalid_vectors(
    encoded: str,
) -> None:
    try:
        converted = _perplexity_embedding_response(
            {
                "model": "pplx-embed-v1-0.6b",
                "data": [{"index": 0, "embedding": encoded}],
                "usage": {"prompt_tokens": 1},
            }
        )
    except HTTPException as error:
        assert error.status_code == 502
        return
    with pytest.raises(HTTPException, match="invalid provider response"):
        _public_embedding_response(
            converted,
            model="perplexity/pplx-embed-v1-0.6b",
            dimensions=768,
            input_count=1,
        )


@pytest.mark.parametrize(
    ("header", "expected"),
    [("", 1), ("invalid", 1), ("0", 1), ("3", 3), ("999", 5)],
)
def test_provider_retry_after_is_bounded(header: str, expected: int) -> None:
    response = httpx.Response(429, headers={"Retry-After": header})
    assert _provider_retry_after_seconds(response) == expected


@pytest.mark.asyncio
async def test_provider_retry_policy_does_not_repeat_ambiguous_read_timeout() -> None:
    calls = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ReadTimeout("provider response timed out", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(_ProviderCallError) as raised:
            await _post_provider_with_retry(
                client,
                "https://provider.example/v1/request",
                payload={"model": "test"},
                headers={},
            )

    assert raised.value.attempts == 1
    assert raised.value.timed_out is True
    assert calls == 1


def _exchange(keypair: bittensor.Keypair) -> InferenceExchangeRequest:
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes_raw()
    unsigned = InferenceExchangeRequest(
        validator_hotkey=keypair.ss58_address,
        grant_id=uuid4(),
        broker_public_key=base64.urlsafe_b64encode(public).decode().rstrip("="),
        nonce=uuid4(),
        requested_at=datetime.now(UTC),
        signature="00" * 64,
    )
    return unsigned.model_copy(
        update={"signature": keypair.sign(_exchange_message(unsigned)).hex()}
    )


def test_forged_validator_and_valid_validator_wrong_ticket_fail() -> None:
    validator = bittensor.Keypair.create_from_uri("//Alice")
    forger = bittensor.Keypair.create_from_uri("//Bob")
    request = _exchange(validator)
    assert _verify_signature(
        validator.ss58_address, _exchange_message(request), request.signature
    )
    assert not _verify_signature(
        validator.ss58_address,
        _exchange_message(request),
        forger.sign(_exchange_message(request)).hex(),
    )
    wrong_ticket = request.model_copy(update={"grant_id": uuid4()})
    assert not _verify_signature(
        validator.ss58_address,
        _exchange_message(wrong_ticket),
        request.signature,
    )


def test_embedding_contract_is_exact_and_response_is_sanitized() -> None:
    model = "perplexity/pplx-embed-v1-0.6b"
    payload = {
        "model": model,
        "input": ["one", "two"],
        "dimensions": 768,
        "encoding_format": "float",
    }
    assert _validated_embedding_payload(payload, model=model, dimensions=768) == [
        "one",
        "two",
    ]
    for changed in (
        {**payload, "model": "attacker/model"},
        {**payload, "dimensions": 1536},
        {**payload, "provider": {"allow_fallbacks": True}},
        {**payload, "input": []},
    ):
        with pytest.raises(HTTPException):
            _validated_embedding_payload(changed, model=model, dimensions=768)

    vector = [0.0] * 768
    public, prompt_tokens = _public_embedding_response(
        {
            "object": "list",
            "model": "pplx-embed-v1-0.6b",
            "provider": "must-not-leak",
            "data": [
                {"object": "embedding", "index": 0, "embedding": vector},
                {"object": "embedding", "index": 1, "embedding": vector},
            ],
            "usage": {"prompt_tokens": 7, "total_tokens": 7, "cost": 1},
        },
        model=model,
        dimensions=768,
        input_count=2,
    )
    assert prompt_tokens == 7
    assert public["model"] == model
    assert public["usage"] == {"prompt_tokens": 7, "total_tokens": 7}
    assert "provider" not in public
    assert "cost" not in str(public)

    for response_model in (
        "Perplexity/pplx-embed-v1-0.6b",
        "pplx-embed-v1-0.6b:latest",
        "attacker/model",
    ):
        with pytest.raises(HTTPException, match="provider identity mismatch"):
            _public_embedding_response(
                {
                    "object": "list",
                    "model": response_model,
                    "data": [
                        {"object": "embedding", "index": 0, "embedding": vector},
                        {"object": "embedding", "index": 1, "embedding": vector},
                    ],
                    "usage": {"prompt_tokens": 7, "total_tokens": 7},
                },
                model=model,
                dimensions=768,
                input_count=2,
            )


def test_output_token_alias_cannot_bypass_ticket_limit() -> None:
    # Disagreeing aliases resolve downward, so neither can raise the other.
    assert (
        _output_token_limit({"max_tokens": 1, "max_completion_tokens": 999_999}, 8192)
        == 1
    )
    assert (
        _output_token_limit({"max_tokens": 999_999, "max_completion_tokens": 1}, 8192)
        == 1
    )
    # An over-ask is clamped to the ticket ceiling instead of killing the run.
    assert _output_token_limit({"max_completion_tokens": 8193}, 8192) == 8192
    assert _output_token_limit({"max_tokens": 10**9}, 8192) == 8192
    assert _output_token_limit({"max_completion_tokens": 32}, 8192) == 32
    assert _output_token_limit({}, 8192) == 8192
    # A non-positive or non-integer ceiling has no conservative normalisation
    # and stays a named refusal.
    for key, bad in (
        ("max_tokens", {"max_tokens": 0}),
        ("max_tokens", {"max_tokens": -1}),
        ("max_completion_tokens", {"max_completion_tokens": True}),
        ("max_completion_tokens", {"max_completion_tokens": "many"}),
    ):
        with pytest.raises(HTTPException) as invalid:
            _output_token_limit(bad, 8192)
        assert str(invalid.value.detail) == f"invalid {key}"


@pytest.mark.parametrize(
    "escape",
    [
        {"models": ["attacker/model"]},
        {"plugins": [{"id": "web"}]},
        {"transforms": ["middle-out"]},
        {
            "messages": [
                {
                    "role": "user",
                    "content": [{"type": "image_url", "image_url": "http://local"}],
                }
            ]
        },
        {"tools": [{"type": "web_search", "web_search": {}}]},
    ],
)
def test_proxy_schema_rejects_model_and_network_escapes(
    escape: dict[str, object],
) -> None:
    payload: dict[str, object] = {
        "model": "openai/gpt-oss-20b",
        "messages": [{"role": "user", "content": "hello"}],
    }
    payload.update(escape)
    with pytest.raises(HTTPException):
        _validate_request_schema(payload)


def test_platform_attaches_middle_out_only_on_oversized_bodies() -> None:
    payload: dict[str, object] = {
        "model": "openai/gpt-oss-20b",
        "messages": [{"role": "user", "content": "hello"}],
    }
    upstream = _locked_upstream_payload(
        payload, model="openai/gpt-oss-20b", max_tokens=256
    )
    _attach_platform_middle_out(
        upstream, original_body_bytes=_HISTORICAL_CHAT_REQUEST_BODY_BYTES
    )
    assert "transforms" not in upstream
    _attach_platform_middle_out(
        upstream, original_body_bytes=_HISTORICAL_CHAT_REQUEST_BODY_BYTES + 1
    )
    assert upstream["transforms"] == ["middle-out"]


def test_miner_transforms_remain_a_named_refusal() -> None:
    payload: dict[str, object] = {
        "model": "openai/gpt-oss-20b",
        "messages": [{"role": "user", "content": "hello"}],
        "transforms": ["middle-out"],
    }
    with pytest.raises(HTTPException) as refused:
        _validate_request_schema(payload)
    assert refused.value.status_code == 400
    assert "transforms" in str(refused.value.detail)


def test_proxy_schema_allows_only_local_function_tools() -> None:
    _validate_request_schema(
        {
            "model": "openai/gpt-oss-20b",
            "messages": [{"role": "user", "content": "hello"}],
            "tools": [
                {
                    "type": "function",
                    "function": {
                        "name": "lookup",
                        "description": "local harness tool",
                        "parameters": {
                            "type": "object",
                            "properties": {"query": {"type": "string"}},
                        },
                    },
                }
            ],
        }
    )


def test_proxy_schema_accepts_exact_openai_text_content_parts() -> None:
    _validate_request_schema(
        {
            "model": "openai/gpt-oss-20b",
            "messages": [
                {
                    "role": "system",
                    "content": [{"type": "text", "text": "follow the tools"}],
                },
                {"role": "user", "content": "hello"},
            ],
        }
    )


@pytest.mark.parametrize(
    "parameter",
    [
        {"temperature": float("nan")},
        {"temperature": 2.01},
        {"top_p": -0.01},
        {"top_p": "fast"},
        {"seed": True},
        {"seed": 2**63},
        {"stop": ["a", "b", "c", "d", "e"]},
        {"stop": ["ok", 1]},
        {"parallel_tool_calls": 1},
        {"stream": "false"},
        {"n": True},
        {"n": 0},
        {"best_of": 0},
        {"frequency_penalty": 2.5},
        {"presence_penalty": float("inf")},
        {"store": "yes"},
        {"tool_choice": {"type": "function", "function": {"name": ""}}},
        {"tool_choice": {"type": "function", "function": {"name": "x", "x": 1}}},
    ],
)
def test_proxy_schema_rejects_invalid_or_amplifying_scalar_controls(
    parameter: dict[str, object],
) -> None:
    payload: dict[str, object] = {
        "model": "openai/gpt-oss-20b",
        "messages": [{"role": "user", "content": "hello"}],
    }
    payload.update(parameter)
    with pytest.raises(HTTPException):
        _validate_request_schema(payload)


def test_proxy_schema_accepts_bounded_scalar_controls() -> None:
    _validate_request_schema(
        {
            "model": "openai/gpt-oss-20b",
            "messages": [{"role": "user", "content": "hello"}],
            "temperature": 0.7,
            "top_p": 0.9,
            "seed": -(2**63),
            "stop": ["done"],
            "parallel_tool_calls": False,
            "stream": False,
            "n": 1,
            "tool_choice": {
                "type": "function",
                "function": {"name": "lookup"},
            },
        }
    )


def test_tool_result_name_is_accepted_then_removed_from_provider_payload() -> None:
    """Legacy-compatible tool annotations must not make a run unevaluable."""
    payload: dict[str, Any] = {
        "model": "openai/gpt-oss-20b",
        "messages": [
            {"role": "user", "content": "look it up"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "call-1",
                        "type": "function",
                        "function": {"name": "lookup", "arguments": "{}"},
                    }
                ],
            },
            {
                "role": "tool",
                "tool_call_id": "call-1",
                "name": "lookup",
                "content": '{"result":"ok"}',
            },
        ],
    }

    _validate_request_schema(payload)
    upstream = _locked_upstream_payload(
        payload, model="openai/gpt-oss-20b", max_tokens=256
    )

    assert upstream["messages"][2] == {
        "role": "tool",
        "tool_call_id": "call-1",
        "content": '{"result":"ok"}',
    }
    assert payload["messages"][2]["name"] == "lookup"


@pytest.mark.parametrize("name", ["", None, 7])
def test_tool_result_name_must_be_a_non_empty_string(name: object) -> None:
    with pytest.raises(HTTPException) as raised:
        _validate_request_schema(
            {
                "model": "openai/gpt-oss-20b",
                "messages": [
                    {
                        "role": "tool",
                        "tool_call_id": "call-1",
                        "name": name,
                        "content": "ok",
                    }
                ],
            }
        )

    assert raised.value.status_code == 400
    assert raised.value.detail == "invalid tool name"


def test_aggregate_route_is_throughput_sorted_and_excludes_unreviewed_routes() -> None:
    assert _provider_preferences(
        routing_mode="aggregate_throughput",
        provider="openrouter",
        quantization=None,
    ) == {
        "sort": "throughput",
        "ignore": ["coreweave"],
        "allow_fallbacks": True,
        "data_collection": "deny",
        "zdr": True,
    }
    assert _reliability_provider_preferences() == {
        "order": ["deepinfra", "groq"],
        "ignore": ["coreweave"],
        "allow_fallbacks": False,
        "data_collection": "deny",
        "zdr": True,
    }
    assert _bounded_provider_cost({"usage": {"cost": 0.012345}}) == 12_345
    assert _bounded_provider_cost({"usage": {"cost": float("nan")}}) is None


def test_bf16_price_order_pins_bf16_providers_and_keeps_privacy() -> None:
    providers = ["deepinfra", "amazon-bedrock", "groq", "dekallm"]
    assert _provider_preferences(
        routing_mode="aggregate_throughput",
        provider="openrouter",
        quantization=None,
        scored_routing="bf16_price_order",
    ) == {
        "order": providers,
        "only": providers,
        "ignore": ["coreweave"],
        "allow_fallbacks": True,
        "data_collection": "deny",
        "zdr": True,
    }
    # The canary mode is resolved per ticket before this call.
    assert _effective_scored_provider_routing(
        "bf16_price_order_canary", "benchmark_canary"
    ) == ("bf16_price_order")
    for routing, purpose in (
        ("bf16_price_order_canary", "continual_retest"),
        ("bf16_price_order_canary", None),
        ("throughput", "benchmark_canary"),
    ):
        assert _effective_scored_provider_routing(routing, purpose) == "throughput"
    assert (
        _effective_scored_provider_routing("bf16_price_order", "canonical_quorum")
        == "bf16_price_order"
    )


def test_glm_5_3_flash_uses_price_ordered_zdr_and_ignores_bf16_order() -> None:
    for scored_routing in ("throughput", "bf16_price_order"):
        assert _provider_preferences(
            routing_mode="aggregate_throughput",
            provider="openrouter",
            quantization=None,
            scored_routing=scored_routing,
            model="z-ai/glm-5.3-flash",
        ) == {
            "sort": "price",
            "ignore": ["coreweave"],
            "allow_fallbacks": True,
            "data_collection": "deny",
            "zdr": True,
        }


def _recovery_config() -> InferenceProxyConfig:
    return cast(
        InferenceProxyConfig,
        SimpleNamespace(
            routing_mode="aggregate_throughput",
            upstream_url="https://openrouter.ai/api/v1/chat/completions",
            openrouter_api_key="test-key",
            response_body_bytes=2 << 20,
            scored_provider_routing="throughput",
        ),
    )


def _provider_completion(*, provider: str | None, attempt: int = 1) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": "gen-test",
        "object": "chat.completion",
        "created": 1,
        "model": "openai/gpt-oss-20b",
        "choices": [
            {
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": "OK"},
            }
        ],
        "usage": {
            "prompt_tokens": 10,
            "completion_tokens": 2,
            "cost": 0.00000135,
        },
    }
    if provider is not None:
        payload["openrouter_metadata"] = {
            "attempt": attempt,
            "endpoints": {"available": [{"provider": provider, "selected": True}]},
        }
    return payload


@pytest.mark.asyncio
async def test_invalid_fast_response_parks_without_recovery_dispatch() -> None:
    requests: list[dict[str, Any]] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            return httpx.Response(
                200,
                request=request,
                json={"model": "openai/gpt-oss-20b", "choices": []},
            )
        return httpx.Response(
            200,
            request=request,
            json=_provider_completion(provider="DeepInfra", attempt=2),
        )

    async def no_sleep(_: float) -> None:
        return None

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(_ChatProviderExhausted) as raised:
            await _complete_chat_with_recovery(
                client,
                _recovery_config(),
                payload={"model": "openai/gpt-oss-20b", "messages": []},
                model="openai/gpt-oss-20b",
                expected_provider="openrouter",
                expected_quantization=None,
                expected_prompt_price=None,
                expected_completion_price=None,
                sleep=no_sleep,
            )

    assert requests[0]["provider"]["sort"] == "throughput"
    assert len(requests) == 1
    assert raised.value.terminal_error_code == "provider_identity_mismatch"
    assert raised.value.fallback_phase == 0
    assert raised.value.upstream_attempts == 1


_CONTEXT_OVERFLOW_RAW = (
    "Input length (145769) exceeds model's maximum context length (131072)."
)


def _context_overflow_error(raw: str) -> dict[str, Any]:
    return {
        "error": {
            "message": "Provider returned error",
            "code": 400,
            "metadata": {"raw": raw, "provider_name": "Amazon Bedrock"},
        }
    }


def test_context_length_overflow_requires_an_input_only_provider_rejection() -> None:
    assert _provider_context_length_exceeded(
        400, _context_overflow_error(_CONTEXT_OVERFLOW_RAW)
    )
    assert _provider_context_length_exceeded(
        200, {"error": {"code": 400, "message": _CONTEXT_OVERFLOW_RAW}}
    )
    assert _provider_context_length_exceeded(
        400,
        _context_overflow_error(
            "This model's maximum context length is 32768 tokens. However, you "
            "requested 38000 tokens (33000 in the messages, 5000 in the "
            "completion)."
        ),
    )
    for message in (
        "This endpoint's maximum context length is 32768 tokens. However, you "
        "requested about 38000 tokens (33000 in the messages, 5000 in the output).",
        "This endpoint's maximum context length is 131072 tokens. However, you "
        "requested about 160000 tokens (100000 of text input, 40000 of tool "
        "input, 20000 in the output).",
    ):
        assert _provider_context_length_exceeded(
            400, {"error": {"code": 400, "message": message}}
        )
    for status_code, decoded in (
        (502, _context_overflow_error(_CONTEXT_OVERFLOW_RAW)),
        (400, _context_overflow_error("'tools' : maximum number of items is 128")),
        (
            400,
            _context_overflow_error(
                "This model's maximum context length is 8192 tokens. However, you "
                "requested 20000 tokens (2000 in the messages, 18000 in the "
                "completion)."
            ),
        ),
        (400, {"error": {"code": "400", "message": _CONTEXT_OVERFLOW_RAW}}),
        (400, {"message": _CONTEXT_OVERFLOW_RAW}),
        (200, {"error": {"code": 502, "message": _CONTEXT_OVERFLOW_RAW}}),
        (200, {"id": "", "error": {"code": 400, "message": _CONTEXT_OVERFLOW_RAW}}),
        (
            200,
            {
                "error": {
                    "code": 400,
                    "message": _CONTEXT_OVERFLOW_RAW,
                    "metadata": "raw",
                }
            },
        ),
        (
            400,
            {
                "error": {
                    "code": 400,
                    "message": "This endpoint's maximum context length is 131072 "
                    "tokens. However, you requested about 140000 tokens (120000 "
                    "of text input, 20000 in the output).",
                }
            },
        ),
        (
            200,
            {
                "model": "openai/gpt-oss-20b",
                "error": {"code": 400, "message": _CONTEXT_OVERFLOW_RAW},
            },
        ),
    ):
        assert not _provider_context_length_exceeded(status_code, decoded)


@pytest.mark.asyncio
async def test_context_length_overflow_is_single_shot_with_its_own_code() -> None:
    requests: list[dict[str, Any]] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        return httpx.Response(
            400, request=request, json=_context_overflow_error(_CONTEXT_OVERFLOW_RAW)
        )

    async def no_sleep(_: float) -> None:
        return None

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(_ChatProviderExhausted) as raised:
            await _complete_chat_with_recovery(
                client,
                _recovery_config(),
                payload={"model": "openai/gpt-oss-20b", "messages": []},
                model="openai/gpt-oss-20b",
                expected_provider="openrouter",
                expected_quantization=None,
                expected_prompt_price=None,
                expected_completion_price=None,
                sleep=no_sleep,
            )

    assert len(requests) == 1
    assert raised.value.terminal_error_code == "provider_context_length_exceeded"
    assert not raised.value.timed_out
    assert not raised.value.route_observable


def test_openrouter_failure_metadata_preserves_internal_attempts() -> None:
    payload = {
        "openrouter_metadata": {
            "attempt": 2,
            "attempts": [
                {"provider": "DeepInfra", "status": 502},
                {"provider": "Groq", "status": 503},
            ],
            "endpoints": {
                "available": [
                    {"provider": "DeepInfra", "selected": False},
                    {"provider": "Groq", "selected": False},
                ]
            },
        }
    }
    assert _openrouter_attempt_count(payload) == 2
    assert _openrouter_last_attempted_provider(payload) == "Groq"
    assert _openrouter_headers("secret", include_metadata=True) == {
        "Authorization": "Bearer secret",
        "Content-Type": "application/json",
        "HTTP-Referer": "https://heyditto.ai/",
        "X-OpenRouter-Title": "Ditto",
        "X-OpenRouter-Metadata": "enabled",
    }


def test_v7_upstream_profile_pins_medium_reasoning_without_changing_v6() -> None:
    payload = {
        "model": "attacker/model",
        "messages": [{"role": "user", "content": "hello"}],
        "max_completion_tokens": 999,
        "stream": False,
    }
    v7 = _locked_upstream_payload(payload, model="openai/gpt-oss-20b", max_tokens=256)
    assert v7["model"] == "openai/gpt-oss-20b"
    assert v7["max_tokens"] == 256
    assert v7["n"] == 1
    assert v7["stream"] is False
    assert v7["reasoning"] == {"effort": "medium", "exclude": True}
    assert "max_completion_tokens" not in v7

    v6 = _locked_upstream_payload(payload, model="qwen/qwen3-32b", max_tokens=256)
    assert "reasoning" not in v6


def _confirmation_grant(*, lane: str, model: str) -> SimpleNamespace:
    return SimpleNamespace(lane=lane, model=model, route_provider="deepinfra")


def _confirmation_reader_payload(model: str, **extra: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "model": model,
        "messages": [{"role": "user", "content": "memory"}],
        "max_tokens": 64,
        "provider": {
            "sort": "throughput",
            "ignore": ["coreweave"],
            "allow_fallbacks": False,
            "data_collection": "deny",
        },
    }
    payload.update(extra)
    return payload


def test_confirmation_reader_rejects_vendor_pin() -> None:
    grant = _confirmation_grant(lane="reader", model="openai/gpt-oss-20b")
    payload = _confirmation_reader_payload("openai/gpt-oss-20b")
    payload["provider"] = {
        "only": ["deepinfra"],
        "order": ["deepinfra"],
        "allow_fallbacks": False,
        "require_parameters": True,
        "data_collection": "deny",
    }
    with pytest.raises(HTTPException) as raised:
        _locked_confirmation_chat_payload(payload, grant=grant, max_output_tokens=128)
    assert raised.value.status_code == 403
    assert raised.value.detail == "confirmation route is not permitted"


def test_confirmation_judge_does_not_gain_gpt_oss_reasoning() -> None:
    grant = _confirmation_grant(lane="judge", model="openai/gpt-4o-2024-08-06")
    payload = {
        "model": "openai/gpt-4o-2024-08-06",
        "messages": [{"role": "user", "content": "memory"}],
        "max_tokens": 64,
        "provider": {
            "only": ["deepinfra"],
            "order": ["deepinfra"],
            "allow_fallbacks": False,
            "require_parameters": True,
            "data_collection": "deny",
        },
    }
    upstream, max_tokens = _locked_confirmation_chat_payload(
        payload, grant=grant, max_output_tokens=128
    )
    assert max_tokens == 64
    assert "reasoning" not in upstream
    assert "max_tokens" not in upstream
    assert upstream["max_completion_tokens"] == 64


_SCORER_JUDGE_PROVIDER_GOLDEN = (
    Path(__file__).resolve().parents[6]
    / "services/dittobench-api/internal/longmemeval/testdata"
    / "judge-provider-routing-v1.json"
)


def _together_judge_payload(provider: Any) -> dict[str, Any]:
    return {
        "model": "deepseek/deepseek-v4.1-flash",
        "messages": [{"role": "user", "content": "Is the answer correct?"}],
        "max_completion_tokens": 64,
        "provider": provider,
    }


def _together_judge_grant() -> SimpleNamespace:
    return SimpleNamespace(
        lane="judge", model="deepseek/deepseek-v4.1-flash", route_provider="together"
    )


@pytest.mark.parametrize("zdr", [False, None, "true", 1])
def test_confirmation_lock_refuses_any_zdr_other_than_true(zdr: Any) -> None:
    """An explicit opt-out is refused rather than silently overridden.

    The outbound block always carries ``zdr: True``. Accepting ``zdr: False``
    would mean quietly sending the opposite of what the caller asked for.
    """
    block = {
        "only": ["together"],
        "order": ["together"],
        "allow_fallbacks": False,
        "require_parameters": True,
        "data_collection": "deny",
        "zdr": zdr,
    }
    with pytest.raises(HTTPException) as raised:
        _locked_confirmation_chat_payload(
            _together_judge_payload(block),
            grant=_together_judge_grant(),
            max_output_tokens=128,
        )
    assert raised.value.status_code == 403
    assert raised.value.detail == "confirmation route is not permitted"


@pytest.mark.parametrize(
    "value",
    [
        None,
        True,
        False,
        1,
        1.0,
        "",
        "LOW",
        " medium",
        "medium ",
        "none",
        "minimal",
        "xhigh",
    ],
)
def test_v9_invalid_flat_reasoning_effort_fails_closed(value: object) -> None:
    payload = {
        "model": "openai/gpt-oss-20b",
        "messages": [{"role": "user", "content": "hello"}],
        "reasoning_effort": value,
    }

    with pytest.raises(HTTPException) as raised:
        _locked_upstream_payload(
            payload,
            model="openai/gpt-oss-20b",
            max_tokens=256,
            bench_version=9,
        )

    assert raised.value.status_code == 400
    assert raised.value.detail == "invalid reasoning_effort"


@pytest.mark.parametrize(
    "value",
    [
        None,
        True,
        "low",
        [],
        {},
        {"effort": None},
        {"effort": True},
        {"effort": "none"},
        {"effort": "LOW"},
        {"effort": "medium", "exclude": False},
        {"effort": "medium", "enabled": True},
        {"effort": "medium", "max_tokens": 1},
        {"exclude": True},
    ],
)
def test_v9_invalid_or_provider_controlled_reasoning_object_fails_closed(
    value: object,
) -> None:
    payload = {
        "model": "openai/gpt-oss-20b",
        "messages": [{"role": "user", "content": "hello"}],
        "reasoning": value,
    }

    with pytest.raises(HTTPException) as raised:
        _locked_upstream_payload(
            payload,
            model="openai/gpt-oss-20b",
            max_tokens=256,
            bench_version=9,
        )

    assert raised.value.status_code == 400
    assert raised.value.detail in {"invalid reasoning", "invalid reasoning effort"}


@pytest.mark.parametrize(
    ("field", "value", "detail"),
    [
        ("reasoning", {"effort": "medium"}, "invalid reasoning"),
        ("reasoning_content", {"text": "think"}, "invalid reasoning_content"),
        ("reasoning_details", "think", "invalid reasoning_details"),
    ],
)
def test_malformed_assistant_reasoning_traces_fail_closed(
    field: str, value: object, detail: str
) -> None:
    payload: dict[str, object] = {
        "model": "openai/gpt-oss-20b",
        "messages": [
            {"role": "assistant", "content": "", field: value},
        ],
    }
    with pytest.raises(HTTPException) as raised:
        _validate_request_schema(payload)
    assert raised.value.status_code == 400
    assert raised.value.detail == detail


def test_request_level_reasoning_pin_does_not_wipe_message_traces() -> None:
    payload: dict[str, object] = {
        "model": "openai/gpt-oss-20b",
        "reasoning": {"effort": "high"},
        "reasoning_effort": "low",
        "messages": [
            {
                "role": "assistant",
                "content": "ok",
                "reasoning_content": "keep this trace",
            }
        ],
    }
    _validate_request_schema(payload)
    upstream = _locked_upstream_payload(
        payload, model="openai/gpt-oss-20b", max_tokens=256, bench_version=9
    )
    assert "reasoning_effort" not in upstream
    assert upstream["reasoning"] == {"effort": "high", "exclude": True}
    assert upstream["messages"][0]["reasoning_content"] == "keep this trace"


def test_unsupported_parameter_error_names_every_offending_key() -> None:
    """A miner must be able to discover which field broke the run."""
    with pytest.raises(HTTPException) as refused:
        _validate_request_schema(
            {
                "model": "openai/gpt-oss-20b",
                "messages": [{"role": "user", "content": "hello"}],
                "plugins": [{"id": "web"}],
                "models": ["attacker/model"],
            }
        )
    assert refused.value.status_code == 400
    detail = str(refused.value.detail)
    assert "unsupported inference parameter" in detail
    # Both keys named, sorted so the message is stable across dict ordering,
    # and each carrying the reason rather than a bare "unsupported".
    assert "models" in detail
    assert "plugins" in detail
    assert detail.index("models") < detail.index("plugins")
    assert "pinned by the ticket" in detail

    # A key nobody has classified still names itself.
    with pytest.raises(HTTPException) as novel:
        _validate_request_schema(
            {
                "model": "openai/gpt-oss-20b",
                "messages": [{"role": "user", "content": "hello"}],
                "some_future_openrouter_field": 1,
            }
        )
    assert "some_future_openrouter_field" in str(novel.value.detail)


def test_capability_limits_say_they_are_limits() -> None:
    """`stream` and `top_logprobs` are refusals we would rather not make.

    Both are capability limits of this lane rather than policy, so the message
    has to say which key and why -- a miner reading it should know whether to
    change their harness or ask us to change the platform.
    """
    with pytest.raises(HTTPException) as streaming:
        _validate_request_schema(
            {
                "model": "openai/gpt-oss-20b",
                "messages": [{"role": "user", "content": "hello"}],
                "stream": True,
            }
        )
    assert "stream" in str(streaming.value.detail)
    assert "non-streaming" in str(streaming.value.detail)

    with pytest.raises(HTTPException) as top:
        _validate_request_schema(
            {
                "model": "openai/gpt-oss-20b",
                "messages": [{"role": "user", "content": "hello"}],
                "logprobs": True,
                "top_logprobs": 5,
            }
        )
    detail = str(top.value.detail)
    assert "top_logprobs" in detail
    # Says the neighbouring field DOES work, so the miner keeps what they can.
    assert "logprobs is supported" in detail
    assert "response size" in detail


def test_router_metadata_provider_is_trusted_but_never_returned_to_harness() -> None:
    upstream = {
        "id": "gen-test",
        "object": "chat.completion",
        "created": 1,
        "model": "openai/gpt-oss-20b",
        "provider": "legacy-provider-must-not-leak",
        "system_fingerprint": "provider-specific-fingerprint",
        "service_tier": "provider-specific-tier",
        "openrouter_metadata": {
            "summary": "selected Groq",
            "endpoints": {
                "available": [
                    {
                        "provider": "Groq",
                        "model": "openai/gpt-oss-20b",
                        "selected": True,
                    }
                ]
            },
        },
        "choices": [
            {
                "index": 0,
                "finish_reason": "tool_calls",
                "native_finish_reason": "provider-native-finish",
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "call-1",
                            "type": "function",
                            "function": {"name": "lookup", "arguments": "{}"},
                            "provider_extension": "must-not-leak",
                        }
                    ],
                    "provider_extension": "must-not-leak",
                },
            }
        ],
        "usage": {
            "prompt_tokens": 3,
            "completion_tokens": 4,
            "total_tokens": 7,
            "cost": 0.01,
            "cost_details": {"upstream_inference_cost": 0.009},
            "is_byok": False,
        },
    }

    assert _upstream_provider(upstream) == "Groq"
    public = _public_provider_response(upstream)
    encoded = str(public)
    for secret in (
        "Groq",
        "legacy-provider",
        "provider-specific",
        "must-not-leak",
        "openrouter_metadata",
        "system_fingerprint",
        "service_tier",
        "native_finish_reason",
        "cost",
    ):
        assert secret not in encoded
    assert public["usage"] == {
        "prompt_tokens": 3,
        "completion_tokens": 4,
        "total_tokens": 7,
    }
    assert public["choices"][0]["message"]["tool_calls"][0] == {
        "id": "call-1",
        "type": "function",
        "function": {"name": "lookup", "arguments": "{}"},
    }


def test_public_response_carries_bounded_reasoning_tokens() -> None:
    """The v13 cost ledger books answer tokens as completion minus reasoning.

    #2972: the response carries ``completion_tokens_details.reasoning_tokens``
    when the provider reports an integer in [0, completion_tokens], and leaves
    it out otherwise. The model relay's Go mirror pins the same golden bytes
    (``TestPublicProviderResponseCarriesBoundedReasoningTokens``), and the
    dittobench-api broker reads them.
    """
    upstream: dict[str, Any] = {
        "id": "gen-1",
        "object": "chat.completion",
        "created": 1755000000,
        "model": "openai/gpt-oss-20b",
        "choices": [
            {
                "index": 0,
                "finish_reason": "stop",
                "logprobs": None,
                "message": {"role": "assistant", "content": "hi"},
            }
        ],
        "usage": {
            "prompt_tokens": 10,
            "completion_tokens": 1500,
            "cost": 0.01,
            "completion_tokens_details": {"reasoning_tokens": 1200, "audio_tokens": 0},
        },
    }
    golden = (
        Path(__file__).parents[6]
        / "services/model-relay/internal/inference/testdata"
        / "public_response_reasoning_usage.json"
    )
    public = _public_provider_response(upstream)
    assert json.dumps(public, separators=(",", ":")) == golden.read_text().strip()

    plain = {"prompt_tokens": 10, "completion_tokens": 1500, "total_tokens": 1510}
    for details in (
        None,
        {},
        {"reasoning_tokens": None},
        {"reasoning_tokens": -1},
        {"reasoning_tokens": 1501},
        {"reasoning_tokens": 12.0},
        {"reasoning_tokens": True},
        {"reasoning_tokens": "12"},
        [1200],
    ):
        usage: dict[str, Any] = {"prompt_tokens": 10, "completion_tokens": 1500}
        usage["completion_tokens_details"] = details
        assert _public_provider_response({**upstream, "usage": usage})["usage"] == plain
    absent = {"prompt_tokens": 10, "completion_tokens": 1500}
    assert _public_provider_response({**upstream, "usage": absent})["usage"] == plain


def test_router_metadata_rejects_ambiguous_selected_provider() -> None:
    with pytest.raises(HTTPException):
        _upstream_provider(
            {
                "openrouter_metadata": {
                    "endpoints": {
                        "available": [
                            {"provider": "Groq", "selected": True},
                            {"provider": "Together", "selected": True},
                        ]
                    }
                }
            }
        )


def test_provider_choice_error_metadata_is_not_deliverable() -> None:
    with pytest.raises(HTTPException):
        _public_provider_response(
            {
                "id": "gen-test",
                "object": "chat.completion",
                "created": 1,
                "model": "openai/gpt-oss-20b",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": None},
                        "error": {
                            "message": "Groq raw error",
                            "metadata": {"provider": "Groq"},
                        },
                    }
                ],
                "usage": {"prompt_tokens": 3, "completion_tokens": 0},
            }
        )


def test_adaptive_route_remains_exact_and_disables_fallback() -> None:
    assert _provider_preferences(
        routing_mode="adaptive",
        provider="Groq",
        quantization="fp8",
    ) == {
        "only": ["Groq"],
        "quantizations": ["fp8"],
        "allow_fallbacks": False,
        "data_collection": "deny",
        "zdr": True,
    }


class _FakeGrant:
    """Minimal stand-in for the ORM row the proxy loads after proof verification."""

    def __init__(self, *, bench_version: int, allowed_models: list[str]) -> None:
        self.bench_version = bench_version
        self.allowed_models = allowed_models
        self.grant_id = uuid4()
        self.agent_id = uuid4()
        self.slot_id = "slot-0"


class _FakeConfig:
    allowed_models = ("qwen/qwen3-32b", "openai/gpt-oss-20b")


def test_v7_model_mismatch_is_recorded_as_an_evasion_signal(monkeypatch) -> None:
    grant = _FakeGrant(bench_version=7, allowed_models=["openai/gpt-oss-20b"])
    warning = MagicMock()
    monkeypatch.setattr(inference_endpoint.logger, "warning", warning)
    _locked_grant_model(grant, requested="qwen/qwen3-32b", config=_FakeConfig())
    warning.assert_called_once()
    template, *arguments = warning.call_args.args
    rendered = template % tuple(arguments)
    assert "model mismatch" in rendered
    assert "qwen/qwen3-32b" in rendered
    assert "openai/gpt-oss-20b" in rendered


def test_v7_grant_without_a_pinned_model_fails_closed() -> None:
    grant = _FakeGrant(bench_version=7, allowed_models=[])
    with pytest.raises(HTTPException) as excinfo:
        _locked_grant_model(grant, requested="openai/gpt-oss-20b", config=_FakeConfig())
    assert excinfo.value.status_code == 409


def test_pre_v7_model_selection_semantics_are_unchanged() -> None:
    """Historical replay must not move: the caller still chooses from the set."""
    grant = _FakeGrant(bench_version=6, allowed_models=["openai/gpt-oss-20b"])
    assert (
        _locked_grant_model(grant, requested="qwen/qwen3-32b", config=_FakeConfig())
        == "qwen/qwen3-32b"
    )
    with pytest.raises(HTTPException) as excinfo:
        _locked_grant_model(grant, requested="anthropic/claude", config=_FakeConfig())
    assert excinfo.value.status_code == 403


def test_embedding_vectors_pass_through_without_per_element_validation() -> None:
    """Vector contents are forwarded as parsed; the envelope is still checked.

    Per-element float validation cost 42us per 768-dim vector on the shared
    event loop, and the trusted broker re-validates every element for NaN/Inf
    before any harness sees it (inference_broker.go:1144-1151). Dropping the
    duplicate check must not weaken anything that is O(vectors) rather than
    O(floats): arity, ordering, vector length, model identity, and usage all
    still fail closed below.
    """
    model = "perplexity/pplx-embed-v1-0.6b"

    # A payload that the old per-element validator would have rejected and the
    # passthrough forwards verbatim. This is the behavior change, stated
    # explicitly so a future reader sees it was chosen, not overlooked.
    exotic = [float("nan"), float("inf"), -float("inf")] + [0.5] * 765
    public, prompt_tokens = _public_embedding_response(
        {
            "object": "list",
            "model": model,
            "data": [{"object": "embedding", "index": 0, "embedding": exotic}],
            "usage": {"prompt_tokens": 3, "total_tokens": 3},
        },
        model=model,
        dimensions=768,
        input_count=1,
    )
    assert prompt_tokens == 3
    assert public["data"][0]["embedding"] is exotic

    # Everything cheap stays enforced.
    vector = [0.0] * 768
    for broken in (
        # wrong arity vs the request
        {
            "model": model,
            "data": [{"object": "embedding", "index": 0, "embedding": vector}],
            "usage": {"prompt_tokens": 1, "total_tokens": 1},
        },
        # out-of-order / misaligned index
        {
            "model": model,
            "data": [
                {"object": "embedding", "index": 1, "embedding": vector},
                {"object": "embedding", "index": 0, "embedding": vector},
            ],
            "usage": {"prompt_tokens": 1, "total_tokens": 1},
        },
        # truncated vector: length is still validated, only elements are not
        {
            "model": model,
            "data": [
                {"object": "embedding", "index": 0, "embedding": [0.0] * 512},
                {"object": "embedding", "index": 1, "embedding": vector},
            ],
            "usage": {"prompt_tokens": 1, "total_tokens": 1},
        },
        # a vector that is not a list at all
        {
            "model": model,
            "data": [
                {"object": "embedding", "index": 0, "embedding": "not-a-vector"},
                {"object": "embedding", "index": 1, "embedding": vector},
            ],
            "usage": {"prompt_tokens": 1, "total_tokens": 1},
        },
        # missing usage: metering depends on it, so it must still fail closed
        {
            "model": model,
            "data": [
                {"object": "embedding", "index": 0, "embedding": vector},
                {"object": "embedding", "index": 1, "embedding": vector},
            ],
        },
    ):
        with pytest.raises(HTTPException, match="invalid provider response"):
            _public_embedding_response(
                broken, model=model, dimensions=768, input_count=2
            )
