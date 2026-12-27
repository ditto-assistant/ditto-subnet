"""Doc pointer encoders: POST /v1/embeddings on the fast executor host.

Serves both Qwen3-Embedding-0.6B encoders of Ditto's doc pointer (backend
pkg/services/dittoexecutor/docpointer.go) from one small process:
- the base model (upstream Qwen/Qwen3-Embedding-0.6B) embeds documentation
  slices (truncate 512) and requests (256); its top-1 cosine decides whether
  a request gets docs at all;
- the query encoder (the same model with a query-side LoRA merged, Hippius
  ditto/qwen3-emb-docpointer:q1-merged) embeds requests only (256) and ranks
  the slices against the base model's vectors.

Encoding is the research encoder's (doc-pointer code/encoders.py QwenEmb):
the model's tokenizer, truncation keeping the first N tokens, left padding,
the last position's final hidden state, L2-normalised. The caller sends the
whole text, instruction included; the server adds nothing.

The two checkpoints share one tokenizer and, because the LoRA only touched the
attention and MLP projections, one token-embedding table: both are checked at
load and held once. Weights run in bfloat16 under a hard PyTorch cap
(--gpu-memory-gib); a request past it gets 503, never another server's memory.

Bounds: at most MAX_INPUTS inputs per request, MAX_TOKENS tokens per input
(truncate_prompt_tokens, or 400 without it), a body of at most MAX_BODY_BYTES
and at most MAX_WAITING requests admitted (503 past it). Requests share the
GPU one forward pass at a time, so a query waits behind at most one batch of
another request's slices, never the whole request; each wait is bounded by
--queue-timeout. No log line holds request text.

Runs inside the pinned vLLM image (torch, transformers). Everything above
Engine imports no torch, so the repository tests run it.
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import hmac
import json
import re
import sys
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

MAX_TOKENS = 512  # the base model's training cut for slices; queries use 256
MAX_INPUTS = 256  # the backend sends at most 64
MAX_BODY_BYTES = 4 * 1024 * 1024
MAX_WAITING = 16
# One forward pass holds at most BATCH_ROWS inputs and BATCH_TOKENS padded
# tokens (a few hundred MiB of activations at bfloat16).
BATCH_ROWS = 64
BATCH_TOKENS = 8192
NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,199}")
# What the two checkpoints must share for one tokenizer to serve both.
TOKENIZER_FILES = (
    "tokenizer.json",
    "tokenizer_config.json",
    "vocab.json",
    "merges.txt",
)
# Longer than Caddy's 2-minute idle keep-alive, as in cpm_server.py.
SOCKET_TIMEOUT_S = 180


class RequestError(Exception):
    """A client error whose message is fixed (never quotes the request)."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class EmbedRequest:
    model: str
    inputs: list[str]
    truncate: int | None  # keep the first N tokens; None: refuse over MAX_TOKENS


def parse_request(body: bytes, models) -> EmbedRequest:
    """The OpenAI embeddings body this server accepts (vLLM's, text only)."""
    try:
        value = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        raise RequestError(400, "body is not JSON") from None
    if not isinstance(value, dict):
        raise RequestError(400, "body is not a JSON object")
    model = value.get("model")
    if not isinstance(model, str) or model not in models:
        raise RequestError(404, "model not found")
    raw = value.get("input")
    if isinstance(raw, str):
        inputs = [raw]
    elif isinstance(raw, list) and raw and all(isinstance(x, str) for x in raw):
        inputs = list(raw)
    else:
        raise RequestError(400, "input must be a string or a non-empty list of strings")
    if len(inputs) > MAX_INPUTS:
        raise RequestError(413, f"more than {MAX_INPUTS} inputs")
    if not all(inputs):
        raise RequestError(400, "input strings must be non-empty")
    truncate = value.get("truncate_prompt_tokens")
    if truncate is not None:
        # bool is an int in Python; vLLM's -1 means "the model's limit".
        if type(truncate) is not int or not (
            truncate == -1 or 1 <= truncate <= MAX_TOKENS
        ):
            raise RequestError(
                400, f"truncate_prompt_tokens must be -1 or 1 to {MAX_TOKENS}"
            )
        if truncate == -1:
            truncate = MAX_TOKENS
    if value.get("encoding_format") not in (None, "float"):
        raise RequestError(400, "encoding_format must be float")
    if value.get("dimensions") is not None:
        raise RequestError(400, "dimensions is not supported")
    return EmbedRequest(model, inputs, truncate)


