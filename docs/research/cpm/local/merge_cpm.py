# ruff: noqa: E501 -- long command lines in the docstring
"""Merge a span_v2 LoRA into its Qwen3.5 base and save a plain HF checkpoint
(text-only, for `mlx_lm.convert`), with the span head copied alongside.

Runs on the CPU in float32; the head is not touched (it reads the backbone's
final hidden state, so it works unchanged on the merged weights).

    uv run --project services/cpm-scorer python docs/research/cpm/local/merge_cpm.py \\
        --model ~/cpm-poc/span/pods/pod1/runs/r24/final --out ~/cpm-poc/local/models/cpm-r24-hf
    ~/cpm-poc/cm/mlxenv/bin/python -m mlx_lm convert --hf-path ~/cpm-poc/local/models/cpm-r24-hf \\
        --mlx-path ~/cpm-poc/local/models/cpm-r24-bf16 --dtype bfloat16
"""

from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

from cpm_scorer import model as m
from cpm_scorer.bases import get_base


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", type=Path, required=True)
    ap.add_argument("--base", default="qwen3.5-0.8b")
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    base_dir = m.download_base(get_base(args.base))
    tok = m.load_tokenizer(base_dir)
    net = m.apply_lora(m.load_base_model(base_dir), args.model)
    args.out.mkdir(parents=True, exist_ok=True)
    net.save_pretrained(args.out, safe_serialization=True)
    tok.save_pretrained(args.out)
    # mlx_lm keys its Qwen3.5 module on "qwen3_5"; the text-only class saves
    # "qwen3_5_text" (same weights, no vision tower).
    cfg_path = args.out / "config.json"
    cfg = json.loads(cfg_path.read_text())
    cfg["model_type"] = "qwen3_5"
    cfg_path.write_text(json.dumps(cfg, indent=2) + "\n")
    for name in ("span_head.safetensors", "head_meta.json"):
        shutil.copy(args.model / name, args.out / name)
    print(f"merged {args.model} into {args.out}")


if __name__ == "__main__":
    main()
