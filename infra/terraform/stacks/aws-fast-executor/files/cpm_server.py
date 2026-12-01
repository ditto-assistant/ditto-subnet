"""Shadow CPM span packer: POST /v1/cpm/pack on the fast executor host.

Serves ditto/qwen35-cpm-span (Qwen3.5-0.8B, a merged LoRA, and a slots span
head with a count head; research code docs/research/cpm/span_v2 on the CPM
PoC branch). Given a query and the user's memories, it returns the verbatim
spans of those memories the model marks relevant. Shadow only: a caller logs
the result beside its production packet and never hands it to a reader.

The pipeline is eval_multi.py's `multi` mode with `--clip-pairs`:
- each memory renders as "[timestamp] text" and memories join with a blank
  line into one document;
- the base chat template (thinking off) puts the query, cut to 256 tokens,
  before the document;
- the count head picks n; the n best non-overlapping slot spans, each inside
  one memory, are returned in document order.
Decoding runs in float64 on the CPU with ties to the earliest position.

Bounds: one forward pass at a time, at most MAX_WAITING requests waiting and
each for at most --queue-timeout seconds (503 past either), a document of at
most MAX_DOC_TOKENS tokens (413) and a body of at most MAX_BODY_BYTES. No log
line holds request text: only the method, path, status, latency and counts.

Runs inside the pinned vLLM image (torch, transformers, safetensors, numpy).
Everything above Engine imports no torch, so the repository tests run it.
"""

from __future__ import annotations

import argparse
import bisect
import hmac
import json
import re
import sys
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SYSTEM_PROMPT = (
    "Find the exact span of the Document that answers the Query for this user."
)
DOC_OPEN, DOC_CLOSE = "<Document>", "</Document>"
SEPARATOR = "\n\n"
QUERY_MAX_TOKENS = 256
MAX_DOC_TOKENS = 8192  # the r24 model was checked on 4-8k-token documents
MAX_DOC_CHARS = 200_000  # rejects before tokenizing
MAX_QUERY_CHARS = 8_000
MAX_MEMORIES = 2_000
MAX_BODY_BYTES = 2 * 1024 * 1024
MAX_WAITING = 8
TIMESTAMP_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
HEAD_FILE = "span_head.safetensors"


