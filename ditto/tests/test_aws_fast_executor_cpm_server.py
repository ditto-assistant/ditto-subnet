"""The shadow CPM span packer the fast executor host serves (files/cpm_server.py).

Everything above its Engine is pure Python plus numpy, so these tests run the
request contract, document layout, encoding, the recall decode (against a
brute-force port of docs/research/cpm/span_v2/recall.py with the r48 rule,
ties included, and on a pinned fixture), span offsets, admission and the HTTP
layer without torch or a GPU. The README records the decoder's parity with
recall.py on saved r48 logits and the GPU smoke test of the whole pipeline.
"""

from __future__ import annotations

import http.client
import importlib.util
import json
import random
import socket
import sys
import threading
import time
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2] / "infra/terraform/stacks/aws-fast-executor"


def _load():
    spec = importlib.util.spec_from_file_location(
        "fast_executor_cpm_server", ROOT / "files" / "cpm_server.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    # dataclasses resolve string annotations through sys.modules.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


cs = _load()
SECRET = "do-not-log-this-memory-text"


class CharTokenizer:
    """One token per character; offsets are exact."""

    def __call__(self, text, add_special_tokens=False, return_offsets_mapping=False):  # noqa: ARG002
        out = {"input_ids": [ord(c) for c in text]}
        if return_offsets_mapping:
            out["offset_mapping"] = [(i, i + 1) for i in range(len(text))]
        return out

    def decode(self, ids):
        return "".join(chr(i) for i in ids)

    def apply_chat_template(self, messages, **kwargs):
        assert kwargs == {
            "tokenize": False,
            "add_generation_prompt": True,
            "enable_thinking": False,
        }
        system, user = messages
        return f"<s>{system['content']}</s><u>{user['content']}</u><a>"


# --- request contract ------------------------------------------------------------


def _body(**fields) -> bytes:
    value = {
        "query": "what is the work email?",
        "memories": [{"text": "User: hi\nAssistant: ok", "timestamp": None}],
    }
    value.update(fields)
    return json.dumps(value).encode()


def test_a_valid_request_parses() -> None:
    query, memories = cs.parse_request(
        _body(
            memories=[
                {"text": "a", "timestamp": "2025-04-01T11:42:00Z"},
                {"text": "b"},
            ]
        )
    )
    assert query == "what is the work email?"
    assert memories == [
        cs.Memory("a", "2025-04-01T11:42:00Z"),
        cs.Memory("b", None),
    ]


@pytest.mark.parametrize(
    "body, status",
    [
        (b"not json " + SECRET.encode(), 400),
        (json.dumps([SECRET]).encode(), 400),
        (_body(query=""), 400),
        (_body(query=SECRET * 1000), 413),
        (_body(memories=[]), 400),
        (_body(memories=[SECRET]), 400),
        (_body(memories=[{"text": ""}]), 400),
        (_body(memories=[{"text": SECRET, "timestamp": "yesterday " + SECRET}]), 400),
        (_body(memories=[{"text": "x"}] * (cs.MAX_MEMORIES + 1)), 413),
        (_body(memories=[{"text": SECRET * 10_000}]), 413),
    ],
    # Short ids: a body in the node id would overflow CI's shard command line.
    ids=[
        "not-json",
        "not-object",
        "empty-query",
        "long-query",
        "no-memories",
        "memory-not-object",
        "empty-memory",
        "bad-timestamp",
        "too-many-memories",
        "too-many-chars",
    ],
)
def test_bad_requests_get_fixed_messages(body: bytes, status: int) -> None:
    with pytest.raises(cs.RequestError) as error:
        cs.parse_request(body)
    assert error.value.status == status
    assert SECRET not in str(error.value)


# --- document and encoding ----------------------------------------------------------


def test_document_layout_matches_the_training_data() -> None:
    # multi_data.py: "[timestamp] " + memory text, memories joined by "\n\n".
    doc = cs.render_document(
        [cs.Memory("User: a", "2025-04-01T11:42:00Z"), cs.Memory("User: b", None)]
    )
    assert doc.text == "[2025-04-01T11:42:00Z] User: a\n\nUser: b"
    assert doc.bounds == ((0, 30, 23), (32, 39, 32))


def test_encode_finds_the_document_and_each_memory() -> None:
    memories = [cs.Memory("ab", "2025-04-01T11:42:00Z"), cs.Memory("cd", None)]
    doc = cs.render_document(memories)
    e = cs.encode(CharTokenizer(), "q", doc)
    assert e.n == len(doc.text)
    assert "".join(chr(e.input_ids[e.first + i]) for i in range(e.n)) == doc.text
    # Separator characters belong to no memory.
    assert e.seg == [0] * 25 + [-1, -1] + [1, 1]
    assert e.input_ids[-1] == ord(">")  # the null position: the last token
    assert not e.query_truncated


def test_a_query_that_quotes_the_document_does_not_move_it() -> None:
    # The query comes first in the prompt and may contain the exact marked
    # document; the document's offsets must still be the real document's.
    memories = [cs.Memory("ab", None), cs.Memory("cd", None)]
    doc = cs.render_document(memories)
    quoted = cs.DOC_OPEN + doc.text + cs.DOC_CLOSE
    text, start, _ = cs.render_prompt(CharTokenizer(), quoted, doc.text)
    assert text.count(quoted) == 2
    assert start == text.rindex(quoted) + len(cs.DOC_OPEN)
    assert text[:start].endswith("</Query>\n" + cs.DOC_OPEN)
    e = cs.encode(CharTokenizer(), quoted, doc)
    prompt = "".join(chr(i) for i in e.input_ids)
    assert prompt[: e.first].endswith("</Query>\n" + cs.DOC_OPEN)
    assert prompt[e.first : e.last + 1] == doc.text
    assert e.seg == [0, 0, -1, -1, 1, 1]


def test_long_queries_are_cut_to_256_tokens() -> None:
    doc = cs.render_document([cs.Memory("x", None)])
    e = cs.encode(CharTokenizer(), "q" * 300, doc)
    assert e.query_truncated
    prompt = "".join(chr(i) for i in e.input_ids)
    assert "<Query>" + "q" * 256 + "</Query>" in prompt


def test_documents_over_the_token_limit_are_refused(monkeypatch) -> None:
    monkeypatch.setattr(cs, "MAX_DOC_TOKENS", 10)
    doc = cs.render_document([cs.Memory("x" * 11, None)])
    with pytest.raises(cs.RequestError) as error:
        cs.encode(CharTokenizer(), "q", doc)
    assert error.value.status == 413


# --- decoding -------------------------------------------------------------------------


def _reference_decode(logits, k, max_span, seg):
    """recall.py (slot_proposals, then select with the r48 rule) in plain Python."""
    n = len(logits) - 1
    n_hat = max(range(k + 1), key=lambda c: (logits[n][2 * k + c], -c))
    props = []
    for slot in range(k):
        s = [row[2 * slot] for row in logits[:n]]
        t = [row[2 * slot + 1] for row in logits[:n]]
        null = logits[n][2 * slot] + logits[n][2 * slot + 1]
        used: list[tuple[int, int]] = []
        for rank in range(cs.RECALL_TOP_M):
            best = None
            for i in range(n):  # row-major, first maximum wins
                for off in range(max_span):
                    j = i + off
                    if j >= n or seg[i] < 0 or seg[j] != seg[i]:
                        continue
                    if any(i <= b and a <= j for a, b in used):
                        continue
                    if best is None or s[i] + t[j] > best[2]:
                        best = (i, j, s[i] + t[j])
            if best is None:
                break
            used.append(best[:2])
            props.append((best[2] - null, best[0], best[1], slot, rank))
    props.sort(key=lambda p: (-p[0], p[1], p[2]))
    taken = []
    for p in props:
        if not any(p[1] <= q[2] and q[1] <= p[2] for q in taken):
            taken.append(p)
    if n_hat == 0:
        return [], n_hat
    chosen: list[tuple[int, int]] = []
    for r, p in enumerate(taken):
        if r >= n_hat and p[0] <= cs.RECALL_MARGIN:
            continue
        cover = sorted(
            {x for a, b in chosen for x in range(a, b + 1)} | set(range(p[1], p[2] + 1))
        )
        if chosen and len(cover) > cs.RECALL_BUDGET:
            continue
        chosen = []
        for x in cover:  # runs of consecutive tokens
            if chosen and x == chosen[-1][1] + 1:
                chosen[-1] = (chosen[-1][0], x)
            else:
                chosen.append((x, x))
    return chosen, n_hat


def test_the_recall_rule_is_r48_m4_t6() -> None:
    # recall-r48-m4-t6's recorded rule (span-v2.md §14.4); never tuned here.
    assert (cs.RECALL_TOP_M, cs.RECALL_EXTRA, cs.RECALL_MARGIN, cs.RECALL_BUDGET) == (
        4,
        0,
        -6.0,
        200,
    )
    assert cs.RECALL_RULE == {
        "checkpoint": "ditto/qwen35-cpm-span:recall-r48-m4-t6",
        "top_m": 4,
        "extra": 0,
        "margin": -6.0,
        "budget": 200,
    }


@pytest.mark.parametrize("seed", range(40))
def test_decode_matches_the_research_decode(seed: int, monkeypatch) -> None:
    rng = random.Random(seed)
    # A small budget and margin so both bind on these short documents.
    monkeypatch.setattr(cs, "RECALL_BUDGET", rng.choice([3, 8, 200]))
    monkeypatch.setattr(cs, "RECALL_MARGIN", float(rng.choice([-6, -1, 0, 2])))
    k, max_span = 3, rng.choice([1, 2, 5])
    n = rng.randint(1, 30)
    # Small integer logits force ties; the decode must break them the same way.
    logits = [
        [float(rng.randint(-3, 3)) for _ in range(2 * k + k + 1)] for _ in range(n + 1)
    ]
    seg: list[int] = []
    while len(seg) < n:
        seg += [len(seg) % 4 - 1] * rng.randint(1, 6)
    seg = seg[:n]
    got = cs.decode_recall(np.array(logits), k, max_span, seg)
    assert got == _reference_decode(logits, k, max_span, seg)


def test_decode_output_is_pinned_on_a_fixture() -> None:
    # Two slots over two memories (tokens 0-5 and 7-11; token 6 a separator).
    # Slot 0 proposes 1-2 (margin 5.0), 9-10 (4.0), 4-5 (-1.0), 7-7 (-6.5);
    # slot 1 proposes 1-2 again (3.5, overlaps), 8-8 (-5.5), then 4-4 and
    # 11-11 tied at -7.0 (the earlier position first). The count head says
    # n = 1: 1-2 by count, then 9-10, 4-5 and 8-8 by margin; 8-8 touches 9-10
    # and joins it; 7-7, 4-4 and 11-11 fall below the margin.
    k, max_span, n = 2, 3, 12
    seg = [0] * 6 + [-1] + [1] * 5
    logits = np.full((n + 1, 2 * k + k + 1), -20.0)
    logits[n, : 2 * k] = 0.0  # null scores
    logits[n, 2 * k :] = [0.0, 4.0, 1.0]  # n_hat = 1
    for slot, spans in {
        0: [
            (1, 2, 2.5, 2.5),
            (9, 10, 2.0, 2.0),
            (4, 5, -0.5, -0.5),
            (7, 7, -3.25, -3.25),
        ],
        1: [
            (1, 2, 1.75, 1.75),
            (8, 8, -2.75, -2.75),
            (11, 11, -3.5, -3.5),
            (4, 4, -3.5, -3.5),
        ],
    }.items():
        for i, j, start, end in spans:
            logits[i, 2 * slot] = start
            logits[j, 2 * slot + 1] = end
    spans, n_hat = cs.decode_recall(logits, k, max_span, seg)
    assert n_hat == 1
    assert spans == [(1, 2), (4, 5), (8, 10)]
    props, _ = cs.slot_proposals(logits, k, max_span, seg, cs.RECALL_TOP_M)
    assert [p[:3] for p in props if p[0] > -20] == [
        (5.0, 1, 2),
        (4.0, 9, 10),
        (-1.0, 4, 5),
        (-6.5, 7, 7),
        (3.5, 1, 2),
        (-5.5, 8, 8),
        (-7.0, 4, 4),
        (-7.0, 11, 11),
    ]
    assert spans == _reference_decode(logits.tolist(), k, max_span, seg)[0]


def test_the_budget_skips_a_span_that_would_overflow(monkeypatch) -> None:
    monkeypatch.setattr(cs, "RECALL_BUDGET", 4)
    # Ranked: 0-2 (3 tokens), 4-7 (4, skipped: 7 > 4), 9-9 (1, fits: 4).
    props = [(9.0, 0, 2, 0, 0), (8.0, 4, 7, 1, 0), (7.0, 9, 9, 2, 0)]
    assert cs.select_recall(props, 3) == [(0, 2), (9, 9)]
    # The first span is kept whatever its length.
    assert cs.select_recall([(1.0, 0, 9, 0, 0)], 1) == [(0, 9)]


def test_count_zero_means_no_spans() -> None:
    k = 2
    logits = np.zeros((5, 2 * k + k + 1))
    logits[:4, : 2 * k] = 9.0  # confident spans, but the count head says none
    logits[4, 2 * k] = 9.0  # n_hat = 0
    assert cs.decode_recall(logits, k, 4, [0, 0, 0, 0]) == ([], 0)


def test_spans_report_offsets_into_each_memorys_own_text() -> None:
    memories = [
        cs.Memory("User: one", "2025-04-01T11:42:00Z"),
        cs.Memory("User: two", None),
    ]
    doc = cs.render_document(memories)
    e = cs.encode(CharTokenizer(), "q", doc)
    prefix = len("[2025-04-01T11:42:00Z] ")
    second = len(doc.text) - len("User: two")
    spans = [
        (0, prefix + 3),  # starts inside the timestamp prefix: clamped
        (2, 5),  # only the timestamp: dropped
        (second + 6, second + 8),
    ]
    out = cs.spans_out(e, doc, memories, spans)
    assert out == [
        {"memory_index": 0, "start": 0, "end": 4, "text": "User", "tokens": prefix + 4},
        {"memory_index": 1, "start": 6, "end": 9, "text": "two", "tokens": 3},
    ]


def test_a_joined_span_is_reported_per_memory() -> None:
    # Defensive: if two memories ever touched with no separator token, a
    # joined span is split at the boundary instead of crossing it.
    memories = [cs.Memory("ab", None), cs.Memory("cd", None)]
    doc = cs.render_document(memories)  # "ab\n\ncd"
    e = cs.Encoded(
        input_ids=[0] * 4,
        first=0,
        last=3,
        offsets=[(0, 1), (1, 2), (4, 5), (5, 6)],
        seg=[0, 0, 1, 1],
        query_truncated=False,
    )
    assert cs.spans_out(e, doc, memories, [(1, 2)]) == [
        {"memory_index": 0, "start": 1, "end": 2, "text": "b", "tokens": 1},
        {"memory_index": 1, "start": 0, "end": 1, "text": "c", "tokens": 1},
    ]


# --- service and HTTP ---------------------------------------------------------


class FakeEngine:
    def __init__(self, gate: threading.Event | None = None):
        self.gate = gate
        self.seen: list[tuple[str, list]] = []

    def pack(self, query, memories):
        self.seen.append((query, memories))
        if self.gate:
            self.gate.wait(5)
        return {
            "spans": [
                {
                    "memory_index": 0,
                    "start": 0,
                    "end": 4,
                    "text": memories[0].text[:4],
                    "tokens": 2,
                }
            ],
            "span_count": 1,
            "packed_tokens": 2,
            "document_tokens": 40,
            "query_truncated": False,
            "forward_ms": 1.0,
        }


KEY = "k" * 40


def test_admission_is_bounded() -> None:
    gate = threading.Event()
    service = cs.Service(FakeEngine(gate), "m", KEY, queue_timeout=3)
    body = _body()
    statuses = []

    def call() -> None:
        try:
            service.pack(body)
            statuses.append(200)
        except cs.RequestError as error:
            statuses.append(error.status)

    workers = [threading.Thread(target=call) for _ in range(cs.MAX_WAITING + 1)]
    for worker in workers:
        worker.start()
    try:
        for _ in range(100):  # let every worker take its admission slot
            if service.admit._value == 0:
                break
            threading.Event().wait(0.01)
        with pytest.raises(cs.RequestError) as error:
            service.pack(body)
        assert error.value.status == 503
    finally:
        gate.set()
        for worker in workers:
            worker.join(10)
    # Everyone admitted was served once the GPU freed up.
    assert statuses == [200] * (cs.MAX_WAITING + 1)


def test_bearer_must_match_exactly() -> None:
    service = cs.Service(FakeEngine(), "m", KEY, queue_timeout=1)
    assert service.authorized(f"Bearer {KEY}")
    for header in (None, "", KEY, f"Bearer {KEY}x", f"bearer {KEY}"):
        assert not service.authorized(header)


@pytest.fixture
def server(request):
    timeout = getattr(request, "param", None)
    if timeout is not None:  # the handler class reads it when it is made
        request.getfixturevalue("monkeypatch").setattr(cs, "SOCKET_TIMEOUT_S", timeout)
    logs = []
    engine = FakeEngine()
    service = cs.Service(
        engine, "ditto/qwen35-cpm-span-recall-r48-m4-t6", KEY, queue_timeout=1
    )
    handler = cs.make_handler(service, log=lambda line, **_: logs.append(line))
    httpd = cs.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield httpd.server_address[1], logs, engine
    httpd.shutdown()


def _call(port, method, path, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request(method, path, body=body, headers=headers or {})
    response = conn.getresponse()
    payload = json.loads(response.read() or b"{}")
    conn.close()
    return response.status, payload


def test_http_contract_and_logs_hold_no_request_text(server) -> None:
    port, logs, engine = server
    auth = {"Authorization": f"Bearer {KEY}", "Content-Type": "application/json"}
    body = _body(
        query=SECRET, memories=[{"text": SECRET, "timestamp": "2025-04-01T11:42:00Z"}]
    )
    assert _call(port, "GET", "/health") == (
        200,
        {"status": "ok", "model": "ditto/qwen35-cpm-span-recall-r48-m4-t6"},
    )
    status, payload = _call(port, "POST", "/v1/cpm/pack", body, auth)
    assert status == 200
    assert payload["model"] == "ditto/qwen35-cpm-span-recall-r48-m4-t6"
    assert payload["spans"][0]["memory_index"] == 0
    assert engine.seen[0][0] == SECRET
    assert _call(port, "POST", "/v1/cpm/pack", body, {})[0] == 401
    assert _call(port, "POST", "/v1/other", body, auth)[0] == 404
    assert _call(port, "GET", "/metrics")[0] == 404
    status, payload = _call(port, "POST", "/v1/cpm/pack", b"[" + SECRET.encode(), auth)
    assert (status, payload) == (400, {"error": "body is not JSON"})
    big = {**auth, "Content-Length": str(cs.MAX_BODY_BYTES + 1)}
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.putrequest("POST", "/v1/cpm/pack")
    for name, value in big.items():
        conn.putheader(name, value)
    conn.endheaders()
    assert conn.getresponse().status == 413
    conn.close()
    assert logs and all(SECRET not in line for line in logs)
    first = json.loads(logs[0])
    assert set(first) == {
        "path",
        "status",
        "ms",
        "document_tokens",
        "packed_tokens",
        "spans",
    }


def _raw(port: int) -> socket.socket:
    sock = socket.create_connection(("127.0.0.1", port), timeout=5)
    return sock


def _read_until_closed(sock: socket.socket) -> bytes:
    data = b""
    while chunk := sock.recv(65536):
        data += chunk
    return data


@pytest.mark.parametrize(
    ("path", "auth", "status"),
    [("/v1/other", True, 404), ("/v1/cpm/pack", False, 401)],
)
def test_errors_before_the_body_is_read_close_the_connection(
    server, path: str, auth: bool, status: int
) -> None:
    # The unread body here is itself a well-formed request; were the
    # connection kept open, it would be parsed and answered as a second one.
    port, _, engine = server
    smuggled = (
        b"POST /v1/cpm/pack HTTP/1.1\r\nHost: x\r\n"
        + f"Authorization: Bearer {KEY}\r\n".encode()
        + f"Content-Length: {len(_body())}\r\n\r\n".encode()
        + _body()
    )
    headers = f"POST {path} HTTP/1.1\r\nHost: x\r\nContent-Length: {len(smuggled)}\r\n"
    if auth:
        headers += f"Authorization: Bearer {KEY}\r\n"
    sock = _raw(port)
    sock.sendall(headers.encode() + b"\r\n" + smuggled)
    reply = _read_until_closed(sock)  # returns only because the server closed
    sock.close()
    assert reply.startswith(f"HTTP/1.1 {status} ".encode())
    assert reply.count(b"HTTP/1.1 ") == 1
    assert b"\r\nConnection: close\r\n" in reply
    assert engine.seen == []


def test_errors_after_the_body_is_read_keep_the_connection(server) -> None:
    port, _, _ = server
    auth = {"Authorization": f"Bearer {KEY}", "Content-Type": "application/json"}
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request("POST", "/v1/cpm/pack", body=b"[", headers=auth)
    first = conn.getresponse()
    first.read()
    assert first.status == 400 and not first.will_close
    conn.request("POST", "/v1/cpm/pack", body=_body(), headers=auth)
    second = conn.getresponse()
    assert second.status == 200
    second.read()
    conn.close()


def test_the_handler_bounds_every_socket_read() -> None:
    handler = cs.make_handler(cs.Service(FakeEngine(), "m", KEY, queue_timeout=1))
    # Finite, and longer than Caddy's 2-minute idle keep-alive so Caddy
    # always closes an idle upstream connection first.
    assert handler.timeout == cs.SOCKET_TIMEOUT_S
    assert 120 < cs.SOCKET_TIMEOUT_S <= 300


@pytest.mark.parametrize("server", [0.5], indirect=True)
def test_a_stalled_body_releases_its_connection(server) -> None:
    port, logs, engine = server
    sock = _raw(port)
    sock.sendall(
        b"POST /v1/cpm/pack HTTP/1.1\r\nHost: x\r\n"
        + f"Authorization: Bearer {KEY}\r\nContent-Length: 100\r\n\r\n".encode()
        + b'{"query": '
    )
    started = time.monotonic()
    reply = _read_until_closed(sock)  # the client never sends the rest
    sock.close()
    assert time.monotonic() - started < 4
    assert reply.startswith(b"HTTP/1.1 500 ")
    assert b"\r\nConnection: close\r\n" in reply
    assert engine.seen == []
    assert json.loads(logs[-1])["exception"] == "TimeoutError"


def test_an_error_reply_to_a_vanished_client_is_swallowed() -> None:
    handler = cs.make_handler(cs.Service(FakeEngine(), "m", KEY, queue_timeout=1))
    replying = object.__new__(handler)  # no socket: only the helper is exercised
    replying.close_connection = False

    def gone(*_args, **_kwargs):
        raise BrokenPipeError

    replying._send = gone
    replying._send_quietly(500, {"error": "internal error"}, close=False)
    assert replying.close_connection is True
