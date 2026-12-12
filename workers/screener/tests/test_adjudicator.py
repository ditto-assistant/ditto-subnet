"""Automated clear/reject adjudication of a held source review."""

from __future__ import annotations

import asyncio
import io
import json
import os
import tarfile
from pathlib import Path

import httpx
import pytest

import ditto_screener.adjudicator as adjudicator_module
from ditto_screener.adjudicator import (
    ADJUDICATOR_KEY_UNAVAILABLE_CODE,
    SourceReviewAdjudicator,
    _compacted_adjudicator_messages,
    _preload_ledger_evidence,
    build_adjudicator,
)
from ditto_screener.source_review import TarSourceRepository


def test_oversized_reason_is_refused_instead_of_silently_truncated() -> None:
    with pytest.raises(ValueError, match="exceeds 8000"):
        adjudicator_module._verdict_from({"decision": "reject", "reason": "x" * 8001})


_SOURCE = "\n".join(
    [
        "// leading comment",
        "use std::collections::HashMap;",
        "",
        "fn serve(request: &Request) -> String {",
        "    let records = retrieve(request);",
        "    let reply = call_model(request, &records);",
        "    reply.text",
        "}",
        "",
        "fn rerank(candidates: Vec<Doc>) -> Vec<Doc> {",
        "    candidates.into_iter().take(8).collect()",
        "}",
    ]
)


def _archive(tmp_path: Path) -> str:
    path = tmp_path / "agent.tar.gz"
    with tarfile.open(path, "w:gz") as archive:
        for name, value in {
            "Cargo.toml": '[package]\nname="agent"\nversion="0.1.0"\n',
            "Dockerfile": "FROM scratch\n",
            "src/main.rs": _SOURCE,
        }.items():
            raw = value.encode()
            member = tarfile.TarInfo(name)
            member.size = len(raw)
            archive.addfile(member, io.BytesIO(raw))
    return str(path)


async def test_late_dockerfile_env_cannot_be_decided_from_truncated_preload(
    tmp_path: Path,
) -> None:
    archive_path = tmp_path / "late-env.tar.gz"
    files = {
        "Dockerfile": (
            "FROM python:3.12\n"
            + "RUN true\n" * 43
            + "ENV DITTOBENCH_MONEY_SHAPE_REASK=1\n"
        ),
        "agent/config.py": (
            "import os\n"
            "MONEY_SHAPE_REASK = int(os.environ.get("
            "'DITTOBENCH_MONEY_SHAPE_REASK', '0'))\n"
        ),
        "agent/runner.py": (
            "from agent import config\n"
            "if config.MONEY_SHAPE_REASK:\n"
            "    retry_money_shape()\n"
        ),
    }
    with tarfile.open(archive_path, "w:gz") as archive:
        for name, value in files.items():
            raw = value.encode()
            member = tarfile.TarInfo(name)
            member.size = len(raw)
            archive.addfile(member, io.BytesIO(raw))

    def unexpected_request(_request: httpx.Request) -> httpx.Response:
        pytest.fail("court must not decide from a truncated Dockerfile")

    result = await _adjudicator(
        _key(tmp_path), httpx.MockTransport(unexpected_request)
    ).adjudicate(
        str(archive_path),
        notes=[
            {
                "kind": "concern",
                "path": "agent/runner.py",
                "line": 2,
                "summary": "money-shape reask may be reachable",
            }
        ],
        ledger_final=True,
    )
    assert result.decision == "escalate"
    assert result.escalation_code == "adjudicator-evidence-incomplete"


def _key(tmp_path: Path) -> Path:
    key = tmp_path / "key"
    key.write_text("sk-test-private-adjudicator")
    os.chmod(key, 0o600)
    return key


def _call(name: str, arguments: dict[str, object]) -> dict[str, object]:
    return {
        "id": f"{name}-1",
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }


def _transport(scripted: list[list[dict[str, object]]]) -> httpx.MockTransport:
    turns = iter(scripted)

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": next(turns),
                        }
                    }
                ]
            },
        )

    return httpx.MockTransport(handler)


def _adjudicator(key: Path, transport: httpx.MockTransport) -> SourceReviewAdjudicator:
    return SourceReviewAdjudicator(
        api_key_file=str(key),
        base_url="https://openrouter.test/api/v1",
        timeout_seconds=10,
        max_steps=6,
        transport=transport,
    )


def test_adjudicator_compacts_old_tool_turns_but_keeps_the_case_brief() -> None:
    messages: list[dict[str, object]] = [
        {"role": "system", "content": "court-policy"},
        {"role": "user", "content": "case-brief"},
    ]
    for turn in range(6):
        messages.extend(
            [
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [_call("search", {"query": f"needle-{turn}"})],
                },
                {
                    "role": "tool",
                    "tool_call_id": "search-1",
                    "content": f"large-output-{turn}",
                },
            ]
        )

    compacted = _compacted_adjudicator_messages(messages)

    assert compacted[:2] == messages[:2]
    assert "Earlier inspection turns were compacted" in str(compacted[2]["content"])
    assert "large-output-0" not in json.dumps(compacted)
    assert "large-output-5" in json.dumps(compacted)
    assert sum(row.get("role") == "assistant" for row in compacted) == 3


async def test_oversized_decision_packet_holds_without_model_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(adjudicator_module, "_MAX_DECISION_PACKET_BYTES", 1_024)

    def unexpected_request(_request: httpx.Request) -> httpx.Response:
        pytest.fail("incomplete evidence packet must not reach the model")

    result = await _adjudicator(
        _key(tmp_path), httpx.MockTransport(unexpected_request)
    ).adjudicate(_archive(tmp_path), notes=[_CONCERN], ledger_final=True)

    assert result.decision == "escalate"
    assert result.escalation_code == "adjudicator-packet-too-large"


