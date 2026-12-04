# ruff: noqa: E501 -- long command lines in the docstring
"""Recover a LoRA adapter from a merged checkpoint: delta = merged - base per
linear weight, truncated SVD at --rank. Used for the tools head, whose
merged checkpoint is the only local copy (its PEFT adapter lives on the
training pod), so the tools head and the CPM span model can share one
Qwen3.5-0.8B backbone with two adapters.

Reports, per target, how much of the delta the rank-r factors explain and
checks that no non-linear tensor (norms, conv, embeddings, A_log, dt_bias)
differs, which would make a shared backbone inexact.

    uv run --project services/cpm-scorer python docs/research/cpm/local/extract_lora.py \\
        --merged ~/cpm-poc/tools/merged/t08 --out ~/cpm-poc/local/models/t08-lora.safetensors
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import torch
from safetensors import safe_open
from safetensors.torch import save_file

PREFIX = "model.language_model."


def tensors(d: Path) -> dict[str, Path]:
    idx = json.loads((d / "model.safetensors.index.json").read_text())["weight_map"]
    return {k: d / f for k, f in idx.items() if k.startswith(PREFIX)}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--merged", type=Path, required=True)
    ap.add_argument(
        "--base", type=Path, default=None, help="default: cached Qwen3.5-0.8B"
    )
    ap.add_argument("--rank", type=int, default=16)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    base = args.base or next(
        (
            Path.home() / ".cache/huggingface/hub/models--Qwen--Qwen3.5-0.8B/snapshots"
        ).iterdir()
    )
    mt, bt = tensors(args.merged), tensors(base)
    if set(mt) != set(bt):
        raise SystemExit("merged and base checkpoints differ in tensor names")
    out: dict[str, torch.Tensor] = {}
    stats, other_changed = [], []
    for name in sorted(mt):
        with safe_open(str(mt[name]), "pt") as f:
            w1 = f.get_tensor(name).float()
        with safe_open(str(bt[name]), "pt") as f:
            w0 = f.get_tensor(name).float()
        delta = w1 - w0
        if not delta.abs().max():
            continue
        is_linear = name.endswith("proj.weight") or "proj_" in name
        if w1.ndim != 2 or not is_linear:
            other_changed.append(name)
            continue
        u, s, vh = torch.linalg.svd(delta, full_matrices=False)
        r = args.rank
        energy = float((s[:r] ** 2).sum() / (s**2).sum())
        approx = (u[:, :r] * s[:r]) @ vh[:r]
        rel = float((delta - approx).norm() / delta.norm())
        # mlx_lm layout: language_model.model.layers.N.<mod>
        key = "language_model.model." + name[len(PREFIX) :].removesuffix(".weight")
        out[key + ".lora_b"] = (u[:, :r] * s[:r]).contiguous()  # [out, r]
        out[key + ".lora_a"] = vh[:r].contiguous()  # [r, in]
        stats.append(
            (name, energy, rel, float(s[r]) / float(s[0]) if len(s) > r else 0.0)
        )
    save_file(out, str(args.out))
    worst = max(stats, key=lambda x: x[2])
    summary = {
        "targets": len(stats),
        "rank": args.rank,
        "min_energy": round(min(x[1] for x in stats), 6),
        "max_rel_residual": round(worst[2], 6),
        "worst": worst[0],
        "max_sigma_r_over_sigma_1": round(max(x[3] for x in stats), 6),
        "non_linear_changed": other_changed,
        "out": str(args.out),
    }
    args.out.with_suffix(".json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
