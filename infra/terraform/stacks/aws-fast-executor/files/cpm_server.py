"""Shadow CPM span packer: POST /v1/cpm/pack on the fast executor host.

Serves ditto/qwen35-cpm-span:recall-r48-m4-t6 (Qwen3.5-0.8B, a merged LoRA,
and a slots span head with a count head; research code
docs/research/cpm/span_v2 on the CPM PoC branches, write-up span-v2.md §14).
Given a query and the user's memories, it returns the verbatim spans of those
memories the model marks relevant. Shadow only: a caller logs the result
beside its production packet and never hands it to a reader.

The pipeline is eval_multi.py's `multi` encoding with `--clip-pairs`, decoded
by recall.py's `apply` with the checkpoint's frozen rule (RECALL_* below):
- each memory renders as "[timestamp] text" and memories join with a blank
  line into one document;
- the base chat template (thinking off) puts the query, cut to 256 tokens,
  before the document;
- each of the K slots proposes its RECALL_TOP_M best non-overlapping spans,
  each inside one memory, scored by margin over the slot's null score;
- the count head's n = 0 means "no answer" (no spans); otherwise the top n
  proposals plus every proposal above RECALL_MARGIN are kept in rank order
  while the packet stays within RECALL_BUDGET tokens, and touching spans
  join. Spans are returned in document order.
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

SYSTEM_PROMPT = (
    "Find the exact span of the Document that answers the Query for this user."
)
DOC_OPEN, DOC_CLOSE = "<Document>", "</Document>"
SEPARATOR = "\n\n"
QUERY_MAX_TOKENS = 256
MAX_DOC_TOKENS = 8192  # the r48 model was checked on 4-8k-token documents
MAX_DOC_CHARS = 200_000  # rejects before tokenizing
MAX_QUERY_CHARS = 8_000
MAX_MEMORIES = 2_000
MAX_BODY_BYTES = 2 * 1024 * 1024
MAX_WAITING = 8
TIMESTAMP_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
HEAD_FILE = "span_head.safetensors"
# Unified recall.py rule for v3-r32-warm (gate "count", top_m 3, extra 0,
# margin -4.0, budget 600, no widening), validated on LT + ST holdouts
# (97.33% contained / 100% null_correct). Belongs to the checkpoint named in
# it, whose files prepare.py pins by SHA-256. Do not tune these here.
#
# The rule is one literal so that prepare.py can read it without importing
# this file. Before anything is served it refuses to start unless
# `checkpoint` names the configured CPM revision and rule_sha256() equals
# variables.tf cpm_rule_sha256, a pin reviewed beside cpm_revision: changing
# the revision or this rule alone fails closed.
RECALL_RULE: dict[str, str | int | float] = {
    "checkpoint": "ditto/qwen35-cpm-span:v3-r32-warm",
    "top_m": 3,  # proposals per slot
    "extra": 0,  # proposals kept past the count head's n
    "margin": -4.0,  # also keep every proposal whose margin is above this
    "budget": 600,  # packet tokens; a span that would overflow is skipped
}
RECALL_TOP_M = int(RECALL_RULE["top_m"])
RECALL_EXTRA = int(RECALL_RULE["extra"])
RECALL_MARGIN = float(RECALL_RULE["margin"])
RECALL_BUDGET = int(RECALL_RULE["budget"])
# Longest a socket read may block: a request line, its headers or its body.
# Longer than Caddy's 2-minute idle keep-alive, so Caddy always drops an idle
# upstream connection first; a caller that stalls mid-request only holds its
# handler thread this long.
SOCKET_TIMEOUT_S = 180


def rule_sha256(rule: dict) -> str:
    """SHA-256 of the rule as canonical JSON (prepare.py computes the same)."""
    canonical = json.dumps(rule, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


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
    # The last occurrence: the query comes first and may itself contain the
    # marked document, but nothing after the document repeats it.
    start = text.rindex(DOC_OPEN + doc + DOC_CLOSE) + len(DOC_OPEN)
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


# --- decoding (recall.py: slot proposals, count gate, margin, budget) -------


def _same_segment(seg, max_span: int):
    """ok[i, o]: tokens i and i + o sit in the same memory (seg >= 0)."""
    import numpy as np

    seg = np.asarray(seg, dtype=np.int64)
    n = seg.shape[0]
    ext = np.concatenate([seg, np.full(max_span, -2, dtype=np.int64)])
    cols = [(ext[k : k + n] == seg) & (seg >= 0) for k in range(max_span)]
    return np.stack(cols, 1)


def slot_proposals(logits, k: int, max_span: int, seg, top_m: int):
    """recall.slot_proposals: [(margin, i, j, slot, rank)], count logits.

    logits: [n + 1, 2k + k + 1], rows are the document tokens then the null
    position (the last input token). i and j are document-token positions.
    Each slot proposes its `top_m` best spans (i <= j < i + max_span, inside
    one memory), each the first maximum in row-major order after removing
    every span that overlaps the ones it already proposed."""
    import numpy as np

    full = np.asarray(logits, dtype=np.float64)
    n = full.shape[0] - 1
    sub = full[:, : 2 * k]
    count = full[n, 2 * k :]
    ok = _same_segment(seg, max_span)
    ii = np.arange(n)[:, None]
    jj = ii + np.arange(max_span)[None, :]
    out = []
    for slot in range(k):
        s, t = sub[:n, 2 * slot], sub[:n, 2 * slot + 1]
        null = float(sub[n, 2 * slot] + sub[n, 2 * slot + 1])
        grid = np.full((n, max_span), -np.inf)
        for o in range(min(max_span, n)):
            grid[: n - o, o] = s[: n - o] + t[o:]
        grid[~ok] = -np.inf
        for rank in range(top_m):
            i, o = divmod(int(np.argmax(grid)), max_span)
            score = float(grid[i, o])
            if score == -np.inf:
                break
            j = i + o
            out.append((score - null, i, i + o, slot, rank))
            grid[(ii <= j) & (jj >= i)] = -np.inf
    return out, count


def merge_spans(spans) -> list[tuple[int, int]]:
    """recall.merge: join overlapping or touching spans."""
    out: list[list[int]] = []
    for a, b in sorted(spans):
        if out and a <= out[-1][1] + 1:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [(a, b) for a, b in out]


def select_recall(props, n_hat: int) -> list[tuple[int, int]]:
    """recall.select with the RECALL_* rule (count gate, no widening)."""
    ranked = sorted(
        (p for p in props if p[4] < RECALL_TOP_M), key=lambda p: (-p[0], p[1], p[2])
    )
    taken: list[tuple] = []
    for p in ranked:
        if any(p[1] <= q[2] and q[1] <= p[2] for q in taken):
            continue
        taken.append(p)
    if n_hat == 0:
        return []
    chosen: list[tuple[int, int]] = []
    for r, p in enumerate(taken):
        if not (r < n_hat + RECALL_EXTRA or p[0] > RECALL_MARGIN):
            continue
        trial = merge_spans([*chosen, (p[1], p[2])])
        if chosen and sum(b - a + 1 for a, b in trial) > RECALL_BUDGET:
            continue
        chosen = trial
    return chosen


def decode_recall(logits, k: int, max_span: int, seg) -> tuple[list, int]:
    """Spans as sorted, disjoint document-token (start, end), and the count
    head's n (its first maximum)."""
    import numpy as np

    props, count = slot_proposals(logits, k, max_span, seg, RECALL_TOP_M)
    n_hat = int(np.argmax(count))
    return select_recall(props, n_hat), n_hat