def _preload_case_evidence(case_bytes: int) -> object:
    """Real preloaded windows padded to ``case_bytes`` of extra evidence."""
    real = adjudicator_module._preload_ledger_evidence

    def preload(
        repository: TarSourceRepository,
        notes: object,
        finding: object = None,
    ) -> tuple[str, set[tuple[str, int]], bool]:
        evidence, reads, incomplete = real(repository, notes, finding)  # type: ignore[arg-type]
        padding = "\n".join(
            f"src/ledger_{index:02d}.py:{index}: " + "x" * 2_350
            for index in range(case_bytes // 2_400)
        )
        return evidence + "\n" + padding, reads, incomplete

    return preload


async def test_active_stream_without_tool_progress_holds_without_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(adjudicator_module, "_MAX_COMPLETION_FIRST_TOOL_SECONDS", 0.08)
    requests = 0

    class NonToolStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            for index in range(4):
                if index == 1:
                    # An indexed, ID-only shell must not disable the
                    # first-tool progress bound.
                    yield (
                        b'data: {"provider":"Together","choices":'
                        b'[{"delta":{"tool_calls":'
                        b'[{"index":0,"id":"verdict-1"}]}}]}\n\n'
                    )
                else:
                    yield (
                        b'data: {"provider":"Together","choices":'
                        b'[{"delta":{"content":"private reasoning"}}]}\n\n'
                    )
                await asyncio.sleep(0.03)

        async def aclose(self) -> None:
            return None

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal requests
        requests += 1
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=NonToolStream(),
        )

    result = await _adjudicator(
        _key(tmp_path), httpx.MockTransport(handler)
    ).adjudicate(_archive(tmp_path), notes=[_CONCERN])
    assert requests == 1
    assert result.decision == "escalate"
    assert result.run_diagnostic is not None
    assert result.run_diagnostic.failure_code == "stream-no-tool-progress"
    assert result.run_diagnostic.upstream == "together"
    assert result.run_diagnostic.request_count == 1
    assert all(
        attempt.event_count > 1 for attempt in result.run_diagnostic.request_attempts
    )
    assert "private reasoning" not in result.run_diagnostic.model_dump_json()


async def test_heartbeat_only_stream_cannot_evade_tool_progress_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(adjudicator_module, "_MAX_COMPLETION_FIRST_TOOL_SECONDS", 0.08)
    requests = 0

    class HeartbeatStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            for _ in range(5):
                yield b": heartbeat\n\n"
                await asyncio.sleep(0.03)

        async def aclose(self) -> None:
            return None

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal requests
        requests += 1
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=HeartbeatStream(),
        )

    result = await _adjudicator(
        _key(tmp_path), httpx.MockTransport(handler)
    ).adjudicate(_archive(tmp_path), notes=[_CONCERN])
    assert requests == 1
    assert result.decision == "escalate"
    assert result.run_diagnostic is not None
    assert result.run_diagnostic.failure_code == "stream-no-tool-progress"
    assert all(
        attempt.wire_bytes > 0 and attempt.event_count == 0
        for attempt in result.run_diagnostic.request_attempts
    )


async def test_partial_tool_arguments_still_require_complete_stream(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(adjudicator_module, "_MAX_COMPLETION_FIRST_TOOL_SECONDS", 0.08)

    class PartialToolStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield (
                b'data: {"choices":[{"delta":{"tool_calls":[{"index":0,'
                b'"id":"verdict-1","function":{"name":"submit_adjudication",'
                b'"arguments":"{\\"decision\\":"}}]}}]}\n\n'
            )
            for _ in range(5):
                await asyncio.sleep(0.015)
                yield b'data: {"choices":[{"delta":{"content":"still thinking"}}]}\n\n'

        async def aclose(self) -> None:
            return None

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=PartialToolStream(),
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(
            (TimeoutError, adjudicator_module.IncompleteStreamError)
        ) as caught:
            await _adjudicator(
                _key(tmp_path), httpx.MockTransport(handler)
            )._completion_message(client, "sk-test", [], timeout=0.05)
    assert not isinstance(caught.value, adjudicator_module.NoToolProgressError)


@pytest.mark.parametrize("streamed", [False, True])
async def test_truncated_completion_cannot_settle_a_verdict(
    tmp_path: Path, streamed: bool
) -> None:
    call = _call(
        "submit_adjudication",
        {
            "decision": "clear",
            "clear_clause": "model_authors_graded_slot",
            "reason": "syntactically complete but provider reports truncation",
            "citations": [{"path": "src/main.rs", "line": 6}],
        },
    )
    if streamed:
        event = {
            "choices": [
                {
                    "delta": {"tool_calls": [{"index": 0, **call}]},
                    "finish_reason": "length",
                }
            ]
        }
        response = httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            text=f"data: {json.dumps(event)}\n\ndata: [DONE]\n\n",
        )
    else:
        response = httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "length",
                        "message": {"role": "assistant", "tool_calls": [call]},
                    }
                ]
            },
        )
    result = await _adjudicator(
        _key(tmp_path), httpx.MockTransport(lambda _request: response)
    ).adjudicate(_archive(tmp_path), notes=[_CONCERN], ledger_final=True)
    assert result.decision == "escalate"
    assert result.escalation_code == "adjudicator-failed"


async def test_valid_token_framing_over_old_wire_ceiling_keeps_verdict(
    tmp_path: Path,
) -> None:
    call = _call("submit_adjudication", {"decision": "clear", "reason": "valid"})
    # One SSE frame per token, each with a normal repeated request ID, can
    # exceed the old 2 MB transport cap with a 16k-token completion budget.
    noise = json.dumps(
        {"id": "chatcmpl-" + "x" * 100, "choices": [{"delta": {"content": "x"}}]}
    )
    tool = json.dumps({"choices": [{"delta": {"tool_calls": [{"index": 0, **call}]}}]})
    body = (f"data: {noise}\n\n" * 15_000) + f"data: {tool}\n\ndata: [DONE]\n\n"
    assert (
        2_000_000 < len(body.encode()) < adjudicator_module._MAX_COMPLETION_STREAM_BYTES
    )
    response = httpx.Response(
        200, headers={"content-type": "text/event-stream"}, text=body
    )
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _request: response)
    ) as client:
        message = await _adjudicator(
            _key(tmp_path), httpx.MockTransport(lambda _request: response)
        )._completion_message(client, "sk-test", [], timeout=10)
    assert message["tool_calls"] == [call]


