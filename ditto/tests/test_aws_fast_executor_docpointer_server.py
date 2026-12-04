"""The doc pointer encoders the fast executor host serves
(files/docpointer_server.py).

Everything above its Engine is pure Python, so these tests run the request
contract, truncation, batching, admission and the HTTP layer without torch or
a GPU. test_aws_fast_executor_docpointer_parity.py checks the served vectors
against the research encoder on the CPU (opt-in: it needs both checkpoints).
"""

from __future__ import annotations

import http.client
import importlib.util
import json
import socket
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2] / "infra/terraform/stacks/aws-fast-executor"


def _load():
    spec = importlib.util.spec_from_file_location(
        "fast_executor_docpointer_server", ROOT / "files" / "docpointer_server.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


ds = _load()
BASE = "ditto/qwen3-emb-0.6b"
QUERY = "ditto/qwen3-emb-docpointer-q1"
MODELS = (BASE, QUERY)
KEY = "k" * 40
SECRET = "do-not-log-this-request-text"


def _body(**fields) -> bytes:
    value = {"model": BASE, "input": ["hello"], "truncate_prompt_tokens": 256}
    value.update(fields)
    return json.dumps(value).encode()


# --- request contract ------------------------------------------------------------


def test_the_backend_request_parses() -> None:
    # backend pkg/services/dittoexecutor: {model, input, truncate_prompt_tokens}
    request = ds.parse_request(
        _body(input=["a", "b"], truncate_prompt_tokens=512), MODELS
    )
    assert request == ds.EmbedRequest(BASE, ["a", "b"], 512)
    assert ds.parse_request(_body(model=QUERY, input="q"), MODELS).inputs == ["q"]
    no_truncate = json.dumps({"model": BASE, "input": ["a"]}).encode()
    assert ds.parse_request(no_truncate, MODELS).truncate is None
    # vLLM's -1 means the model's limit; float is the only encoding.
    assert ds.parse_request(_body(truncate_prompt_tokens=-1), MODELS).truncate == 512
    assert ds.parse_request(_body(encoding_format="float", user="u"), MODELS)


@pytest.mark.parametrize(
    ("body", "status"),
    [
        (b"[", 400),
        (b"[]", 400),
        (_body(model="ditto/qwen35-tools-head-t08"), 404),
        (_body(model=None), 404),
        (_body(input=[]), 400),
        (_body(input=[1, 2]), 400),
        (_body(input=[[1, 2]]), 400),
        (_body(input=[""]), 400),
        (_body(input=["a"] * (ds.MAX_INPUTS + 1)), 413),
        (_body(truncate_prompt_tokens=0), 400),
        (_body(truncate_prompt_tokens=513), 400),
        (_body(truncate_prompt_tokens=True), 400),
        (_body(truncate_prompt_tokens=256.0), 400),
        (_body(encoding_format="base64"), 400),
        (_body(dimensions=256), 400),
    ],
    ids=[
        "not-json",
        "not-object",
        "other-model",
        "no-model",
        "empty-input",
        "token-ids",
        "token-id-lists",
        "empty-string",
        "too-many-inputs",
        "truncate-zero",
        "truncate-over-limit",
        "truncate-bool",
        "truncate-float",
        "base64",
        "dimensions",
    ],
)
def test_bad_requests_are_refused_without_echoing(body: bytes, status: int) -> None:
    with pytest.raises(ds.RequestError) as error:
        ds.parse_request(body, MODELS)
    assert error.value.status == status
    assert "ditto/qwen35" not in str(error.value)


class WordTokenizer:
    """One token per word plus an end token, like Qwen3-Embedding's template
    post-processor; truncation keeps the head and the end token."""

    END = 0

    def __call__(self, texts, truncation=False, max_length=None):
        rows = []
        for text in texts:
            ids = [len(w) for w in text.split()]
            if truncation:
                ids = ids[: max_length - 1]
            rows.append([*ids, self.END])
        return {"input_ids": rows}


def test_truncation_keeps_the_head_as_the_research_encoder_does() -> None:
    tok = WordTokenizer()
    long = " ".join(["word"] * 600)
    rows = ds.tokenize(tok, ["a bb", long], 256)
    assert rows[0] == [1, 2, 0]
    assert len(rows[1]) == 256 and rows[1][-1] == 0
    # Without truncate_prompt_tokens an input over the limit is a 400, as in
    # vLLM; one at the limit is served.
    with pytest.raises(ds.RequestError) as error:
        ds.tokenize(tok, [long], None)
    assert error.value.status == 400
    assert len(ds.tokenize(tok, [" ".join(["w"] * 511)], None)[0]) == 512


def test_batches_bound_rows_and_padded_tokens_and_cover_every_input() -> None:
    lengths = [512, 3, 3, 40, 512, 7, 100, 3] * 20
    batches = ds.plan_batches(lengths)
    flat = sorted(i for batch in batches for i in batch)
    assert flat == list(range(len(lengths)))
    for batch in batches:
        assert len(batch) <= ds.BATCH_ROWS
        assert max(lengths[i] for i in batch) * len(batch) <= ds.BATCH_TOKENS
    # Sorted by length, so short inputs never pad to a long one's width.
    widths = [max(lengths[i] for i in batch) for batch in batches]
    assert widths == sorted(widths)
    assert ds.plan_batches([5]) == [[0]]
    with pytest.raises(ValueError):
        ds.plan_batches([5], tokens=ds.MAX_TOKENS - 1)


def test_served_names_are_parsed_once_each() -> None:
    assert ds.parse_models([f"{BASE}=/m/base", f"{QUERY}=/m/q"]) == {
        BASE: Path("/m/base"),
        QUERY: Path("/m/q"),
    }
    for specs in ([BASE], [f"{BASE}=/a", f"{BASE}=/b"], ["bad name=/a"], [f"{BASE}="]):
        with pytest.raises(SystemExit):
            ds.parse_models(specs)


def test_shared_tokenizer_files_are_compared_byte_for_byte(tmp_path: Path) -> None:
    a, b = tmp_path / "a", tmp_path / "b"
    for d in (a, b):
        d.mkdir()
        for name in ds.TOKENIZER_FILES:
            (d / name).write_text(name)
    assert ds.same_files(a, b)
    (b / "vocab.json").write_text("other")
    assert not ds.same_files(a, b)


# --- service and HTTP ---------------------------------------------------------


class FakeEngine:
    """Vectors that encode (model, length) so order and routing are checked."""

    def __init__(self, gate: threading.Event | None = None):
        self.gate = gate
        self.forwards: list[tuple[str, int]] = []
        self.seen: list[str] = []

    def tokenize(self, inputs, truncate):
        self.seen.extend(inputs)
        return ds.tokenize(WordTokenizer(), inputs, truncate)

    def forward(self, model, rows):
        self.forwards.append((model, len(rows)))
        if self.gate:
            self.gate.wait(5)
        return [[float(MODELS.index(model)), float(len(r))] for r in rows]


def test_vectors_come_back_in_input_order_across_batches() -> None:
    engine = FakeEngine()
    service = ds.Service(engine, MODELS, KEY, queue_timeout=1)
    lengths = [300, 2, 60, 2, 511] + [511] * 20  # 25 inputs, two batches
    inputs = [" ".join(["w"] * n) for n in lengths]
    out = service.embed(_body(model=QUERY, input=inputs, truncate_prompt_tokens=512))
    assert out["model"] == QUERY and out["object"] == "list"
    assert [d["index"] for d in out["data"]] == list(range(25))
    assert [d["embedding"] for d in out["data"]][:5] == [
        [1.0, 301.0],
        [1.0, 3.0],
        [1.0, 61.0],
        [1.0, 3.0],
        [1.0, 512.0],
    ]
    assert out["usage"]["prompt_tokens"] == 880 + 20 * 512
    assert len(engine.forwards) == 2  # one forward per batch


def test_admission_is_bounded() -> None:
    gate = threading.Event()
    service = ds.Service(FakeEngine(gate), MODELS, KEY, queue_timeout=3)
    statuses = []

    def call() -> None:
        try:
            service.embed(_body())
            statuses.append(200)
        except ds.RequestError as error:
            statuses.append(error.status)

    workers = [threading.Thread(target=call) for _ in range(ds.MAX_WAITING)]
    for worker in workers:
        worker.start()
    try:
        for _ in range(200):  # let every worker take its admission slot
            if service.admit._value == 0:
                break
            threading.Event().wait(0.01)
        with pytest.raises(ds.RequestError) as error:
            service.embed(_body())
        assert error.value.status == 503
    finally:
        gate.set()
        for worker in workers:
            worker.join(10)
    assert statuses == [200] * ds.MAX_WAITING


def test_a_query_waits_for_one_batch_not_a_whole_request() -> None:
    # The GPU lock is taken per forward pass: a request of many slice batches
    # lets a query in between two of them.
    service = ds.Service(FakeEngine(), MODELS, KEY, queue_timeout=1)
    order: list[str] = []
    first = threading.Event()
    release = threading.Event()
    real = service.engine.forward

    def forward(model, rows):
        order.append(model)
        if model == BASE and not first.is_set():
            first.set()
            release.wait(5)
        return real(model, rows)

    service.engine.forward = forward
    slices = [" ".join(["w"] * 500)] * 40  # 40 batches of one 501-token row each
    big = threading.Thread(
        target=service.embed,
        args=(_body(input=slices, truncate_prompt_tokens=512),),
    )
    big.start()
    assert first.wait(5)
    query = threading.Thread(target=service.embed, args=(_body(model=QUERY),))
    query.start()
    for _ in range(200):  # the query is queued on the GPU before release
        if service.gpu._queue:
            break
        threading.Event().wait(0.01)
    release.set()
    query.join(5)
    big.join(10)
    # FIFO: the query runs right after the batch it queued behind.
    assert order[:2] == [BASE, QUERY] and order.count(BASE) > 2


def test_the_gpu_lock_is_granted_in_arrival_order() -> None:
    lock = ds.FifoLock()
    assert lock.acquire(1)
    granted: list[int] = []

    def take(n: int) -> None:
        assert lock.acquire(5)
        granted.append(n)
        lock.release()

    workers = []
    for n in range(5):
        workers.append(threading.Thread(target=take, args=(n,)))
        workers[-1].start()
        while len(lock._queue) < n + 1:
            threading.Event().wait(0.001)
    lock.release()
    for worker in workers:
        worker.join(5)
    assert granted == [0, 1, 2, 3, 4]
    # A waiter that times out leaves the queue and blocks no one after it.
    assert lock.acquire(1)
    assert not lock.acquire(0.05)
    assert not lock._queue
    lock.release()


def test_bearer_must_match_exactly() -> None:
    service = ds.Service(FakeEngine(), MODELS, KEY, queue_timeout=1)
    assert service.authorized(f"Bearer {KEY}")
    for header in (None, "", KEY, f"Bearer {KEY}x", f"bearer {KEY}"):
        assert not service.authorized(header)


@pytest.fixture
def server():
    logs: list[str] = []
    engine = FakeEngine()
    service = ds.Service(engine, MODELS, KEY, queue_timeout=1)
    handler = ds.make_handler(service, log=lambda line, **_: logs.append(line))
    httpd = ds.ThreadingHTTPServer(("127.0.0.1", 0), handler)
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
    assert _call(port, "GET", "/health") == (
        200,
        {"status": "ok", "models": list(MODELS)},
    )
    status, payload = _call(port, "POST", "/v1/embeddings", _body(input=[SECRET]), auth)
    assert status == 200
    assert payload["model"] == BASE
    assert payload["data"] == [
        {"object": "embedding", "index": 0, "embedding": [0.0, 2.0]}
    ]
    assert engine.seen == [SECRET]
    assert _call(port, "POST", "/v1/embeddings", _body(), {})[0] == 401
    assert _call(port, "POST", "/v1/other", _body(), auth)[0] == 404
    assert _call(port, "GET", "/metrics")[0] == 404
    status, payload = _call(
        port, "POST", "/v1/embeddings", _body(model=SECRET, input=[SECRET]), auth
    )
    assert status == 404
    assert payload["error"]["message"] == "model not found"
    status, payload = _call(
        port, "POST", "/v1/embeddings", b"[" + SECRET.encode(), auth
    )
    assert (status, payload["error"]["message"]) == (400, "body is not JSON")
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.putrequest("POST", "/v1/embeddings")
    for name, value in {**auth, "Content-Length": str(ds.MAX_BODY_BYTES + 1)}.items():
        conn.putheader(name, value)
    conn.endheaders()
    assert conn.getresponse().status == 413
    conn.close()
    assert logs and all(SECRET not in line for line in logs)
    first = json.loads(logs[0])
    assert first == {
        "path": "/v1/embeddings",
        "status": 200,
        "ms": first["ms"],
        "model": BASE,
        "inputs": 1,
        "tokens": 2,
    }


def _read_until_closed(sock: socket.socket) -> bytes:
    data = b""
    while chunk := sock.recv(65536):
        data += chunk
    return data


def test_errors_before_the_body_is_read_close_the_connection(server) -> None:
    # The unread body is itself a well-formed request; were the connection
    # kept open, it would be parsed and answered as a second one.
    port, _, engine = server
    smuggled = (
        b"POST /v1/embeddings HTTP/1.1\r\nHost: x\r\n"
        + f"Authorization: Bearer {KEY}\r\n".encode()
        + f"Content-Length: {len(_body())}\r\n\r\n".encode()
        + _body()
    )
    sock = socket.create_connection(("127.0.0.1", port), timeout=5)
    head = f"POST /v1/embeddings HTTP/1.1\r\nHost: x\r\nContent-Length: {len(smuggled)}"
    sock.sendall(head.encode() + b"\r\n\r\n" + smuggled)
    reply = _read_until_closed(sock)
    sock.close()
    assert reply.startswith(b"HTTP/1.1 401 ")
    assert reply.count(b"HTTP/1.1 ") == 1
    assert b"\r\nConnection: close\r\n" in reply
    assert engine.seen == []


def test_the_handler_bounds_every_socket_read() -> None:
    handler = ds.make_handler(ds.Service(FakeEngine(), MODELS, KEY, queue_timeout=1))
    assert handler.timeout == ds.SOCKET_TIMEOUT_S
    assert 120 < ds.SOCKET_TIMEOUT_S <= 300


def test_a_blank_api_key_refuses_to_start(tmp_path: Path, monkeypatch) -> None:
    key = tmp_path / "key"
    key.write_text(" \n\t", encoding="utf-8")

    def no_engine(*args, **kwargs):
        raise AssertionError("models loaded before the key was checked")

    monkeypatch.setattr(ds, "Engine", no_engine)
    with pytest.raises(SystemExit, match="empty"):
        ds.main(
            [
                "--model",
                f"{BASE}={tmp_path}",
                "--api-key-file",
                str(key),
                "--device",
                "cpu",
            ]
        )


def test_a_failed_success_write_closes_instead_of_answering_twice() -> None:
    sent: list[int] = []

    class Handler(ds.make_handler(service=None, log=lambda *_: None)):  # type: ignore[misc]
        def __init__(self) -> None:  # no socket: only _send_quietly is exercised
            self.close_connection = False

        def _send(self, status: int, payload: dict, close: bool = False) -> None:
            sent.append(status)
            raise BrokenPipeError

    handler = Handler()
    handler._send_quietly(200, {"ok": True}, close=False)
    assert sent == [200] and handler.close_connection