class RequestError(Exception):
    """A client error whose message is fixed (never quotes the request)."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Memory:
    text: str
    timestamp: str | None


@dataclass(frozen=True)
class Document:
    text: str
    # Per memory: (start, end) of the rendered memory in the document, and
    # where its caller-supplied text starts (after "[timestamp] ").
    bounds: tuple[tuple[int, int, int], ...]


@dataclass(frozen=True)
class Encoded:
    input_ids: list[int]
    first: int  # input positions of the first and last document token
    last: int
    offsets: list[tuple[int, int]]  # per input token, in document chars
    seg: list[int]  # per document token: memory index, -1 between memories
    query_truncated: bool

    @property
    def n(self) -> int:
        return self.last - self.first + 1


def parse_request(body: bytes) -> tuple[str, list[Memory]]:
    try:
        value = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        raise RequestError(400, "body is not JSON") from None
    if not isinstance(value, dict):
        raise RequestError(400, "body is not a JSON object")
    query, memories = value.get("query"), value.get("memories")
    if not isinstance(query, str) or not query.strip():
        raise RequestError(400, "query must be a non-empty string")
    if len(query) > MAX_QUERY_CHARS:
        raise RequestError(413, f"query is over {MAX_QUERY_CHARS} characters")
    if not isinstance(memories, list) or not memories:
        raise RequestError(400, "memories must be a non-empty list")
    if len(memories) > MAX_MEMORIES:
        raise RequestError(413, f"more than {MAX_MEMORIES} memories")
    out, chars = [], 0
    for item in memories:
        if not isinstance(item, dict):
            raise RequestError(400, "each memory must be an object")
        text, ts = item.get("text"), item.get("timestamp")
        if not isinstance(text, str) or not text:
            raise RequestError(400, "memory text must be a non-empty string")
        if ts is not None and (
            not isinstance(ts, str) or not TIMESTAMP_RE.fullmatch(ts)
        ):
            raise RequestError(400, "memory timestamp must be YYYY-MM-DDTHH:MM:SSZ")
        chars += len(text) + len(SEPARATOR) + 24
        if chars > MAX_DOC_CHARS:
            raise RequestError(413, f"memories are over {MAX_DOC_CHARS} characters")
        out.append(Memory(text, ts))
    return query, out


def render_document(memories: list[Memory]) -> Document:
    """span_data/multi_data layout: "[ts] text" per memory, blank-line joined."""
    parts, bounds, cursor = [], [], 0
    for memory in memories:
        if parts:
            parts.append(SEPARATOR)
            cursor += len(SEPARATOR)
        prefix = f"[{memory.timestamp}] " if memory.timestamp else ""
        rendered = prefix + memory.text
        parts.append(rendered)
        bounds.append((cursor, cursor + len(rendered), cursor + len(prefix)))
        cursor += len(rendered)
    return Document("".join(parts), tuple(bounds))


def render_prompt(tok, query: str, doc: str) -> tuple[str, int, bool]:
    """(prompt, char offset of the document in it, query truncated)."""
    ids = tok(query, add_special_tokens=False)["input_ids"]
    truncated = len(ids) > QUERY_MAX_TOKENS
    if truncated:
        query = tok.decode(ids[:QUERY_MAX_TOKENS])
    user = f"<Query>{query}</Query>\n{DOC_OPEN}{doc}{DOC_CLOSE}"
    text = tok.apply_chat_template(
        [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user},
        ],
        tokenize=False,
        add_generation_prompt=True,
        enable_thinking=False,
    )
    start = text.index(DOC_OPEN + doc + DOC_CLOSE) + len(DOC_OPEN)
    return text, start, truncated


def encode(tok, query: str, document: Document) -> Encoded:
    text, d0, truncated = render_prompt(tok, query, document.text)
    d1 = d0 + len(document.text)
    enc = tok(text, add_special_tokens=False, return_offsets_mapping=True)
    ids, offs = list(enc["input_ids"]), enc["offset_mapping"]
    doc_pos = [i for i, (a, b) in enumerate(offs) if b > a and a < d1 and b > d0]
    if not doc_pos:
        raise RequestError(400, "document has no tokens")
    first, last = doc_pos[0], doc_pos[-1]
    if last - first + 1 > MAX_DOC_TOKENS:
        raise RequestError(413, f"document is over {MAX_DOC_TOKENS} tokens")
    if doc_pos != list(range(first, last + 1)):
        raise RequestError(422, "document tokens are not contiguous")
    rel = [(a - d0, b - d0) for a, b in offs]
    # multi_model.segments: a token belongs to the memory that contains it
    # whole. Memories are disjoint and in order, so one bisect finds it.
    starts = [start for start, _, _ in document.bounds]
    seg = []
    for i in range(first, last + 1):
        a, b = rel[i]
        idx = bisect.bisect_right(starts, a) - 1
        inside = idx >= 0 and b <= document.bounds[idx][1]
        seg.append(idx if inside else -1)
    return Encoded(ids, first, last, rel, seg, truncated)


# --- decoding (multi_model.decode: slots, count head, clipped to memories) ---


def _same_segment(seg, max_span: int):
    import numpy as np

    seg = np.asarray(seg, dtype=np.int64)
    n = seg.shape[0]
    ext = np.concatenate([seg, np.full(max_span, -2, dtype=np.int64)])
    cols = [(ext[k : k + n] == seg) & (seg >= 0) for k in range(max_span)]
    return np.stack(cols, 1)


def _best_span(s, t, max_span: int, ok):
    """Best (i, j, score), i <= j < i + max_span, inside `ok`; float64."""
    import numpy as np

    n = s.shape[0]
    grid = np.full((n, max_span), -np.inf)
    for k in range(min(max_span, n)):
        grid[: n - k, k] = s[: n - k] + t[k:]
    grid[~ok] = -np.inf
    if not np.isfinite(grid).any():
        return None
    i, k = divmod(int(np.argmax(grid)), max_span)  # first maximum, row-major
    return i, i + k, float(grid[i, k])


def _fill(props, k: int) -> list[tuple[int, int]]:
    """Top-k non-overlapping proposals (score, then position), in order."""
    taken: list[tuple[int, int]] = []
    for _, i, j in sorted(props):
        if len(taken) == k:
            break
        if any(i <= b and a <= j for a, b in taken):
            continue
        taken.append((i, j))
    return sorted(taken)


def decode_count(logits, k: int, max_span: int, seg) -> tuple[list, int]:
    """Spans as document-token (start, end), and the count head's n.

    logits: float64 [n + 1, 2k + k + 1], rows are the document tokens then
    the null position (the last input token)."""
    import numpy as np

    full = np.asarray(logits, dtype=np.float64)
    n = full.shape[0] - 1
    sub = full[:, : 2 * k]
    n_hat = int(np.argmax(full[n, 2 * k :]))
    ok = _same_segment(seg, max_span)
    props = []
    for slot in range(k):
        s, t = sub[:n, 2 * slot], sub[:n, 2 * slot + 1]
        null = float(sub[n, 2 * slot] + sub[n, 2 * slot + 1])
        best = _best_span(s, t, max_span, ok)
        if best is not None:
            props.append((null - best[2], best[0], best[1]))
    return _fill(props, n_hat), n_hat


def spans_out(e: Encoded, doc: Document, memories: list[Memory], spans) -> list:
    """Document-token spans -> offsets into each memory's own text."""
    out = []
    for i, j in spans:
        idx = e.seg[i]
        start, end, text_start = doc.bounds[idx]
        a = e.offsets[e.first + i][0]
        b = min(e.offsets[e.first + j][1], end)
        lo, hi = max(a, text_start) - text_start, b - text_start
        if hi <= lo:  # only the "[timestamp] " the caller adds itself
            continue
        out.append(
            {
                "memory_index": idx,
                "start": lo,
                "end": hi,
                "text": memories[idx].text[lo:hi],
                "tokens": j - i + 1,
            }
        )
    return out