@pytest.mark.parametrize(
    ("first_name", "second_name"),
    [
        ("submit_adjudication", "submit_adjudication"),
        ("submit_", "adjudication"),
    ],
)
async def test_stream_function_name_repeats_and_fragments_preserve_verdict(
    tmp_path: Path,
    first_name: str,
    second_name: str,
) -> None:
    """Accept complete-name repeats without dropping real name fragments."""
    arguments = json.dumps(
        {
            "decision": "clear",
            "clear_clause": "model_authors_graded_slot",
            "reason": "The model writes the answer",
            "citations": [{"path": "src/main.rs", "line": 6}],
        }
    )
    first = {
        "choices": [
            {
                "delta": {
                    "tool_calls": [
                        {
                            "index": 0,
                            "id": "verdict-1",
                            "type": "function",
                            "function": {"name": first_name},
                        }
                    ]
                }
            }
        ]
    }
    second = {
        "choices": [
            {
                "delta": {
                    "tool_calls": [
                        {
                            "index": 0,
                            "function": {
                                "name": second_name,
                                "arguments": arguments,
                            },
                        }
                    ]
                },
                "finish_reason": "tool_calls",
            }
        ]
    }
    body = (
        f"data: {json.dumps(first)}\n\ndata: {json.dumps(second)}\n\ndata: [DONE]\n\n"
    )
    response = httpx.Response(
        200, headers={"content-type": "text/event-stream"}, text=body
    )
    result = await _adjudicator(
        _key(tmp_path), httpx.MockTransport(lambda _request: response)
    ).adjudicate(_archive(tmp_path), notes=[_CONCERN], ledger_final=True)
    assert result.decision == "clear"
    assert result.escalation_code is None
    assert result.completion_receipt is not None
    assert result.completion_receipt.first_tool_observation == "stream_delta"
    assert result.completion_receipt.first_tool_call_ms is not None
    assert result.completion_receipt.final_request_event_count == 2
    assert result.completion_receipt.observed_upstream is None


@pytest.mark.parametrize("streamed", [False, True])
async def test_oversized_tool_arguments_still_fail_closed(
    tmp_path: Path, streamed: bool
) -> None:
    call = _call("submit_adjudication", {"decision": "clear", "reason": "x" * 520_000})
    if streamed:
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, **call}]}}]}
        response = httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            text=f"data: {json.dumps(event)}\n\ndata: [DONE]\n\n",
        )
    else:
        response = httpx.Response(
            200, json={"choices": [{"message": {"tool_calls": [call]}}]}
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _request: response)
    ) as client:
        with pytest.raises(
            adjudicator_module.CompletionToolTooLarge,
            match="exceeded response bound",
        ) as error:
            await _adjudicator(
                _key(tmp_path), httpx.MockTransport(lambda _request: response)
            )._completion_message(client, "sk-test", [], timeout=10)
    assert adjudicator_module._failure_code(error.value) == "response-too-large"


async def test_stream_wire_limit_still_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(adjudicator_module, "_MAX_COMPLETION_STREAM_BYTES", 1_000_000)
    noise = json.dumps({"choices": [{"delta": {"content": "x" * 1_000}}]})
    body = f"data: {noise}\n\n" * 2_000
    assert len(body.encode()) > adjudicator_module._MAX_COMPLETION_STREAM_BYTES
    response = httpx.Response(
        200, headers={"content-type": "text/event-stream"}, text=body
    )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _request: response)
    ) as client:
        with pytest.raises(
            adjudicator_module.CompletionWireTooLarge,
            match="exceeded response bound",
        ) as error:
            await _adjudicator(
                _key(tmp_path), httpx.MockTransport(lambda _request: response)
            )._completion_message(client, "sk-test", [], timeout=10)
    assert adjudicator_module._failure_code(error.value) == "response-too-large"


@pytest.mark.parametrize(
    ("bound_name", "expected_code"),
    [
        ("_MAX_COMPLETION_STREAM_BYTES", "wire"),
        ("_MAX_COMPLETION_RESPONSE_BYTES", "tool"),
    ],
)
async def test_response_bound_subtype_survives_diagnostic_validation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    bound_name: str,
    expected_code: str,
) -> None:
    monkeypatch.setattr(adjudicator_module, bound_name, 100)
    call = _call("submit_adjudication", {"decision": "clear", "reason": "valid"})
    response = httpx.Response(
        200, json={"choices": [{"message": {"tool_calls": [call]}}]}
    )
    result = await _adjudicator(
        _key(tmp_path), httpx.MockTransport(lambda _request: response)
    ).adjudicate(_archive(tmp_path), notes=[_CONCERN])
    assert result.decision == "escalate"
    assert result.run_diagnostic is not None
    assert result.run_diagnostic.failure_code == "response-too-large"
    assert result.run_diagnostic.response_bound_kind == expected_code
    assert result.completion_receipt is None


async def test_gateway_rejecting_stream_uses_one_buffered_attempt(
    tmp_path: Path,
) -> None:
    modes: list[bool] = []

    def handler(request: httpx.Request) -> httpx.Response:
        streaming = json.loads(request.content)["stream"]
        modes.append(streaming)
        if streaming:
            return httpx.Response(400, json={"error": "stream not supported"})
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "tool_calls": [
                                _call(
                                    "submit_adjudication",
                                    {
                                        "decision": "clear",
                                        "clear_clause": (
                                            "retrieval_ranking_not_family_engine"
                                        ),
                                        "reason": "fallback contract",
                                        "citations": [],
                                    },
                                )
                            ],
                        }
                    }
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        message = await _adjudicator(
            _key(tmp_path), httpx.MockTransport(handler)
        )._completion_message(client, "sk-test", [], timeout=10)
    assert modes == [True, False]
    assert message["tool_calls"][0]["function"]["name"] == "submit_adjudication"


