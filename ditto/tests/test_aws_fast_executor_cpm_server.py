"""The shadow CPM span packer the fast executor host serves (files/cpm_server.py).

Everything above its Engine is pure Python plus numpy, so these tests run the
request contract, document layout, encoding, the slots/count decode (against
a brute-force port of the research decode, ties included), span offsets,
admission and the HTTP layer without torch or a GPU. The smoke test on a GPU
compared the whole pipeline with the research evaluation (README).
"""

from __future__ import annotations

import http.client
import importlib.util
import json
import random
import sys
import threading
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
    """multi_model.decode(kind="slots", use_count=True, seg=...) in plain Python."""
    n = len(logits) - 1
    n_hat = max(range(k + 1), key=lambda c: (logits[n][2 * k + c], -c))
    props = []
    for slot in range(k):
        s = [row[2 * slot] for row in logits[:n]]
        t = [row[2 * slot + 1] for row in logits[:n]]
        null = logits[n][2 * slot] + logits[n][2 * slot + 1]
        best = None
        for i in range(n):  # row-major, first maximum wins
            for off in range(max_span):
                j = i + off
                if j >= n or seg[i] < 0 or seg[j] != seg[i]:
                    continue
                score = s[i] + t[j]
                if best is None or score > best[2]:
                    best = (i, j, score)
        if best is not None:
            props.append((null - best[2], best[0], best[1]))
    taken = []
    for _, i, j in sorted(props):
        if len(taken) == n_hat:
            break
        if any(i <= b and a <= j for a, b in taken):
            continue
        taken.append((i, j))
    return sorted(taken), n_hat


@pytest.mark.parametrize("seed", range(40))
def test_decode_matches_the_research_decode(seed: int) -> None:
    rng = random.Random(seed)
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
    got = cs.decode_count(np.array(logits), k, max_span, seg)
    assert got == _reference_decode(logits, k, max_span, seg)


def test_count_zero_means_no_spans() -> None:
    k = 2
    logits = np.zeros((5, 2 * k + k + 1))
    logits[4, 2 * k] = 9.0  # n_hat = 0
    assert cs.decode_count(logits, k, 4, [0, 0, 0, 0]) == ([], 0)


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
def server():
    logs = []
    engine = FakeEngine()
    service = cs.Service(engine, "ditto/qwen35-cpm-span-r24", KEY, queue_timeout=1)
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
        {"status": "ok", "model": "ditto/qwen35-cpm-span-r24"},
    )
    status, payload = _call(port, "POST", "/v1/cpm/pack", body, auth)
    assert status == 200
    assert payload["model"] == "ditto/qwen35-cpm-span-r24"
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
