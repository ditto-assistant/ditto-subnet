# ruff: noqa: E501 -- long command lines in the docstring
"""One Qwen3.5-0.8B backbone in MLX serving both the tools head and the CPM
span model through switchable, unmerged LoRA adapters.

Each targeted Linear (or QuantizedLinear, for a quantized base) is wrapped so
that y = W x + scale * B (A x) for the active adapter; switching adapters is
an attribute write, so the two models cost one backbone plus ~2 x 43 MB.
Checks, against the merged references:
- tools head: vector cosine vs the fp32 reference vectors, recall and
  shortlists (as tools_local.py);
- CPM: spans vs eval_multi's reference predictions (as cpm_local.py).

    uv run --project services/cpm-scorer --with mlx-lm==0.32.2 python \\
        docs/research/cpm/local/shared_backbone.py --base ~/cpm-poc/local/models/base08-bf16 \\
        --tools-lora ~/cpm-poc/local/models/t08-lora.safetensors \\
        --cpm-lora ~/cpm-poc/span/pods/pod1/runs/r24/final \\
        --tools-data ~/cpm-poc/tools/data --tools-ref ~/cpm-poc/local/runs/tools-ref.npz \\
        --cpm-data ~/cpm-poc/span/data/wide.jsonl --cpm-ref ~/cpm-poc/span/pods/pod1/eval/r24-wide.preds.jsonl \\
        --out ~/cpm-poc/local/runs/shared-bf16.json
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from pathlib import Path

import mlx.core as mx
import mlx.nn as nn
import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "span_v2"))
sys.path.insert(0, str(HERE.parent / "tools_head"))
sys.path.insert(0, str(HERE.parent / "codemode"))

import cm_run as cm  # noqa: E402
import tools_model as tm  # noqa: E402
from memfoot import footprint_gb, peak_footprint_gb  # noqa: E402


class MultiLoRA(nn.Module):
    """A frozen base projection plus named low-rank adapters, one active."""

    def __init__(self, base: nn.Module):
        super().__init__()
        self.base = base
        self.adapters: dict[str, tuple[mx.array, mx.array, float]] = {}
        self.active: str | None = None

    def __call__(self, x):
        y = self.base(x)
        ad = self.adapters.get(self.active) if self.active else None
        if ad is None:
            return y
        a, b, scale = ad
        return y + (scale * ((x @ a.T) @ b.T)).astype(y.dtype)


def wrap(model, names: set[str]) -> dict[str, MultiLoRA]:
    """Replace each named Linear under model with a MultiLoRA wrapper."""
    wrapped = {}
    for path in sorted(names):
        parent_path, attr = path.rsplit(".", 1)
        parent = model
        for part in parent_path.split("."):
            parent = parent[int(part)] if part.isdigit() else getattr(parent, part)
        w = MultiLoRA(getattr(parent, attr))
        setattr(parent, attr, w)
        wrapped[path] = w
    return wrapped


def load_extracted(path: Path) -> dict[str, tuple[mx.array, mx.array, float]]:
    w = mx.load(str(path))
    keys = {k.rsplit(".", 1)[0] for k in w}
    return {k: (w[k + ".lora_a"], w[k + ".lora_b"], 1.0) for k in keys}


def load_peft(adapter_dir: Path) -> dict[str, tuple[mx.array, mx.array, float]]:
    cfg = json.loads((adapter_dir / "adapter_config.json").read_text())
    scale = cfg["lora_alpha"] / cfg["r"]
    w = mx.load(str(adapter_dir / "adapter_model.safetensors"))
    out: dict[str, list] = {}
    for k, v in w.items():
        # base_model.model.model.layers.N.<mod>.lora_A.weight
        stem, ab = k.rsplit(".lora_", 1)
        key = stem.replace("base_model.model.model.", "language_model.model.", 1)
        out.setdefault(key, [None, None])[0 if ab.startswith("A") else 1] = v
    return {
        k: (a.astype(mx.float32), b.astype(mx.float32), scale)
        for k, (a, b) in out.items()
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True)
    ap.add_argument("--tools-lora", type=Path, required=True)
    ap.add_argument("--cpm-lora", type=Path, required=True)
    ap.add_argument("--tools-data", type=Path, required=True)
    ap.add_argument("--tools-ref", type=Path, required=True)
    ap.add_argument("--tools-ref-short", type=Path)
    ap.add_argument("--cpm-data", type=Path, action="append", required=True)
    ap.add_argument("--cpm-ref", type=Path, action="append", required=True)
    ap.add_argument("--stride", type=int, default=3)
    ap.add_argument("--k", type=int, default=16)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()

    import eval_multi as em
    import multi_model as mm
    import span_model as sm
    import torch
    from cpm_scorer import model as m
    from cpm_scorer.bases import get_base
    from mlx_lm import load
    from safetensors.torch import load_file

    t0 = time.perf_counter()
    model, tok = load(args.base)
    tools_ad = load_extracted(args.tools_lora)
    cpm_ad = load_peft(args.cpm_lora)
    wrapped = wrap(model, set(tools_ad) | set(cpm_ad))
    for k, w in wrapped.items():
        if k in tools_ad:
            w.adapters["tools"] = tools_ad[k]
        if k in cpm_ad:
            w.adapters["cpm"] = cpm_ad[k]
    mx.eval(model.parameters())
    load_s = time.perf_counter() - t0

    def use(name: str | None) -> None:
        for w in wrapped.values():
            w.active = name

    decoder = model.model
    res: dict = {
        "base": Path(args.base).name,
        "load_s": round(load_s, 2),
        "targets": {"tools": len(tools_ad), "cpm": len(cpm_ad)},
        "loaded_footprint_gb": round(footprint_gb(), 3),
    }

    # ---- tools head
    def embed(texts, max_tokens):
        rows = [tok.encode(t, add_special_tokens=False)[:max_tokens] for t in texts]
        width = max(len(r) for r in rows)
        h = decoder(mx.array([r + [0] * (width - len(r)) for r in rows]))
        v = h[mx.arange(len(rows)), mx.array([len(r) - 1 for r in rows])].astype(
            mx.float32
        )
        v = v / mx.linalg.norm(v, axis=-1, keepdims=True)
        mx.eval(v)
        return np.array(v)

    use("tools")
    ref = np.load(args.tools_ref)
    rows = [
        json.loads(x)
        for x in (args.tools_data / "eval.jsonl").read_text().splitlines()
        if x
    ]
    seeds = sorted({r["seed"] for r in rows})
    cos_all, hits, shorts, q_lat, cat_s = [], [], {}, [], {}
    for s in seeds:
        cat = json.loads((args.tools_data / f"catalog-{s}.json").read_text())
        tools = [t for t in cat if t["name"] not in cm.MEMORY_TOOLS]
        texts = [tm.tool_text(cm.signature(t)) for t in tools]
        order = sorted(range(len(texts)), key=lambda i: len(texts[i]))
        tv = np.zeros((len(texts), ref[f"tools-{s}"].shape[1]), dtype=np.float32)
        t1 = time.perf_counter()
        for i in range(0, len(order), 32):
            idx = order[i : i + 32]
            tv[idx] = embed([texts[j] for j in idx], tm.MAX_TOOL_TOKENS)
            mx.clear_cache()
        cat_s[str(s)] = round(time.perf_counter() - t1, 2)
        cos_all.append((tv * ref[f"tools-{s}"]).sum(-1))
        names_all = {t["name"] for t in cat}
        mem = [n for n in cm.MEMORY_TOOLS if n in names_all]
        for qi, r in enumerate(x for x in rows if x["seed"] == s):
            t2 = time.perf_counter()
            qv = embed([tm.query_text(r["query"])], tm.MAX_QUERY_TOKENS)
            top = np.argsort(-(qv @ tv.T)[0])[:64]
            q_lat.append(time.perf_counter() - t2)
            cos_all.append((qv * ref[f"queries-{s}"][qi : qi + 1]).sum(-1))
            ranked = [tools[i]["name"] for i in top]
            shorts.setdefault(str(s), {})[r["case_id"]] = mem + sorted(
                ranked[: args.k - len(mem)]
            )
            need = [g for g in r["gold"] if g not in cm.MEMORY_TOOLS]
            if r["gold"]:
                hits.append(all(g in ranked[:8] for g in need))
    cos = np.concatenate(cos_all)
    res["tools"] = {
        "cos_min": round(float(cos.min()), 6),
        "cos_mean": round(float(cos.mean()), 6),
        "share_ge_0.999": round(float((cos >= 0.999).mean()), 4),
        "recall@8": round(sum(hits) / len(hits), 3),
        "n": len(hits),
        "catalog_s": cat_s,
        "query_s_p50": round(statistics.median(q_lat), 4),
    }
    if args.tools_ref_short:
        rs = json.loads(args.tools_ref_short.read_text())
        same = [sorted(rs[a][c]) == sorted(shorts[a][c]) for a in rs for c in rs[a]]
        res["tools"]["shortlists_same_as_ref"] = f"{sum(same)}/{len(same)}"

    # ---- CPM span model
    use("cpm")
    btok = m.load_tokenizer(m.download_base(get_base("qwen3.5-0.8b")))
    meta = json.loads((args.cpm_lora / em.HEAD_META).read_text())
    st = load_file(str(args.cpm_lora / sm.HEAD_FILE))
    hw, hb = (
        mx.array(st["weight"].float().numpy()),
        mx.array(st["bias"].float().numpy()),
    )
    opts = {
        "matching": meta.get("matching", "set"),
        "use_count": bool(meta.get("count")),
    }
    res["cpm"] = {}
    for data, refp in zip(args.cpm_data, args.cpm_ref, strict=True):
        drows = em.load_data(data)[1][:: args.stride]
        refs = [json.loads(x) for x in refp.read_text().splitlines() if x][
            :: args.stride
        ]
        same, lat = [], []
        for r, rr in zip(drows, refs, strict=True):
            e = mm.encode(btok, r, meta["level"], 96)
            seg = mm.segments(e, r["pairs"])
            t3 = time.perf_counter()
            h = decoder(mx.array([e.input_ids]))[0].astype(mx.float32)
            lg = h @ hw.T + hb
            mx.eval(lg)
            buf = mm.decode(
                meta["head"],
                torch.from_numpy(np.array(lg)),
                e,
                meta["k"],
                meta["max_span"],
                seg=seg,
                **opts,
            )
            pred = [list(x) for x in mm.live(buf)]
            lat.append(time.perf_counter() - t3)
            mx.clear_cache()
            same.append(pred == rr["pred"])
        res["cpm"][data.stem] = {
            "rows": len(drows),
            "same_spans": round(sum(same) / len(same), 4),
            "pack_s_p50": round(statistics.median(lat), 3),
        }
    res["peak_footprint_gb"] = round(peak_footprint_gb(), 3)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(res, indent=2) + "\n")
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
