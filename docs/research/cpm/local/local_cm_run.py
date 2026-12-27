# ruff: noqa: E501 -- long command lines in the docstring
"""cm_run.py with per-call timing and memory, for local (Mac) profiling.

Runs ../codemode/cm_run.py unchanged (same prompt, parsing, rounds and
scoring) but swaps mlx_lm.generate for a stream_generate loop that records,
per model call: prompt and output tokens, prefill and decode tokens/s, time
to first token, wall time, the MLX allocator peak, and the process memory
footprint (incl. Metal). Each episode record gains a `calls` list.

`--prefix-cache` keeps the model state after each prompt and reuses it when
the next prompt extends it (the chat template is append-only across run_code
turns), so a turn prefills only the new assistant turn and tool result. The
state is snapshotted after prompt[:-1] (before any generated token), so
nothing the model generated is reused. Qwen3.5's linear-attention layers
cannot be rewound, so reuse needs an exact token prefix; anything else
(a new episode, or the forced final turn, whose prompt has no tools block)
falls back to a full prefill.

    ~/cpm-poc/cm/mlxenv/bin/python docs/research/cpm/local/local_cm_run.py \\
        --model mlx --mlx-path ~/cpm-poc/local/models/q2b-v3-q4 \\
        --shortlist-file ~/cpm-poc/tools/eval/t08-short.json \\
        --seeds 42,7,1234,2026 --sim http://127.0.0.1:8765 \\
        --out ~/cpm-poc/local/runs/q4.jsonl [--prefix-cache]
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "codemode"))

import cm_run as cm  # noqa: E402
import mlx.core as mx  # noqa: E402
import mlx_lm  # noqa: E402
from memfoot import footprint_gb, peak_footprint_gb  # noqa: E402
from mlx_lm.models.cache import ArraysCache, KVCache, make_prompt_cache  # noqa: E402

CALLS: list[dict] = []
PREFIX_CACHE = "--prefix-cache" in sys.argv
if PREFIX_CACHE:
    sys.argv.remove("--prefix-cache")
SAVED: dict = {"ids": None, "cache": None}
PREFILL_STEP = 2048


def snapshot(cache: list) -> list:
    """An independent copy (KVCache buffers are updated in place)."""
    out = []
    for c in cache:
        if isinstance(c, KVCache):
            n = KVCache()
            if c.keys is not None:
                n.keys = c.keys[..., : c.offset, :]
                n.values = c.values[..., : c.offset, :]
                n.offset = c.offset
            out.append(n)
        elif isinstance(c, ArraysCache):
            n = ArraysCache(len(c.cache))
            n.cache = list(c.cache)
            out.append(n)
        else:
            raise TypeError(f"no snapshot for {type(c).__name__}")
    return out


def _eval_cache(cache: list) -> None:
    arrs = []
    for c in cache:
        if isinstance(c, KVCache):
            arrs += [c.keys, c.values] if c.keys is not None else []
        else:
            arrs += [a for a in c.cache if a is not None]
    mx.eval(arrs)


def timed_generate(model, tokenizer, prompt, verbose=False, **kwargs) -> str:  # noqa: ARG001 -- mlx_lm.generate signature
    """mlx_lm.generate's loop (identical text without --prefix-cache), plus
    per-call stats."""
    mx.reset_peak_memory()
    t0 = time.perf_counter()
    reused = 0
    prefill_s = 0.0
    if PREFIX_CACHE:
        ids = tokenizer.encode(prompt)
        prev = SAVED["ids"]
        if prev is not None and len(ids) > len(prev) and ids[: len(prev)] == prev:
            cache = snapshot(SAVED["cache"])
            reused = len(prev)
        else:
            cache = make_prompt_cache(model)
        todo = ids[reused:-1]
        for i in range(0, len(todo), PREFILL_STEP):
            # backbone only: prefill needs the cache, not 248k-vocab logits
            # for every prompt token (mlx_lm's own prefill computes them)
            model.model(mx.array(todo[i : i + PREFILL_STEP])[None], cache=cache)
            _eval_cache(cache)
        SAVED["ids"], SAVED["cache"] = ids[:-1], snapshot(cache)
        prefill_s = time.perf_counter() - t0
        gen_prompt = mx.array(ids[-1:])
        kwargs["prompt_cache"] = cache
    else:
        gen_prompt = prompt
    first = None
    text = ""
    resp = None
    for resp in mlx_lm.stream_generate(model, tokenizer, gen_prompt, **kwargs):
        if first is None:
            first = time.perf_counter() - t0
        text += resp.text
    wall = time.perf_counter() - t0
    if resp is not None:
        n_prompt = len(ids) if PREFIX_CACHE else resp.prompt_tokens
        CALLS.append(
            {
                "prompt_tokens": n_prompt,
                "reused_tokens": reused,
                "gen_tokens": resp.generation_tokens,
                "prefill_tps": round(
                    (n_prompt - reused) / prefill_s
                    if PREFIX_CACHE
                    else resp.prompt_tps,
                    1,
                ),
                "decode_tps": round(resp.generation_tps, 1),
                "ttft": round(first or 0.0, 4),
                "wall": round(wall, 4),
                "mlx_peak_gb": round(resp.peak_memory, 3),
                "footprint_gb": round(footprint_gb(), 3),
            }
        )
    return text


_episode = cm.episode


def episode(args, seed, case, short):
    CALLS.clear()
    SAVED["ids"], SAVED["cache"] = None, None  # never reuse across episodes
    rec = _episode(args, seed, case, short)
    rec["calls"] = list(CALLS)
    rec["prefix_cache"] = PREFIX_CACHE
    rec["peak_footprint_gb"] = round(peak_footprint_gb(), 3)
    return rec


mlx_lm.generate = timed_generate
cm.episode = episode

if __name__ == "__main__":
    sys.exit(cm.main())