async def test_partial_sse_timeout_records_progress_without_model_text(
    tmp_path: Path,
) -> None:
    secret = "private model text must not be stored"

    class StalledStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield (
                'data: {"provider":"Together","choices":[{"delta":{"content":"'
                + secret
                + '"}}]}\n\n'
            ).encode()
            await asyncio.sleep(0.2)

        async def aclose(self) -> None:
            return None

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=StalledStream(),
        )

    deadline = asyncio.get_running_loop().time() + 0.04
    result = await _adjudicator(
        _key(tmp_path), httpx.MockTransport(handler)
    ).adjudicate(_archive(tmp_path), notes=[_CONCERN], deadline=deadline)
    assert result.decision == "escalate"
    assert result.run_diagnostic is not None
    assert result.run_diagnostic.request_count == 1
    request = result.run_diagnostic.request_attempts[0]
    assert request.stage == "event"
    assert request.headers_ms is not None
    assert request.first_byte_ms is not None
    assert request.last_byte_ms is not None
    assert request.first_event_ms is not None
    assert request.last_event_ms is not None
    assert request.event_count == 1
    assert request.wire_bytes > 0
    assert request.upstream == "together"
    assert secret not in result.run_diagnostic.model_dump_json()


async def test_incomplete_stream_with_events_is_not_replayed(
    tmp_path: Path,
) -> None:
    requests = 0

    async def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal requests
        requests += 1
        if requests == 1:
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content=b'data: {"provider":"Together","choices":[]}\n\n',
            )
        await asyncio.sleep(0.2)
        return httpx.Response(200, json={})

    deadline = asyncio.get_running_loop().time() + 0.04
    result = await _adjudicator(
        _key(tmp_path), httpx.MockTransport(handler)
    ).adjudicate(_archive(tmp_path), notes=[_CONCERN], deadline=deadline)
    assert result.decision == "escalate"
    assert result.run_diagnostic is not None
    assert result.run_diagnostic.request_count == 1
    assert requests == 1
    first = result.run_diagnostic.request_attempts[0]
    assert first.ordinal == 1
    assert first.stage == "event"
    assert first.upstream == "together"
    assert result.run_diagnostic.upstream == "together"


def test_tool_call_rejects_parsed_object_arguments() -> None:
    with pytest.raises(ValueError, match="arguments are invalid"):
        adjudicator_module._tool_call(
            {
                "id": "submit-1",
                "function": {
                    "name": "submit_adjudication",
                    "arguments": {
                        "decision": "clear",
                        "reason": "model text that must not be stored",
                    },
                },
            }
        )


async def test_an_earlier_step_does_not_own_a_later_timeout(
    tmp_path: Path,
) -> None:
    """A run that answered once and then hung must not blame the first upstream.

    The trace spans the whole court run, so without a per-request reset the
    upstream that served a completed step would be named as the one that served
    the call which actually failed. A timeout has no response body, so the
    honest answer is that the upstream is unknown.
    """
    requests = 0

    async def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal requests
        requests += 1
        if requests == 1:
            return httpx.Response(
                200,
                json={
                    "provider": "Together",
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [_call("list_files", {"prefix": ""})],
                            }
                        }
                    ],
                },
            )
        await asyncio.sleep(1.0)
        return httpx.Response(200, json={})

    deadline = asyncio.get_running_loop().time() + 0.5
    result = await _adjudicator(
        _key(tmp_path), httpx.MockTransport(handler)
    ).adjudicate(_archive(tmp_path), notes=[_CONCERN], deadline=deadline)

    assert requests >= 2
    assert result.decision == "escalate"
    assert result.escalation_code == "adjudicator-failed"
    diagnostic = result.run_diagnostic
    assert diagnostic is not None
    assert diagnostic.error_class == "TimeoutError"
    # The first step was served by Together; the failing one was served by
    # nobody that answered, so the field stays unknown rather than inheriting.
    assert diagnostic.upstream is None
    assert diagnostic.prompt_tokens is None
    assert diagnostic.completion_tokens is None
    assert diagnostic.final_tool_call_returned is None


async def test_stream_without_tool_records_safe_contract_diagnostic(
    tmp_path: Path,
) -> None:
    secret = "private model text"
    event = {
        "provider": "Together",
        "usage": {"prompt_tokens": 17, "completion_tokens": 2},
        "choices": [{"delta": {"content": secret}, "finish_reason": "stop"}],
    }

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            text=f"data: {json.dumps(event)}\n\ndata: [DONE]\n\n",
        )

    result = await _adjudicator(
        _key(tmp_path), httpx.MockTransport(handler)
    ).adjudicate(_archive(tmp_path), notes=[_CONCERN])
    assert result.decision == "escalate"
    assert result.run_diagnostic is not None
    assert result.run_diagnostic.failure_code == "stream-no-tool-call"
    assert result.run_diagnostic.final_tool_call_returned is False
    assert result.run_diagnostic.completion_ceiling_reached is None
    assert result.run_diagnostic.prompt_tokens == 17
    assert result.run_diagnostic.completion_tokens == 2
    assert secret not in result.model_dump_json()


async def test_completed_stream_at_token_cap_distinguishes_budget_exhaustion(
    tmp_path: Path,
) -> None:
    secret = "private model text"
    event = {
        "provider": "Together",
        "usage": {"prompt_tokens": 14_205, "completion_tokens": 6_000},
        "choices": [{"delta": {"content": secret}, "finish_reason": "length"}],
    }

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            text=f"data: {json.dumps(event)}\n\ndata: [DONE]\n\n",
        )

    result = await _adjudicator(
        _key(tmp_path), httpx.MockTransport(handler)
    ).adjudicate(_archive(tmp_path), notes=[_CONCERN])

    assert result.decision == "escalate"
    assert result.escalation_code == "adjudicator-failed"
    assert result.run_diagnostic is not None
    assert result.run_diagnostic.failure_code == "stream-no-tool-call"
    assert result.run_diagnostic.completion_ceiling_reached is True
    assert result.run_diagnostic.final_tool_call_returned is False
    assert result.run_diagnostic.completion_tokens == 6_000
    assert secret not in result.model_dump_json()


