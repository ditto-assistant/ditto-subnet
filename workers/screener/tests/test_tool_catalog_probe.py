"""The full-size tool-catalog probe: gateway measurement, catalog, verdict."""

from __future__ import annotations

import asyncio
import json
import random
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import pytest

from ditto_screener import tool_catalog_probe
from ditto_screener.fake_gateway import (
    FakeModelGateway,
    measure_model_request,
)
from ditto_screener.tool_catalog_probe import (
    FLOOR_TOKENS_PER_TOOL,
    SCORING_CONTEXT_TOKENS,
    full_size_catalog,
    judge,
)

_REPO = Path(__file__).resolve().parents[3]
_GO_CATALOG = _REPO / "research/dittobench-datagen/catalog/v18.go"


def _chat_body(tools: list[dict[str, object]], *, user: str = "hi") -> bytes:
    return json.dumps(
        {
            "model": "openai/gpt-oss-20b",
            "messages": [
                {"role": "system", "content": "You are Ditto."},
                {"role": "user", "content": user},
            ],
            "tools": [{"type": "function", "function": tool} for tool in tools],
        }
    ).encode()


def test_measurement_reads_the_responses_api_shape() -> None:
    body = json.dumps(
        {
            "model": "openai/gpt-oss-20b",
            "instructions": "Be brief",
            "input": [{"role": "user", "content": [{"text": "list my deals"}]}],
            "tools": [
                {"type": "function", "name": "CRM_LIST_DEALS", "description": "List."}
            ],
        }
    ).encode()

    measured = measure_model_request(body)

    assert measured["tools"] == 1
    assert measured["token_lower_bound"] == 2 + 3 + 3 + 1


def test_measurement_of_an_unparseable_body_is_zero_not_large() -> None:
    measured = measure_model_request(b"not json at all")

    assert measured == {"bytes": 15, "tools": 0, "token_lower_bound": 0}


async def test_gateway_logs_one_measurement_per_forwarded_model_request(
    tmp_path: Path,
) -> None:
    log = tmp_path / "model-requests"
    catalog = full_size_catalog(random.Random(1))
    whole = _chat_body(catalog)
    assert len(whole) > 1024 * 1024  # past the gateway's former 1 MiB cap
    async with FakeModelGateway(request_log_file=str(log)) as gateway:
        url = gateway.gateway_url.replace("host.docker.internal", "127.0.0.1")
        async with httpx.AsyncClient(timeout=30) as client:
            assert (
                await client.post(f"{url}/v1/chat/completions", content=whole)
            ).status_code == 200
            small = _chat_body(catalog[:5])
            assert (
                await client.post(f"{url}/v1/chat/completions", content=small)
            ).status_code == 200
            embed = await client.post(f"{url}/v1/embeddings", json={"input": "x"})
            assert embed.status_code == 200

    records = [json.loads(line) for line in log.read_text().splitlines()]
    # Embeddings are not model requests.
    assert len(records) == 2
    assert records[0]["tools"] == len(catalog)
    assert records[0]["bytes"] == len(whole)
    assert records[0]["token_lower_bound"] > SCORING_CONTEXT_TOKENS
    assert records[1]["tools"] == 5
    assert records[1]["token_lower_bound"] < 5 * FLOOR_TOKENS_PER_TOOL + 20


async def test_gateway_records_an_unreadable_body_as_unmeasured(
    tmp_path: Path,
) -> None:
    log = tmp_path / "model-requests"
    async with FakeModelGateway(request_log_file=str(log)) as gateway:
        port = urlsplit(gateway.gateway_url).port
        assert port is not None
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        # A declared body past the cap is refused before it is read.
        writer.write(
            b"POST /v1/chat/completions HTTP/1.1\r\n"
            b"Host: localhost\r\n"
            b"Content-Type: application/json\r\n"
            + f"Content-Length: {4 * 1024 * 1024 + 1}\r\n\r\n".encode()
        )
        await writer.drain()
        raw_response = await reader.read()
        writer.close()
        await writer.wait_closed()
    # The harness still gets an ordinary answer; only the measurement is lost.
    assert raw_response.startswith(b"HTTP/1.1 200 OK\r\n")
    assert [json.loads(line) for line in log.read_text().splitlines()] == [
        {"measured": False}
    ]


def test_judge_passes_a_request_that_fits() -> None:
    verdict = judge(
        [{"bytes": 9000, "tools": 12, "token_lower_bound": 900}], run_note=""
    )

    assert verdict.passed
    assert verdict.detail == ""
    assert "12 tools" in verdict.observation
    assert "Groq" not in verdict.observation


@pytest.mark.parametrize(
    "records",
    [
        [],
        [{"measured": False}],
        [{"bytes": 1, "tools": 1, "token_lower_bound": "999999"}],
        [{"bytes": 1, "tools": -1, "token_lower_bound": 999_999}],
    ],
)
def test_judge_never_fails_without_a_valid_measurement(
    records: list[dict[str, object]],
) -> None:
    verdict = judge(records, run_note="/run failed: HTTP 500")

    assert verdict.passed
    assert "/run failed" in verdict.observation


def test_request_log_parsing_skips_torn_lines() -> None:
    raw = b'{"bytes":1,"tools":1,"token_lower_bound":2}\n{"bytes":\n[1]\n'

    assert tool_catalog_probe.parse_request_log(raw) == [
        {"bytes": 1, "tools": 1, "token_lower_bound": 2}
    ]
