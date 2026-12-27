# ruff: noqa: E501 -- long command lines in the docstring
"""Run the tools head locally (MLX or torch CPU/MPS) and time it.

Same vectors and ranking as ../tools_head/tools_eval.py (last real token,
L2-normalised, no special tokens; shortlist = 4 memory tools + top k-4),
loaded from the merged checkpoint instead of base + adapter. For each seed
it times the one-off catalog embed (batched, cacheable by tool hash) and
each query embed on its own (batch 1, as a live request would be), then
writes tools_eval's metrics, the shortlists, and optionally all vectors for
a cross-backend parity check (--vectors-out / --ref-vectors).

    # MLX (bf16, or a quantized mlx_lm.convert output)
    ~/cpm-poc/cm/mlxenv/bin/python docs/research/cpm/local/tools_local.py \\
        --backend mlx --model ~/cpm-poc/local/models/t08-bf16 \\
        --data ~/cpm-poc/tools/data --out ~/cpm-poc/local/runs/tools-mlx.json
    # torch reference (fp32) on CPU or MPS
    uv run --project services/cpm-scorer python docs/research/cpm/local/tools_local.py \\
        --backend torch --device mps --dtype fp32 --model ~/cpm-poc/tools/merged/t08 ...
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from collections import defaultdict
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "tools_head"))
sys.path.insert(0, str(HERE.parent / "codemode"))

import cm_run as cm  # noqa: E402
import tools_model as tm  # noqa: E402
from memfoot import footprint_gb, peak_footprint_gb  # noqa: E402

TOPS = (8, 16, 32, 64)


def group_of(tags: list[str]) -> str:  # as tools_eval.group_of
    s = set(tags)
    for g in ("heldout", "novel", "catalog_only", "seen"):
        if g in s:
            return g
    return "core"


def pctl(xs: list[float], p: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(p * len(xs)))]


class MLXEncoder:
    def __init__(self, path: str):
        import mlx.core as mx
        from mlx_lm import load

        self.mx = mx
        self.model, self.tok = load(path)
        self.decoder = self.model.model  # final-normed hidden states

    def encode(self, texts: list[str], max_tokens: int) -> np.ndarray:
        mx = self.mx
        rows = [
            self.tok.encode(t, add_special_tokens=False)[:max_tokens] for t in texts
        ]
        width = max(len(r) for r in rows)
        ids = mx.array([r + [0] * (width - len(r)) for r in rows])
        hidden = self.decoder(ids)
        last = mx.array([len(r) - 1 for r in rows])
        vec = hidden[mx.arange(len(rows)), last].astype(mx.float32)
        vec = vec / mx.linalg.norm(vec, axis=-1, keepdims=True)
        mx.eval(vec)
        return np.array(vec)

    def release(self) -> None:
        self.mx.clear_cache()


class TorchEncoder:
    def __init__(self, path: str, device: str, dtype: str):
        import torch
        from cpm_scorer import model as m
        from transformers import AutoTokenizer, Qwen3_5ForCausalLM

        m._pin_kernels()  # the pure-torch conv path tools_eval used
        self.torch = torch
        self.device = device
        dt = {"fp32": torch.float32, "fp16": torch.float16, "bf16": torch.bfloat16}
        self.tok = AutoTokenizer.from_pretrained(path)
        net = Qwen3_5ForCausalLM.from_pretrained(
            path, dtype=dt[dtype], attn_implementation="sdpa"
        )
        self.decoder = net.model.to(device).eval()

    def encode(self, texts: list[str], max_tokens: int) -> np.ndarray:
        with self.torch.no_grad():
            v = tm.embed(self.decoder, self.tok, texts, max_tokens, self.device, False)
        return v.cpu().numpy()

    def release(self) -> None:
        if self.device == "mps":
            self.torch.mps.empty_cache()


def batched(enc, texts: list[str], max_tokens: int, bs: int) -> np.ndarray:
    """Encode in length-sorted batches (less padding), in input order."""
    lens = [len(t) for t in texts]
    order = sorted(range(len(texts)), key=lambda i: lens[i])
    parts = []
    for i in range(0, len(order), bs):
        idx = order[i : i + bs]
        parts.append((idx, enc.encode([texts[j] for j in idx], max_tokens)))
        enc.release()
    out = np.zeros((len(texts), parts[0][1].shape[1]), dtype=np.float32)
    for idx, v in parts:
        out[idx] = v
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--backend", choices=["mlx", "torch"], required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--device", default="mps")
    ap.add_argument("--dtype", default="fp32", choices=["fp32", "fp16", "bf16"])
    ap.add_argument("--data", type=Path, required=True)
    ap.add_argument("--seeds", default="")
    ap.add_argument("--k", type=int, default=16)
    ap.add_argument("--batch", type=int, default=32)
    ap.add_argument("--limit-tools", type=int, default=0, help="smoke test only")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--shortlist-out", type=Path)
    ap.add_argument("--vectors-out", type=Path)
    ap.add_argument("--ref-vectors", type=Path)
    args = ap.parse_args()

    rows = [
        json.loads(x) for x in (args.data / "eval.jsonl").read_text().splitlines() if x
    ]
    seeds = (
        [int(s) for s in args.seeds.split(",")]
        if args.seeds
        else sorted({r["seed"] for r in rows})
    )
    rows = [r for r in rows if r["seed"] in seeds]
    cats = {s: json.loads((args.data / f"catalog-{s}.json").read_text()) for s in seeds}

    t_load = time.perf_counter()
    if args.backend == "mlx":
        enc = MLXEncoder(args.model)
    else:
        enc = TorchEncoder(args.model, args.device, args.dtype)
    load_s = time.perf_counter() - t_load
    loaded_gb = footprint_gb()
    # warm-up (kernel compilation) outside the timings
    enc.encode([tm.query_text("warm up")], tm.MAX_QUERY_TOKENS)

    rank: dict[tuple[int, str], list[str]] = {}
    vectors: dict[str, np.ndarray] = {}
    timing: dict[str, dict] = {}
    q_lat: list[float] = []
    for s in seeds:
        tools = [t for t in cats[s] if t["name"] not in cm.MEMORY_TOOLS]
        if args.limit_tools:
            tools = tools[: args.limit_tools]
        texts = [tm.tool_text(cm.signature(t)) for t in tools]
        t0 = time.perf_counter()
        tv = batched(enc, texts, tm.MAX_TOOL_TOKENS, args.batch)
        cat_s = time.perf_counter() - t0
        case_rows = [r for r in rows if r["seed"] == s]
        qvs = []
        for r in case_rows:
            t1 = time.perf_counter()
            qv = enc.encode([tm.query_text(r["query"])], tm.MAX_QUERY_TOKENS)
            scores = qv @ tv.T  # the live path: embed, then a dot product
            top = np.argsort(-scores[0])[: max(TOPS)]
            q_lat.append(time.perf_counter() - t1)
            qvs.append(qv[0])
            rank[(s, r["case_id"])] = [tools[i]["name"] for i in top]
        enc.release()
        timing[str(s)] = {
            "tools": len(tools),
            "catalog_s": round(cat_s, 2),
            "tools_per_s": round(len(tools) / cat_s, 1),
        }
        print(
            f"seed {s}: {len(tools)} tools in {cat_s:.1f}s; footprint {footprint_gb():.2f} GB",
            flush=True,
        )
        vectors[f"tools-{s}"] = tv
        vectors[f"queries-{s}"] = np.stack(qvs) if qvs else np.zeros((0, tv.shape[1]))

    shortlists: dict[str, dict[str, list[str]]] = defaultdict(dict)
    groups: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        names = {t["name"] for t in cats[r["seed"]]}
        mem = [n for n in cm.MEMORY_TOOLS if n in names]
        ranked = rank[(r["seed"], r["case_id"])]
        short = mem + sorted(ranked[: args.k - len(mem)])
        shortlists[str(r["seed"])][r["case_id"]] = short
        if not r["gold"]:
            continue
        need = [g for g in r["gold"] if g not in cm.MEMORY_TOOLS]
        res = {f"gold_in@{args.k}": all(g in short for g in r["gold"])}
        for n in TOPS:
            res[f"recall@{n}"] = all(g in ranked[:n] for g in need)
        groups[group_of(r["gold_tags"])].append(res)
        groups["all"].append(res)
    table = {
        g: {"n": len(v), **{k: round(sum(x[k] for x in v) / len(v), 3) for k in v[0]}}
        for g, v in sorted(groups.items())
    }
    out = {
        "backend": args.backend,
        "model": Path(args.model).name,
        "device": args.device if args.backend == "torch" else "metal",
        "dtype": args.dtype if args.backend == "torch" else "as-converted",
        "k": args.k,
        "load_s": round(load_s, 2),
        "loaded_footprint_gb": round(loaded_gb, 3),
        "peak_footprint_gb": round(peak_footprint_gb(), 3),
        "catalog": timing,
        "query_s": {
            "n": len(q_lat),
            "p50": round(pctl(q_lat, 0.5), 4),
            "p95": round(pctl(q_lat, 0.95), 4),
            "mean": round(statistics.fmean(q_lat), 4) if q_lat else None,
        },
        "groups": table,
    }
    if args.ref_vectors:
        ref = np.load(args.ref_vectors)
        par = {}
        for key, v in vectors.items():
            if key in ref.files and ref[key].shape == v.shape and len(v):
                cos = (v * ref[key]).sum(-1)  # both unit vectors
                par[key] = {
                    "min": round(float(cos.min()), 6),
                    "mean": round(float(cos.mean()), 6),
                    "share_ge_0.999": round(float((cos >= 0.999).mean()), 4),
                }
        out["parity_vs_ref"] = par
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(out, indent=2) + "\n")
    if args.shortlist_out:
        args.shortlist_out.write_text(json.dumps(shortlists) + "\n")
    if args.vectors_out:
        np.savez(args.vectors_out, **vectors)
    print(
        json.dumps(
            {k: out[k] for k in out if k != "groups"} | {"all": table.get("all")},
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