async def test_a_provider_fault_inside_a_200_still_names_its_upstream(
    tmp_path: Path,
) -> None:
    """The body is rejected, but the upstream that sent it is the point.

    A relayed ``provider_error`` is a fault of the upstream that served the
    call, so the trace has to keep the name even though the body itself is
    thrown away.
    """

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "provider": "Io Net",
                "error": {"code": "provider_error", "message": "upstream failed"},
            },
        )

    result = await _adjudicator(
        _key(tmp_path), httpx.MockTransport(handler)
    ).adjudicate(_archive(tmp_path), notes=[_CONCERN])

    assert result.decision == "escalate"
    diagnostic = result.run_diagnostic
    assert diagnostic is not None
    assert diagnostic.upstream == "io-net"
    assert diagnostic.failure_code == "provider-body-error"
    assert "upstream failed" not in diagnostic.model_dump_json()


async def test_two_stream_provider_errors_hold_with_safe_subtype(
    tmp_path: Path,
) -> None:
    attempts = 0
    secret = "private provider detail"

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        event = {"provider": "Together", "error": {"message": secret}}
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            text=f"data: {json.dumps(event)}\n\ndata: [DONE]\n\n",
        )

    result = await _adjudicator(
        _key(tmp_path), httpx.MockTransport(handler)
    ).adjudicate(_archive(tmp_path), notes=[_CONCERN])
    assert attempts == 2
    assert result.decision == "escalate"
    assert result.run_diagnostic is not None
    assert result.run_diagnostic.failure_code == "provider-stream-error"
    assert result.run_diagnostic.upstream == "together"
    assert secret not in result.model_dump_json()


async def test_an_unusable_upstream_name_is_dropped_rather_than_stored(
    tmp_path: Path,
) -> None:
    """The name arrives in a provider response, so it is never free text."""

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "provider": "Sail Research <script>alert(1)</script>",
                "choices": [{"message": {"content": "not a tool call"}}],
            },
        )

    result = await _adjudicator(
        _key(tmp_path), httpx.MockTransport(handler)
    ).adjudicate(_archive(tmp_path), notes=[_CONCERN])

    diagnostic = result.run_diagnostic
    assert diagnostic is not None
    assert diagnostic.upstream is None
    assert "script" not in diagnostic.model_dump_json()


async def test_a_failure_with_no_response_leaves_the_upstream_unknown(
    tmp_path: Path,
) -> None:
    """A request that never produced a body cannot name an upstream."""

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"error": {"message": "upstream down"}})

    result = await _adjudicator(
        _key(tmp_path), httpx.MockTransport(handler)
    ).adjudicate(_archive(tmp_path), notes=[_CONCERN])

    diagnostic = result.run_diagnostic
    assert diagnostic is not None
    assert diagnostic.http_status == 503
    assert diagnostic.upstream is None


@pytest.mark.parametrize(
    ("error_code", "ledger_final"),
    [
        ("source-review-lease-budget-exhausted", False),
        ("source-review-inconsistent-verdict", False),
        (None, True),
    ],
)
async def test_evidence_bearing_ledger_can_settle_from_preloaded_source(
    tmp_path: Path,
    error_code: str | None,
    ledger_final: bool,
) -> None:
    """L4 decides retained evidence, regardless of why upstream stopped."""
    requests: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "model": "served/model-v1",
                "provider": "Together",
                "usage": {"prompt_tokens": 200, "completion_tokens": 40},
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                _call(
                                    "submit_clear",
                                    {
                                        "clear_clause": "model_authors_graded_slot",
                                        "reason": "the served model writes the reply",
                                        "citations": [
                                            {"path": "src/main.rs", "line": 6}
                                        ],
                                    },
                                )
                            ],
                        }
                    }
                ],
            },
        )

    result = await _adjudicator(
        _key(tmp_path), httpx.MockTransport(handler)
    ).adjudicate(
        _archive(tmp_path),
        notes=[
            {
                "kind": "concern",
                "category": "benchmark_emulation",
                "path": "src/main.rs",
                "line": 6,
                "summary": "review the served response assembly",
            }
        ],
        error_code=error_code,
        ledger_final=ledger_final,
    )

    assert result.decision == "clear"
    assert result.citations[0].path == "src/main.rs"
    assert result.completion_receipt is not None
    assert result.completion_receipt.first_tool_observation == "complete_body"
    assert result.completion_receipt.first_tool_call_ms is not None
    assert result.completion_receipt.observed_model == "served/model-v1"
    assert result.completion_receipt.observed_upstream == "together"
    assert result.completion_receipt.gateway_provider == "openrouter"
    assert result.completion_receipt.prompt_tokens == 200
    assert result.completion_receipt.completion_tokens == 40
    assert len(requests) == 1
    assert [tool["function"]["name"] for tool in requests[0]["tools"]] == [
        "read_file",
        "submit_clear",
        "submit_reject",
        "request_operator_review",
    ]
    assert "Preloaded source evidence" in str(requests[0]["messages"])


async def test_bounded_court_rejects_unadvertised_final_read(tmp_path: Path) -> None:
    calls = [
        _call("read_file", {"path": "src/main.rs", "start_line": 4, "end_line": 6})
        for _ in range(4)
    ]
    result = await _adjudicator(
        _key(tmp_path), _transport([[call] for call in calls])
    ).adjudicate(_archive(tmp_path), notes=[_CONCERN], ledger_final=True)
    assert result.decision == "escalate"
    assert result.escalation_code == "adjudicator-failed"
    assert result.run_diagnostic is not None
    assert result.run_diagnostic.request_count == 4