def spans_out(e: Encoded, doc: Document, memories: list[Memory], spans) -> list:
    """Document-token spans -> offsets into each memory's own text.

    A joined span is reported per memory: every proposal sits inside one
    memory and a separator token belongs to none, so a span only splits here
    if two memories ever touched with no separator token between them."""
    out = []
    for i, j in spans:
        start = i
        for x in range(i + 1, j + 2):
            if x <= j and e.seg[x] == e.seg[start]:
                continue
            if e.seg[start] >= 0:
                item = _span_item(e, doc, memories, start, x - 1)
                if item is not None:
                    out.append(item)
            start = x
    return out


def _span_item(e: Encoded, doc: Document, memories: list[Memory], i: int, j: int):
    idx = e.seg[i]
    _, end, text_start = doc.bounds[idx]
    a = e.offsets[e.first + i][0]
    b = min(e.offsets[e.first + j][1], end)
    lo, hi = max(a, text_start) - text_start, b - text_start
    if hi <= lo:  # only the "[timestamp] " the caller adds itself
        return None
    return {
        "memory_index": idx,
        "start": lo,
        "end": hi,
        "text": memories[idx].text[lo:hi],
        "tokens": j - i + 1,
    }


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


def _install_triton_gdn_kernel(mq) -> bool:
    """Wire vLLM's bundled Triton chunk_gated_delta_rule into Qwen3.5 if present.

    The pinned vLLM image ships Triton + vllm.third_party.flash_linear_attention
    without the standalone `fla` package, so transformers otherwise falls back
    to its slow pure-PyTorch loop (~11x slower at 5k tokens on an L4).
    """
    try:
        from vllm.third_party.flash_linear_attention.ops.chunk import (
            chunk_gated_delta_rule,
        )
    except Exception:
        return False

    def _triton_chunk_gated_delta_rule(
        query,
        key,
        value,
        g,
        beta,
        chunk_size=64,
        initial_state=None,
        output_final_state=False,
        use_qk_l2norm_in_kernel=False,
        cu_seqlens=None,
        **_ignored,
    ):
        del chunk_size  # Triton kernel fixes chunk_size=64 internally
        return chunk_gated_delta_rule(
            query,
            key,
            value,
            g=g,
            beta=beta,
            initial_state=initial_state,
            output_final_state=output_final_state,
            cu_seqlens=cu_seqlens,
            use_qk_l2norm_in_kernel=use_qk_l2norm_in_kernel,
        )

    mq.torch_chunk_gated_delta_rule = _triton_chunk_gated_delta_rule
    return True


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
        self.triton_gdn = _install_triton_gdn_kernel(mq)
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
        spans, n_hat = decode_recall(logits, self.k, self.max_span, e.seg)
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
        # StreamRequestHandler sets this on the socket: a stalled read raises
        # and the connection closes instead of pinning the thread.
        timeout = SOCKET_TIMEOUT_S

        def _send(self, status: int, payload: dict, close: bool = False) -> None:
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            if close:  # also sets self.close_connection
                self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)

        def _send_quietly(self, status: int, payload: dict, close: bool) -> None:
            # An error reply to a client that already went away must not escape
            # do_POST: the request is still logged.
            try:
                self._send(status, payload, close=close)
            except OSError:
                self.close_connection = True

        def log_message(self, *args) -> None:  # the default logs the request line
            pass

        def do_GET(self) -> None:
            if self.path != "/health":
                return self._send(404, {"error": "not found"})
            self._send(200, {"status": "ok", "model": service.model})

        def do_POST(self) -> None:
            started, status, info = time.monotonic(), 500, {}
            # An error sent before the body is read (404, 401, 411, 413, or a
            # read that timed out) leaves body bytes on the socket, where they
            # would be parsed as the next request: that response closes the
            # connection.
            body_read = False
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
                body = self.rfile.read(int(length))
                body_read = True
                result = service.pack(body)
                status = 200
                info = {k: result[k] for k in ("document_tokens", "packed_tokens")} | {
                    "spans": len(result["spans"])
                }
                self._send(200, result)
            except RequestError as error:
                status = error.status
                self._send_quietly(status, {"error": str(error)}, close=not body_read)
            except Exception as error:  # never echo: a message could quote input
                info = {"exception": type(error).__name__}
                self._send_quietly(
                    500, {"error": "internal error"}, close=not body_read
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
    serving = {
        "status": "serving",
        "port": args.port,
        "rule_sha256": rule_sha256(RECALL_RULE),
        "triton_gdn": engine.triton_gdn,
    }
    print(json.dumps(serving), flush=True)
    server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