def tokenize(tok, inputs: list[str], truncate: int | None) -> list[list[int]]:
    """Token ids per input, exactly as the research encoder's tokenizer call
    (truncation=True, max_length=N keeps the head), unpadded."""
    if truncate is None:
        rows = tok(inputs)["input_ids"]
    else:
        rows = tok(inputs, truncation=True, max_length=truncate)["input_ids"]
    rows = [list(r) for r in rows]
    if not all(rows):
        raise RequestError(400, "an input has no tokens")
    if truncate is None and any(len(r) > MAX_TOKENS for r in rows):
        raise RequestError(
            400, f"an input is over {MAX_TOKENS} tokens; set truncate_prompt_tokens"
        )
    return rows


def plan_batches(
    lengths: list[int], rows: int = BATCH_ROWS, tokens: int = BATCH_TOKENS
) -> list[list[int]]:
    """Input indices per forward pass: sorted by length so padding is short,
    at most `rows` inputs and `rows x width` <= `tokens` padded tokens each."""
    if tokens < MAX_TOKENS:
        raise ValueError("a batch must hold one input of MAX_TOKENS tokens")
    batches: list[list[int]] = []
    current: list[int] = []
    width = 0
    for i in sorted(range(len(lengths)), key=lambda i: (lengths[i], i)):
        wider = max(width, lengths[i])
        if current and (len(current) == rows or wider * (len(current) + 1) > tokens):
            batches.append(current)
            current, wider = [], lengths[i]
        current.append(i)
        width = wider
    if current:
        batches.append(current)
    return batches


def same_files(a: Path, b: Path, names=TOKENIZER_FILES) -> bool:
    def digest(path: Path) -> str:
        return hashlib.sha256(path.read_bytes()).hexdigest()

    return all(digest(a / n) == digest(b / n) for n in names)


# --- model -------------------------------------------------------------------


class Engine:
    def __init__(
        self, models: dict[str, Path], device: str, dtype: str, memory_gib: float
    ):
        import torch
        from transformers import AutoModel, AutoTokenizer

        self.torch, self.device = torch, device
        if device == "cuda" and memory_gib > 0:
            total = torch.cuda.get_device_properties(0).total_memory
            torch.cuda.set_per_process_memory_fraction(
                min(1.0, memory_gib * 2**30 / total)
            )
        self.toks = {}
        loaded_toks: list[tuple[Path, object]] = []
        for name, path in models.items():
            tok = next((t for d, t in loaded_toks if same_files(d, path)), None)
            if tok is None:
                tok = AutoTokenizer.from_pretrained(str(path), padding_side="left")
                loaded_toks.append((path, tok))
            self.toks[name] = tok
        self.tok = self.toks[next(iter(models))]
        run_dtype = {"float32": torch.float32, "bfloat16": torch.bfloat16}[dtype]
        self.nets, self.shared_embeddings = {}, 0
        # On the GPU each checkpoint loads straight to the device (accelerate,
        # in the vLLM image), so host memory never holds the weights.
        placement = {"device_map": device} if device == "cuda" else {}
        for name, path in models.items():
            net = AutoModel.from_pretrained(
                str(path), dtype=run_dtype, attn_implementation="sdpa", **placement
            )
            net = net.to(device).eval()
            for other in self.nets.values():
                if (
                    net.embed_tokens.weight.shape == other.embed_tokens.weight.shape
                    and torch.equal(net.embed_tokens.weight, other.embed_tokens.weight)
                ):
                    net.embed_tokens = other.embed_tokens
                    self.shared_embeddings += 1
                    break
            self.nets[name] = net
        if device == "cuda":
            torch.cuda.empty_cache()

    def tokenize(self, inputs: list[str], truncate: int | None) -> list[list[int]]:
        return tokenize(self.tok, inputs, truncate)

    def tokenize_for(
        self, model: str, inputs: list[str], truncate: int | None
    ) -> list[list[int]]:
        return tokenize(self.toks[model], inputs, truncate)

    def forward(self, model: str, rows: list[list[int]]) -> list[list[float]]:
        torch = self.torch
        batch = self.toks[model].pad(
            {"input_ids": rows}, padding=True, return_tensors="pt"
        )
        try:
            with torch.inference_mode():
                hidden = self.nets[model](
                    input_ids=batch["input_ids"].to(self.device),
                    attention_mask=batch["attention_mask"].to(self.device),
                ).last_hidden_state[:, -1]
                vectors = torch.nn.functional.normalize(hidden.float(), dim=-1)
                return vectors.cpu().tolist()
        except torch.cuda.OutOfMemoryError:
            torch.cuda.empty_cache()
            raise RequestError(503, "out of GPU memory; retry later") from None