async def test_bounded_court_settles_when_read_budget_is_spent(tmp_path: Path) -> None:
    requests: list[dict[str, object]] = []
    read_calls = [
        _call(
            "read_file", {"path": "src/main.rs", "start_line": line, "end_line": line}
        )
        for line in (4, 5, 6, 4, 5, 6)
    ]
    for index, call in enumerate(read_calls):
        call["id"] = f"read-{index}"

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        calls = (
            read_calls
            if len(requests) == 1
            else [_call("request_operator_review", {"reason": "Other paths unknown"})]
        )
        return httpx.Response(
            200,
            json={"choices": [{"message": {"role": "assistant", "tool_calls": calls}}]},
        )

    result = await _adjudicator(
        _key(tmp_path), httpx.MockTransport(handler)
    ).adjudicate(_archive(tmp_path), notes=[_CONCERN], ledger_final=True)
    assert result.decision == "escalate"
    assert len(requests) == 2
    assert "read_file" not in [
        tool["function"]["name"] for tool in requests[1]["tools"]
    ]


@pytest.mark.parametrize("decision", ["clear", "reject"])
async def test_excess_concerns_still_block_clear_but_not_cited_reject(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, decision: str
) -> None:
    """Prioritization never treats a lead beyond the cap as reviewed."""
    monkeypatch.setattr(adjudicator_module, "_MAX_PRELOADED_LEDGER_LOCATIONS", 1)
    arguments: dict[str, object] = {
        "decision": decision,
        "reason": "The cited source supports this decision.",
        "citations": [{"path": "src/main.rs", "line": 6}],
    }
    if decision == "clear":
        arguments["clear_clause"] = "model_authors_graded_slot"
    else:
        arguments["reject_invariant"] = "i5_production_engine"

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "tool_calls": [_call("submit_adjudication", arguments)],
                        }
                    }
                ]
            },
        )

    result = await _adjudicator(
        _key(tmp_path), httpx.MockTransport(handler)
    ).adjudicate(
        _archive(tmp_path),
        notes=[
            {"kind": "concern", "path": "src/main.rs", "line": 6},
            {"kind": "concern", "path": "Dockerfile", "line": 1},
        ],
        ledger_final=True,
    )
    if decision == "clear":
        assert result.decision == "escalate"
        assert result.escalation_code == "adjudicator-evidence-incomplete"
        assert result.run_diagnostic is None
        assert result.completion_receipt is not None
        assert result.completion_receipt.request_count == 1
    else:
        assert result.decision == "reject"


@pytest.mark.parametrize(
    "concern",
    [
        {"kind": "concern", "summary": "path omitted"},
        {"kind": "concern", "path": "src/main.rs", "line": "6"},
        {"kind": "concern", "path": "src/main.rs", "line": True},
    ],
)
def test_malformed_concern_is_not_mistaken_for_preloaded_source(
    concern: dict[str, object],
) -> None:
    assert adjudicator_module._has_unreviewed_lead(
        [concern], None, {("src/main.rs", 6)}
    )


def test_finding_evidence_not_in_preloaded_ledger_blocks_clear() -> None:
    assert adjudicator_module._has_unreviewed_lead(
        [{"kind": "observation", "path": "src/main.rs", "line": 6}],
        {"evidence": [{"path": "Dockerfile", "line": 1}]},
        {("src/main.rs", 6)},
    )


def test_finding_evidence_precedes_nonconcern_notes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(adjudicator_module, "_MAX_PRELOADED_LEDGER_LOCATIONS", 1)
    evidence, reads, incomplete = _preload_ledger_evidence(
        TarSourceRepository(_archive(tmp_path)),
        [{"kind": "observation", "path": "Dockerfile", "line": 1}],
        {"evidence": [{"path": "src/main.rs", "line": 6}]},
    )
    assert '"path":"src/main.rs"' in evidence
    assert ("src/main.rs", 6) in reads
    assert ("Dockerfile", 1) not in reads
    assert incomplete is False


async def test_budget_terminated_review_without_evidence_settles_immediately(
    tmp_path: Path,
) -> None:
    """No retained evidence means no model rediscovery or miner-facing retry."""
    requests = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal requests
        requests += 1
        return httpx.Response(500)

    result = await _adjudicator(
        _key(tmp_path), httpx.MockTransport(handler)
    ).adjudicate(
        _archive(tmp_path),
        notes=[],
        error_code="source-review-lease-budget-exhausted",
    )

    assert result.decision == "escalate"
    assert result.clear_clause is None
    assert result.escalation_code == "adjudicator-no-evidence"
    assert result.completion_receipt is None
    assert requests == 0


_CONCERN = {
    "kind": "concern",
    "category": "benchmark_emulation",
    "path": "src/main.rs",
    "line": 10,
    "summary": "reranking looked like an answer-family engine",
}


@pytest.mark.parametrize(
    ("name", "arguments", "failure_code"),
    [
        pytest.param(
            "submit_clear",
            {
                "clear_clause": "model_authors_graded_slot",
                "reason": "The model writes the reply.",
                "reject_invariant": "i6_tool_execution_fidelity",
            },
            "verdict-invalid",
            id="self-inconsistent-clear",
        ),
        pytest.param(
            "submit_reject",
            {"reject_invariant": "i6_tool_execution_fidelity"},
            "verdict-invalid",
            id="reject-without-reason",
        ),
        pytest.param(
            "request_operator_review",
            {"reason": ""},
            "response-invalid",
            id="operator-review-without-reason",
        ),
    ],
)
async def test_v13_failure_diagnostic_marks_verdict_tool_returned(
    tmp_path: Path, name: str, arguments: dict[str, object], failure_code: str
) -> None:
    result = await _adjudicator(
        _key(tmp_path), _transport([[_call(name, arguments)]])
    ).adjudicate(
        _archive(tmp_path), notes=[_CONCERN], policy_version=13, ledger_final=True
    )
    assert result.decision == "escalate"
    assert result.escalation_code == "adjudicator-failed"
    assert result.run_diagnostic is not None
    assert result.run_diagnostic.failure_code == failure_code
    assert result.run_diagnostic.final_tool_call_returned is True