# --- model -------------------------------------------------------------------


def shift_causal_conv1d(hidden_states, weight, bias=None, activation=None, **_):
    """cpm_scorer.model.shift_causal_conv1d: the scorer's pure-torch conv."""
    import torch.nn.functional as F

    k, seq = weight.shape[-1], hidden_states.shape[-1]
    x = F.pad(hidden_states.to(weight.dtype), (k - 1, 0))
    out = x[..., 0:seq] * weight[:, 0:1]
    for i in range(1, k):
        out = out + x[..., i : i + seq] * weight[:, i : i + 1]
    if bias is not None:
        out = out + bias[:, None]
    if activation is not None:
        if activation not in ("silu", "swish"):
            raise ValueError("unsupported activation")
        out = F.silu(out)
    return out.to(hidden_states.dtype)


def merge_lora(net, adapter_dir: Path) -> int:
    """W += (alpha / r) * B @ A for every adapted Linear (peft merge)."""
    import torch
    from safetensors.torch import load_file

    cfg = json.loads((adapter_dir / "adapter_config.json").read_text())
    if (
        cfg.get("peft_type") != "LORA"
        or cfg.get("use_dora")
        or cfg.get("use_rslora")
        or cfg.get("fan_in_fan_out")
        or cfg.get("rank_pattern")
        or cfg.get("alpha_pattern")
        or cfg.get("bias", "none") != "none"
    ):
        raise RuntimeError("adapter is not a plain LoRA this server can merge")
    scale = float(cfg["lora_alpha"]) / float(cfg["r"])
    state = load_file(str(adapter_dir / "adapter_model.safetensors"))
    modules = dict(net.named_modules())
    prefix, merged = "base_model.model.", 0
    for key in sorted(state):
        if not key.endswith(".lora_A.weight"):
            continue
        path = key[len(prefix) : -len(".lora_A.weight")]
        b_key = f"{prefix}{path}.lora_B.weight"
        module = modules.get(path)
        if not key.startswith(prefix) or module is None or b_key not in state:
            raise RuntimeError("adapter names a module the base does not have")
        delta = state[b_key].float() @ state[key].float()
        with torch.no_grad():
            module.weight += (scale * delta).to(module.weight.dtype)
        merged += 1
    if merged == 0 or 2 * merged != len(state):
        raise RuntimeError("adapter has unpaired or unexpected tensors")
    return merged


