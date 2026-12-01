"""LoRA SFT of the Qwen3.5 executor with PyTorch on MPS (loss on completions only).

MLX cannot train Qwen3.5 here: its gated-delta Metal kernel has no VJP, and
the ops fallback unrolls the recurrence per token, which exhausted memory on
the Mac mini. This uses the span PoC's text-only float32 loader, whose chunked
PyTorch gated-delta path trains stably. Checkpoints every --save-every steps;
--resume continues from the last one.

    uv run --project services/cpm-scorer python \
        docs/research/cpm/codemode/sft_train_torch.py \
        --data sft/train.jsonl --out adapters/q2b-r16 --device mps
"""

from __future__ import annotations

import argparse
import json
import math
import random
import time
from pathlib import Path

from cpm_scorer import model as m
from cpm_scorer.bases import ALLOWED_LORA_TARGETS, get_base


def log(msg: str) -> None:
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="qwen3.5-2b")
    ap.add_argument("--data", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--device", default="mps")
    ap.add_argument("--rank", type=int, default=16)
    ap.add_argument("--alpha", type=int, default=32)
    ap.add_argument("--lr", type=float, default=1e-4)
    ap.add_argument("--epochs", type=float, default=2.0)
    ap.add_argument("--accum", type=int, default=4)
    ap.add_argument("--max-tokens", type=int, default=6144)
    ap.add_argument("--save-every", type=int, default=25)
    ap.add_argument("--resume", action="store_true")
    ap.add_argument(
        "--val-limit",
        type=int,
        default=48,
        help="validation examples per evaluation (bounds time and MPS memory)",
    )
    args = ap.parse_args()

    import torch
    from peft import LoraConfig, PeftModel, get_peft_model

    torch.manual_seed(7)
    base = get_base(args.base)
    base_dir = m.download_base(base)
    tok = m.load_tokenizer(base_dir)

    def encode(ex: dict) -> tuple[list[int], int]:
        p = tok.encode(ex["prompt"], add_special_tokens=False)
        c = tok.encode(ex["completion"], add_special_tokens=False)
        return p + c, len(p)

    rows = [json.loads(line) for line in args.data.read_text().splitlines()]
    val_rows = [
        json.loads(line)
        for line in args.data.with_name(args.data.stem + "-val.jsonl")
        .read_text()
        .splitlines()
    ]
    data = [e for e in map(encode, rows) if len(e[0]) <= args.max_tokens]
    val = [e for e in map(encode, val_rows) if len(e[0]) <= args.max_tokens]
    val = val[: args.val_limit]
    log(
        f"{len(data)} train / {len(val)} val examples "
        f"(dropped {len(rows) - len(data)} over {args.max_tokens} tokens)"
    )

    net = m.load_base_model(base_dir)
    net.config.use_cache = False
    net.gradient_checkpointing_enable(
        gradient_checkpointing_kwargs={"use_reentrant": False}
    )
    net.enable_input_require_grads()
    ckpt = args.out / "adapter"
    step0 = 0
    if args.resume and (args.out / "state.json").exists():
        net = PeftModel.from_pretrained(net, str(ckpt), is_trainable=True)
        step0 = json.loads((args.out / "state.json").read_text())["step"]
        log(f"resumed at step {step0}")
    else:
        net = get_peft_model(
            net,
            LoraConfig(
                r=args.rank,
                lora_alpha=args.alpha,
                lora_dropout=0.0,
                target_modules=sorted(ALLOWED_LORA_TARGETS),
            ),
        )
    net.to(device=args.device, dtype=torch.float32)
    net.train()
    params = [p for p in net.parameters() if p.requires_grad]
    log(f"trainable {sum(p.numel() for p in params) / 1e6:.1f}M")

    order: list[int] = []
    for ep in range(math.ceil(args.epochs)):
        idx = list(range(len(data)))
        random.Random(ep).shuffle(idx)
        order += idx
    order = order[: int(len(data) * args.epochs)]
    steps = len(order) // args.accum
    opt = torch.optim.AdamW(params, lr=args.lr, weight_decay=0.0)
    sched = torch.optim.lr_scheduler.LambdaLR(
        opt,
        lambda s: (
            0.1 + 0.9 * 0.5 * (1 + math.cos(math.pi * min(1.0, s / max(1, steps))))
        ),
    )
    if step0:
        st = torch.load(
            args.out / "optim.pt", map_location=args.device, weights_only=True
        )
        opt.load_state_dict(st["opt"])
        sched.load_state_dict(st["sched"])

    def loss_of(ids: list[int], offset: int):
        x = torch.tensor([ids], device=args.device)
        labels = x.clone()
        labels[0, :offset] = -100
        return net(input_ids=x, labels=labels).loss

    def evaluate() -> float:
        net.eval()
        tot = 0.0
        with torch.no_grad():
            for ids, off in val:
                tot += loss_of(ids, off).item()
                # Without this the MPS cache grows across a long eval until
                # the Mac swaps (seen at 70 GB on a 64 GB mini).
                if args.device == "mps":
                    torch.mps.empty_cache()
        net.train()
        return tot / max(1, len(val))

    def save(step: int) -> None:
        net.save_pretrained(str(ckpt))
        torch.save(
            {"opt": opt.state_dict(), "sched": sched.state_dict()},
            args.out / "optim.pt",
        )
        (args.out / "state.json").write_text(json.dumps({"step": step, "steps": steps}))

    args.out.mkdir(parents=True, exist_ok=True)
    log(
        f"{steps} optimiser steps of {args.accum}; val loss before {evaluate():.4f}"
        if step0 == 0
        else f"{steps} steps"
    )
    t0, recent = time.time(), []
    for step in range(step0, steps):
        opt.zero_grad(set_to_none=True)
        tot = 0.0
        for j in range(args.accum):
            ids, off = data[order[step * args.accum + j]]
            loss = loss_of(ids, off) / args.accum
            loss.backward()
            tot += loss.item()
        torch.nn.utils.clip_grad_norm_(params, 1.0)
        opt.step()
        sched.step()
        if args.device == "mps":
            torch.mps.empty_cache()
        recent.append(tot)
        if (step + 1) % 5 == 0:
            log(
                f"step {step + 1}/{steps} "
                f"loss {sum(recent[-5:]) / len(recent[-5:]):.4f} "
                f"{(time.time() - t0) / (step + 1 - step0):.1f}s/step"
            )
        if (step + 1) % args.save_every == 0:
            save(step + 1)
            log(f"saved step {step + 1}; val loss {evaluate():.4f}")
    save(steps)
    log(f"final val loss {evaluate():.4f}")
    (args.out / "trained").write_text("done\n")


if __name__ == "__main__":
    main()