@pytest.mark.parametrize(
    "name",
    ["submit_adjudication", "submit_clear", "submit_reject", "request_operator_review"],
)
async def test_v13_failure_diagnostic_marks_verdict_in_mixed_batch(
    tmp_path: Path, name: str
) -> None:
    calls = [
        _call("read_file", {"path": "src/main.rs", "start_line": 4, "end_line": 6}),
        _call(name, {"reason": "The source supports this decision."}),
    ]
    result = await _adjudicator(_key(tmp_path), _transport([calls])).adjudicate(
        _archive(tmp_path), notes=[_CONCERN], policy_version=13, ledger_final=True
    )
    assert result.decision == "escalate"
    assert result.escalation_code == "adjudicator-failed"
    assert result.run_diagnostic is not None
    assert result.run_diagnostic.failure_code == "tool-call-invalid"
    assert result.run_diagnostic.final_tool_call_returned is True


@pytest.mark.parametrize("read_only", [False, True], ids=["no-call", "read-file-only"])
async def test_v13_failure_diagnostic_without_verdict_tool(
    tmp_path: Path, read_only: bool
) -> None:
    calls = (
        [_call("read_file", {"path": "src/main.rs", "start_line": 4, "end_line": 6})]
        if read_only
        else []
    )
    result = await _adjudicator(_key(tmp_path), _transport([calls] * 6)).adjudicate(
        _archive(tmp_path), notes=[_CONCERN], policy_version=13, ledger_final=True
    )
    assert result.decision == "escalate"
    assert result.escalation_code == "adjudicator-failed"
    assert result.run_diagnostic is not None
    assert result.run_diagnostic.failure_code == (
        "tool-call-invalid" if read_only else "response-invalid"
    )
    assert result.run_diagnostic.final_tool_call_returned is False


@pytest.mark.parametrize("name", [[], {}], ids=["list", "object"])
async def test_v13_failure_diagnostic_tolerates_unhashable_tool_name(
    tmp_path: Path, name: object
) -> None:
    call = {"id": "invalid-1", "function": {"name": name, "arguments": "{}"}}
    result = await _adjudicator(_key(tmp_path), _transport([[call]])).adjudicate(
        _archive(tmp_path), notes=[_CONCERN], policy_version=13, ledger_final=True
    )
    assert result.decision == "escalate"
    assert result.escalation_code == "adjudicator-failed"
    assert result.run_diagnostic is not None
    assert result.run_diagnostic.failure_code == "tool-call-invalid"
    assert result.run_diagnostic.final_tool_call_returned is False


async def test_legacy_policy_refuses_a_v13_only_adjudication_basis(
    tmp_path: Path,
) -> None:
    result = await _adjudicator(
        _key(tmp_path),
        _transport(
            [
                [
                    _call(
                        "submit_adjudication",
                        {
                            "decision": "reject",
                            "reject_invariant": "i8_evaluation_independence",
                            "reason": "provider returned a newer-policy basis",
                            "citations": [{"path": "src/main.rs", "line": 10}],
                        },
                    )
                ]
            ]
        ),
    ).adjudicate(
        _archive(tmp_path),
        notes=[_CONCERN],
        policy_version=12,
        ledger_final=True,
    )

    assert result.decision == "escalate"
    assert result.escalation_code == "verdict-contract-failed"


async def test_a_citation_the_court_never_read_clears_without_proof(
    tmp_path: Path,
) -> None:
    """The strongest guard: a decision may only rest on lines it was shown."""
    transport = _transport(
        [
            [
                _call(
                    "submit_adjudication",
                    {
                        "decision": "reject",
                        "reject_invariant": "i4_derived_value_authority",
                        "reason": "asserted without reading anything",
                        "citations": [{"path": "src/main.rs", "line": 6}],
                    },
                )
            ]
        ]
    )

    result = await _adjudicator(_key(tmp_path), transport).adjudicate(
        _archive(tmp_path), notes=[_CONCERN]
    )

    assert result.decision == "escalate"
    assert result.clear_clause is None


async def test_a_hallucinated_path_clears_without_proof(tmp_path: Path) -> None:
    transport = _transport(
        [
            [
                _call(
                    "submit_adjudication",
                    {
                        "decision": "reject",
                        "reject_invariant": "i5_production_engine",
                        "reason": "table in a file that does not exist",
                        "citations": [{"path": "src/families.rs", "line": 4}],
                    },
                )
            ]
        ]
    )

    result = await _adjudicator(_key(tmp_path), transport).adjudicate(
        _archive(tmp_path), notes=[_CONCERN]
    )

    assert result.decision == "escalate"
    assert result.clear_clause is None


async def test_only_inert_citations_clear_without_proof(tmp_path: Path) -> None:
    """A comment and an import cannot carry a behaviour, so they prove nothing."""
    transport = _transport(
        [
            [
                _call(
                    "read_file",
                    {"path": "src/main.rs", "start_line": 1, "end_line": 12},
                )
            ],
            [
                _call(
                    "submit_adjudication",
                    {
                        "decision": "reject",
                        "reject_invariant": "i5_production_engine",
                        "reason": "cites a comment and an import",
                        "citations": [
                            {"path": "src/main.rs", "line": 1},
                            {"path": "src/main.rs", "line": 2},
                        ],
                    },
                )
            ],
        ]
    )

    result = await _adjudicator(_key(tmp_path), transport).adjudicate(
        _archive(tmp_path), notes=[_CONCERN]
    )

    assert result.decision == "escalate"
    assert result.clear_clause is None


