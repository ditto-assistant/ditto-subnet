"""Bake a PEFT LoRA adapter into a copy of the original Qwen3.5 checkpoint.

The result keeps the original file layout (vision tower and MTP head
included), so mlx_lm.load(<out>) serves it with the fast inference kernels.
Each target weight becomes W + (alpha / r) * B @ A, computed in float32 and
stored in the original dtype.

    uv run --project services/cpm-scorer python \
        docs/research/cpm/codemode/sft_merge.py \
        --adapter adapters/q2b-r16/adapter --out merged/q2b-r16
"""

from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

import torch
from safetensors.torch import load_file, save_file


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--adapter", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument(
        "--snapshot",
        type=Path,
        default=None,
        help="original HF snapshot dir (default: cached Qwen3.5-2B)",
    )
    args = ap.parse_args()
    snap = args.snapshot or next(
        (
            Path.home() / ".cache/huggingface/hub/models--Qwen--Qwen3.5-2B/snapshots"
        ).iterdir()
    )
    cfg = json.loads((args.adapter / "adapter_config.json").read_text())
    scale = cfg["lora_alpha"] / cfg["r"]
    lora = load_file(str(args.adapter / "adapter_model.safetensors"))
    pairs: dict[str, dict[str, torch.Tensor]] = {}
    for k, v in lora.items():
        # base_model.model.model.layers.N.<mod>.lora_A.weight
        #   -> model.language_model.layers.N.<mod>.weight
        stem, ab = k.rsplit(".lora_", 1)
        target = (
            stem.replace("base_model.model.model.", "model.language_model.", 1)
            + ".weight"
        )
        pairs.setdefault(target, {})[ab.split(".")[0]] = v
    if args.out.exists():
        shutil.rmtree(args.out)
    shutil.copytree(snap, args.out, symlinks=False)
    changed = 0
    for f in sorted(args.out.glob("*.safetensors")):
        tensors = load_file(str(f))
        for name in list(tensors):
            if name in pairs:
                a, b = pairs[name]["A"].float(), pairs[name]["B"].float()
                w = tensors[name]
                tensors[name] = (w.float() + scale * (b @ a)).to(w.dtype)
                changed += 1
        f.unlink()
        save_file(tensors, str(f), metadata={"format": "pt"})
    print(
        json.dumps(
            {
                "merged_tensors": changed,
                "adapter_targets": len(pairs),
                "scale": scale,
                "out": str(args.out),
            }
        )
    )
    if changed != len(pairs):
        raise SystemExit(
            f"merged {changed} of {len(pairs)} adapter targets: key mapping is wrong"
        )


if __name__ == "__main__":
    main()