# --- HTTP --------------------------------------------------------------------


class FifoLock:
    """A lock granted in arrival order. threading.Lock is not fair: a request
    looping over its batches could re-take it ahead of a waiting query."""

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._queue: collections.deque[object] = collections.deque()
        self._held = False

    def acquire(self, timeout: float) -> bool:
        me = object()
        with self._cond:
            self._queue.append(me)
            if not self._cond.wait_for(
                lambda: not self._held and self._queue[0] is me, timeout
            ):
                self._queue.remove(me)
                self._cond.notify_all()
                return False
            self._queue.popleft()
            self._held = True
            return True

    def release(self) -> None:
        with self._cond:
            self._held = False
            self._cond.notify_all()


class Service:
    """Admission, batching and GPU serialization around one engine."""

    def __init__(self, engine, models, api_key: str, queue_timeout: float):
        self.engine, self.models, self.api_key = engine, tuple(models), api_key
        self.queue_timeout = queue_timeout
        self.admit = threading.BoundedSemaphore(MAX_WAITING)
        self.gpu = FifoLock()

    def authorized(self, header: str | None) -> bool:
        expected = f"Bearer {self.api_key}".encode()
        return hmac.compare_digest((header or "").encode(), expected)

    def embed(self, body: bytes) -> dict:
        request = parse_request(body, self.models)
        if not self.admit.acquire(blocking=False):
            raise RequestError(503, "busy; retry later")
        try:
            tokenize_for = getattr(self.engine, "tokenize_for", None)
            if tokenize_for is not None:
                rows = tokenize_for(request.model, request.inputs, request.truncate)
            else:
                rows = self.engine.tokenize(request.inputs, request.truncate)
            vectors: list = [None] * len(rows)
            for batch in plan_batches([len(r) for r in rows]):
                if not self.gpu.acquire(timeout=self.queue_timeout):
                    raise RequestError(503, "busy; retry later")
                try:
                    out = self.engine.forward(request.model, [rows[i] for i in batch])
                finally:
                    self.gpu.release()
                for i, vector in zip(batch, out, strict=True):
                    vectors[i] = vector
        finally:
            self.admit.release()
        tokens = sum(len(r) for r in rows)
        return {
            "object": "list",
            "model": request.model,
            "data": [
                {"object": "embedding", "index": i, "embedding": v}
                for i, v in enumerate(vectors)
            ],
            "usage": {"prompt_tokens": tokens, "total_tokens": tokens},
        }


def error_body(status: int, message: str) -> dict:
    """vLLM's (OpenAI's) error shape."""
    kind = "invalid_request_error" if status < 500 else "service_unavailable"
    return {"error": {"message": message, "type": kind, "param": None, "code": status}}