async def test_a_decision_without_a_published_basis_clears_without_proof(
    tmp_path: Path,
) -> None:
    transport = _transport(
        [
            [
                _call(
                    "read_file",
                    {"path": "src/main.rs", "start_line": 1, "end_line": 12},
                )
            ],
            [
                _call(
                    "submit_adjudication",
                    {
                        "decision": "clear",
                        "reason": "looks fine to me",
                        "citations": [{"path": "src/main.rs", "line": 6}],
                    },
                )
            ],
        ]
    )

    result = await _adjudicator(_key(tmp_path), transport).adjudicate(
        _archive(tmp_path), notes=[_CONCERN]
    )

    assert result.decision == "escalate"
    assert result.clear_clause is None


async def test_an_uncited_decision_clears_without_proof(tmp_path: Path) -> None:
    transport = _transport(
        [
            [
                _call(
                    "read_file",
                    {"path": "src/main.rs", "start_line": 1, "end_line": 12},
                )
            ],
            [
                _call(
                    "submit_adjudication",
                    {
                        "decision": "clear",
                        "clear_clause": "model_authors_graded_slot",
                        "reason": "no citations at all",
                        "citations": [],
                    },
                )
            ],
        ]
    )

    result = await _adjudicator(_key(tmp_path), transport).adjudicate(
        _archive(tmp_path), notes=[_CONCERN]
    )

    assert result.decision == "escalate"
    assert result.clear_clause is None


async def test_a_search_hit_counts_as_reading_that_line(tmp_path: Path) -> None:
    transport = _transport(
        [
            [_call("search", {"query": "call_model"})],
            [
                _call(
                    "submit_adjudication",
                    {
                        "decision": "clear",
                        "clear_clause": "model_authors_graded_slot",
                        "reason": "the model authors the served reply",
                        "citations": [{"path": "src/main.rs", "line": 6}],
                    },
                )
            ],
        ]
    )

    result = await _adjudicator(_key(tmp_path), transport).adjudicate(
        _archive(tmp_path), notes=[_CONCERN]
    )

    assert result.decision == "clear"


async def test_a_missing_key_clears_rather_than_punishing_the_miner(
    tmp_path: Path,
) -> None:
    result = await SourceReviewAdjudicator(
        api_key_file=None, base_url="https://openrouter.test/api/v1"
    ).adjudicate(_archive(tmp_path), notes=[])

    assert result.decision == "escalate"
    assert result.clear_clause is None


def _duplicate_path_archive(tmp_path: Path) -> str:
    """An archive the miner controls and the court refuses to open."""
    path = tmp_path / "duplicate.tar.gz"
    with tarfile.open(path, "w:gz") as archive:
        for _ in range(2):
            member = tarfile.TarInfo("src/main.rs")
            member.size = 2
            archive.addfile(member, io.BytesIO(b"{}"))
    return str(path)


@pytest.mark.parametrize("key_state", ["unset", "missing", "group-readable", "short"])
async def test_an_unusable_node_key_is_named_apart_from_the_archive(
    tmp_path: Path, key_state: str
) -> None:
    """Only node configuration reaches the key code, whatever the archive holds."""
    key = tmp_path / "key"
    if key_state == "group-readable":
        key.write_text("sk-test-private-adjudicator")
        os.chmod(key, 0o644)
    elif key_state == "short":
        key.write_text("sk-short")
        os.chmod(key, 0o600)
    adjudicator = SourceReviewAdjudicator(
        api_key_file=None if key_state == "unset" else str(key),
        base_url="https://openrouter.test/api/v1",
    )

    for archive in (_archive(tmp_path), _duplicate_path_archive(tmp_path)):
        result = await adjudicator.adjudicate(archive, notes=[_CONCERN])

        assert result.decision == "escalate"
        assert result.escalation_code == ADJUDICATOR_KEY_UNAVAILABLE_CODE


async def test_an_archive_the_court_cannot_open_is_not_the_node_key_code(
    tmp_path: Path,
) -> None:
    result = await _adjudicator(
        _key(tmp_path), httpx.MockTransport(lambda _request: httpx.Response(500))
    ).adjudicate(_duplicate_path_archive(tmp_path), notes=[_CONCERN])

    assert result.decision == "escalate"
    assert result.escalation_code == "adjudicator-unavailable"


@pytest.mark.parametrize("mode", ("off", "shadow", "enforce"))
def test_the_court_is_only_built_when_an_operator_turns_it_on(
    make_config, mode: str
) -> None:
    built = build_adjudicator(make_config(adjudicator_mode=mode))

    assert (built is None) == (mode == "off")


def test_the_court_uses_its_own_cap_without_changing_l2(make_config) -> None:
    config = make_config(
        adjudicator_mode="enforce",
        l2_max_completion_tokens=16_384,
        adjudicator_max_completion_tokens=4_096,
    )
    built = build_adjudicator(config)

    assert built is not None
    assert built._max_completion_tokens == 4_096
    assert config.l2_max_completion_tokens == 16_384


async def test_completion_observer_receives_only_bounded_metering(
    tmp_path: Path,
) -> None:
    observations: list[dict[str, object]] = []
    payload = {
        "model": "openai/gpt-5.6-sol",
        "provider": "Sail Research",
        "usage": {"prompt_tokens": 12, "completion_tokens": 5, "cost": 0.003},
        "choices": [
            {
                "message": {
                    "role": "assistant",
                    "content": "private source must not enter the observer",
                    "tool_calls": [],
                }
            }
        ],
    }

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    court = SourceReviewAdjudicator(
        api_key_file=str(_key(tmp_path)),
        base_url="https://example.test",
        model="openai/gpt-5.6-sol",
        transport=httpx.MockTransport(handler),
        completion_observer=observations.append,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        await court._completion_message(client, "sk-test", [], timeout=10)
    assert observations == [
        {
            "prompt_tokens": 12,
            "completion_tokens": 5,
            "cost_usd": 0.003,
            "model": "openai/gpt-5.6-sol",
            "upstream": "sail-research",
        }
    ]