class Engine:
    def __init__(self, base: Path, adapter: Path, dtype: str, memory_gib: float):
        import torch
        import transformers.models.qwen3_5.modeling_qwen3_5 as mq
        from safetensors.torch import load_file
        from transformers import AutoTokenizer, Qwen3_5ForCausalLM

        self.torch = torch
        if memory_gib > 0:
            total = torch.cuda.get_device_properties(0).total_memory
            torch.cuda.set_per_process_memory_fraction(
                min(1.0, memory_gib * 2**30 / total)
            )
        mq.causal_conv1d_fn = shift_causal_conv1d
        meta = json.loads((adapter / "head_meta.json").read_text())
        if meta.get("head") != "slots" or not meta.get("count"):
            raise RuntimeError("adapter is not a slots head with a count head")
        self.k, self.max_span = int(meta["k"]), int(meta["max_span"])
        self.tok = AutoTokenizer.from_pretrained(str(base))
        net, info = Qwen3_5ForCausalLM.from_pretrained(
            str(base),
            dtype=torch.float32,
            attn_implementation="sdpa",
            output_loading_info=True,
        )
        if info["missing_keys"] or info["mismatched_keys"]:
            raise RuntimeError("base checkpoint is missing text weights")
        merge_lora(net, adapter)
        run_dtype = {"float32": torch.float32, "bfloat16": torch.bfloat16}[dtype]
        self.net = net.to(device="cuda", dtype=run_dtype).eval()
        state = load_file(str(adapter / HEAD_FILE))
        out = 2 * self.k + self.k + 1
        self.head = torch.nn.Linear(net.config.hidden_size, out)
        self.head.load_state_dict(state)
        self.head.to("cuda").eval()

    def logits(self, e: Encoded):
        torch = self.torch
        positions = [*range(e.first, e.last + 1), len(e.input_ids) - 1]
        with torch.inference_mode():
            ids = torch.tensor([e.input_ids], dtype=torch.long, device="cuda")
            hidden = self.net.model(input_ids=ids).last_hidden_state[0]
            rows = hidden[torch.tensor(positions, device="cuda")].float()
            out = self.head(rows).double().cpu().numpy()
        return out

    def pack(self, query: str, memories: list[Memory]) -> dict:
        doc = render_document(memories)
        e = encode(self.tok, query, doc)
        started = time.monotonic()
        try:
            logits = self.logits(e)
        except self.torch.cuda.OutOfMemoryError:
            self.torch.cuda.empty_cache()
            raise RequestError(503, "out of GPU memory; retry later") from None
        forward_ms = (time.monotonic() - started) * 1000
        spans, n_hat = decode_count(logits, self.k, self.max_span, e.seg)
        out = spans_out(e, doc, memories, spans)
        return {
            "spans": out,
            "span_count": n_hat,
            "packed_tokens": sum(s["tokens"] for s in out),
            "document_tokens": e.n,
            "query_truncated": e.query_truncated,
            "forward_ms": round(forward_ms, 1),
        }


