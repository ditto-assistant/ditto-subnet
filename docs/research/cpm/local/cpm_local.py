# ruff: noqa: E501 -- long command lines in the docstring
"""Run the CPM span model (span_v2 multi head) locally and time each pack.

Same encoding, head and decoding as ../span_v2/eval_multi.py `multi` with
`--clip-pairs` (the r24 reference setting), on a strided subset of a held-out
file. Backends:

- `torch`: base + LoRA (as eval_multi), on mps or cpu, fp32 or fp16;
- `mlx`: the merged backbone from merge_cpm.py + `mlx_lm.convert` (bf16,
  fp32 or quantized); the span head (a Linear) runs in float32 on its hidden
  states, then the same CPU decode.

Per document it records the input tokens, forward seconds (to logits on the
host), decode seconds, and the process memory footprint (incl. Metal/MPS).
Predictions are compared, row by row, to a reference `*.preds.jsonl` from
eval_multi (same spans or not), and the subset's containment is reported
next to the reference's on the same rows.

    uv run --project services/cpm-scorer python docs/research/cpm/local/cpm_local.py \\
        --backend torch --device mps --model ~/cpm-poc/span/pods/pod1/runs/r24/final \\
        --data ~/cpm-poc/span/data/wide.jsonl --stride 6 \\
        --ref-preds ~/cpm-poc/span/pods/pod1/eval/r24-wide.preds.jsonl \\
        --out ~/cpm-poc/local/runs/cpm-torch-mps-wide.json
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "span_v2"))

import eval_multi as em  # noqa: E402
import multi_model as mm  # noqa: E402
import span_model as sm  # noqa: E402
from cpm_scorer import model as m  # noqa: E402
from cpm_scorer.bases import get_base  # noqa: E402
from memfoot import footprint_gb, peak_footprint_gb  # noqa: E402


def pctl(xs: list[float], p: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(p * len(xs)))]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--backend", choices=["torch", "mlx"], required=True)
    ap.add_argument("--model", type=Path, required=True)
    ap.add_argument("--base", default="qwen3.5-0.8b")
    ap.add_argument("--device", default="mps")
    ap.add_argument("--dtype", default="fp32", choices=["fp32", "fp16", "bf16"])
    ap.add_argument("--data", type=Path, required=True)
    ap.add_argument("--stride", type=int, default=1, help="every Nth row")
    ap.add_argument("--ref-preds", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()

    import torch
    from safetensors.torch import load_file

    raw, rows = em.load_data(args.data)
    rows = rows[:: args.stride]
    base_dir = m.download_base(get_base(args.base))
    tok = m.load_tokenizer(base_dir)
    meta = json.loads((args.model / em.HEAD_META).read_text())
    level = meta["level"]
    enc = [mm.encode(tok, r, level, 96) for r in rows]
    enc_needle = [mm.encode(tok, r, "needle", 96) for r in rows]
    segs = [mm.segments(e, r["pairs"]) for r, e in zip(rows, enc, strict=True)]
    opts = em.decode_opts(
        argparse.Namespace(
            matching=None,
            no_stop=False,
            null_margin=0.0,
            end_threshold=0.0,
            no_count=False,
        ),
        meta,
    )
    state = load_file(str(args.model / sm.HEAD_FILE))
    head = torch.nn.Linear(state["weight"].shape[1], state["weight"].shape[0])
    head.load_state_dict(state)
    head.eval()

    t_load = time.perf_counter()
    if args.backend == "torch":
        from torch.nn.attention import SDPBackend, sdpa_kernel

        dt = {"fp32": torch.float32, "fp16": torch.float16, "bf16": torch.bfloat16}[
            args.dtype
        ]
        net = em.load_net(base_dir, args.model).to(device=args.device, dtype=dt).eval()
        head_dev = head.to(args.device)

        def logits_for(ids):
            with torch.inference_mode(), sdpa_kernel(SDPBackend.MATH):
                t = torch.tensor([ids], dtype=torch.long, device=args.device)
                hidden = net.model(input_ids=t).last_hidden_state[0]
                lg = head_dev(hidden.float()).cpu()
            if args.device == "mps":
                torch.mps.empty_cache()
            return lg
    else:
        import mlx.core as mx
        import numpy as np
        from mlx_lm import load

        mlx_model, _ = load(str(args.model))
        w = mx.array(state["weight"].float().numpy())
        b = mx.array(state["bias"].float().numpy())

        def logits_for(ids):
            hidden = mlx_model.model(mx.array([ids]))[0].astype(mx.float32)
            lg = hidden @ w.T + b
            mx.eval(lg)
            out = torch.from_numpy(np.array(lg))
            mx.clear_cache()
            return out

    load_s = time.perf_counter() - t_load
    loaded_gb = footprint_gb()
    logits_for(enc[0].input_ids[:64])  # warm-up outside the timings

    preds, per_doc = [], []
    for i, e in enumerate(enc):
        t0 = time.perf_counter()
        lg = logits_for(e.input_ids)
        t1 = time.perf_counter()
        buf = mm.decode(
            meta["head"], lg, e, meta["k"], meta["max_span"], seg=segs[i], **opts
        )
        pred = mm.live(buf)
        t2 = time.perf_counter()
        preds.append(pred)
        per_doc.append(
            {
                "tokens": len(e.input_ids),
                "forward_s": t1 - t0,
                "decode_s": t2 - t1,
                "footprint_gb": footprint_gb(),
            }
        )
        if (i + 1) % 20 == 0:
            print(
                f"{i + 1}/{len(rows)} last {len(e.input_ids)} tok {t1 - t0:.2f}s "
                f"footprint {footprint_gb():.2f} GB",
                flush=True,
            )

    out_rows = em.score_rows(tok, rows, enc, enc_needle, segs, preds)
    pos = [x for x in out_rows if x["n_gold"]]
    nul = [x for x in out_rows if not x["n_gold"]]
    res = {
        "backend": args.backend,
        "device": args.device if args.backend == "torch" else "metal",
        "dtype": args.dtype if args.backend == "torch" else args.model.name,
        "data": args.data.name,
        "rows": len(rows),
        "stride": args.stride,
        "load_s": round(load_s, 2),
        "loaded_footprint_gb": round(loaded_gb, 3),
        "peak_footprint_gb": round(peak_footprint_gb(), 3),
        "tokens": {
            "p50": pctl([d["tokens"] for d in per_doc], 0.5),
            "max": max(d["tokens"] for d in per_doc),
        },
        "forward_s": {
            "p50": round(pctl([d["forward_s"] for d in per_doc], 0.5), 3),
            "p95": round(pctl([d["forward_s"] for d in per_doc], 0.95), 3),
        },
        "decode_s": {
            "p50": round(pctl([d["decode_s"] for d in per_doc], 0.5), 3),
            "p95": round(pctl([d["decode_s"] for d in per_doc], 0.95), 3),
        },
        "pack_s": {
            "p50": round(
                pctl([d["forward_s"] + d["decode_s"] for d in per_doc], 0.5), 3
            ),
            "p95": round(
                pctl([d["forward_s"] + d["decode_s"] for d in per_doc], 0.95), 3
            ),
        },
        "ms_per_1k_tokens": round(
            1000
            * statistics.fmean(d["forward_s"] / d["tokens"] * 1000 for d in per_doc),
            1,
        ),
        "needle_gold_contained": round(
            statistics.fmean(x["needle_gold_contained"] for x in pos), 4
        )
        if pos
        else None,
        "null_correct": round(
            statistics.fmean(float(x["null_correct"]) for x in nul), 4
        )
        if nul
        else None,
        "packet_tokens": round(statistics.fmean(x["tokens"] for x in pos), 1)
        if pos
        else None,
        "n_pos": len(pos),
        "n_null": len(nul),
    }
    if args.ref_preds:
        # eval_multi writes one row per input row, in order; (seed_key,
        # case_id) is not unique (variants), so match by row index
        ref_all = [json.loads(x) for x in args.ref_preds.read_text().splitlines() if x]
        ref = ref_all[:: args.stride]
        assert len(ref) == len(out_rows) and all(
            a["case_id"] == b["case_id"] for a, b in zip(ref, out_rows, strict=True)
        )
        same = [a["pred"] == b["pred"] for a, b in zip(ref, out_rows, strict=True)]
        rpos = [a for a, b in zip(ref, out_rows, strict=True) if b["n_gold"]]
        rnul = [a for a, b in zip(ref, out_rows, strict=True) if not b["n_gold"]]
        res["ref"] = {
            "same_spans": round(sum(same) / len(same), 4),
            "needle_gold_contained": round(
                statistics.fmean(x["needle_gold_contained"] for x in rpos), 4
            )
            if rpos
            else None,
            "null_correct": round(
                statistics.fmean(float(x["null_correct"]) for x in rnul), 4
            )
            if rnul
            else None,
            "packet_tokens": round(statistics.fmean(x["tokens"] for x in rpos), 1)
            if rpos
            else None,
        }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(res, indent=2) + "\n")
    args.out.with_suffix(".docs.jsonl").write_text(
        "".join(json.dumps(d) + "\n" for d in per_doc)
    )
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
