"""Train the tools head: a contrastive LoRA bi-encoder on Qwen3.5.

Per case the request vector must score each gold tool above that case's
negatives (same-app look-alikes, IDF confusions, random tools): an InfoNCE
loss per gold tool, with the case's other gold tools left out of its
denominator. Checkpoints (adapter + optimiser + step) every --ckpt-every
optimiser steps; a rerun with the same --out resumes.

    uv run --project services/cpm-scorer python \\
        docs/research/cpm/tools_head/tools_train.py \\
        --data data/train.jsonl --out runs/t08 --device cuda --bf16
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import tools_model as tm  # noqa: E402
from cpm_scorer import model as m  # noqa: E402
from cpm_scorer.bases import ALLOWED_LORA_TARGETS, get_base  # noqa: E402


def log(msg: str) -> None:
    print(f"[tools_train {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--base", default="qwen3.5-0.8b")
    ap.add_argument("--device", default="cuda")
    ap.add_argument("--bf16", action="store_true")
    ap.add_argument("--rank", type=int, default=16)
    ap.add_argument("--alpha", type=int, default=32)
    ap.add_argument("--lr", type=float, default=1e-4)
    ap.add_argument("--epochs", type=int, default=2)
    ap.add_argument("--accum", type=int, default=4)
    ap.add_argument("--negs", type=int, default=48, help="negatives sampled per case")
    ap.add_argument("--tau", type=float, default=0.05)
    ap.add_argument("--warmup", type=int, default=10)
    ap.add_argument("--ckpt-every", type=int, default=50)
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()

    import torch
    from peft import LoraConfig, PeftModel, get_peft_model

    torch.manual_seed(args.seed)
    raw = args.data.read_bytes()
    data_sha = hashlib.sha256(raw).hexdigest()
    rows = [json.loads(x) for x in raw.decode().splitlines() if x]
    base_dir = m.download_base(get_base(args.base))
    tok = m.load_tokenizer(base_dir)
    net = m.load_base_model(base_dir)
    net.config.use_cache = False
    net.gradient_checkpointing_enable(
        gradient_checkpointing_kwargs={"use_reentrant": False}
    )
    net.enable_input_require_grads()
    args.out.mkdir(parents=True, exist_ok=True)
    state_f, ckpt_dir = args.out / "state.json", args.out / "adapter"
    step0 = 0
    if state_f.exists():
        net = PeftModel.from_pretrained(net, str(ckpt_dir), is_trainable=True)
        step0 = json.loads(state_f.read_text())["step"]
        log(f"resuming at step {step0}")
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
    decoder = net.get_base_model().model
    params = [p for p in net.parameters() if p.requires_grad]
    opt = torch.optim.AdamW(params, lr=args.lr, weight_decay=0.0)
    order: list[int] = []
    for ep in range(args.epochs):
        idx = list(range(len(rows)))
        random.Random(args.seed * 1000 + ep).shuffle(idx)
        order += idx
    steps = len(order) // args.accum

    def lr_at(s: int) -> float:
        if s < args.warmup:
            return (s + 1) / args.warmup
        return 0.1 + 0.9 * 0.5 * (
            1 + math.cos(math.pi * (s - args.warmup) / max(1, steps - args.warmup))
        )

    sched = torch.optim.lr_scheduler.LambdaLR(opt, lr_at)
    if step0:
        st = torch.load(
            args.out / "optim.pt", map_location=args.device, weights_only=True
        )
        opt.load_state_dict(st["opt"])
        sched.load_state_dict(st["sched"])

    def save(step: int) -> None:
        net.save_pretrained(str(ckpt_dir))
        torch.save(
            {"opt": opt.state_dict(), "sched": sched.state_dict()},
            args.out / "optim.pt",
        )
        state_f.write_text(json.dumps({"step": step, "steps": steps}))

    log(
        f"{len(rows)} cases, {steps} optimiser steps of {args.accum} "
        f"(data sha256 {data_sha[:16]})"
    )
    t0, recent = time.time(), []
    for step in range(step0, steps):
        opt.zero_grad(set_to_none=True)
        tot = 0.0
        for j in range(args.accum):
            i = order[step * args.accum + j]
            r = rows[i]
            rng = random.Random(f"{args.seed}:{step}:{j}")
            negs = rng.sample(r["neg"], min(args.negs, len(r["neg"])))
            q = tm.embed(
                decoder,
                tok,
                [tm.query_text(r["query"])],
                tm.MAX_QUERY_TOKENS,
                args.device,
                args.bf16,
            )
            c = tm.embed(
                decoder,
                tok,
                [tm.tool_text(t) for t in r["pos"] + negs],
                tm.MAX_TOOL_TOKENS,
                args.device,
                args.bf16,
            )
            s = (q @ c.T)[0] / args.tau
            npos = len(r["pos"])
            neg_s = s[npos:]
            loss = (
                torch.stack(
                    [
                        -torch.log_softmax(torch.cat([s[p : p + 1], neg_s]), 0)[0]
                        for p in range(npos)
                    ]
                ).mean()
                / args.accum
            )
            loss.backward()
            tot += loss.item()
        torch.nn.utils.clip_grad_norm_(params, 1.0)
        opt.step()
        sched.step()
        recent.append(tot)
        if (step + 1) % 10 == 0:
            log(
                f"step {step + 1}/{steps} "
                f"loss {sum(recent[-10:]) / len(recent[-10:]):.4f} "
                f"{(time.time() - t0) / (step + 1 - step0):.2f}s/step"
            )
        if (step + 1) % args.ckpt_every == 0:
            save(step + 1)
    save(steps)
    final = args.out / "final"
    net.save_pretrained(str(final))
    (final / "train_meta.json").write_text(
        json.dumps(
            {
                "base": args.base,
                "data_sha256": data_sha,
                "cases": len(rows),
                "steps": steps,
                "args": {k: str(v) for k, v in vars(args).items()},
                "query_prefix": tm.QUERY_PREFIX,
                "tool_prefix": tm.TOOL_PREFIX,
            },
            indent=2,
        )
        + "\n"
    )
    log(f"saved {final}")


if __name__ == "__main__":
    main()