# --- HTTP --------------------------------------------------------------------


class Service:
    """Admission and serialization around one engine."""

    def __init__(self, engine, model: str, api_key: str, queue_timeout: float):
        self.engine, self.model, self.api_key = engine, model, api_key
        self.queue_timeout = queue_timeout
        self.admit = threading.BoundedSemaphore(MAX_WAITING + 1)
        self.gpu = threading.Lock()

    def authorized(self, header: str | None) -> bool:
        expected = f"Bearer {self.api_key}".encode()
        return hmac.compare_digest((header or "").encode(), expected)

    def pack(self, body: bytes) -> dict:
        query, memories = parse_request(body)
        if not self.admit.acquire(blocking=False):
            raise RequestError(503, "busy; retry later")
        try:
            if not self.gpu.acquire(timeout=self.queue_timeout):
                raise RequestError(503, "busy; retry later")
            try:
                result = self.engine.pack(query, memories)
            finally:
                self.gpu.release()
        finally:
            self.admit.release()
        return {"model": self.model, **result}


def make_handler(service: Service, log=print):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "ditto-cpm"
        sys_version = ""

        def _send(self, status: int, payload: dict) -> None:
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args) -> None:  # the default logs the request line
            pass

        def do_GET(self) -> None:
            if self.path != "/health":
                return self._send(404, {"error": "not found"})
            self._send(200, {"status": "ok", "model": service.model})

        def do_POST(self) -> None:
            started, status, info = time.monotonic(), 500, {}
            try:
                if self.path != "/v1/cpm/pack":
                    raise RequestError(404, "not found")
                if not service.authorized(self.headers.get("Authorization")):
                    raise RequestError(401, "unauthorized")
                length = self.headers.get("Content-Length")
                if length is None or not length.isdigit():
                    raise RequestError(411, "Content-Length is required")
                if int(length) > MAX_BODY_BYTES:
                    raise RequestError(413, f"body is over {MAX_BODY_BYTES} bytes")
                result = service.pack(self.rfile.read(int(length)))
                status = 200
                info = {k: result[k] for k in ("document_tokens", "packed_tokens")} | {
                    "spans": len(result["spans"])
                }
                self._send(200, result)
            except RequestError as error:
                status = error.status
                self.close_connection = status in (411, 413)
                self._send(status, {"error": str(error)})
            except Exception as error:  # never echo: a message could quote input
                info = {"exception": type(error).__name__}
                self._send(500, {"error": "internal error"})
            elapsed = (time.monotonic() - started) * 1000
            log(
                json.dumps(
                    {"path": self.path[:40], "status": status, "ms": round(elapsed)}
                    | info
                ),
                flush=True,
            )

    return Handler


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--base", type=Path, required=True)
    ap.add_argument("--adapter", type=Path, required=True)
    ap.add_argument("--api-key-file", type=Path, required=True)
    ap.add_argument("--model-name", required=True)
    ap.add_argument("--dtype", choices=("float32", "bfloat16"), default="float32")
    ap.add_argument("--gpu-memory-gib", type=float, default=0.0)
    ap.add_argument("--queue-timeout", type=float, default=30.0)
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8000)
    args = ap.parse_args(argv)
    api_key = args.api_key_file.read_text(encoding="utf-8").strip()
    engine = Engine(args.base, args.adapter, args.dtype, args.gpu_memory_gib)
    warm = [Memory("User: warm up\nAssistant: ok", "2026-01-01T00:00:00Z")]
    engine.pack("warm up", warm)
    service = Service(engine, args.model_name, api_key, args.queue_timeout)
    server = ThreadingHTTPServer((args.host, args.port), make_handler(service))
    server.daemon_threads = True
    print(json.dumps({"status": "serving", "port": args.port}), flush=True)
    server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