def make_handler(service: Service, log=print):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "ditto-docpointer"
        sys_version = ""
        timeout = SOCKET_TIMEOUT_S

        def _send(self, status: int, payload: dict, close: bool = False) -> None:
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            if close:
                self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)

        def _send_quietly(self, status: int, payload: dict, close: bool) -> None:
            try:
                self._send(status, payload, close=close)
            except OSError:
                self.close_connection = True

        def log_message(self, *args) -> None:  # the default logs the request line
            pass

        def do_GET(self) -> None:
            if self.path != "/health":
                return self._send(404, error_body(404, "not found"))
            self._send(200, {"status": "ok", "models": list(service.models)})

        def do_POST(self) -> None:
            started, status, info = time.monotonic(), 500, {}
            # An error sent before the body is read leaves it on the socket,
            # where it would parse as the next request: that reply closes.
            body_read = False
            try:
                if self.path != "/v1/embeddings":
                    raise RequestError(404, "not found")
                if not service.authorized(self.headers.get("Authorization")):
                    raise RequestError(401, "unauthorized")
                length = self.headers.get("Content-Length")
                if length is None or not length.isdigit():
                    raise RequestError(411, "Content-Length is required")
                if int(length) > MAX_BODY_BYTES:
                    raise RequestError(413, f"body is over {MAX_BODY_BYTES} bytes")
                body = self.rfile.read(int(length))
                body_read = True
                result = service.embed(body)
                status = 200
                # The model is one of the served names, never caller text.
                info = {
                    "model": result["model"],
                    "inputs": len(result["data"]),
                    "tokens": result["usage"]["prompt_tokens"],
                }
                # A write that fails part-way leaves no room for a second
                # response on this connection: close it instead.
                self._send_quietly(200, result, close=False)
            except RequestError as error:
                status = error.status
                self._send_quietly(
                    status, error_body(status, str(error)), close=not body_read
                )
            except Exception as error:  # never echo: a message could quote input
                info = {"exception": type(error).__name__}
                self._send_quietly(
                    500, error_body(500, "internal error"), close=not body_read
                )
            elapsed = (time.monotonic() - started) * 1000
            log(
                json.dumps(
                    {"path": self.path[:40], "status": status, "ms": round(elapsed)}
                    | info
                ),
                flush=True,
            )

    return Handler


def parse_models(specs: list[str]) -> dict[str, Path]:
    """--model NAME=DIR, each name once."""
    models: dict[str, Path] = {}
    for spec in specs:
        name, sep, path = spec.partition("=")
        if not sep or not NAME_RE.fullmatch(name) or not path or name in models:
            raise SystemExit("--model must be NAME=DIR with a distinct served name")
        models[name] = Path(path)
    return models


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--model", action="append", required=True, metavar="NAME=DIR")
    ap.add_argument("--api-key-file", type=Path, required=True)
    ap.add_argument("--device", choices=("cuda", "cpu"), default="cuda")
    ap.add_argument("--dtype", choices=("float32", "bfloat16"), default="bfloat16")
    ap.add_argument("--gpu-memory-gib", type=float, default=0.0)
    ap.add_argument("--queue-timeout", type=float, default=30.0)
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8000)
    args = ap.parse_args(argv)
    models = parse_models(args.model)
    api_key = args.api_key_file.read_text(encoding="utf-8").strip()
    if not api_key:
        # A server that rejects every request would look healthy to /health.
        raise SystemExit("--api-key-file is empty")
    engine = Engine(models, args.device, args.dtype, args.gpu_memory_gib)
    for name in models:  # first-call kernels and allocator warm-up
        engine.forward(name, engine.tokenize_for(name, ["warm up"], 16))
    service = Service(engine, models, api_key, args.queue_timeout)
    server = ThreadingHTTPServer((args.host, args.port), make_handler(service))
    server.daemon_threads = True
    serving = {"status": "serving", "port": args.port, "models": list(models)}
    print(
        json.dumps(serving | {"shared_embeddings": engine.shared_embeddings}),
        flush=True,
    )
    server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
